"""Extracted pure helpers and snapshot cache DTO for Step-4 JobMcpBroker tools."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from opendv.models.document_ir import DOC_SOURCE_KINDS, SourceBlob
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import GroundingReceipt
from opendv.models.grounding import GroundingResponse
from opendv.models.grounding_spi import DocumentGroundingInput
from opendv.models.json_hasher import sha256_jcs
from opendv.models.ontology import GraphAOntology
from opendv.models.pii_tokenizer import (
    ensure_no_redacted_placeholder as _check_quote_no_leaks,
)
from opendv.models.project import ConceptMemorySpec, EvolutionLockSpec, StagedCandidateSpec
from opendv.models.project_spi import ArtifactKind, ProjectView
from opendv.models.sources import DocumentMap, SourceSummary
from opendv.models.wire_dtos_discovery import FiboQueryReq, FiboQueryResp, ScoutDigest
from opendv.project.core.service import ProjectService
from opendv.service._mcp_ports import (
    latest_artifact_payload,
    list_all_project_artifacts,
    resolve_doc_source_path_or_bytes,
)
from opendv.service.parsing_svc import ParsingService
from opendv.service.workflows._discovery_wave_ops import load_doc_map_for_source
from opendv.service.workflows._doc_enrichment import EnrichmentDocInput
from opendv.service.workflows._doc_enrichment_verify import check_op_no_leaks
from opendv.service.workflows._ocr_hydration import hydrate_ir_with_receipts_digest
from opendv.service.workflows._ontology_grounding import (
    GROUNDING_MIN_CONFIDENCE,
    map_op_citations,
)

if TYPE_CHECKING:
    from opendv.service._mcp_tools import BrokerToolContext
    from opendv.service.workflows._grounding_projection import GroundingProjectionResult


@dataclass(frozen=True, slots=True)
class CachedGroundingSnapshot:
    """Cached Phase-B post-pin grounding snapshot shared with MCP tools."""

    response: GroundingResponse
    receipts_by_id: dict[str, GroundingReceipt]
    projection: GroundingProjectionResult


def compute_overlay_sha256(
    existing_ont: GraphAOntology,
    mem_specs: Sequence[ConceptMemorySpec],
    steward_answers: Mapping[str, str] | Sequence[str] | None,
    discovery_mode: str,
) -> str:
    """Return deterministic RFC 8785 JCS digest over overlay inputs."""
    norm_answers: Any
    if isinstance(steward_answers, Mapping):
        norm_answers = [[str(k), str(v)] for k, v in sorted(steward_answers.items())]
    elif steward_answers is not None:
        norm_answers = [str(v) for v in steward_answers]
    else:
        norm_answers = None
    payload = {
        "ontology_sha256": sha256_jcs(existing_ont),
        "concept_memory": [m.model_dump(mode="json") for m in mem_specs],
        "steward_answers": norm_answers,
        "discovery_mode": discovery_mode,
    }
    return sha256_jcs(payload)


def _latest_rev_payload(
    project_service: ProjectService, project_id: str, kind: ArtifactKind
) -> dict[str, Any] | None:
    return latest_artifact_payload(project_service, project_id, kind)


def _norm_slug(name: str) -> str:
    low = name.strip().lower()
    for prefix in ("hub_", "lnk_", "t_lnk_", "sal_", "hal_", "sat_", "mas_", "esat_", "ref_"):
        if low.startswith(prefix):
            low = low[len(prefix) :]
            break
    if low.endswith("_canonical"):
        low = low[: -len("_canonical")]
    return re.sub(r"[^a-z0-9]+", "", low)


def _locked_hub_names(project_service: ProjectService, project_id: str) -> set[str]:
    raw_lock = _latest_rev_payload(project_service, project_id, ArtifactKind.EVOLUTION_LOCK)
    if not raw_lock:
        return set()
    locks = EvolutionLockSpec.model_validate(raw_lock)
    return {_norm_slug(name) for name in locks.locked_hub_bks}


def _locked_link_names(project_service: ProjectService, project_id: str) -> set[str]:
    raw_lock = _latest_rev_payload(project_service, project_id, ArtifactKind.EVOLUTION_LOCK)
    if not raw_lock:
        return set()
    locks = EvolutionLockSpec.model_validate(raw_lock)
    return set(locks.locked_links.keys())


def _slug_key(prefix: str, name: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "_", name.lower()).strip("_")[:28] or "concept"
    sha8 = hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]
    return f"{prefix}-{slug}-{sha8}"


def _derive_grounding_path(op: Any) -> Literal["PATH_A1", "PATH_A2", "PATH_B1", "PATH_B2"]:
    mappings = list(getattr(op, "external_mappings", ()) or ())
    single = getattr(op, "mapping", None)
    if single is not None:
        mappings.append(single)
    qualifying = [m for m in mappings if m.confidence >= GROUNDING_MIN_CONFIDENCE]
    if any(m.mapping_type == "skos:exactMatch" for m in qualifying):
        return "PATH_A1"
    if any(m.mapping_type == "skos:closeMatch" for m in qualifying):
        return "PATH_A2"
    if (
        getattr(op, "table_bindings", None)
        or getattr(op, "source_citations", None)
        or getattr(op, "mcp_evidence", None)
        or getattr(op, "op_type", "") in ("AddTableBinding", "AddSourceCitation", "AddMcpEvidence")
    ):
        return "PATH_B1"
    return "PATH_B2"


_GPATH = Literal["PATH_A1", "PATH_A2", "PATH_B1", "PATH_B2"]
_PATH_RANK: dict[_GPATH, int] = {"PATH_A1": 4, "PATH_A2": 3, "PATH_B1": 2, "PATH_B2": 1}
_PARENT_INHERIT_OPS = frozenset(
    {
        "SetConceptKeyAuthority",
        "AddKeyAuthorityPattern",
        "SetConceptGovernanceTags",
        "UpdateAttributeMetadata",
        "SetDescription",
        "AddSynonym",
        "SetParentConcept",
        "AddExternalMapping",
    }
)


def _max_gpath(cur: _GPATH | None, nxt: _GPATH) -> _GPATH:
    if cur is None or _PATH_RANK[nxt] > _PATH_RANK[cur]:
        return nxt
    return cur


def _concept_evidence_path(
    ext_maps: Sequence[Any], tbs: Sequence[Any], cits: Sequence[Any], mcps: Sequence[Any]
) -> _GPATH:
    qual = [m for m in ext_maps if m.confidence >= GROUNDING_MIN_CONFIDENCE]
    if any(m.mapping_type == "skos:exactMatch" for m in qual):
        return "PATH_A1"
    if any(m.mapping_type == "skos:closeMatch" for m in qual):
        return "PATH_A2"
    if tbs or cits or mcps:
        return "PATH_B1"
    return "PATH_B2"


def derive_batch_grounding_paths(
    ops: Sequence[Any],
    *,
    base_ontology: GraphAOntology | None,
    existing_staged: Sequence[StagedCandidateSpec] = (),
) -> list[_GPATH]:
    """Classify additive delta ops against committed, existing staged, and current batch state."""
    concept_paths: dict[str, _GPATH] = {}
    bound_attrs: set[tuple[str, str]] = set()
    cited_concepts: set[str] = set()
    enum_paths: dict[str, _GPATH] = {}

    def _rec_tb(cu: str, tb: Any) -> None:
        bound_attrs.add((cu, tb.col_name))
        if tb.attribute_name:
            bound_attrs.add((cu, tb.attribute_name))

    def _absorb(op: Any, fallback_cu: str | None = None) -> None:
        ot = op.op_type
        cu = getattr(op, "concept_uri", None) or fallback_cu
        if ot == "AddConcept" and cu:
            cp = _concept_evidence_path(
                op.external_mappings, op.table_bindings, op.source_citations, op.mcp_evidence
            )
            concept_paths[cu] = _max_gpath(concept_paths.get(cu), cp)
            if op.source_citations or op.mcp_evidence:
                cited_concepts.add(cu)
            for tb in op.table_bindings:
                _rec_tb(cu, tb)
        elif ot == "AddEnumeration":
            ep: _GPATH = "PATH_B1" if op.enumeration.source_table_bindings else "PATH_B2"
            enum_paths[op.enumeration.enum_uri] = _max_gpath(
                enum_paths.get(op.enumeration.enum_uri), ep
            )
        elif ot == "AddTableBinding" and cu:
            _rec_tb(cu, op.binding)
            concept_paths[cu] = _max_gpath(concept_paths.get(cu), "PATH_B1")
        elif ot in ("AddSourceCitation", "AddMcpEvidence") and cu:
            cited_concepts.add(cu)
            concept_paths[cu] = _max_gpath(concept_paths.get(cu), "PATH_B1")

    if base_ontology is not None:
        for c in base_ontology.concepts:
            cu = c.concept_uri
            concept_paths[cu] = _concept_evidence_path(
                c.external_mappings, c.table_bindings, c.source_citations, c.mcp_evidence
            )
            if c.source_citations or c.mcp_evidence:
                cited_concepts.add(cu)
            for tb in c.table_bindings:
                _rec_tb(cu, tb)
        for en in base_ontology.enumerations:
            enum_paths[en.enum_uri] = "PATH_B1" if en.source_table_bindings else "PATH_B2"

    for cand in existing_staged:
        if cand.status in ("PROMOTED", "DISMISSED") or (
            cand.requires_confirmation and cand.tentative_match is not None
        ):
            continue
        cu = cand.concept_uri
        if cand.op_type == "AddConcept" or any(o.op_type == "AddConcept" for o in cand.staged_ops):
            concept_paths[cu] = _max_gpath(concept_paths.get(cu), cand.grounding_path)
        if cand.source_citations or cand.mcp_evidence:
            cited_concepts.add(cu)
        for tb in cand.table_bindings:
            _rec_tb(cu, tb)
        for sop in cand.staged_ops:
            _absorb(sop, cu)

    for op in ops:
        _absorb(op)

    out: list[_GPATH] = []
    for op in ops:
        ot = op.op_type
        if ot == "AddConcept":
            out.append(concept_paths.get(op.concept_uri, "PATH_B2"))
        elif ot == "AddEnumeration":
            out.append(enum_paths.get(op.enumeration.enum_uri, "PATH_B2"))
        elif ot == "AddEnumerationCode":
            out.append(enum_paths.get(op.enum_uri, "PATH_B2"))
        elif ot == "AddRelationship":
            r = op.relationship
            has_ev = bool(
                (r.source_table_id and (r.source_col_name or r.source_col_names))
                or r.standard_property_uri
            )
            out.append("PATH_B1" if has_ev else "PATH_B2")
        elif ot == "AddAttribute":
            parent_p = concept_paths.get(op.concept_uri, "PATH_B2")
            aname = op.attribute.name
            has_bind = (op.concept_uri, aname) in bound_attrs or op.concept_uri in cited_concepts
            out.append("PATH_B1" if parent_p != "PATH_B2" and has_bind else "PATH_B2")
        elif ot in ("AddTableBinding", "AddSourceCitation", "AddMcpEvidence"):
            p_path = concept_paths.get(op.concept_uri, "PATH_B2")
            out.append("PATH_B1" if p_path != "PATH_B2" else "PATH_B2")
        elif ot in _PARENT_INHERIT_OPS:
            out.append(concept_paths.get(op.concept_uri, "PATH_B2"))
        else:
            out.append("PATH_B2")
    return out


def load_grounding_receipts_index(
    project_service: ProjectService, project_id: str
) -> dict[str, GroundingReceipt]:
    """Load persisted GroundingReceipt artifacts indexed by receipt_id."""
    out: dict[str, GroundingReceipt] = {}
    for env in list_all_project_artifacts(
        project_service,
        project_id,
        kind=ArtifactKind.GROUNDING_RECEIPT,
        is_active_only=False,
        include_payload=True,
    ):
        if env.payload is None:
            continue
        rcpt = GroundingReceipt.model_validate(env.payload)
        out[rcpt.receipt_id] = rcpt
    return out


def reconcile_op_grounding_receipts(
    op: Any,
    receipts_by_id: Mapping[str, GroundingReceipt],
    *,
    run_id: str,
) -> Any:
    """Validate and canonicalize ExternalMapping fields from server-minted GroundingReceipts."""

    def _fix_mapping(m: Any) -> Any:
        rid = getattr(m, "grounding_receipt_id", None)
        if not rid:
            return m
        rcpt = receipts_by_id.get(rid)
        if (
            rcpt is None
            or rcpt.provenance != "server_verified"
            or rcpt.mapping_type == "skos:relatedMatch"
            or rcpt.standard_uri != m.standard_uri
        ):
            raise OpenDVError(
                f"Invalid or mismatched grounding_receipt_id '{rid}' for '{m.standard_uri}'.",
                error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
                run_id=run_id,
            )
        return m.model_copy(
            update={
                "reference_pack_id": rcpt.reference_pack_id,
                "reference_pack_sha256": rcpt.reference_pack_sha256,
                "confidence": rcpt.confidence,
                "mapping_type": rcpt.mapping_type,
            }
        )

    if op.op_type == "AddConcept" and op.external_mappings:
        return op.model_copy(
            update={"external_mappings": [_fix_mapping(m) for m in op.external_mappings]}
        )
    if op.op_type == "AddExternalMapping":
        return op.model_copy(update={"mapping": _fix_mapping(op.mapping)})
    return op


async def coord_dispatch_scout(
    ctx: BrokerToolContext,
    scout_kind: Literal["table_cluster", "page_range"],
    target_ids: Sequence[str],
) -> list[ScoutDigest]:
    """Dispatch isolated Step 4 scouts via ScoutToolDispatcher with drain tracking."""
    hc = ctx.coord()
    if hc.hold_requested:
        raise OpenDVError(
            "Cannot dispatch scouts after HOLD_REQUESTED.",
            error_code=ErrorCode.HOLD_CHECKPOINTED,
            run_id=ctx.run_id,
        )
    ctx.budget_tracker.check_and_consume(
        {"scout_kind": scout_kind, "target_ids": list(target_ids)},
        tool_name="dispatch_scout",
    )
    if ctx.scout_dispatcher is None:
        raise OpenDVError(
            "ScoutToolDispatcher is not configured on JobMcpBroker.",
            error_code=ErrorCode.AGENT_NOT_CONFIGURED,
            run_id=ctx.run_id,
        )
    hc.emit(
        "TOOL_CALL",
        {"tool_name": "dispatch_scout", "args_redacted": f"{scout_kind}:{list(target_ids)}"},
    )
    hc.begin_scout()
    try:
        digests = await ctx.scout_dispatcher.dispatch_scout(
            scout_kind, target_ids, run_id=ctx.run_id
        )
    finally:
        hc.end_scout()

    dumped = [d.model_dump(mode="json") for d in digests]
    ctx.budget_tracker.check_payload_size(dumped, label="dispatch_scout result")
    hc.emit(
        "TOOL_RESULT",
        {"tool_name": "dispatch_scout", "ok": True, "summary": f"{len(digests)} digests"},
    )
    return digests


def load_doc_ir_for_ctx(
    ctx: BrokerToolContext, sid: str, dmap: DocumentMap | None, src_row: SourceSummary
) -> Any | None:
    """Resolve, OCR-hydrate, and cache ParsedDocumentIR for an attached document source."""
    if src_row.status == "METADATA_ONLY_BINARY_ABSENT":
        return None
    cached_ir = (
        ctx.parsed_irs.get(dmap.doc_id) if dmap is not None else None
    ) or ctx.parsed_irs.get(sid)
    if cached_ir is None:
        src_path, raw_bytes = resolve_doc_source_path_or_bytes(
            ctx.project_service,
            ctx.project_id,
            src_row,
            source_path_resolver=ctx.source_path_resolver,
            wave_id=ctx.wave_id,
        )
        if (src_path is None or not src_path.is_file()) and raw_bytes is None:
            return None
        hint = dmap.filename if dmap is not None else "doc"
        blob_ctx = (
            SourceBlob.from_path(src_path)
            if src_path is not None
            else SourceBlob.from_bytes(raw_bytes or b"", filename_hint=hint)
        )
        with blob_ctx as blob:
            psvc = ctx.parsing_service or ParsingService(allowed_roots=[blob.path.parent])
            cached_ir = psvc.parse_document(
                blob, options=None, sink_class="LOCAL_HUMAN_IO", redaction="off"
            )
    cached_ir, ocr_digest = hydrate_ir_with_receipts_digest(
        ctx.project_service,
        ctx.project_id,
        cached_ir,
        source_id=sid,
        dmap=dmap,
        wave_id=ctx.wave_id,
    )
    if dmap is not None:
        ctx.parsed_irs[dmap.doc_id] = cached_ir
    ctx.parsed_irs[sid] = cached_ir
    ctx._ocr_digest_by_doc[sid] = ocr_digest
    return cached_ir


def resolve_doc_records_and_inputs(
    ctx: BrokerToolContext,
    *,
    doc_ids: Sequence[str] | None = None,
) -> tuple[
    ProjectView,
    list[tuple[str, DocumentMap, SourceSummary]],
    list[DocumentGroundingInput],
    list[EnrichmentDocInput],
]:
    """Collect project doc records, parse missing IRs into ctx.parsed_irs, and build inputs."""
    view = ctx.project_service.get_project_view(ctx.project_id)
    doc_records: list[tuple[str, DocumentMap, SourceSummary]] = []
    index_by_key: dict[str, int] = {}
    for src in view.sources:
        if src.kind not in DOC_SOURCE_KINDS:
            continue
        try:
            dmap, _ = load_doc_map_for_source(ctx.project_service, view, src, wave_id=ctx.wave_id)
        except OpenDVError as exc:
            if exc.error_code == ErrorCode.RESOURCE_NOT_FOUND:
                continue
            raise
        index_by_key[src.source_id] = len(doc_records)
        index_by_key[dmap.doc_id] = len(doc_records)
        doc_records.append((src.source_id, dmap, src))

    if doc_ids is not None:
        missing = [did for did in doc_ids if did not in index_by_key]
        if missing:
            raise OpenDVError(
                f"Document(s) not found in project '{ctx.project_id}': {missing}",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
                run_id=ctx.run_id,
            )
        target_docs = [doc_records[i] for i in dict.fromkeys(index_by_key[d] for d in doc_ids)]
    else:
        target_docs = doc_records

    doc_inputs: list[DocumentGroundingInput] = []
    enr_inputs: list[EnrichmentDocInput] = []
    for sid, dmap, src_row in target_docs:
        approved = [int(p) for p in (src_row.approved_scan_pages or dmap.approved_scan_pages)]
        cached_ir = load_doc_ir_for_ctx(ctx, sid, dmap, src_row)
        doc_inputs.append(
            DocumentGroundingInput(
                doc_id=dmap.doc_id,
                filename=dmap.filename,
                parsed_ir=cached_ir,
                approved_scan_pages=approved,
                metadata_only_binary_absent=cached_ir is None,
            )
        )
        if cached_ir is not None:
            enr_inputs.append(
                EnrichmentDocInput(
                    doc_id=dmap.doc_id,
                    filename=dmap.filename,
                    binary_sha256=cached_ir.provenance.binary_sha256,
                    parsed_ir=cached_ir,
                    approved_scan_pages=tuple(approved),
                    ocr_receipts_sha256=ctx._ocr_digest_by_doc.get(sid, ""),
                )
            )
    return view, target_docs, doc_inputs, enr_inputs


def coord_search_fibo(
    ctx: BrokerToolContext, query: str, domain_namespace: str | None = None, top_k: int = 10
) -> FiboQueryResp:
    """Query precompiled FIBO BM25 matcher via Bm25MatcherPort."""
    ctx.budget_tracker.check_and_consume({"query": query, "top_k": top_k}, tool_name="search_fibo")
    ctx.coord().emit("TOOL_CALL", {"tool_name": "search_fibo", "args_redacted": query})
    resp = (
        FiboQueryResp(matches=[])
        if ctx.bm25_matcher is None
        else ctx.bm25_matcher.query(
            FiboQueryReq(query=query, domain_namespace=domain_namespace, top_k=top_k)
        )
    )
    ctx.budget_tracker.check_payload_size(resp.model_dump(mode="json"), label="search_fibo result")
    ctx.coord().emit(
        "TOOL_RESULT",
        {"tool_name": "search_fibo", "ok": True, "summary": f"{len(resp.matches)} matches"},
    )
    return resp


__all__ = [
    "CachedGroundingSnapshot",
    "_check_quote_no_leaks",
    "_derive_grounding_path",
    "_latest_rev_payload",
    "_locked_hub_names",
    "_locked_link_names",
    "_norm_slug",
    "_slug_key",
    "check_op_no_leaks",
    "compute_overlay_sha256",
    "coord_dispatch_scout",
    "coord_search_fibo",
    "derive_batch_grounding_paths",
    "load_doc_ir_for_ctx",
    "load_grounding_receipts_index",
    "map_op_citations",
    "reconcile_op_grounding_receipts",
    "resolve_doc_records_and_inputs",
]

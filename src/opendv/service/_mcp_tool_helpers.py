"""Extracted pure helpers and snapshot cache DTO for Step-4 JobMcpBroker tools."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from opendv.models.diagnostics import VerifierDiagnostic
from opendv.models.document_ir import DOC_SOURCE_KINDS, SourceBlob
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import GroundingReceipt
from opendv.models.grounding import GroundingResponse
from opendv.models.grounding_spi import DocumentGroundingInput
from opendv.models.json_hasher import sha256_jcs
from opendv.models.ontology import GraphAOntology
from opendv.models.ontology_deltas import OntologyDelta, UpdateRelationshipMetadata
from opendv.models.pii_tokenizer import (
    ensure_no_redacted_placeholder as _check_quote_no_leaks,
)
from opendv.models.project import ConceptMemorySpec, EvolutionLockSpec
from opendv.models.project_spi import ArtifactKind, ProjectView
from opendv.models.sources import DocumentMap, SourceSummary
from opendv.models.wire_dtos_discovery import CitationResolveReq, ScoutDigest
from opendv.project.core.service import ProjectService
from opendv.service._mcp_ports import (
    latest_artifact_payload,
    list_all_project_artifacts,
    resolve_doc_source_path_or_bytes,
)
from opendv.service.parsing_svc import ParsingService
from opendv.service.workflows._discovery_wave_ops import load_doc_map_for_source
from opendv.service.workflows._doc_enrichment import EnrichmentDocInput
from opendv.service.workflows._doc_enrichment_verify import (
    check_op_no_leaks,
    snap_citation_ref,
)
from opendv.service.workflows._ontology_grounding import (
    GROUNDING_MIN_CONFIDENCE,
    _inline_citations,
    is_auto_generated_description,
    map_op_citations,
)
from opendv.verifier._citation_verify import verify_and_resolve_citation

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
    """Resolve and cache ParsedDocumentIR for an attached document source."""
    if src_row.status == "METADATA_ONLY_BINARY_ABSENT":
        return None
    cached_ir = (
        ctx.parsed_irs.get(dmap.doc_id) if dmap is not None else None
    ) or ctx.parsed_irs.get(sid)
    if cached_ir is not None:
        return cached_ir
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
    if dmap is not None:
        ctx.parsed_irs[dmap.doc_id] = cached_ir
    ctx.parsed_irs[sid] = cached_ir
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
                )
            )
    return view, target_docs, doc_inputs, enr_inputs


def validate_agent_rel_update(
    op: UpdateRelationshipMetadata, eff_ont: GraphAOntology, locked_links: set[str], *, run_id: str
) -> None:
    """Enforce additive-only UpdateRelationshipMetadata rules for agent proposals."""
    if (
        op.relationship_uri in locked_links or op.standard_property_uri is not None
        or op.role_uri is not None or op.played_by_uri is not None
    ):
        raise OpenDVError(
            f"Agent cannot modify locked/structural relationship '{op.relationship_uri}'.",
            error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION, run_id=run_id,
        )
    rel = next(
        (r for r in eff_ont.relationships if r.relationship_uri == op.relationship_uri), None
    )
    if rel is not None and (
        rel.target_link in locked_links
        or (
            op.description is not None
            and not is_auto_generated_description(rel.relationship_name, rel.description)
            and op.description != rel.description
        )
        or (op.grain_semantics is not None and rel.grain_semantics.strip()
            and op.grain_semantics != rel.grain_semantics)
    ):
        raise OpenDVError(
            f"UpdateRelationshipMetadata violates additive/lock rules on '{op.relationship_uri}'.",
            error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION, run_id=run_id,
        )


def resolve_op_citations_in_ctx(
    ctx: BrokerToolContext, view: ProjectView, op: OntologyDelta
) -> tuple[OntologyDelta, int, VerifierDiagnostic | None]:
    """Resolve citations against loaded/attached project docs with allow_newline_snap=True."""
    if not (cits := _inline_citations(op)):
        return op, 0, None
    doc_idx: dict[str, tuple[DocumentMap, SourceSummary]] = {}
    for src in view.sources:
        if src.kind in DOC_SOURCE_KINDS:
            try:
                src_dm, _ = load_doc_map_for_source(
                    ctx.project_service, view, src, wave_id=ctx.wave_id
                )
                doc_idx[src.source_id] = doc_idx[src_dm.doc_id] = (src_dm, src)
            except OpenDVError as exc:
                if exc.error_code != ErrorCode.RESOURCE_NOT_FOUND:
                    raise
    verified, resolved = 0, {}
    for cit in cits:
        ir = ctx.parsed_irs.get(cit.doc_id)
        pages = ctx.parsed_pages.get(cit.doc_id)
        entry = doc_idx.get(cit.doc_id)
        if ir is None and pages is None and entry is None:
            continue
        dm: DocumentMap | None = entry[0] if entry is not None else None
        sr: SourceSummary | None = entry[1] if entry is not None else None
        ir = ir or (load_doc_ir_for_ctx(ctx, sr.source_id, dm, sr) if sr is not None else None)
        dm_ap = list(dm.approved_scan_pages) if dm else None
        approved = list(sr.approved_scan_pages or dm_ap or ()) if sr else dm_ap
        try:
            req = CitationResolveReq(
                doc_id=cit.doc_id,
                page_number=cit.page_number,
                verbatim_quote=cit.verbatim_quote,
                occurrence=cit.occurrence,
                content_sha256=cit.content_sha256,
                allow_newline_snap=True,
            )
            sp = verify_and_resolve_citation(
                req,
                parsed_ir=ir,
                parsed_pages=pages,
                document_map=dm,
                approved_scan_pages=approved,
                allow_absent_binary=bool(sr and sr.status == "METADATA_ONLY_BINARY_ABSENT"),
            )
        except OpenDVError as exc:
            if exc.error_code in (
                ErrorCode.REDACTED_PLACEHOLDER_LEAK, ErrorCode.UNREDACTED_SCAN_BLOCKED
            ):
                raise
            ptr = (
                getattr(op, "concept_uri", None)
                or getattr(op, "relationship_uri", None)
                or getattr(op, "enum_uri", None)
                or op.op_type
            )
            return op, verified, VerifierDiagnostic(
                gate="V4", rule_id="V4-CITATION-UNRESOLVED", severity="ERROR",
                entity_name=str(ptr), concept_uri=getattr(op, "concept_uri", None),
                message=str(exc),
            )
        verified += 1
        resolved[cit.model_dump_json()] = snap_citation_ref(
            cit, sp, parsed_ir=ir, parsed_pages=pages
        )
    return (
        map_op_citations(op, lambda c: resolved.get(c.model_dump_json(), c)) if resolved else op
    ), verified, None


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
    "load_doc_ir_for_ctx",
    "load_grounding_receipts_index",
    "map_op_citations",
    "reconcile_op_grounding_receipts",
    "resolve_doc_records_and_inputs",
    "resolve_op_citations_in_ctx",
    "validate_agent_rel_update",
]

"""Coordinator (6 tools) implementations, HarnessBudget tracker, and hold-drain coordinator."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from opendv.agents.ports import ScoutToolDispatcher
    from opendv.grounding.spi import KnowledgeSource
    from opendv.models.document_ir import ParsedDocumentIR
    from opendv.service.parsing_svc import ParsingService

from opendv.models.diagnostics import ClarificationQuestion
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import RunCheckpointRecord
from opendv.models.ontology import GraphAOntology
from opendv.models.ontology_deltas import AGENT_ADDITIVE_OPS, HUMAN_ONLY_OPS, SERVER_ONLY_OPS
from opendv.models.project import (
    ConceptMemorySpec,
    DiscoveryMode,
    RevisionMetadata,
    StagedCandidateSpec,
)
from opendv.models.project_spi import ArtifactKind, RunStateRecord
from opendv.models.wire_dtos_discovery import (
    ClientAdditiveOp,
    ConceptSummary,
    DeltaStageResp,
    FiboQueryReq,
    FiboQueryResp,
    HoldAck,
)
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._mcp_ports import (
    Bm25MatcherPort,
    BrokerBudgetTracker,
    BrokerHoldCoordinator,
    ExternalMcpGatewayPort,
    OcrProviderFn,
    latest_artifact_payload,
    list_all_project_artifacts,
    release_fenced_job_lease,
    stage_candidate_writes,
)
from opendv.service._mcp_scout_tools import (
    scout_call_external_mcp,
    scout_inspect_table_cluster,
    scout_inspect_table_profile,
    scout_read_document_pages,
    scout_view_page_image,
)
from opendv.service._mcp_tool_helpers import (
    CachedGroundingSnapshot,
    _check_quote_no_leaks,
    _derive_grounding_path,
    _locked_hub_names,
    _locked_link_names,
    _norm_slug,
    _slug_key,
    coord_dispatch_scout,
    load_grounding_receipts_index,
    reconcile_op_grounding_receipts,
)
from opendv.service._self_link import with_hal_for_self_reference
from opendv.service.workflows._ontology_human_ops import check_attr_description_safe


def _g(obj: Any, key: str) -> Any:
    return obj.get(key) if isinstance(obj, Mapping) else getattr(obj, key, None)


def _index_op_meta(
    op_obj: Any, uri_to_name: dict[str, str], known_attrs: dict[str, set[str]], *, record_name: bool
) -> None:
    ot, cu = _g(op_obj, "op_type"), _g(op_obj, "concept_uri")
    if not cu:
        return
    cu_s = str(cu)
    if ot == "AddConcept":
        if record_name and (cname := _g(op_obj, "concept_name")):
            uri_to_name.setdefault(cu_s, str(cname))
        for a in _g(op_obj, "attributes") or ():
            if an := _g(a, "name"):
                known_attrs.setdefault(cu_s, set()).add(str(an))
    elif ot == "AddAttribute" and (attr := _g(op_obj, "attribute")) is not None:
        if an := _g(attr, "name"):
            known_attrs.setdefault(cu_s, set()).add(str(an))


def _validate_op_text_fields(op: Any) -> None:
    ot = op.op_type
    if ot == "AddSourceCitation":
        _check_quote_no_leaks(op.citation.verbatim_quote, context=ot)
    elif ot == "AddMcpEvidence":
        _check_quote_no_leaks(op.evidence.masked_excerpt, context=ot)
    elif ot == "SetDescription":
        _check_quote_no_leaks(op.description, context=ot)
    elif ot == "AddConcept":
        _check_quote_no_leaks(op.description, context=ot)
        for c in op.source_citations:
            _check_quote_no_leaks(c.verbatim_quote, context="AddConcept.source_citations")
        for ev in op.mcp_evidence:
            _check_quote_no_leaks(ev.masked_excerpt, context="AddConcept.mcp_evidence")
        for a in op.attributes:
            check_attr_description_safe(a.description, context=f"{ot}.{a.name}")
    elif ot == "AddAttribute":
        check_attr_description_safe(op.attribute.description, context=f"{ot}.{op.attribute.name}")
    elif ot == "UpdateAttributeMetadata":
        check_attr_description_safe(op.description, context=f"{ot}.{op.attribute_name}")


@dataclass
class BrokerToolContext:
    """Injected dependencies and state for a Step 4 JobMcpBroker session."""

    project_id: str
    run_id: str
    project_service: ProjectService
    runtime_store: RuntimeCoordinationStore
    bm25_matcher: Bm25MatcherPort | None = None
    external_gateway: ExternalMcpGatewayPort | None = None
    scout_dispatcher: ScoutToolDispatcher | None = None
    budget_tracker: BrokerBudgetTracker = field(default_factory=BrokerBudgetTracker)
    hold_coord: BrokerHoldCoordinator | None = None
    workspace_seeds: list[ConceptSummary] = field(default_factory=list)
    parsed_pages: dict[str, dict[int, str]] = field(default_factory=dict)
    parsed_irs: dict[str, ParsedDocumentIR] = field(default_factory=dict)
    masked_doc_pages: dict[str, dict[int, str]] = field(default_factory=dict)
    source_path_resolver: Callable[[str, str], Path | None] | None = None
    ocr_provider: OcrProviderFn | None = None
    parsing_service: ParsingService | None = None
    ontology_rev_id: str | None = None
    sources_fingerprint: str = "fp-step4"
    discovery_mode: DiscoveryMode = "incremental_new"
    fibo_source: KnowledgeSource | None = None
    steward_answers: Mapping[str, str] | Sequence[str] | None = None
    wave_id: str | None = None
    expected_lease_epoch: int | None = None
    secret_store: Any | None = None
    grounding_snapshot_cache: dict[tuple[str, str, str], CachedGroundingSnapshot] = field(
        default_factory=dict
    )

    def coord(self) -> BrokerHoldCoordinator:
        if self.hold_coord is None:
            from opendv.service.workflows._run_adapters import ServiceRunEventSink

            self.hold_coord = BrokerHoldCoordinator(
                project_id=self.project_id,
                run_id=self.run_id,
                event_sink=ServiceRunEventSink(self.runtime_store, self.project_id),
            )
        return self.hold_coord


def coord_search_concepts(
    ctx: BrokerToolContext, query: str, include_seeds: bool = True
) -> list[ConceptSummary]:
    """Search committed Graph A, staged in-run candidates, concept memory, and workspace seeds."""
    ctx.budget_tracker.check_and_consume({"query": query}, tool_name="search_concepts")
    ctx.coord().emit("TOOL_CALL", {"tool_name": "search_concepts", "args_redacted": query})
    q = query.strip().lower()
    ps, pid = ctx.project_service, ctx.project_id
    locked = _locked_hub_names(ps, pid)
    results: list[ConceptSummary] = []

    def _hit(uri: str, name: str, layer: Any, is_locked: bool = False) -> None:
        results.append(
            ConceptSummary(
                concept_uri=uri, concept_name=name, source_layer=layer, locked_in_vault=is_locked
            )
        )

    def _arts(kind: ArtifactKind) -> list[dict[str, Any]]:
        res = list_all_project_artifacts(
            ps, pid, kind=kind, is_active_only=True, include_payload=True
        )
        return [a.payload for a in res if a.payload is not None]

    if raw_ont := latest_artifact_payload(ps, pid, ArtifactKind.ONTOLOGY):
        for c in GraphAOntology.model_validate(raw_ont).concepts:
            if not q or q in c.concept_name.lower() or any(q in s.lower() for s in c.synonyms):
                _hit(
                    c.concept_uri, c.concept_name, "committed_graph_a",
                    _norm_slug(c.concept_name) in locked,
                )
    for payload in _arts(ArtifactKind.STAGED_CANDIDATE):
        cand = StagedCandidateSpec.model_validate(payload)
        if not q or q in cand.concept_name.lower():
            _hit(cand.concept_uri, cand.concept_name, "in_run")
    for payload in _arts(ArtifactKind.CONCEPT_MEMORY):
        mem = ConceptMemorySpec.model_validate(payload)
        if (not q or q in mem.term.lower()) and mem.concept_uri:
            _hit(mem.concept_uri, mem.term, "concept_memory")

    if include_seeds:
        results.extend(s for s in ctx.workspace_seeds if not q or q in s.concept_name.lower())

    ctx.budget_tracker.check_payload_size(
        [r.model_dump(mode="json") for r in results], label="search_concepts result"
    )
    ctx.coord().emit(
        "TOOL_RESULT",
        {"tool_name": "search_concepts", "ok": True, "summary": f"{len(results)} hits"},
    )
    return results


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


def _build_staged_candidate(
    op: Any, *, target_name: str, target_uri: Any, run_id: str, run_tag: str
) -> StagedCandidateSpec:
    ot = op.op_type
    if ot == "AddConcept":
        cid = f"{_slug_key('CAND', op.concept_name)}-{run_tag}"
        cn, cu = op.concept_name, op.concept_uri
        tbs, cits, mcps = list(op.table_bindings), list(op.source_citations), list(op.mcp_evidence)
        syns, exts = list(op.synonyms), list(op.external_mappings)
    else:
        if ot == "AddRelationship":
            raw_ref, op_attr = op.relationship.relationship_uri, op.relationship.target_link
        elif ot == "AddEnumeration":
            raw_ref, op_attr = op.enumeration.enum_uri, op.enumeration.target_reference_table
        elif ot == "AddEnumerationCode":
            raw_ref, op_attr = op.enum_uri, op.code
        else:
            raw_ref = getattr(op, "concept_uri", "") or ot
            op_attr = (
                getattr(op, "attribute_name", None)
                or getattr(getattr(op, "attribute", None), "name", None)
                or ""
            )
        cn, cu = target_name or ot, str(target_uri or raw_ref)
        cid = f"{_slug_key('CAND', f'{ot}-{raw_ref}-{op_attr}-{op.model_dump_json()}')}-{run_tag}"
        tbs, cits, mcps, syns, exts = [], [], [], [], []
    return StagedCandidateSpec(
        candidate_id=cid, concept_name=cn, concept_uri=cu,
        grounding_path=_derive_grounding_path(op), table_bindings=tbs, source_citations=cits,
        mcp_evidence=mcps, synonyms=syns, external_mappings=exts, run_id=run_id, op_type=ot,
        status="QUARANTINED", staged_ops=[op],
    )


def coord_propose_ontology_delta(
    ctx: BrokerToolContext, ops: Sequence[ClientAdditiveOp], *, origin: str | None = None
) -> DeltaStageResp:
    """Validate and stage additive _AOps into revisions (rejecting _DOps/server ops/locks/leaks)."""
    ps, pid, rid = ctx.project_service, ctx.project_id, ctx.run_id
    hc = ctx.coord()

    def _fail(msg: str, code: ErrorCode) -> Any:
        raise OpenDVError(msg, error_code=code, run_id=rid)

    if hc.hold_requested:
        _fail("Cannot propose ontology deltas after HOLD_REQUESTED.", ErrorCode.HOLD_CHECKPOINTED)
    ctx.budget_tracker.check_and_consume(
        [op.model_dump(mode="json") for op in ops], tool_name="propose_ontology_delta"
    )
    hc.emit(
        "TOOL_CALL",
        {"tool_name": "propose_ontology_delta", "args_redacted": f"{len(ops)} ops"},
    )

    locked, locked_links = _locked_hub_names(ps, pid), _locked_link_names(ps, pid)
    uri_to_name: dict[str, str] = {}
    known_attrs: dict[str, set[str]] = {}
    if raw_ont := latest_artifact_payload(ps, pid, ArtifactKind.ONTOLOGY):
        ont = GraphAOntology.model_validate(raw_ont)
        uri_to_name = {c.concept_uri: c.concept_name for c in ont.concepts}
        known_attrs = {c.concept_uri: {a.name for a in c.attributes} for c in ont.concepts}

    staged_uris: set[str] = set()
    for env in list_all_project_artifacts(
        ps, pid, kind=ArtifactKind.STAGED_CANDIDATE, is_active_only=False, include_payload=True
    ):
        raw = env.payload
        if not isinstance(raw, Mapping):
            continue
        st = str(raw.get("status") or "").upper()
        is_act = env.is_active and st not in ("PROMOTED", "DISMISSED")
        if is_act and raw.get("concept_uri"):
            staged_uris.add(str(raw["concept_uri"]))
            if raw.get("op_type") == "AddConcept" and raw.get("concept_name"):
                uri_to_name.setdefault(str(raw["concept_uri"]), str(raw["concept_name"]))
        for s_op in raw.get("staged_ops") or ():
            _index_op_meta(s_op, uri_to_name, known_attrs, record_name=is_act)
    for item in ops:
        _index_op_meta(item.op, uri_to_name, known_attrs, record_name=True)

    view = ps.get_project_view(pid)
    proj_tag = hashlib.sha256(pid.encode("utf-8")).hexdigest()[:12]
    run_tag = hashlib.sha256(rid.encode("utf-8")).hexdigest()[:6]
    staged_records: list[tuple[str, str, StagedCandidateSpec, RevisionMetadata]] = []
    rcpts: dict[str, Any] | None = None
    for item in ops:
        op = item.op
        if (
            op.op_type == "AddConcept"
            and any(m.grounding_receipt_id for m in op.external_mappings)
        ) or (op.op_type == "AddExternalMapping" and op.mapping.grounding_receipt_id):
            if rcpts is None:
                rcpts = load_grounding_receipts_index(ps, pid)
            op = reconcile_op_grounding_receipts(op, rcpts, run_id=rid)
        if op.op_type == "AddRelationship":
            op = with_hal_for_self_reference(op)
        ot = op.op_type
        if ot in SERVER_ONLY_OPS:
            _fail(f"Server-only op '{ot}' is forbidden.", ErrorCode.SYNTAX_INVALID_ARGUMENT)
        if ot in HUMAN_ONLY_OPS or ot not in AGENT_ADDITIVE_OPS:
            _fail(
                f"Human-only/destructive op '{ot}' is forbidden.",
                ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
            )
        _validate_op_text_fields(op)
        if op.op_type == "AddRelationship" and (
            op.relationship.relationship_uri in locked_links
            or op.relationship.target_link in locked_links
        ):
            _fail(
                f"Locked link '{op.relationship.target_link}'.",
                ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
            )
        target_uri = getattr(op, "concept_uri", None)
        target_name = uri_to_name.get(target_uri, "") if target_uri else ""
        if (
            target_name
            and _norm_slug(target_name) in locked
            and (
                op.op_type in ("SetConceptKeyAuthority", "AddKeyAuthorityPattern")
                or (op.op_type == "AddAttribute" and op.attribute.is_business_key)
                or (op.op_type == "UpdateAttributeMetadata" and op.is_business_key is not None)
            )
        ):
            _fail(
                f"Locked business key on '{target_name}' via '{ot}'.",
                ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
            )
        if op.op_type == "UpdateAttributeMetadata" and (
            op.attribute_name not in known_attrs.get(op.concept_uri, set())
        ):
            _fail(
                f"Unknown attr '{op.attribute_name}' on '{op.concept_uri}'; "
                "emit AddAttribute first.",
                ErrorCode.RESOURCE_NOT_FOUND,
            )
        spec = _build_staged_candidate(
            op, target_name=target_name, target_uri=target_uri, run_id=rid, run_tag=run_tag
        )
        cid = spec.candidate_id
        meta = RevisionMetadata(actor="agent", reason=f"{origin}:{ot}" if origin else ot)
        staged_records.append((f"rev-{proj_tag}-{cid}", cid, spec, meta))

    cids = stage_candidate_writes(
        ps, pid, run_id=rid, wave_id=ctx.wave_id or view.open_wave_id,
        staged_records=staged_records, expected_lease_epoch=ctx.expected_lease_epoch,
    )
    if cids:
        try:
            from opendv.service.workflows._discovery_progress import emit_discovery_progress
        except ImportError:
            pass
        else:
            staged_uris.update(s.concept_uri for _, _, s, _ in staged_records)
            names = list(
                dict.fromkeys(
                    s.concept_name for _, _, s, _ in staged_records
                    if s.op_type == "AddConcept" or s.concept_name != s.op_type
                )
            ) or list(dict.fromkeys(s.concept_name for _, _, s, _ in staged_records))
            label = (
                f"{names[-1]} ({len(cids)}/{len(ops)})" if names else f"{len(cids)} candidate(s)"
            )
            emit_discovery_progress(
                hc.event_sink, rid, phase="phase_b_discovery",
                stage=f"Staged {len(cids)} ontology candidate(s)",
                item_kind="concept", item_label=label[:160],
                completed=len(cids), total=len(ops),
                staged_concepts_count=len(staged_uris), recent_items=names[:50],
                refresh_explorer=True,
            )

    hc.emit(
        "TOOL_RESULT",
        {"tool_name": "propose_ontology_delta", "ok": True, "summary": f"staged {len(cids)}"},
    )
    return DeltaStageResp(staged_count=len(cids), candidate_ids=cids, diagnostics=[])


async def coord_ask_domain_clarification(
    ctx: BrokerToolContext, questions: Sequence[ClarificationQuestion]
) -> HoldAck:
    """Drain active scouts, checkpoint HOLD_CHECKPOINTED, and release active_job_lease."""
    hc = ctx.coord()
    if hc.hold_requested:
        raise OpenDVError(
            "Cannot ask domain clarification after HOLD_REQUESTED.",
            error_code=ErrorCode.HOLD_CHECKPOINTED,
            run_id=ctx.run_id,
        )
    q_dicts = [q.model_dump(mode="json") for q in questions]
    ctx.budget_tracker.check_and_consume(q_dicts, tool_name="ask_domain_clarification")
    hc.hold_requested = True
    hc.emit("HOLD_REQUESTED", {"pending_questions": q_dicts})
    await hc.wait_for_drain()

    release_fenced_job_lease(
        ctx.project_service, ctx.project_id, ctx.run_id,
        expected_lease_epoch=ctx.expected_lease_epoch,
    )
    hc.lease_released_by_hold = True
    checkpoint_seq = hc.sync_seq() + 1
    q_ids = [q.question_id for q in questions]
    cp = RunCheckpointRecord(
        run_id=ctx.run_id, step="step4", phase="S4-HOLD", status="HOLD_CHECKPOINTED",
        last_seq=checkpoint_seq, ontology_rev_id=ctx.ontology_rev_id,
        sources_fingerprint=ctx.sources_fingerprint, pending_questions=list(questions),
        budget_turns_used=ctx.budget_tracker.calls_used, budget_tokens_used=0,
        token_count_source="estimated",
        resume_payload={"pending_question_ids": q_ids, "discovery_mode": ctx.discovery_mode},
    )
    existing_cps = ctx.runtime_store.list_run_states(
        ctx.project_id, "run_checkpoint", run_id=ctx.run_id
    )
    cp_seq = max((r.seq for r in existing_cps), default=-1) + 1
    ctx.runtime_store.upsert_run_state(
        RunStateRecord(
            project_id=ctx.project_id, run_id=ctx.run_id, record_kind="run_checkpoint",
            seq=cp_seq, payload_json=cp.model_dump_json(),
            updated_at=datetime.now(tz=UTC).isoformat(),
        )
    )
    seq = hc.emit("HOLD_CHECKPOINTED", {"pending_questions": q_dicts, "last_seq": checkpoint_seq})
    return HoldAck(
        run_id=ctx.run_id, checkpoint_seq=seq, status="HOLD_CHECKPOINTED",
        pending_question_ids=q_ids,
    )


__all__ = [
    "BrokerBudgetTracker",
    "BrokerHoldCoordinator",
    "BrokerToolContext",
    "coord_ask_domain_clarification",
    "coord_dispatch_scout",
    "coord_propose_ontology_delta",
    "coord_search_concepts",
    "coord_search_fibo",
    "scout_call_external_mcp",
    "scout_inspect_table_cluster",
    "scout_inspect_table_profile",
    "scout_read_document_pages",
    "scout_view_page_image",
]

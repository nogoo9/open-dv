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

from opendv.models.diagnostics import ClarificationQuestion, VerifierDiagnostic
from opendv.models.enrichment import EnrichmentVerificationMetrics, StewardControlLevel
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import RunCheckpointRecord
from opendv.models.ontology import GraphAOntology
from opendv.models.ontology_deltas import (
    SERVER_ONLY_OPS,
    OntologyDelta,
    is_agent_op_permitted,
)
from opendv.models.project import (
    ConceptMemorySpec,
    DiscoveryMode,
    EvolutionLockSpec,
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
from opendv.service._mcp_grounding_helpers import load_project_evolution_locks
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
from opendv.service._mcp_receipt_helpers import build_delta_candidate_spec
from opendv.service._mcp_scout_tools import (
    scout_call_external_mcp,
    scout_inspect_table_cluster,
    scout_inspect_table_profile,
    scout_read_document_pages,
    scout_view_page_image,
)
from opendv.service._mcp_tool_helpers import (
    CachedGroundingSnapshot,
    _locked_hub_names,
    _locked_link_names,
    _norm_slug,
    check_op_no_leaks,
    coord_dispatch_scout,
    load_grounding_receipts_index,
    reconcile_op_grounding_receipts,
    resolve_op_citations_in_ctx,
    validate_agent_rel_update,
)
from opendv.service._mcp_tool_helpers import (
    _derive_grounding_path as _derive_grounding_path,
)
from opendv.service._self_link import with_hal_for_self_reference
from opendv.service.workflows._discovery_run_ctx import build_eff_ont_and_attrs
from opendv.service.workflows._doc_enrichment_verify import (
    check_enrichment_lock_collision,
    classify_delta_risk,
)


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
    steward_control: StewardControlLevel = "structural"
    doc_block_index: Any | None = None
    seen_enrichment_blocks: set[tuple[str, int, str]] = field(default_factory=set)
    pending_enrichment_questions: list[ClarificationQuestion] = field(default_factory=list)
    enrichment_verification_metrics: dict[str, int] | None = None
    _doc_block_index_cache: dict[Any, Any] = field(default_factory=dict, repr=False)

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
    locked = _locked_hub_names(ctx.project_service, ctx.project_id)
    results: list[ConceptSummary] = []

    raw_ont = latest_artifact_payload(ctx.project_service, ctx.project_id, ArtifactKind.ONTOLOGY)
    if raw_ont:
        ont = GraphAOntology.model_validate(raw_ont)
        for c in ont.concepts:
            if not q or q in c.concept_name.lower() or any(q in s.lower() for s in c.synonyms):
                results.append(
                    ConceptSummary(
                        concept_uri=c.concept_uri,
                        concept_name=c.concept_name,
                        source_layer="committed_graph_a",
                        locked_in_vault=_norm_slug(c.concept_name) in locked,
                    )
                )

    for art in list_all_project_artifacts(
        ctx.project_service,
        ctx.project_id,
        kind=ArtifactKind.STAGED_CANDIDATE,
        is_active_only=True,
        include_payload=True,
    ):
        if art.payload is None:
            continue
        cand = StagedCandidateSpec.model_validate(art.payload)
        if not q or q in cand.concept_name.lower():
            results.append(
                ConceptSummary(
                    concept_uri=cand.concept_uri,
                    concept_name=cand.concept_name,
                    source_layer="in_run",
                    locked_in_vault=False,
                )
            )

    for art in list_all_project_artifacts(
        ctx.project_service,
        ctx.project_id,
        kind=ArtifactKind.CONCEPT_MEMORY,
        is_active_only=True,
        include_payload=True,
    ):
        if art.payload is None:
            continue
        mem = ConceptMemorySpec.model_validate(art.payload)
        if (not q or q in mem.term.lower()) and mem.concept_uri:
            results.append(
                ConceptSummary(
                    concept_uri=mem.concept_uri,
                    concept_name=mem.term,
                    source_layer="concept_memory",
                    locked_in_vault=False,
                )
            )

    if include_seeds:
        for seed in ctx.workspace_seeds:
            if not q or q in seed.concept_name.lower():
                results.append(seed)

    dumped = [r.model_dump(mode="json") for r in results]
    ctx.budget_tracker.check_payload_size(dumped, label="search_concepts result")
    ctx.coord().emit(
        "TOOL_RESULT",
        {"tool_name": "search_concepts", "ok": True, "summary": f"{len(results)} hits"},
    )
    return results


def coord_search_fibo(
    ctx: BrokerToolContext,
    query: str,
    domain_namespace: str | None = None,
    top_k: int = 10,
) -> FiboQueryResp:
    """Query precompiled FIBO BM25 matcher via Bm25MatcherPort."""
    ctx.budget_tracker.check_and_consume({"query": query, "top_k": top_k}, tool_name="search_fibo")
    ctx.coord().emit("TOOL_CALL", {"tool_name": "search_fibo", "args_redacted": query})
    if ctx.bm25_matcher is None:
        resp = FiboQueryResp(matches=[])
    else:
        resp = ctx.bm25_matcher.query(
            FiboQueryReq(query=query, domain_namespace=domain_namespace, top_k=top_k)
        )
    ctx.budget_tracker.check_payload_size(resp.model_dump(mode="json"), label="search_fibo result")
    ctx.coord().emit(
        "TOOL_RESULT",
        {"tool_name": "search_fibo", "ok": True, "summary": f"{len(resp.matches)} matches"},
    )
    return resp


def coord_propose_ontology_delta(
    ctx: BrokerToolContext, ops: Sequence[ClientAdditiveOp], *, origin: str | None = None
) -> DeltaStageResp:
    """Validate and stage additive _AOps into revisions (rejecting _DOps/server ops/locks/leaks)."""
    if ctx.coord().hold_requested:
        raise OpenDVError(
            "Cannot propose ontology deltas after HOLD_REQUESTED.",
            error_code=ErrorCode.HOLD_CHECKPOINTED, run_id=ctx.run_id,
        )
    ctx.budget_tracker.check_and_consume(
        [op.model_dump(mode="json") for op in ops], tool_name="propose_ontology_delta"
    )
    ctx.coord().emit(
        "TOOL_CALL", {"tool_name": "propose_ontology_delta", "args_redacted": f"{len(ops)} ops"}
    )

    view = ctx.project_service.get_project_view(ctx.project_id)
    locked = _locked_hub_names(ctx.project_service, ctx.project_id)
    locked_links = _locked_link_names(ctx.project_service, ctx.project_id)
    locks: list[EvolutionLockSpec] = load_project_evolution_locks(
        ctx.project_service, ctx.project_id
    )
    raw_ont = latest_artifact_payload(ctx.project_service, ctx.project_id, ArtifactKind.ONTOLOGY)
    base_ont = (
        GraphAOntology.model_validate(raw_ont) if raw_ont
        else GraphAOntology(ontology_version="0.0.0", domain_namespace=view.domain_namespace)
    )
    uri_to_name = {c.concept_uri: c.concept_name for c in base_ont.concepts}
    staged_envs = list_all_project_artifacts(
        ctx.project_service, ctx.project_id, kind=ArtifactKind.STAGED_CANDIDATE,
        is_active_only=False, include_payload=True,
    )
    eff_ont, known_attrs_by_uri = build_eff_ont_and_attrs(base_ont, staged_envs, ops)

    proj_tag = hashlib.sha256(ctx.project_id.encode("utf-8")).hexdigest()[:12]
    run_tag = hashlib.sha256(ctx.run_id.encode("utf-8")).hexdigest()[:6]
    staged_records: list[tuple[str, str, StagedCandidateSpec, RevisionMetadata]] = []
    diagnostics: list[VerifierDiagnostic] = []
    pending_q: list[tuple[OntologyDelta, StagedCandidateSpec, str, str | None]] = []
    receipts_idx: dict[str, Any] | None = None
    c_ver = c_rej = d_low = d_high = d_lock = d_rej = 0

    for item in ops:
        op = item.op
        needs_rcpt = (
            op.op_type == "AddConcept" and any(m.grounding_receipt_id for m in op.external_mappings)
        ) or (op.op_type == "AddExternalMapping" and op.mapping.grounding_receipt_id)
        if needs_rcpt:
            if receipts_idx is None:
                receipts_idx = load_grounding_receipts_index(ctx.project_service, ctx.project_id)
            op = reconcile_op_grounding_receipts(op, receipts_idx, run_id=ctx.run_id)
        if op.op_type == "AddRelationship":
            op = with_hal_for_self_reference(op)
        ot = op.op_type
        if ot in SERVER_ONLY_OPS:
            raise OpenDVError(
                f"Server-only delta op '{ot}' forbidden.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT, run_id=ctx.run_id,
            )
        if not is_agent_op_permitted(ot):
            raise OpenDVError(
                f"Human-only/destructive op '{ot}' forbidden for agents.",
                error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION, run_id=ctx.run_id,
            )
        check_op_no_leaks(op)
        if op.op_type == "UpdateRelationshipMetadata":
            validate_agent_rel_update(op, eff_ont, locked_links, run_id=ctx.run_id)
        if op.op_type == "AddRelationship" and (
            op.relationship.relationship_uri in locked_links
            or op.relationship.target_link in locked_links
        ):
            raise OpenDVError(
                f"Cannot propose AddRelationship on locked link '{op.relationship.target_link}'.",
                error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION, run_id=ctx.run_id,
            )

        target_uri = getattr(op, "concept_uri", None)
        target_name = uri_to_name.get(target_uri, "") if target_uri else ""
        if bool(target_name and _norm_slug(target_name) in locked) and (
            ot in ("SetConceptKeyAuthority", "AddKeyAuthorityPattern")
            or (op.op_type == "AddAttribute" and op.attribute.is_business_key)
            or (op.op_type == "UpdateAttributeMetadata" and op.is_business_key is not None)
        ):
            raise OpenDVError(
                f"Cannot modify locked business key on '{target_name}' via '{ot}'.",
                error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION, run_id=ctx.run_id,
            )
        if op.op_type == "UpdateAttributeMetadata":
            k_attrs = known_attrs_by_uri.get(str(op.concept_uri or ""), set())
            if op.attribute_name not in k_attrs:
                raise OpenDVError(
                    f"Unknown attr '{op.attribute_name}' on '{op.concept_uri}'; "
                    f"emit AddAttribute first.",
                    error_code=ErrorCode.RESOURCE_NOT_FOUND, run_id=ctx.run_id,
                )

        op, cit_ok, cit_diag = resolve_op_citations_in_ctx(ctx, view, op)
        c_ver += cit_ok
        if cit_diag is not None:
            c_rej += 1
            d_rej += 1
            diagnostics.append(cit_diag)
            continue

        tier = classify_delta_risk(op, eff_ont, actor="agent")
        adv = check_enrichment_lock_collision(op, eff_ont, locks)
        d_lock += 1 if adv is not None else 0
        if tier == "LOW_DESCRIPTIVE":
            d_low += 1
        else:
            d_high += 1

        spec = build_delta_candidate_spec(
            ctx, op, eff_ont=eff_ont, uri_to_name=uri_to_name,
            risk_tier=tier, origin=origin, run_tag=run_tag,
        )
        pending_q.append((op, spec, tier, adv))
        reason = f"{origin}:{ot}" if origin else ot
        meta_r = RevisionMetadata(actor="agent", reason=reason)
        staged_records.append(
            (f"rev-{proj_tag}-{spec.candidate_id}", spec.candidate_id, spec, meta_r)
        )

    wid = ctx.wave_id or view.open_wave_id
    candidate_ids = (
        stage_candidate_writes(
            ctx.project_service, ctx.project_id, run_id=ctx.run_id, wave_id=wid,
            staged_records=staged_records, expected_lease_epoch=ctx.expected_lease_epoch,
        ) if staged_records else []
    )
    if origin != "grounded_projection" and ctx.steward_control != "off":
        for op_q, spec_q, tier_q, adv_q in pending_q:
            ask_all = ctx.steward_control == "all" and (
                tier_q == "HIGH_STRUCTURAL" or adv_q is not None
            )
            ask_str = ctx.steward_control == "structural" and adv_q is not None
            if ask_all or ask_str:
                q_msg = adv_q or f"Approve {tier_q} {op_q.op_type} ({spec_q.concept_uri})?"
                ctx.pending_enrichment_questions.append(ClarificationQuestion(
                    question_id=f"enr-{spec_q.candidate_id}", concept_name=spec_q.concept_name,
                    title=f"Steward review: {op_q.op_type} on {spec_q.concept_name}",
                    prompt=q_msg, sample_rows=[],
                    impact_if_locked=adv_q or f"Stages {tier_q} delta on {spec_q.concept_name}.",
                    recommended_answer="approve",
                ))

    m_dump = EnrichmentVerificationMetrics(
        citations_verified=c_ver, citations_rejected_v4=c_rej, deltas_low_descriptive=d_low,
        deltas_high_structural=d_high, deltas_lock_downgraded=d_lock, deltas_rejected=d_rej,
    ).model_dump(mode="json")
    ctx.enrichment_verification_metrics = m_dump
    ctx.coord().emit("TOOL_RESULT", {
        "tool_name": "propose_ontology_delta", "ok": True,
        "summary": f"staged {len(candidate_ids)} candidates",
        "enrichment_verification_metrics": m_dump,
    })
    return DeltaStageResp(
        staged_count=len(candidate_ids), candidate_ids=candidate_ids, diagnostics=diagnostics
    )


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
        ctx.project_service,
        ctx.project_id,
        ctx.run_id,
        expected_lease_epoch=ctx.expected_lease_epoch,
    )
    hc.lease_released_by_hold = True

    checkpoint_seq = hc.sync_seq() + 1
    cp = RunCheckpointRecord(
        run_id=ctx.run_id,
        step="step4",
        phase="S4-HOLD",
        status="HOLD_CHECKPOINTED",
        last_seq=checkpoint_seq,
        ontology_rev_id=ctx.ontology_rev_id,
        sources_fingerprint=ctx.sources_fingerprint,
        pending_questions=list(questions),
        budget_turns_used=ctx.budget_tracker.calls_used,
        budget_tokens_used=0,
        token_count_source="estimated",
        resume_payload={
            "pending_question_ids": [q.question_id for q in questions],
            "discovery_mode": ctx.discovery_mode,
            "steward_control": ctx.steward_control,
            **({"wave_id": ctx.wave_id} if ctx.wave_id else {}),
        },
    )
    existing_cps = ctx.runtime_store.list_run_states(
        ctx.project_id, "run_checkpoint", run_id=ctx.run_id
    )
    cp_seq = max((r.seq for r in existing_cps), default=-1) + 1
    ctx.runtime_store.upsert_run_state(
        RunStateRecord(
            project_id=ctx.project_id,
            run_id=ctx.run_id,
            record_kind="run_checkpoint",
            seq=cp_seq,
            payload_json=cp.model_dump_json(),
            updated_at=datetime.now(tz=UTC).isoformat(),
        )
    )
    seq = hc.emit(
        "HOLD_CHECKPOINTED",
        {
            "pending_questions": q_dicts,
            "last_seq": checkpoint_seq,
        },
    )
    return HoldAck(
        run_id=ctx.run_id,
        checkpoint_seq=seq,
        status="HOLD_CHECKPOINTED",
        pending_question_ids=[q.question_id for q in questions],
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

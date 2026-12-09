"""Coordinator (6 tools) implementations, HarnessBudget tracker, and hold-drain coordinator."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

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
    ReviewFlagKind,
    RevisionMetadata,
    StagedCandidateSpec,
)
from opendv.models.project_spi import ArtifactKind, RunStateRecord
from opendv.models.wire_dtos_discovery import (
    ClientAdditiveOp,
    ConceptSummary,
    DeltaStageResp,
    HoldAck,
)
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._mcp_concept_binding_guard import (
    run_batch_binding_guards,
    validate_op_text_fields,
)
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
    derive_batch_grounding_paths,
    load_grounding_receipts_index,
    reconcile_op_grounding_receipts,
)
from opendv.service._mcp_tool_helpers import (
    _derive_grounding_path as _derive_grounding_path,
)
from opendv.service._mcp_tool_helpers import (
    coord_search_fibo as coord_search_fibo,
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
    table_profiles_by_id: dict[str, tuple[str, Any]] = field(default_factory=dict)
    held_table_ids: list[str] = field(default_factory=list)
    answered_question_ids: list[str] = field(default_factory=list)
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
    ps, pid = ctx.project_service, ctx.project_id
    locked = _locked_hub_names(ps, pid)
    results: list[ConceptSummary] = []

    def _hit(uri: str, name: str, layer: Any, is_locked: bool = False) -> None:
        results.append(ConceptSummary(
            concept_uri=uri, concept_name=name, source_layer=layer, locked_in_vault=is_locked
        ))

    if raw_ont := latest_artifact_payload(ps, pid, ArtifactKind.ONTOLOGY):
        for c in GraphAOntology.model_validate(raw_ont).concepts:
            if not q or q in c.concept_name.lower() or any(q in s.lower() for s in c.synonyms):
                _hit(
                    c.concept_uri, c.concept_name, "committed_graph_a",
                    _norm_slug(c.concept_name) in locked,
                )
    for kind, layer, cls, nm_attr in (
        (ArtifactKind.STAGED_CANDIDATE, "in_run", StagedCandidateSpec, "concept_name"),
        (ArtifactKind.CONCEPT_MEMORY, "concept_memory", ConceptMemorySpec, "term"),
    ):
        for art in list_all_project_artifacts(
            ps, pid, kind=kind, is_active_only=True, include_payload=True
        ):
            if art.payload is None:
                continue
            obj = cls.model_validate(art.payload)
            nm = str(getattr(obj, nm_attr))
            if obj.concept_uri and (not q or q in nm.lower()):
                _hit(obj.concept_uri, nm, layer)
    if include_seeds:
        results.extend(s for s in ctx.workspace_seeds if not q or q in s.concept_name.lower())

    ctx.budget_tracker.check_payload_size(
        [r.model_dump(mode="json") for r in results], label="search_concepts result"
    )
    ctx.coord().emit(
        "TOOL_RESULT", {"tool_name": "search_concepts", "ok": True, "summary": f"{len(results)}"}
    )
    return results


def coord_propose_ontology_delta(
    ctx: BrokerToolContext, ops: Sequence[ClientAdditiveOp], *, origin: str | None = None
) -> DeltaStageResp:
    """Validate and stage additive _AOps into revisions (rejecting _DOps/server ops/locks/leaks)."""
    from opendv.service._mcp_doc_grounding_tool import (
        resolve_op_citations_in_ctx,
        validate_agent_rel_update,
    )

    ps, pid, rid = ctx.project_service, ctx.project_id, ctx.run_id
    hc = ctx.coord()

    def _fail(msg: str, code: ErrorCode) -> NoReturn:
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

    view = ps.get_project_view(pid)
    locked, locked_links = _locked_hub_names(ps, pid), _locked_link_names(ps, pid)
    locks: list[EvolutionLockSpec] = load_project_evolution_locks(ps, pid)
    raw_ont = latest_artifact_payload(ps, pid, ArtifactKind.ONTOLOGY)
    base_ont = (
        GraphAOntology.model_validate(raw_ont) if raw_ont
        else GraphAOntology(ontology_version="0.0.0", domain_namespace=view.domain_namespace)
    )
    uri_to_name = {c.concept_uri: c.concept_name for c in base_ont.concepts}
    staged_envs = list_all_project_artifacts(
        ps, pid, kind=ArtifactKind.STAGED_CANDIDATE, is_active_only=False, include_payload=True
    )
    staged_uris: set[str] = set()
    existing_staged: list[StagedCandidateSpec] = []
    for env in staged_envs:
        if (
            isinstance(raw := env.payload, Mapping)
            and env.is_active
            and str(raw.get("status") or "").upper() not in ("PROMOTED", "DISMISSED")
        ):
            existing_staged.append(StagedCandidateSpec.model_validate(raw))
            if cu_s := raw.get("concept_uri"):
                staged_uris.add(str(cu_s))
                if raw.get("op_type") == "AddConcept" and raw.get("concept_name"):
                    uri_to_name.setdefault(str(cu_s), str(raw["concept_name"]))
    for item in ops:
        if item.op.op_type == "AddConcept" and item.op.concept_uri and item.op.concept_name:
            uri_to_name.setdefault(str(item.op.concept_uri), str(item.op.concept_name))
    eff_ont, known_attrs = build_eff_ont_and_attrs(base_ont, staged_envs, ops)

    proj_tag = hashlib.sha256(pid.encode("utf-8")).hexdigest()[:12]
    run_tag = hashlib.sha256(rid.encode("utf-8")).hexdigest()[:6]
    staged_records: list[tuple[str, str, StagedCandidateSpec, RevisionMetadata]] = []
    diags: list[VerifierDiagnostic] = []
    pending_q: list[tuple[OntologyDelta, StagedCandidateSpec, str, str | None]] = []
    rcpts: dict[str, Any] | None = None
    counts = {
        "llm_backfill_bound_count": 0,
        "llm_ambiguous_attr_count": 0,
        "llm_unmatched_attr_count": 0,
    }
    c_ver = c_rej = d_low = d_high = d_lock = d_rej = 0
    prepared: list[tuple[Any, str, Any, list[ReviewFlagKind]]] = []

    for item in ops:
        op = item.op
        if (
            op.op_type == "AddConcept"
            and any(m.grounding_receipt_id for m in op.external_mappings)
        ) or (op.op_type == "AddExternalMapping" and op.mapping.grounding_receipt_id):
            rcpts = rcpts if rcpts is not None else load_grounding_receipts_index(ps, pid)
            op = reconcile_op_grounding_receipts(op, rcpts, run_id=rid)
        if op.op_type == "AddRelationship":
            op = with_hal_for_self_reference(op)
        ot = op.op_type
        if ot in SERVER_ONLY_OPS:
            _fail(f"Server-only delta op '{ot}' forbidden.", ErrorCode.SYNTAX_INVALID_ARGUMENT)
        if not is_agent_op_permitted(ot):
            _fail(f"Disallowed agent op '{ot}'.", ErrorCode.ONT_EVO_CONTRACT_VIOLATION)
        validate_op_text_fields(op)
        check_op_no_leaks(op)
        if op.op_type == "UpdateRelationshipMetadata":
            validate_agent_rel_update(op, eff_ont, locked_links, run_id=rid)
        if op.op_type == "AddRelationship" and (
            op.relationship.relationship_uri in locked_links
            or op.relationship.target_link in locked_links
        ):
            _fail(
                f"Cannot propose AddRelationship on locked link '{op.relationship.target_link}'.",
                ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
            )
        target_uri = getattr(op, "concept_uri", None)
        target_name = uri_to_name.get(target_uri, "") if target_uri else ""
        if bool(target_name and _norm_slug(target_name) in locked) and (
            ot in ("SetConceptKeyAuthority", "AddKeyAuthorityPattern")
            or (op.op_type == "AddAttribute" and op.attribute.is_business_key)
            or (op.op_type == "UpdateAttributeMetadata" and op.is_business_key is not None)
        ):
            _fail(
                f"Cannot modify locked business key on '{target_name}' via '{ot}'.",
                ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
            )
        if (
            op.op_type == "UpdateAttributeMetadata"
            and op.attribute_name not in known_attrs.get(str(op.concept_uri or ""), set())
        ):
            _fail(
                f"Unknown attr '{op.attribute_name}' on '{op.concept_uri}'; "
                "emit AddAttribute first.",
                ErrorCode.RESOURCE_NOT_FOUND,
            )
        op, cit_ok, cit_diag = resolve_op_citations_in_ctx(ctx, view, op)
        c_ver += cit_ok
        if cit_diag is not None:
            c_rej += 1
            d_rej += 1
            diags.append(cit_diag)
            continue
        prepared.append((op, target_name, target_uri, []))

    prepared = run_batch_binding_guards(
        ctx, prepared, base_ont=base_ont, existing_staged=existing_staged,
        origin=origin, diags_out=diags, counts_out=counts,
    )
    batch_paths = derive_batch_grounding_paths(
        [p[0] for p in prepared], base_ontology=base_ont, existing_staged=existing_staged
    )
    for (op, _tname, _turi, r_flags), gpath in zip(prepared, batch_paths, strict=True):
        tier = classify_delta_risk(op, eff_ont, actor="agent")
        adv = check_enrichment_lock_collision(op, eff_ont, locks)
        d_lock += int(adv is not None)
        d_low += int(tier == "LOW_DESCRIPTIVE")
        d_high += int(tier != "LOW_DESCRIPTIVE")
        spec = build_delta_candidate_spec(
            ctx, op, eff_ont=eff_ont, uri_to_name=uri_to_name,
            risk_tier=tier, origin=origin, run_tag=run_tag,
        ).model_copy(update={"grounding_path": gpath, "review_flags": list(r_flags)})
        pending_q.append((op, spec, tier, adv))
        reason = f"{origin}:{op.op_type}" if origin else op.op_type
        staged_records.append((
            f"rev-{proj_tag}-{spec.candidate_id}", spec.candidate_id, spec,
            RevisionMetadata(actor="agent", reason=reason),
        ))

    cids = (
        stage_candidate_writes(
            ps, pid, run_id=rid, wave_id=ctx.wave_id or view.open_wave_id,
            staged_records=staged_records, expected_lease_epoch=ctx.expected_lease_epoch,
        ) if staged_records else []
    )
    if cids:
        try:
            from opendv.service.workflows._discovery_progress import emit_discovery_progress
        except ImportError:
            pass
        else:
            staged_uris.update(s.concept_uri for _, _, s, _ in staged_records)
            names = list(dict.fromkeys(
                s.concept_name for _, _, s, _ in staged_records
                if s.op_type == "AddConcept" or s.concept_name != s.op_type
            )) or list(dict.fromkeys(s.concept_name for _, _, s, _ in staged_records))
            lbl = (
                f"{names[-1]} ({len(cids)}/{len(ops)})" if names else f"{len(cids)} candidate(s)"
            )[:160]
            emit_discovery_progress(
                hc.event_sink, rid, phase="phase_b_discovery",
                stage=f"Staged {len(cids)} ontology candidate(s)", item_kind="concept",
                item_label=lbl, completed=len(cids), total=len(ops),
                staged_concepts_count=len(staged_uris), recent_items=names[:50],
                refresh_explorer=True,
            )
    if origin != "grounded_projection" and ctx.steward_control != "off":
        for op_q, spec_q, tier_q, adv_q in pending_q:
            need_q = (
                ctx.steward_control == "all" and (tier_q == "HIGH_STRUCTURAL" or adv_q is not None)
            ) or (ctx.steward_control == "structural" and adv_q is not None)
            if need_q:
                ctx.pending_enrichment_questions.append(ClarificationQuestion(
                    question_id=f"enr-{spec_q.candidate_id}", concept_name=spec_q.concept_name,
                    title=f"Steward review: {op_q.op_type} on {spec_q.concept_name}",
                    prompt=adv_q or f"Approve {tier_q} {op_q.op_type} ({spec_q.concept_uri})?",
                    sample_rows=[],
                    impact_if_locked=adv_q or f"Stages {tier_q} delta on {spec_q.concept_name}.",
                    recommended_answer="approve",
                ))

    m_dump = EnrichmentVerificationMetrics(
        citations_verified=c_ver, citations_rejected_v4=c_rej, deltas_low_descriptive=d_low,
        deltas_high_structural=d_high, deltas_lock_downgraded=d_lock, deltas_rejected=d_rej,
    ).model_dump(mode="json")
    ctx.enrichment_verification_metrics = m_dump
    hc.emit("TOOL_RESULT", {
        "tool_name": "propose_ontology_delta", "ok": True, "summary": f"staged {len(cids)}",
        **counts, "entry_path": origin or "mcp_or_coordinator",
        "enrichment_verification_metrics": m_dump,
    })
    return DeltaStageResp(staged_count=len(cids), candidate_ids=cids, diagnostics=diags)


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
    checkpoint_seq, q_ids = hc.sync_seq() + 1, [q.question_id for q in questions]
    cp = RunCheckpointRecord(
        run_id=ctx.run_id, step="step4", phase="S4-HOLD", status="HOLD_CHECKPOINTED",
        last_seq=checkpoint_seq, ontology_rev_id=ctx.ontology_rev_id,
        sources_fingerprint=ctx.sources_fingerprint, pending_questions=list(questions),
        budget_turns_used=ctx.budget_tracker.calls_used, budget_tokens_used=0,
        token_count_source="estimated",
        resume_payload={
            "pending_question_ids": q_ids, "discovery_mode": ctx.discovery_mode,
            "steward_control": ctx.steward_control,
            **({"wave_id": ctx.wave_id} if ctx.wave_id else {}),
        },
    )
    cps = ctx.runtime_store.list_run_states(ctx.project_id, "run_checkpoint", run_id=ctx.run_id)
    cp_seq = max((r.seq for r in cps), default=-1) + 1
    ctx.runtime_store.upsert_run_state(RunStateRecord(
        project_id=ctx.project_id, run_id=ctx.run_id, record_kind="run_checkpoint",
        seq=cp_seq, payload_json=cp.model_dump_json(), updated_at=datetime.now(tz=UTC).isoformat(),
    ))
    seq = hc.emit("HOLD_CHECKPOINTED", {"pending_questions": q_dicts, "last_seq": checkpoint_seq})
    return HoldAck(
        run_id=ctx.run_id,
        checkpoint_seq=seq,
        status="HOLD_CHECKPOINTED",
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

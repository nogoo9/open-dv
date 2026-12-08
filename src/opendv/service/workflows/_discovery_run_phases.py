"""Step 4 Phase-A bootstrap hold and Phase-B single-snapshot grounding helpers."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from opendv.agents.ports import AgentHarnessPort
from opendv.grounding.kernel.overlay import OverlayKnowledgeSource
from opendv.grounding.providers.fibo.knowledge_source import FiboKnowledgeSource
from opendv.grounding.providers.fibo.loader import (
    FiboPackQueryAdapter,
    get_bundled_fibo_pack_sha256,
)
from opendv.grounding.providers.glossary.knowledge_source import GlossaryKnowledgeSource
from opendv.grounding.structured.engine import ColumnGroundingEngine
from opendv.models.diagnostics import ClarificationQuestion
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import RunCheckpointRecord, RunStreamEvent
from opendv.models.grounding import GroundingPolicy
from opendv.models.grounding_ext import CatalogDescriptionBundle, GlossaryDraftBundle
from opendv.models.grounding_spi import TableRerankResult
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.ontology import GraphAOntology
from opendv.models.ontology_deltas import AGENT_ADDITIVE_OPS
from opendv.models.policy import HarnessBudget
from opendv.models.project import (
    DiscoveryMode,
    ProjectSettingsSnapshot,
)
from opendv.models.project_spi import ProjectView
from opendv.models.sources import SourceProfile, TableProfile
from opendv.models.wire_dtos_discovery import ClientAdditiveOp, RunStateResp
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._glossary_store import get_active_glossary, get_latest_pinned_glossary
from opendv.service._mcp_concept_binding_guard import stage_tentative_candidate_groups
from opendv.service._mcp_grounding_helpers import (
    chunk_additive_ops,
    resolve_active_base_source,
    supersede_prior_staged_candidates,
)
from opendv.service._mcp_receipt_helpers import mint_receipts_for_response
from opendv.service._mcp_tool_helpers import CachedGroundingSnapshot, compute_overlay_sha256
from opendv.service._mcp_tools import coord_propose_ontology_delta
from opendv.service.workflows._discovery_progress import (
    Step4RunMetrics,
    emit_discovery_progress,
)
from opendv.service.workflows._discovery_run_ctx import (
    build_post_pin_projection_digest,
    compute_profiles_fp,
)
from opendv.service.workflows._glossary_bootstrap import (
    bootstrap_glossary_phase_a,
    build_bootstrap_packets,
)
from opendv.service.workflows._grounding_orchestrator import ground_columns_orchestrated
from opendv.service.workflows._grounding_projection import project_grounding_to_deltas
from opendv.service.workflows._ontology_grounding import GROUNDING_MIN_CONFIDENCE
from opendv.service.workflows._run_adapters import (
    ServiceRunCheckpointStore,
    ServiceRunEventSink,
    load_latest_run_state,
    record_run_state,
)
from opendv.sources.grounding_adapter import source_profiles_to_grounding_request

if TYPE_CHECKING:
    from opendv.service.mcp_broker import JobMcpBroker

_MIN_FIBO_ANCHOR_RATIO = 0.10


def should_trigger_phase_a(
    project_service: ProjectService,
    project_id: str,
    settings_snapshot: ProjectSettingsSnapshot,
    profiles: Sequence[SourceProfile],
    catalog_bundles: Mapping[str, CatalogDescriptionBundle],
    overlaps: Sequence[PkContainmentOverlap],
    matcher: FiboPackQueryAdapter,
) -> bool:
    """Determine whether Step 4 must enter Phase-A glossary bootstrap hold before Phase B."""
    latest_pin = get_active_glossary(project_service, project_id)
    if latest_pin is not None:
        if latest_pin.provenance == "imported_unverified":
            raise OpenDVError(
                "Imported glossary revision must be confirmed via glossary --action confirm.",
                error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
            )
        return False

    total_tables = sum(len(p.tables) for p in profiles)
    if total_tables == 0:
        return False
    if settings_snapshot.domain_mode in ("arbitrary", "glossary"):
        return True

    req = source_profiles_to_grounding_request(
        profiles,
        project_state=None,
        catalog_metadata=catalog_bundles,
        containment_overlaps=overlaps,
        policy=GroundingPolicy(mode="deterministic_only", skip_reason="phase_a_relevance_probe"),
    )
    draft = ColumnGroundingEngine(FiboKnowledgeSource(loader=matcher.loader)).ground_symbolic(req)
    anchored = sum(
        1
        for td in draft.table_drafts.values()
        if any(a.to_quantized_confidence() >= GROUNDING_MIN_CONFIDENCE for a in td.anchors)
    )
    return (anchored / total_tables) < _MIN_FIBO_ANCHOR_RATIO


async def run_phase_a_bootstrap_hold(
    *,
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    run_id: str,
    view: ProjectView,
    eff_wave_id: str,
    profiles: Sequence[SourceProfile],
    table_profiles: Sequence[TableProfile],
    catalog_bundles: Mapping[str, CatalogDescriptionBundle],
    overlaps: Sequence[PkContainmentOverlap],
    harness: AgentHarnessPort,
    budget: HarnessBudget,
    eff_mode: DiscoveryMode,
    fp: str,
    sink: ServiceRunEventSink,
    ckpt_store: ServiceRunCheckpointStore,
    running_state: RunStateResp,
    expected_lease_epoch: int | None = None,
    metrics: Step4RunMetrics | None = None,
) -> RunStateResp:
    """Execute Phase-A glossary bootstrap + zero-LLM preview and pause at HOLD_CHECKPOINTED."""
    eff_metrics = metrics if metrics is not None else Step4RunMetrics()
    packets = build_bootstrap_packets(
        table_profiles,
        catalog_metadata=catalog_bundles,
        containment_overlaps=overlaps,
    )
    emit_discovery_progress(
        sink,
        run_id,
        phase="phase_a_glossary",
        stage=f"Drafting domain glossary across {len(packets.shards)} table groups",
        item_kind="shard",
        item_label=f"{len(packets.shards)} groups",
        completed=0,
        total=len(packets.shards),
        turns_used=eff_metrics.turns_used,
        tokens_used=eff_metrics.tokens_used,
    )
    try:
        draft = await bootstrap_glossary_phase_a(
            project_service,
            project_id,
            harness=harness,
            packets=packets,
            table_profiles=table_profiles,
            source_profiles=profiles,
            catalog_metadata=catalog_bundles,
            containment_overlaps=overlaps,
            budget=budget,
            sink=sink,
            run_id=run_id,
            expected_lease_epoch=expected_lease_epoch,
            model_overrides=view.settings_snapshot.model_overrides,
            metrics=eff_metrics,
        )
    except OpenDVError as exc:
        if exc.error_code != ErrorCode.UNCERTIFIED_DRAFT:
            raise
        next_seq = sink.current_seq(run_id) + 1
        ckpt_store.save_checkpoint(
            RunCheckpointRecord(
                run_id=run_id,
                step="step4",
                phase="phase_a_bootstrap",
                status="UNCERTIFIED_DRAFT",
                last_seq=next_seq,
                ontology_rev_id=view.active_ontology_rev_id,
                sources_fingerprint=fp,
                pending_questions=[],
                budget_turns_used=eff_metrics.turns_used,
                budget_tokens_used=eff_metrics.tokens_used,
                token_count_source=eff_metrics.token_count_source,
                resume_payload={
                    "phase": "phase_a_bootstrap",
                    "discovery_mode": eff_mode,
                    "wave_id": eff_wave_id,
                },
            )
        )
        draft_state = running_state.model_copy(
            update={
                "status": "UNCERTIFIED_DRAFT",
                "phase": "phase_a_bootstrap",
                "budget_turns_used": eff_metrics.turns_used,
                "budget_tokens_used": eff_metrics.tokens_used,
                "last_seq": next_seq,
            }
        )
        record_run_state(runtime_store, project_id, draft_state)
        sink.emit(
            RunStreamEvent(
                seq=next_seq,
                run_id=run_id,
                ts=datetime.now(tz=UTC).isoformat(),
                event_type="STAGE_UPDATE",
                step="step4",
                payload={"status": "UNCERTIFIED_DRAFT", "phase": "phase_a_bootstrap"},
            )
        )
        ckpt_store.release_active_lease(run_id)
        sink.flush_deferred_events()
        return load_latest_run_state(runtime_store, project_id, run_id)

    draft_sha = draft.draft_sha256 if isinstance(draft, GlossaryDraftBundle) else draft.patch_sha256
    term_count = (
        len(draft.term_evidence)
        if isinstance(draft, GlossaryDraftBundle)
        else len(draft.operations)
    )
    emit_discovery_progress(
        sink,
        run_id,
        phase="steward_glossary_gate",
        stage="Draft glossary ready for steward review",
        item_kind="shard",
        item_label="Glossary review",
        completed=len(packets.shards),
        total=len(packets.shards),
        extracted_terms_count=term_count,
        turns_used=eff_metrics.turns_used,
        tokens_used=eff_metrics.tokens_used,
    )
    hold_q = ClarificationQuestion(
        question_id="glossary_approval",
        concept_name="GlossaryApproval",
        title="Approve staged glossary draft",
        prompt=f"Review and approve staged glossary ({draft_sha[:12]}) before Phase B.",
        sample_rows=[],
        impact_if_locked="Pins glossary revision and unlocks server_verified grounding receipts.",
        recommended_answer="approve",
    )
    hold_seq = sink.current_seq(run_id) + 1
    ckpt_store.save_checkpoint(
        RunCheckpointRecord(
            run_id=run_id,
            step="step4",
            phase="glossary_approval",
            status="HOLD_CHECKPOINTED",
            last_seq=hold_seq,
            ontology_rev_id=view.active_ontology_rev_id,
            sources_fingerprint=fp,
            pending_questions=[hold_q],
            budget_turns_used=eff_metrics.turns_used,
            budget_tokens_used=eff_metrics.tokens_used,
            token_count_source=eff_metrics.token_count_source,
            resume_payload={
                "phase": "glossary_approval",
                "draft_sha256": draft_sha,
                "discovery_mode": eff_mode,
                "wave_id": eff_wave_id,
            },
        )
    )
    hold_state = running_state.model_copy(
        update={
            "status": "HOLD_CHECKPOINTED",
            "phase": "glossary_approval",
            "budget_turns_used": eff_metrics.turns_used,
            "budget_tokens_used": eff_metrics.tokens_used,
            "pending_questions": [hold_q],
            "last_seq": hold_seq,
        }
    )
    record_run_state(runtime_store, project_id, hold_state)
    sink.emit(
        RunStreamEvent(
            seq=hold_seq,
            run_id=run_id,
            ts=datetime.now(tz=UTC).isoformat(),
            event_type="HOLD_CHECKPOINTED",
            step="step4",
            payload={
                "pending_questions": [hold_q.model_dump(mode="json")],
                "phase": "glossary_approval",
                "draft_sha256": draft_sha,
            },
        )
    )
    ckpt_store.release_active_lease(run_id)
    sink.flush_deferred_events()
    return load_latest_run_state(runtime_store, project_id, run_id)


async def run_phase_b_grounding_snapshot(
    *,
    project_service: ProjectService,
    project_id: str,
    run_id: str,
    view: ProjectView,
    eff_wave_id: str,
    ontology: GraphAOntology,
    profiles: Sequence[SourceProfile],
    table_profiles: Sequence[TableProfile],
    table_fp_map: Mapping[str, str],
    table_id_map: Mapping[str, str],
    catalog_bundles: Mapping[str, CatalogDescriptionBundle],
    overlaps: Sequence[PkContainmentOverlap],
    matcher: FiboPackQueryAdapter,
    harness: AgentHarnessPort,
    budget: HarnessBudget,
    eff_mode: DiscoveryMode,
    answers: Mapping[str, str] | None,
    checkpoint: RunCheckpointRecord | None,
    sink: ServiceRunEventSink,
    ckpt_store: ServiceRunCheckpointStore,
    broker: JobMcpBroker,
    expected_lease_epoch: int | None = None,
    metrics: Step4RunMetrics | None = None,
) -> tuple[str | None, str, str, list[ClarificationQuestion]]:
    """Run single post-pin ground_columns_orchestrated() pass, cache snapshot, and stage agy ops."""
    if not table_profiles:
        return (None, "fibo-core", get_bundled_fibo_pack_sha256(), [])

    eff_metrics = metrics if metrics is not None else Step4RunMetrics()
    emit_discovery_progress(
        sink,
        run_id,
        phase="phase_b_grounding",
        stage=f"Grounding {len(table_profiles)} source tables",
        item_kind="table",
        item_label=f"{len(table_profiles)} tables",
        completed=0,
        total=len(table_profiles),
        turns_used=eff_metrics.turns_used,
        tokens_used=eff_metrics.tokens_used,
    )

    from opendv.service._mcp_grounding_helpers import (
        load_active_concept_memories,
        load_project_evolution_locks,
    )

    latest_pin = get_latest_pinned_glossary(project_service, project_id)
    base_src = resolve_active_base_source(
        project_service,
        project_id,
        settings_snapshot=view.settings_snapshot,
        fibo_source=None,
        bm25_matcher=matcher,
        allow_unverified_as_draft=False,
    )
    mem_specs = load_active_concept_memories(project_service, project_id)
    locks = load_project_evolution_locks(project_service, project_id)
    overlay = OverlayKnowledgeSource(
        base_src,
        ontology=ontology,
        concept_memory=mem_specs,
        steward_answers=answers,
        discovery_mode=eff_mode,
    )
    request = source_profiles_to_grounding_request(
        profiles,
        project_state=None,
        catalog_metadata=catalog_bundles,
        containment_overlaps=overlaps,
        policy=GroundingPolicy(mode="agentic"),
    )

    prior_batches: dict[str, TableRerankResult] | None = None
    if checkpoint is not None:
        raw_b = checkpoint.resume_payload.get("phase_b_batch_results_json")
        if isinstance(raw_b, str) and raw_b.strip():
            decoded: dict[str, Any] = json.loads(raw_b)
            prior_batches = {k: TableRerankResult.model_validate(v) for k, v in decoded.items()}

    fp = compute_profiles_fp(list(profiles))

    def _ckpt_fn(completed_batches: dict[str, TableRerankResult], completed_ids: list[str]) -> None:
        c_seq = sink.current_seq(run_id) + 1
        ckpt_store.save_checkpoint(
            RunCheckpointRecord(
                run_id=run_id,
                step="step4",
                phase="phase_b_rerank",
                status="UNCERTIFIED_DRAFT",
                last_seq=c_seq,
                ontology_rev_id=view.active_ontology_rev_id,
                sources_fingerprint=fp,
                pending_questions=[],
                budget_turns_used=eff_metrics.turns_used,
                budget_tokens_used=eff_metrics.tokens_used,
                token_count_source=eff_metrics.token_count_source,
                resume_payload={
                    "phase": "phase_b_rerank",
                    "phase_b_batch_results_json": json.dumps(
                        {k: v.model_dump(mode="json") for k, v in completed_batches.items()}
                    ),
                    "completed_batch_ids": completed_ids,
                    "discovery_mode": eff_mode,
                    "wave_id": eff_wave_id,
                },
            )
        )

    raw_resp = await ground_columns_orchestrated(
        request,
        source=overlay,
        harness=harness,
        budget=budget,
        prior_batch_results=prior_batches,
        checkpoint_fn=_ckpt_fn,
        checkpoint_on_budget_exhausted=True,
        event_sink=sink,
        run_id=run_id,
        metrics=eff_metrics,
    )
    src_kind: Literal["fibo", "pinned_glossary"] = (
        "pinned_glossary" if isinstance(base_src, GlossaryKnowledgeSource) else "fibo"
    )
    allow_rcpts = base_src.metadata.origin_kind == "reference_standard"
    updated_resp, receipts_by_id = mint_receipts_for_response(
        project_service,
        project_id,
        run_id,
        raw_resp,
        table_id_map=table_id_map,
        table_fp_map=table_fp_map,
        knowledge_source_kind=src_kind,
        allow_receipts=allow_rcpts,
        wave_id=eff_wave_id,
        expected_lease_epoch=expected_lease_epoch,
    )
    proj_res = project_grounding_to_deltas(
        updated_resp,
        table_profiles=table_profiles,
        existing_ontology=ontology,
        table_id_map=table_id_map,
        receipts_by_id=receipts_by_id,
        evolution_locks=locks,
        containment_overlaps=overlaps,
        answered_question_ids=frozenset(answers.keys()) if answers else frozenset(),
        steward_answers=answers,
    )
    for idx, tbl in enumerate(table_profiles, start=1):
        emit_discovery_progress(
            sink,
            run_id,
            phase="phase_b_grounding",
            stage=f"Grounded table {tbl.table_name}",
            item_kind="table",
            item_label=f"{tbl.table_name} ({idx}/{len(table_profiles)})",
            completed=idx,
            total=len(table_profiles),
            turns_used=eff_metrics.turns_used,
            tokens_used=eff_metrics.tokens_used,
        )
    overlay_sha = compute_overlay_sha256(ontology, mem_specs, answers, eff_mode)
    broker.context.fibo_source = base_src
    broker.context.held_table_ids = list(proj_res.held_table_ids)
    broker.context.table_profiles_by_id = {
        tp.table_id: (p.source_id, tp) for p in profiles for tp in p.tables
    }
    broker.context.answered_question_ids = list(answers.keys()) if answers else []
    broker.context.grounding_snapshot_cache[(fp, base_src.metadata.sha256, overlay_sha)] = (
        CachedGroundingSnapshot(
            response=updated_resp,
            receipts_by_id=receipts_by_id,
            projection=proj_res,
        )
    )

    post_pin_digest: str | None = None
    # Provider-neutral: every harness gets the deterministic projection auto-proposed + digest.
    wrapped_ops = [
        ClientAdditiveOp(op=op)
        for op in proj_res.suggested_deltas
        if op.op_type in AGENT_ADDITIVE_OPS
    ]
    if wrapped_ops or proj_res.tentative_deltas:
        supersede_prior_staged_candidates(
            project_service,
            project_id,
            run_id=run_id,
            wave_id=eff_wave_id,
            expected_lease_epoch=expected_lease_epoch,
        )
    if wrapped_ops:
        max_bytes = broker.context.budget_tracker.budget.max_tool_payload_bytes
        for chunk in chunk_additive_ops(wrapped_ops, max_payload_bytes=max_bytes):
            coord_propose_ontology_delta(broker.context, chunk, origin="grounded_projection")
        staged_names: list[str] = [
            str(getattr(op.op, "concept_name", None) or getattr(op.op, "concept_uri", ""))
            for op in wrapped_ops
            if op.op.op_type == "AddConcept"
        ]
        emit_discovery_progress(
            sink,
            run_id,
            phase="phase_b_discovery",
            stage=f"Staged {len(wrapped_ops)} grounded ontology proposals",
            item_kind="concept",
            item_label=f"{len(staged_names) or len(wrapped_ops)} concepts",
            completed=len(table_profiles),
            total=len(table_profiles),
            staged_concepts_count=len(staged_names),
            recent_items=staged_names[:20],
            turns_used=eff_metrics.turns_used,
            tokens_used=eff_metrics.tokens_used,
            refresh_explorer=True,
        )
    if proj_res.tentative_deltas:
        stage_tentative_candidate_groups(broker.context, proj_res.tentative_deltas)
    sink.emit(
        RunStreamEvent(
            seq=sink.current_seq(run_id) + 1,
            run_id=run_id,
            ts=datetime.now(tz=UTC).isoformat(),
            event_type="TOOL_RESULT",
            step="step4",
            payload={
                "tool_name": "phase_b_grounding_snapshot",
                "ok": True,
                "ap12_classified_count": sum(
                    1 for d in proj_res.ap12_decisions if d.get("classified_as_ap12")
                ),
                "ap12_vetoed_count": sum(
                    1
                    for d in proj_res.ap12_decisions
                    if str(d.get("reason_code", "")).endswith("_veto")
                ),
                "tentative_r8_count": len(proj_res.tentative_deltas),
                "ap12_decisions": proj_res.ap12_decisions,
            },
        )
    )
    post_pin_digest = build_post_pin_projection_digest(
        pinned_glossary=latest_pin,
        suggested_deltas=proj_res.suggested_deltas,
        clarification_questions=proj_res.clarification_questions,
        pack_id=base_src.metadata.source_id,
        pack_sha256=base_src.metadata.sha256,
        held_table_ids=proj_res.held_table_ids,
        table_profiles=table_profiles,
    )

    return (
        post_pin_digest,
        base_src.metadata.source_id,
        base_src.metadata.sha256,
        list(proj_res.clarification_questions),
    )


__all__ = [
    "run_phase_a_bootstrap_hold",
    "run_phase_b_grounding_snapshot",
    "should_trigger_phase_a",
]

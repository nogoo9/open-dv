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
from opendv.grounding.unstructured import DocumentBlockIndex
from opendv.models.diagnostics import ClarificationQuestion
from opendv.models.enrichment import StewardControlLevel
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import RunCheckpointRecord, RunStreamEvent
from opendv.models.grounding import GroundingPolicy
from opendv.models.grounding_ext import CatalogDescriptionBundle, GlossaryDraftBundle
from opendv.models.grounding_spi import TableRerankResult
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.ontology import GraphAOntology
from opendv.models.ontology_deltas import is_agent_op_permitted
from opendv.models.policy import HarnessBudget
from opendv.models.project import DiscoveryMode, ProjectSettingsSnapshot
from opendv.models.project_spi import ProjectView
from opendv.models.sources import SourceProfile, TableProfile
from opendv.models.wire_dtos_discovery import ClientAdditiveOp, RunStateResp
from opendv.models.wire_dtos_vault import DocumentScanPoolManifest
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._glossary_store import get_active_glossary, get_latest_pinned_glossary
from opendv.service._mcp_concept_binding_guard import stage_tentative_candidate_groups
from opendv.service._mcp_grounding_helpers import (
    chunk_additive_ops,
    load_active_concept_memories,
    load_project_evolution_locks,
    resolve_active_base_source,
    resolve_active_glossary_labels,
    supersede_prior_staged_candidates,
)
from opendv.service._mcp_receipt_helpers import mint_receipts_for_response
from opendv.service._mcp_tool_helpers import CachedGroundingSnapshot, compute_overlay_sha256
from opendv.service._mcp_tools import coord_propose_ontology_delta
from opendv.service.workflows._discovery_progress import (
    Step4RunMetrics,
    emit_discovery_progress,
    remaining_step4_budget,
    step4_metrics_resume_scalars,
)
from opendv.service.workflows._discovery_run_ctx import compute_profiles_fp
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
from opendv.service.workflows._semantic_scan_helpers import extract_phase_a_doc_excerpts_by_cluster
from opendv.service.workflows._semantic_scan_turn import collect_phase_b_doc_enrichment
from opendv.service.workflows._vault_conformance import load_conformance_for_wave
from opendv.sources.grounding_adapter import source_profiles_to_grounding_request
from opendv.verifier._v6b_ontology_ap import classify_table_role_hint

if TYPE_CHECKING:
    from opendv.service.mcp_broker import JobMcpBroker

_MIN_FIBO_ANCHOR_RATIO = 0.10


def _emit_step4_event(
    sink: ServiceRunEventSink, run_id: str,
    event_type: Literal["STAGE_UPDATE", "HOLD_CHECKPOINTED", "TOOL_RESULT"],
    payload: dict[str, Any], *, seq: int | None = None,
) -> None:
    sink.emit(RunStreamEvent(
        seq=seq if seq is not None else sink.current_seq(run_id) + 1,
        run_id=run_id, ts=datetime.now(tz=UTC).isoformat(),
        event_type=event_type, step="step4", payload=payload,
    ))


def _prog(
    sink: ServiceRunEventSink, run_id: str, m: Step4RunMetrics,
    phase: Any, stage: str, kind: Any, lbl: str, done: int, tot: int, **kw: Any,
) -> None:
    emit_discovery_progress(
        sink, run_id, phase=phase, stage=stage, item_kind=kind, item_label=lbl,
        completed=done, total=tot, turns_used=m.turns_used, tokens_used=m.tokens_used, **kw,
    )


def should_trigger_phase_a(
    project_service: ProjectService, project_id: str, settings_snapshot: ProjectSettingsSnapshot,
    profiles: Sequence[SourceProfile], catalog_bundles: Mapping[str, CatalogDescriptionBundle],
    overlaps: Sequence[PkContainmentOverlap], matcher: FiboPackQueryAdapter,
    *, ontology: GraphAOntology | None = None,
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
    if ontology is not None and any(c.table_bindings for c in ontology.concepts):
        return False
    total_tables = sum(len(p.tables) for p in profiles)
    if total_tables == 0:
        return False
    if settings_snapshot.domain_mode in ("arbitrary", "glossary"):
        return True
    req = source_profiles_to_grounding_request(
        profiles, project_state=None, catalog_metadata=catalog_bundles,
        containment_overlaps=overlaps,
        policy=GroundingPolicy(mode="deterministic_only", skip_reason="phase_a_relevance_probe"),
    )
    draft = ColumnGroundingEngine(FiboKnowledgeSource(loader=matcher.loader)).ground_symbolic(req)
    anchored = sum(
        1 for td in draft.table_drafts.values()
        if any(a.to_quantized_confidence() >= GROUNDING_MIN_CONFIDENCE for a in td.anchors)
    )
    return (anchored / total_tables) < _MIN_FIBO_ANCHOR_RATIO


async def run_phase_a_bootstrap_hold(
    *,
    project_service: ProjectService, runtime_store: RuntimeCoordinationStore,
    project_id: str, run_id: str, view: ProjectView, eff_wave_id: str,
    profiles: Sequence[SourceProfile], table_profiles: Sequence[TableProfile],
    catalog_bundles: Mapping[str, CatalogDescriptionBundle],
    overlaps: Sequence[PkContainmentOverlap], harness: AgentHarnessPort,
    budget: HarnessBudget, eff_mode: DiscoveryMode, fp: str,
    sink: ServiceRunEventSink, ckpt_store: ServiceRunCheckpointStore,
    running_state: RunStateResp, expected_lease_epoch: int | None = None,
    metrics: Step4RunMetrics | None = None, steward_control: StewardControlLevel = "structural",
    scan_manifest: DocumentScanPoolManifest | None = None,
    doc_block_index: DocumentBlockIndex | None = None,
) -> RunStateResp:
    """Execute Phase-A glossary bootstrap + zero-LLM preview and pause at HOLD_CHECKPOINTED."""
    eff_metrics = metrics if metrics is not None else Step4RunMetrics()

    def _pause_at(
        *, phase: str, status: Literal["UNCERTIFIED_DRAFT", "HOLD_CHECKPOINTED"],
        event_type: Literal["STAGE_UPDATE", "HOLD_CHECKPOINTED"],
        pending_questions: list[Any],
        resume_payload: dict[str, Any], event_payload: dict[str, Any],
    ) -> RunStateResp:
        seq = sink.current_seq(run_id) + 1
        ckpt_store.save_checkpoint(RunCheckpointRecord(
            run_id=run_id, step="step4", phase=phase, status=status, last_seq=seq,
            ontology_rev_id=view.active_ontology_rev_id, sources_fingerprint=fp,
            pending_questions=pending_questions, budget_turns_used=eff_metrics.turns_used,
            budget_tokens_used=eff_metrics.tokens_used,
            token_count_source=eff_metrics.token_count_source, resume_payload=resume_payload,
        ))
        ckpt_store.release_active_lease(run_id)
        sink.flush_deferred_events()
        record_run_state(runtime_store, project_id, running_state.model_copy(update={
            "status": status, "phase": phase, "budget_turns_used": eff_metrics.turns_used,
            "budget_tokens_used": eff_metrics.tokens_used,
            "pending_questions": pending_questions, "last_seq": seq,
        }))
        _emit_step4_event(sink, run_id, event_type, event_payload, seq=seq)
        return load_latest_run_state(runtime_store, project_id, run_id)

    excerpts_by_cluster = (
        extract_phase_a_doc_excerpts_by_cluster(scan_manifest, doc_block_index)
        if scan_manifest is not None and doc_block_index is not None
        else None
    )
    hints_by_table = {
        t.table_id: classify_table_role_hint(t, overlaps) for t in table_profiles
    }
    packets = build_bootstrap_packets(
        table_profiles, catalog_metadata=catalog_bundles, containment_overlaps=overlaps,
        doc_excerpts_by_cluster=excerpts_by_cluster,
        table_role_hints_by_table=hints_by_table,
    )
    _prog(sink, run_id, eff_metrics, "phase_a_glossary",
          f"Drafting domain glossary across {len(packets.shards)} table groups",
          "shard", f"{len(packets.shards)} groups", 0, len(packets.shards))
    try:
        draft = await bootstrap_glossary_phase_a(
            project_service, project_id, harness=harness, packets=packets,
            table_profiles=table_profiles, source_profiles=profiles,
            catalog_metadata=catalog_bundles, containment_overlaps=overlaps,
            budget=budget, sink=sink, run_id=run_id, expected_lease_epoch=expected_lease_epoch,
            model_overrides=view.settings_snapshot.model_overrides, metrics=eff_metrics,
        )
    except OpenDVError as exc:
        if exc.error_code != ErrorCode.UNCERTIFIED_DRAFT:
            raise
        return _pause_at(
            phase="phase_a_bootstrap", status="UNCERTIFIED_DRAFT", event_type="STAGE_UPDATE",
            pending_questions=[],
            resume_payload={
                "phase": "phase_a_bootstrap", "discovery_mode": eff_mode,
                "wave_id": eff_wave_id, "steward_control": steward_control,
                **step4_metrics_resume_scalars(eff_metrics),
            },
            event_payload={"status": "UNCERTIFIED_DRAFT", "phase": "phase_a_bootstrap"},
        )

    if isinstance(draft, GlossaryDraftBundle):
        draft_sha, term_count = draft.draft_sha256, len(draft.term_evidence)
    else:
        draft_sha, term_count = draft.patch_sha256, len(draft.operations)
    _prog(sink, run_id, eff_metrics, "steward_glossary_gate",
          "Draft glossary ready for steward review",
          "shard", "Glossary review", len(packets.shards), len(packets.shards),
          extracted_terms_count=term_count)
    hold_q = ClarificationQuestion(
        question_id="glossary_approval", concept_name="GlossaryApproval",
        title="Approve staged glossary draft",
        prompt=f"Review and approve staged glossary ({draft_sha[:12]}) before Phase B.",
        sample_rows=[],
        impact_if_locked="Pins glossary revision and unlocks server_verified grounding receipts.",
        recommended_answer="approve",
    )
    return _pause_at(
        phase="glossary_approval", status="HOLD_CHECKPOINTED", event_type="HOLD_CHECKPOINTED",
        pending_questions=[hold_q],
        resume_payload={
            "phase": "glossary_approval", "draft_sha256": draft_sha,
            "discovery_mode": eff_mode, "wave_id": eff_wave_id, "steward_control": steward_control,
            **step4_metrics_resume_scalars(eff_metrics),
        },
        event_payload={
            "pending_questions": [hold_q.model_dump(mode="json")],
            "phase": "glossary_approval", "draft_sha256": draft_sha,
        },
    )


async def run_phase_b_grounding_snapshot(
    *,
    project_service: ProjectService, project_id: str, run_id: str, view: ProjectView,
    eff_wave_id: str, ontology: GraphAOntology, profiles: Sequence[SourceProfile],
    table_profiles: Sequence[TableProfile], table_fp_map: Mapping[str, str],
    table_id_map: Mapping[str, str], catalog_bundles: Mapping[str, CatalogDescriptionBundle],
    overlaps: Sequence[PkContainmentOverlap], matcher: FiboPackQueryAdapter,
    harness: AgentHarnessPort, budget: HarnessBudget, eff_mode: DiscoveryMode,
    answers: Mapping[str, str] | None, checkpoint: RunCheckpointRecord | None,
    sink: ServiceRunEventSink, ckpt_store: ServiceRunCheckpointStore, broker: JobMcpBroker,
    expected_lease_epoch: int | None = None, metrics: Step4RunMetrics | None = None,
    scan_manifest: DocumentScanPoolManifest | None = None,
) -> tuple[str | None, str, str, list[ClarificationQuestion]]:
    """Run single post-pin ground_columns_orchestrated() pass, cache snapshot, and stage agy ops."""
    if not table_profiles:
        return (None, "fibo-core", get_bundled_fibo_pack_sha256(), [])

    eff_metrics = metrics if metrics is not None else Step4RunMetrics()
    _prog(sink, run_id, eff_metrics, "phase_b_grounding",
          f"Grounding {len(table_profiles)} source tables",
          "table", f"{len(table_profiles)} tables", 0, len(table_profiles))

    latest_pin = get_latest_pinned_glossary(project_service, project_id)
    base_src = resolve_active_base_source(
        project_service, project_id, settings_snapshot=view.settings_snapshot,
        fibo_source=None, bm25_matcher=matcher, allow_unverified_as_draft=False,
    )
    mem_specs = load_active_concept_memories(project_service, project_id)
    locks = load_project_evolution_locks(project_service, project_id)
    overlay = OverlayKnowledgeSource(
        base_src, ontology=ontology, concept_memory=mem_specs,
        steward_answers=answers, discovery_mode=eff_mode,
    )
    req = source_profiles_to_grounding_request(
        profiles, project_state=None, catalog_metadata=catalog_bundles,
        containment_overlaps=overlaps, policy=GroundingPolicy(mode="agentic"),
    )
    prior_batches: dict[str, TableRerankResult] | None = None
    if checkpoint is not None and isinstance(
        raw_b := checkpoint.resume_payload.get("phase_b_batch_results_json"), str
    ) and raw_b.strip():
        prior_batches = {
            k: TableRerankResult.model_validate(v) for k, v in json.loads(raw_b).items()
        }
    fp = compute_profiles_fp(list(profiles))

    def _ckpt_fn(batches: dict[str, TableRerankResult], done_ids: list[str]) -> None:
        ckpt_store.save_checkpoint(RunCheckpointRecord(
            run_id=run_id, step="step4", phase="phase_b_rerank", status="UNCERTIFIED_DRAFT",
            last_seq=sink.current_seq(run_id) + 1, ontology_rev_id=view.active_ontology_rev_id,
            sources_fingerprint=fp, pending_questions=[], budget_turns_used=eff_metrics.turns_used,
            budget_tokens_used=eff_metrics.tokens_used,
            token_count_source=eff_metrics.token_count_source,
            resume_payload={
                "phase": "phase_b_rerank",
                "phase_b_batch_results_json": json.dumps(
                    {k: v.model_dump(mode="json") for k, v in batches.items()}
                ),
                "completed_batch_ids": done_ids, "discovery_mode": eff_mode,
                "wave_id": eff_wave_id, "steward_control": broker.context.steward_control,
                **step4_metrics_resume_scalars(
                    eff_metrics,
                    doc_browse_calls_used=getattr(broker.context, "doc_browse_calls_used", 0),
                ),
            },
        ))

    cp, mc, lp = load_conformance_for_wave(project_service, project_id, view.waves, eff_wave_id)
    ch: list[ClarificationQuestion] = []
    raw_resp = await ground_columns_orchestrated(
        req, source=overlay, harness=harness, budget=remaining_step4_budget(budget, eff_metrics),
        prior_batch_results=prior_batches, checkpoint_fn=_ckpt_fn,
        checkpoint_on_budget_exhausted=True, event_sink=sink, run_id=run_id, metrics=eff_metrics,
        conformance_pack=cp, mounted_contracts=mc, logical_ports=lp, hold_questions_out=ch,
    )
    updated_resp, receipts_by_id = mint_receipts_for_response(
        project_service, project_id, run_id, raw_resp, table_id_map=table_id_map,
        table_fp_map=table_fp_map,
        knowledge_source_kind=(
            "pinned_glossary" if isinstance(base_src, GlossaryKnowledgeSource) else "fibo"
        ),
        allow_receipts=base_src.metadata.origin_kind == "reference_standard",
        wave_id=eff_wave_id, expected_lease_epoch=expected_lease_epoch,
    )
    active_labels = resolve_active_glossary_labels(project_service, project_id, base_src)
    proj_res = project_grounding_to_deltas(
        updated_resp, table_profiles=table_profiles, existing_ontology=ontology,
        table_id_map=table_id_map, receipts_by_id=receipts_by_id, evolution_locks=locks,
        containment_overlaps=overlaps,
        answered_question_ids=frozenset(answers.keys()) if answers else frozenset(),
        steward_answers=answers,
        catalog_metadata=catalog_bundles,
        active_glossary_labels=active_labels,
    )
    for idx, tbl in enumerate(table_profiles, start=1):
        _prog(sink, run_id, eff_metrics, "phase_b_grounding",
              f"Grounded table {tbl.table_name}", "table",
              f"{tbl.table_name} ({idx}/{len(table_profiles)})", idx, len(table_profiles))
    bc = broker.context
    bc.fibo_source, bc.held_table_ids = base_src, list(proj_res.held_table_ids)
    bc.table_profiles_by_id = {tp.table_id: (p.source_id, tp) for p in profiles for tp in p.tables}
    bc.answered_question_ids = list(answers.keys()) if answers else []
    ov_sha = compute_overlay_sha256(ontology, mem_specs, answers, eff_mode)
    bc.grounding_snapshot_cache[(fp, base_src.metadata.sha256, ov_sha)] = CachedGroundingSnapshot(
        response=updated_resp, receipts_by_id=receipts_by_id, projection=proj_res
    )

    wrapped_ops = [
        ClientAdditiveOp(op=op)
        for op in proj_res.suggested_deltas if is_agent_op_permitted(op.op_type)
    ]
    if wrapped_ops or proj_res.tentative_deltas:
        supersede_prior_staged_candidates(
            project_service, project_id, run_id=run_id,
            wave_id=eff_wave_id, expected_lease_epoch=expected_lease_epoch,
        )
    if wrapped_ops:
        cap = bc.budget_tracker.budget.max_tool_payload_bytes
        for chunk in chunk_additive_ops(wrapped_ops, max_payload_bytes=cap):
            coord_propose_ontology_delta(bc, chunk, origin="grounded_projection")
        names = [
            str(getattr(op.op, "concept_name", None) or getattr(op.op, "concept_uri", ""))
            for op in wrapped_ops if op.op.op_type == "AddConcept"
        ]
        _prog(
            sink, run_id, eff_metrics,
            "phase_b_discovery", f"Staged {len(wrapped_ops)} grounded ontology proposals",
            "concept", f"{len(names) or len(wrapped_ops)} concepts",
            len(table_profiles), len(table_profiles),
            staged_concepts_count=len(names), recent_items=names[:20], refresh_explorer=True,
        )
    if proj_res.tentative_deltas:
        stage_tentative_candidate_groups(bc, proj_res.tentative_deltas)

    digest = collect_phase_b_doc_enrichment(
        bc=bc,
        sink=sink,
        project_service=project_service,
        project_id=project_id,
        run_id=run_id,
        profiles=profiles,
        table_profiles=table_profiles,
        catalog_bundles=catalog_bundles,
        overlaps=overlaps,
        grounding_response=updated_resp,
        ontology=ontology,
        base_src=base_src,
        held_table_ids=proj_res.held_table_ids,
        suggested_deltas=proj_res.suggested_deltas,
        clarification_questions=proj_res.clarification_questions,
        latest_pin=latest_pin,
        scan_manifest=scan_manifest,
        eff_metrics=eff_metrics,
    )
    decs = proj_res.ap12_decisions
    _emit_step4_event(sink, run_id, "TOOL_RESULT", {
        "tool_name": "phase_b_grounding_snapshot", "ok": True,
        "ap12_classified_count": sum(1 for d in decs if d.get("classified_as_ap12")),
        "ap12_vetoed_count": sum(
            1 for d in decs if str(d.get("reason_code", "")).endswith("_veto")
        ),
        "tentative_r8_count": len(proj_res.tentative_deltas), "ap12_decisions": decs,
    })
    qs = list(proj_res.clarification_questions)
    seen = {q.question_id for q in qs}
    qs.extend(q for q in ch if q.question_id not in seen)
    return (digest, base_src.metadata.source_id, base_src.metadata.sha256, qs)


__all__ = [
    "run_phase_a_bootstrap_hold",
    "run_phase_b_grounding_snapshot",
    "should_trigger_phase_a",
]

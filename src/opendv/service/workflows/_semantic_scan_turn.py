"""Extracted Step-4 turn bootstrap, coordinator request builder, and Phase-B doc wiring."""

from __future__ import annotations

import contextlib
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from opendv.agents import AgentHarnessPort, AgentPackConfig, AgentTurnRequest
from opendv.grounding.spi import KnowledgeSource
from opendv.models.enrichment import (
    EnrichmentRetrievalMetrics,
    RetrievedDocumentBlock,
    StructuredEnrichmentPacket,
)
from opendv.models.errors import OpenDVError
from opendv.models.events import RunCheckpointRecord
from opendv.models.grounding import GroundingResponse
from opendv.models.grounding_ext import CatalogDescriptionBundle, PinnedGlossaryRevision
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.ontology import GraphAOntology
from opendv.models.ontology_deltas import OntologyDelta
from opendv.models.policy import STEP4_DEFAULT_BUDGET, HarnessBudget
from opendv.models.project import DiscoveryMode, WorkspaceSettings
from opendv.models.project_spi import ProjectView
from opendv.models.sources import SourceProfile, TableProfile
from opendv.models.wire_dtos_discovery import AgentPackDetail, RunStateResp
from opendv.models.wire_dtos_vault import DocumentScanPoolManifest
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._mcp_grounding_helpers import resolve_active_glossary_labels
from opendv.service._mcp_tool_helpers import resolve_doc_records_and_inputs
from opendv.service.readiness import HarnessReadinessService
from opendv.service.secrets import KeyringSecretStore
from opendv.service.settings_store import SettingsStore
from opendv.service.workflows._discovery_progress import (
    Step4RunMetrics,
    emit_discovery_progress,
)
from opendv.service.workflows._discovery_run_ctx import (
    Step4CoordinatorOutput,
    build_post_pin_projection_digest,
)
from opendv.service.workflows._discovery_wave_ops import open_and_commit_governed_wave
from opendv.service.workflows._doc_enrichment import (
    retrieve_trimmed_enrichment_packets,
    summarize_blind_spot_hints,
)
from opendv.service.workflows._run_adapters import (
    ServiceRunEventSink,
    acquire_project_job_lease,
    check_run_preflight_not_cancelled,
    coalesce_prior_state_budget,
    coalesce_snapshot_budget,
    compute_job_lease_ttl,
    record_run_state,
    release_project_job_lease,
    resolve_harness,
    stage1_lease_guard,
)

if TYPE_CHECKING:
    from opendv.models.diagnostics import ClarificationQuestion


def prepare_step4_turn_and_claim_lease(
    *,
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    settings_store: SettingsStore,
    secret_store: KeyringSecretStore,
    readiness_service: HarnessReadinessService | None,
    injected_harness: AgentHarnessPort | None,
    stage1_queue: object | None,
    project_id: str,
    run_id: str,
    discovery_mode: DiscoveryMode | None,
    checkpoint: RunCheckpointRecord | None,
    prior_state: RunStateResp | None,
    requested_wave_id: str | None,
    attempt: int = 1,
) -> tuple[
    ProjectView,
    str,
    DiscoveryMode,
    HarnessBudget,
    WorkspaceSettings,
    AgentHarnessPort,
    RunStateResp,
    int,
    int,
]:
    """Open wave, resolve budget/harness, claim active job lease, and emit RUNNING state."""
    check_run_preflight_not_cancelled()
    view, eff_wave_id = open_and_commit_governed_wave(
        project_service, project_id, requested_wave_id=requested_wave_id, allow_auto_open=True
    )
    snap = view.settings_snapshot
    eff_mode: DiscoveryMode = discovery_mode or snap.discovery_mode
    snap_budget = coalesce_snapshot_budget(STEP4_DEFAULT_BUDGET, snap)
    if checkpoint is not None and prior_state is not None:
        prior_budget = coalesce_prior_state_budget(STEP4_DEFAULT_BUDGET, prior_state)
        budget = HarnessBudget(
            max_turns=max(prior_budget.max_turns, snap_budget.max_turns),
            max_tokens=max(prior_budget.max_tokens, snap_budget.max_tokens),
            timeout_seconds=max(prior_budget.timeout_seconds, snap_budget.timeout_seconds),
        )
    else:
        budget = snap_budget
    ws_settings = settings_store.load_settings()
    harness = resolve_harness(
        snap,
        secret_store,
        injected_harness=injected_harness,
        readiness_service=readiness_service,
    )
    running_state = RunStateResp(
        run_id=run_id, project_id=project_id, step="step4", status="RUNNING",
        phase="discovery_scouting", attempt=attempt,
        budget_turns_used=0, budget_tokens_used=0,
        effective_max_turns=budget.max_turns,
        effective_max_tokens=budget.max_tokens,
        effective_timeout_seconds=budget.timeout_seconds,
    )
    check_run_preflight_not_cancelled()
    ttl = compute_job_lease_ttl(budget.max_turns, budget.timeout_seconds)
    lease = acquire_project_job_lease(
        project_service, project_id, run_id, ttl_seconds=ttl,
        harness_provider=snap.harness_provider, step="step4",
        pre_claim_guard=stage1_lease_guard(stage1_queue, project_id),
    )
    try:
        check_run_preflight_not_cancelled()
        pre_sig_count = len(runtime_store.poll_control_signals(project_id, run_id))
        record_run_state(runtime_store, project_id, running_state)
    except Exception:
        with contextlib.suppress(OpenDVError):
            release_project_job_lease(project_service, project_id, run_id)
        raise
    return (
        view, eff_wave_id, eff_mode, budget, ws_settings,
        harness, running_state, pre_sig_count, lease.lease_epoch,
    )


def build_step4_coord_turn_request(
    *,
    run_id: str,
    prompt: str,
    pack_detail: AgentPackDetail,
    pack_cfg: AgentPackConfig,
    broker_coord_token: str,
    broker_coord_url: str,
    budget: HarnessBudget,
    checkpoint: RunCheckpointRecord | None,
    attempt: int,
    eff_mode: DiscoveryMode,
    model_overrides: dict[str, str],
) -> AgentTurnRequest:
    """Build Step-4 coordinator AgentTurnRequest."""
    return AgentTurnRequest(
        run_id=run_id,
        agent_id="ontology-first-mate",
        step="step4",
        prompt=prompt,
        system_instructions=pack_detail.markdown_body,
        output_schema=Step4CoordinatorOutput,
        model_tier=pack_cfg.model_tier,
        role_kind="coord",
        role_token=broker_coord_token,
        broker_url=broker_coord_url,
        allowed_tools=list(pack_cfg.allowed_tools),
        budget=budget,
        checkpoint=checkpoint,
        attempt=attempt,
        metadata={"discovery_mode": eff_mode, "model_overrides": model_overrides},
    )


def collect_phase_b_doc_enrichment(
    *,
    bc: Any,
    sink: ServiceRunEventSink,
    project_service: ProjectService,
    project_id: str,
    run_id: str,
    profiles: Sequence[SourceProfile],
    table_profiles: Sequence[TableProfile],
    catalog_bundles: Mapping[str, CatalogDescriptionBundle],
    overlaps: Sequence[PkContainmentOverlap],
    grounding_response: GroundingResponse,
    ontology: GraphAOntology,
    base_src: KnowledgeSource,
    held_table_ids: Sequence[str],
    suggested_deltas: Sequence[OntologyDelta],
    clarification_questions: Sequence[ClarificationQuestion],
    latest_pin: PinnedGlossaryRevision | None,
    scan_manifest: DocumentScanPoolManifest | None,
    eff_metrics: Step4RunMetrics,
) -> str | None:
    """Retrieve Phase-B enrichment packets, emit telemetry, and format post-pin digest."""
    _, t_docs, _, enr_inputs = resolve_doc_records_and_inputs(bc)
    hints: list[dict[str, Any]] = []
    pkts: list[StructuredEnrichmentPacket] = []
    cc_blocks: list[RetrievedDocumentBlock] = []
    ret_m = EnrichmentRetrievalMetrics()
    scan_terms = (
        list(
            dict.fromkeys(
                term
                for g in scan_manifest.table_guesses
                for term in (*g.query_terms, *g.cross_cutting_topics)
            )
        )[:24]
        if scan_manifest is not None
        else []
    )
    if t_docs:
        pkts, ret_m, blk_idx = retrieve_trimmed_enrichment_packets(
            enr_inputs,
            source_profiles=profiles,
            catalog_metadata=catalog_bundles,
            containment_overlaps=overlaps,
            grounding_response=grounding_response,
            existing_ontology=ontology,
            active_glossary_labels=resolve_active_glossary_labels(
                project_service, project_id, base_src
            ),
            cache=bc._doc_block_index_cache,
            cross_cutting_out=cc_blocks,
            extra_query_terms=scan_terms,
        )
        bc.doc_block_index = blk_idx
        hints = summarize_blind_spot_hints(pkts)
    emit_discovery_progress(
        sink,
        run_id,
        phase="phase_b_doc_enrichment",
        stage="Retrieved document enrichment packets",
        item_kind="document",
        item_label=f"{ret_m.docs_indexed} doc(s)",
        completed=len(pkts),
        total=len(pkts),
        turns_used=eff_metrics.turns_used,
        tokens_used=eff_metrics.tokens_used,
        enrichment_retrieval_metrics=ret_m.model_dump(mode="json"),
    )
    return build_post_pin_projection_digest(
        pinned_glossary=latest_pin,
        suggested_deltas=suggested_deltas,
        clarification_questions=clarification_questions,
        pack_id=base_src.metadata.source_id,
        pack_sha256=base_src.metadata.sha256,
        held_table_ids=held_table_ids,
        table_profiles=table_profiles,
        blind_spot_hints=hints,
        cross_cutting_blocks=cc_blocks,
    )


__all__ = [
    "build_step4_coord_turn_request",
    "collect_phase_b_doc_enrichment",
    "prepare_step4_turn_and_claim_lease",
]

"""Step 6 CEGAR DVModelingRequest assembly and Hold/Horizon resume preparation."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

from opendv.agents import AgentHarnessPort
from opendv.agents._pii_redact import redact_telemetry_text
from opendv.agents.pack_loader import load_modeling_guide
from opendv.modeling import (
    DVModelingRequest,
    DVModelingResult,
    ModelingCheckpointStore,
    ModelingControlReader,
    ModelingEventSink,
    ModelingHarnessPort,
    ModelingResumeInput,
    WaveEvolutionInput,
)
from opendv.modeling._modeling_progress import OnLiveStateFn
from opendv.models.events import RunCheckpointRecord
from opendv.models.modeling_decisions import ProjectModelingDecision
from opendv.models.policy import CEGAR_POLICY_SPECS, CegarPolicy, HarnessBudget, ModelTier
from opendv.models.project import (
    HorizonAssumptionSpec,
    ProjectSettingsSnapshot,
    TrustedWorkspaceSpec,
)
from opendv.models.project_spi import ProjectView, WaveRecord
from opendv.models.wire_dtos_discovery import HoldAnswersReq, RunStateResp
from opendv.models.wire_dtos_vault import DraftPreviewRecord, VaultBuildReq
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service.parsing_svc import ParsingService
from opendv.service.secrets import KeyringSecretStore
from opendv.service.workflows._discovery_wave_ops import resolve_wave_record
from opendv.service.workflows._grounding_reranker_helpers import scrub_jargon_and_pii
from opendv.service.workflows._run_adapters import (
    ServiceControlSignalReader,
    ServiceModelingPackLoader,
    ServiceRunCheckpointStore,
    ServiceRunEventSink,
    coalesce_prior_state_budget,
    coalesce_snapshot_budget,
    wrap_modeling_harness,
)
from opendv.service.workflows._run_telemetry import update_live_run_state
from opendv.service.workflows._runtime_ir_blobs import compact_draft_preview
from opendv.service.workflows._vault_decisions import load_effective_active_decisions
from opendv.service.workflows._vault_revisions import resolve_pre_steer_fallback
from opendv.storage.prover.duckdb_prover import DuckDbProverAdapter
from opendv.verifier import VerifierContext

if TYPE_CHECKING:
    from opendv.service.workflows._vault_helpers import VerifierInputsBundle


def resolve_target_and_prior_wave(
    view: ProjectView,
    wave_id: str | None,
) -> tuple[WaveRecord | None, WaveRecord | None]:
    """Resolve target WaveRecord and its strictly preceding SEALED WaveRecord."""
    if wave_id is not None:
        target_wave = resolve_wave_record(view, wave_id)
    elif view.open_wave_id is not None:
        target_wave = resolve_wave_record(view, view.open_wave_id)
    elif view.latest_sealed_wave_id is not None:
        target_wave = resolve_wave_record(view, view.latest_sealed_wave_id)
    else:
        target_wave = None

    prior_candidates = [
        w
        for w in view.waves
        if w.status == "SEALED" and (target_wave is None or w.wave_number < target_wave.wave_number)
    ]
    prior_wave = max(prior_candidates, key=lambda w: w.wave_number, default=None)
    return target_wave, prior_wave


def resolve_step6_v7_tier(policy: CegarPolicy, snap: ProjectSettingsSnapshot) -> ModelTier:
    """Enforce FRONTIER_CRITIC under strict CEGAR policy regardless of snapshot setting."""
    return "FRONTIER_CRITIC" if policy == "strict" else snap.v7_critic_tier


def _build_live_state_callback(
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    run_id: str,
) -> OnLiveStateFn:
    def _on_live_state(
        phase: str,
        attempt: int,
        budget_turns_used: int,
        budget_tokens_used: int,
        last_seq: int,
    ) -> None:
        update_live_run_state(
            runtime_store,
            project_id,
            run_id,
            phase=phase,
            attempt=attempt,
            budget_turns_used=budget_turns_used,
            budget_tokens_used=budget_tokens_used,
            last_seq=last_seq,
        )

    return _on_live_state


def _build_draft_preview_callback(
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    *,
    project_service: ProjectService | None = None,
) -> Callable[[DraftPreviewRecord], None]:
    def _on_draft_preview(rec: DraftPreviewRecord) -> None:
        compact = compact_draft_preview(
            rec, runtime_store, project_id, project_service=project_service
        )
        runtime_store.upsert_draft_preview(
            project_id,
            compact.run_id,
            compact.model_dump_json(),
            updated_at=compact.updated_at,
        )

    return _on_draft_preview


def _sanitize_modeling_text(value: str) -> str:
    return redact_telemetry_text(scrub_jargon_and_pii(value))


class ServiceShardSynthesisCache:
    """ShardSynthesisCachePort adapter backed by RuntimeCoordinationStore."""

    def __init__(self, runtime_store: RuntimeCoordinationStore) -> None:
        self._runtime_store = runtime_store

    def get(self, cache_key: str) -> bytes | None:
        return self._runtime_store.get_shard_cache(cache_key)

    def put(
        self,
        cache_key: str,
        project_id: str,
        run_id: str,
        cluster_id: str,
        input_sha256: str,
        payload_jcs: bytes,
    ) -> None:
        self._runtime_store.put_shard_cache(
            cache_key, project_id, run_id, cluster_id, input_sha256, payload_jcs
        )


def _build_req_from_verifier_bundle(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    workspace_root: Path,
    *,
    view: ProjectView,
    run_id: str,
    policy: CegarPolicy,
    harness: AgentHarnessPort | ModelingHarnessPort,
    bundle: VerifierInputsBundle,
    guide_text: str,
    trusted_workspaces: Sequence[TrustedWorkspaceSpec],
    model_overrides: Mapping[str, str] | None,
    assumptions_override: Sequence[HorizonAssumptionSpec] | None = None,
    ctx_override: VerifierContext | None = None,
    secondary_critic_harness: AgentHarnessPort | ModelingHarnessPort | None = None,
    prior_wave_id: str | None = None,
    wave_override: int | None = None,
    business_context_hints: str | None = None,
    ckpt_store: ServiceRunCheckpointStore | None = None,
    resume: ModelingResumeInput | None = None,
    explicit_budget: HarnessBudget | None = None,
    v7_critic_tier: ModelTier | None = None,
    on_live_state: OnLiveStateFn | None = None,
    on_draft_preview: Callable[[DraftPreviewRecord], None] | None = None,
    sanitize_text: Callable[[str], str] | None = None,
    interrupts_mode: Literal["auto", "advisory_only"] = "auto",
    active_modeling_decisions: Sequence[ProjectModelingDecision] = (),
    full_rebuild: bool = False,
) -> DVModelingRequest:
    eff_ctx = ctx_override if ctx_override is not None else bundle.ctx
    eff_assumptions = (
        assumptions_override if assumptions_override is not None else bundle.assumptions
    )
    return DVModelingRequest(
        run_id=run_id,
        project_id=view.project_id,
        ontology=bundle.ontology,
        profiles=bundle.profiles,
        clusters=bundle.clusters,
        anchor_hub_clusters=bundle.anchor_hub_clusters,
        full_rebuild=full_rebuild,
        shard_cache=ServiceShardSynthesisCache(runtime_store),
        competency_questions=tuple(bundle.ontology.competency_questions),
        policy=policy,
        budget=explicit_budget,
        harness=wrap_modeling_harness(harness),
        secondary_critic_harness=(
            wrap_modeling_harness(secondary_critic_harness)
            if secondary_critic_harness is not None
            else None
        ),
        pack_loader=ServiceModelingPackLoader(
            workspace_root=workspace_root,
            trusted_workspaces=trusted_workspaces,
        ),
        prover=DuckDbProverAdapter(),
        verifier_ctx=eff_ctx,
        mounted_contracts=list(eff_ctx.mounted_contracts),
        event_sink=cast(
            ModelingEventSink, ServiceRunEventSink(runtime_store, view.project_id)
        ),
        control_reader=cast(
            ModelingControlReader, ServiceControlSignalReader(runtime_store, view.project_id)
        ),
        checkpoint_store=cast(
            ModelingCheckpointStore,
            ckpt_store
            or ServiceRunCheckpointStore(
                runtime_store, view.project_id, project_service=project_service
            ),
        ),
        modeling_preferences=view.settings_snapshot.modeling_preferences,
        business_context_hints=business_context_hints,
        guide_markdown=guide_text,
        cdc_volatility_by_table=dict(eff_ctx.cdc_volatility_by_table) or None,
        fk_turnover_by_table=dict(eff_ctx.fk_turnover_by_table) or None,
        source_rows_by_table=eff_ctx.source_rows_by_table,
        table_sample_flags=eff_ctx.table_sample_flags,
        real_row_proving=eff_ctx.real_row_proving,
        proving_row_store=bundle.proving_row_store,
        persisted_waivers=list(eff_ctx.persisted_waivers),
        horizon_assumptions=list(eff_assumptions),
        wave=WaveEvolutionInput(
            evolution_locks=bundle.locks,
            prior_certified_ir=bundle.prior_ir,
            prior_wave_id=prior_wave_id,
            wave_number_override=wave_override,
        ),
        resume=resume or ModelingResumeInput(),
        v7_critic_tier=v7_critic_tier
        if v7_critic_tier is not None
        else resolve_step6_v7_tier(policy, view.settings_snapshot),
        model_overrides=model_overrides,
        on_live_state=on_live_state
        or _build_live_state_callback(runtime_store, view.project_id, run_id),
        on_draft_preview=on_draft_preview
        or _build_draft_preview_callback(
            runtime_store, view.project_id, project_service=project_service
        ),
        sanitize_text=sanitize_text or _sanitize_modeling_text,
        interrupts_mode=interrupts_mode,
        active_modeling_decisions=list(active_modeling_decisions),
    )


def build_initial_modeling_request(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    workspace_root: Path,
    *,
    view: ProjectView,
    run_id: str,
    req: VaultBuildReq,
    harness: AgentHarnessPort | ModelingHarnessPort,
    secondary_critic_harness: AgentHarnessPort | ModelingHarnessPort | None = None,
    secret_store: KeyringSecretStore | None = None,
    trusted_workspaces: Sequence[TrustedWorkspaceSpec] = (),
    model_overrides: Mapping[str, str] | None = None,
    parsing_service: ParsingService | None = None,
    wave_id: str | None = None,
) -> DVModelingRequest:
    """Hydrate initial Step 6 DVModelingRequest from ProjectService, runtime store, and req."""
    from opendv.service.workflows._vault_helpers import load_verifier_inputs_for_scaling

    snap = view.settings_snapshot
    effective_policy: CegarPolicy = req.policy or snap.cegar_policy
    eff_budget = coalesce_snapshot_budget(CEGAR_POLICY_SPECS[effective_policy].budget, snap)
    v7_tier = resolve_step6_v7_tier(effective_policy, snap)
    eff_overrides = (
        dict(model_overrides)
        if model_overrides is not None
        else (dict(snap.model_overrides) or None)
    )
    target_wave, prior_wave = resolve_target_and_prior_wave(view, wave_id or view.open_wave_id)
    eff_wave_id = target_wave.wave_id if target_wave is not None else None
    bundle = load_verifier_inputs_for_scaling(
        project_service,
        runtime_store,
        workspace_root,
        view.project_id,
        wave_id=eff_wave_id,
        secret_store=secret_store,
        real_row_proving_override=req.real_row_proving,
        cdc_volatility_by_table=req.cdc_volatility_by_table,
        fk_turnover_by_table=req.fk_turnover_by_table,
        parsing_service=parsing_service,
    )
    guide_text, _ = load_modeling_guide(
        workspace_root=workspace_root,
        trusted_workspaces=trusted_workspaces,
    )
    eff_hints = (
        req.business_context_hints
        if req.business_context_hints is not None
        else snap.business_context_hints
    )
    active_decisions = load_effective_active_decisions(
        project_service, view.project_id, wave_id=eff_wave_id
    )
    return _build_req_from_verifier_bundle(
        project_service,
        runtime_store,
        workspace_root,
        view=view,
        run_id=run_id,
        policy=effective_policy,
        harness=harness,
        secondary_critic_harness=secondary_critic_harness,
        bundle=bundle,
        ctx_override=bundle.ctx.model_copy(update={"policy": effective_policy}),
        guide_text=guide_text,
        trusted_workspaces=trusted_workspaces,
        model_overrides=eff_overrides,
        prior_wave_id=prior_wave.wave_id if prior_wave is not None else None,
        wave_override=target_wave.wave_number if target_wave is not None else None,
        business_context_hints=eff_hints,
        explicit_budget=eff_budget,
        v7_critic_tier=v7_tier,
        interrupts_mode=req.interrupts_mode,
        active_modeling_decisions=active_decisions,
        full_rebuild=req.full_rebuild,
    )


def prepare_resume_cegar_request(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    workspace_root: Path,
    *,
    project_id: str,
    run_id: str,
    policy: CegarPolicy,
    harness: AgentHarnessPort | ModelingHarnessPort,
    prior_res: DVModelingResult | None,
    secondary_critic_harness: AgentHarnessPort | ModelingHarnessPort | None = None,
    ckpt_store: ServiceRunCheckpointStore | None = None,
    checkpoint: RunCheckpointRecord | None = None,
    hold_answers: HoldAnswersReq | None = None,
    secret_store: KeyringSecretStore | None = None,
    trusted_workspaces: Sequence[TrustedWorkspaceSpec] = (),
    model_overrides: Mapping[str, str] | None = None,
    revert_to_pre_steer: bool = False,
    prior_state: RunStateResp | None = None,
    parsing_service: ParsingService | None = None,
    wave_id: str | None = None,
) -> tuple[str | None, str | None, DVModelingRequest]:
    """Hydrate DVModelingRequest for Hold resume, Revert, or in-place V8 Horizon upgrade."""
    from opendv.service.workflows._vault_helpers import load_verifier_inputs_for_scaling

    view = project_service.get_project_view(project_id)
    target_wave, prior_wave = resolve_target_and_prior_wave(view, wave_id or view.open_wave_id)
    eff_wave_id = target_wave.wave_id if target_wave is not None else None
    bundle = load_verifier_inputs_for_scaling(
        project_service,
        runtime_store,
        workspace_root,
        project_id,
        wave_id=eff_wave_id,
        secret_store=secret_store,
        parsing_service=parsing_service,
    )
    guide_text, _ = load_modeling_guide(
        workspace_root=workspace_root,
        trusted_workspaces=trusted_workspaces,
    )
    wave_override = (
        prior_res.wave_number
        if prior_res is not None
        else (target_wave.wave_number if target_wave is not None else None)
    )
    assumptions = bundle.assumptions
    if prior_res is not None and prior_res.horizon_assumptions:
        merged_assumptions = {a.assumption_id: a for a in assumptions}
        for a in prior_res.horizon_assumptions:
            merged_assumptions[a.assumption_id] = a
        assumptions = list(merged_assumptions.values())

    sig_watermark = (
        len(runtime_store.poll_control_signals(project_id, run_id))
        if checkpoint is None
        else 0
    )
    snap = view.settings_snapshot
    v7_tier = resolve_step6_v7_tier(policy, snap)
    base_budget = CEGAR_POLICY_SPECS[policy].budget
    budget: HarnessBudget | None
    if checkpoint is not None:
        if "budget_max_turns" in checkpoint.resume_payload:
            budget = None
        else:
            run_rows = runtime_store.list_run_states(project_id, "run_state", run_id=run_id)
            init_state = (
                RunStateResp.model_validate_json(run_rows[0].payload_json)
                if run_rows
                else prior_state
            )
            budget = coalesce_prior_state_budget(base_budget, init_state)
    elif prior_state is not None:
        budget = coalesce_prior_state_budget(base_budget, prior_state)
    else:
        budget = coalesce_snapshot_budget(base_budget, snap)

    eff_overrides = (
        dict(model_overrides)
        if model_overrides is not None
        else (dict(snap.model_overrides) or None)
    )
    fb_draft, fb_cert = resolve_pre_steer_fallback(
        project_service,
        runtime_store,
        project_id,
        run_id,
        prior_res,
        checkpoint,
        revert_requested=revert_to_pre_steer,
    )
    active_decisions = load_effective_active_decisions(
        project_service, project_id, wave_id=eff_wave_id
    )
    req = _build_req_from_verifier_bundle(
        project_service,
        runtime_store,
        workspace_root,
        view=view,
        run_id=run_id,
        policy=policy,
        harness=harness,
        secondary_critic_harness=secondary_critic_harness,
        bundle=bundle,
        assumptions_override=assumptions,
        ctx_override=bundle.ctx.model_copy(
            update={
                "policy": policy,
                "prior_certified_ir": bundle.prior_ir,
                "evolution_locks": bundle.locks,
            }
        ),
        guide_text=guide_text,
        trusted_workspaces=trusted_workspaces,
        model_overrides=eff_overrides,
        prior_wave_id=prior_wave.wave_id if prior_wave is not None else None,
        wave_override=wave_override,
        business_context_hints=snap.business_context_hints,
        ckpt_store=ckpt_store,
        resume=ModelingResumeInput(
            checkpoint=checkpoint,
            hold_answers=hold_answers,
            revert_to_pre_steer=revert_to_pre_steer,
            resumed_draft_ir=prior_res.draft_ir if prior_res else None,
            resumed_certified_ir=prior_res.certified_ir if prior_res else None,
            pre_steer_fallback_draft_ir=fb_draft,
            pre_steer_fallback_certified_ir=fb_cert,
            last_sig_seq=sig_watermark,
        ),
        explicit_budget=budget,
        v7_critic_tier=v7_tier,
        active_modeling_decisions=active_decisions,
    )
    return view.active_ontology_rev_id, eff_wave_id, req


__all__ = [
    "build_initial_modeling_request",
    "prepare_resume_cegar_request",
    "resolve_step6_v7_tier",
    "resolve_target_and_prior_wave",
]

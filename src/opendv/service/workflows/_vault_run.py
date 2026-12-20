"""Step 6 Vault run preparation, lease fencing, and resume/horizon helper functions."""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from pathlib import Path

from opendv.agents import AgentHarnessPort
from opendv.modeling import DVModelingRequest, DVModelingResult
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.policy import CEGAR_POLICY_SPECS, CegarPolicy
from opendv.models.project import WorkspaceSettings
from opendv.models.project_spi import ProjectView
from opendv.models.wire_dtos_discovery import HoldAnswersReq, RunStateResp
from opendv.models.wire_dtos_vault import HorizonActionReq, VaultBuildReq
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._mcp_ports import release_fenced_job_lease
from opendv.service.parsing_svc import ParsingService
from opendv.service.readiness import HarnessReadinessService
from opendv.service.secrets import KeyringSecretStore
from opendv.service.workflows._discovery_wave_ops import (
    open_and_commit_governed_wave,
    resolve_governed_write_wave,
)
from opendv.service.workflows._run_adapters import (
    ServiceRunCheckpointStore,
    ServiceRunEventSink,
    acquire_project_job_lease,
    active_job_lease_key,
    check_run_preflight_not_cancelled,
    coalesce_snapshot_budget,
    compute_job_lease_ttl,
    load_latest_run_state,
    record_run_state,
    release_project_job_lease,
    resolve_harness,
    resolve_secondary_critic_harness,
)
from opendv.service.workflows._vault_decisions import (
    load_effective_active_decisions,
    record_decisions_from_hold_answers,
)
from opendv.service.workflows._vault_helpers import (
    build_initial_modeling_request,
    load_cegar_result,
    prepare_resume_cegar_request,
    save_horizon_assumption_revision,
)


def require_step6_run(
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    run_id: str,
) -> RunStateResp:
    """Load latest RunStateResp and assert it belongs to Step 6."""
    state = load_latest_run_state(runtime_store, project_id, run_id)
    if state.step != "step6":
        raise OpenDVError(
            f"Step 6 run '{run_id}' not found in project '{project_id}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    return state


def _has_active_job_lease(runtime_store: RuntimeCoordinationStore, project_id: str) -> bool:
    return any(
        lease.lease_kind == "active_job_lease"
        for lease in runtime_store.list_active_leases(project_id=project_id)
    )


def reconcile_orphaned_step6_state(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    state: RunStateResp,
) -> RunStateResp:
    """Reconcile a RUNNING Step 6 state when no active_job_lease is held and a checkpoint exists."""
    if state.status != "RUNNING":
        return state
    if _has_active_job_lease(runtime_store, project_id):
        return state
    prior_res = load_cegar_result(runtime_store, project_id, state.run_id)
    ckpt = ServiceRunCheckpointStore(
        runtime_store, project_id, project_service=project_service
    ).load_checkpoint(state.run_id)
    if prior_res is not None and prior_res.status in ("HOLD_CHECKPOINTED", "UNCERTIFIED_DRAFT"):
        return state.model_copy(
            update={
                "status": prior_res.status,
                "phase": ckpt.phase if ckpt is not None else state.phase,
                "pending_questions": (
                    list(ckpt.pending_questions)
                    if ckpt is not None
                    else list(prior_res.pending_questions)
                ),
            }
        )
    if ckpt is not None:
        return state.model_copy(
            update={
                "status": "HOLD_CHECKPOINTED",
                "phase": ckpt.phase,
                "pending_questions": list(ckpt.pending_questions),
            }
        )
    return state


def carry_prior_proposals(
    prior_res: DVModelingResult | None,
    current: DVModelingResult,
) -> DVModelingResult:
    """Carry unseen prior ontology proposals across HOLD/Horizon resumes."""
    if prior_res is None or not prior_res.ontology_proposals:
        return current
    seen_ids = {p.proposal_id for p in current.ontology_proposals}
    carried = [p for p in prior_res.ontology_proposals if p.proposal_id not in seen_ids]
    if not carried:
        return current
    return current.model_copy(
        update={"ontology_proposals": [*carried, *current.ontology_proposals]}
    )


def require_open_wave_for_interactive(
    project_service: ProjectService,
    project_id: str,
    wave_id: str | None = None,
) -> str:
    """Enforce an OPEN wave for interactive Step 6 mutations (no Wave N+1 auto-open)."""
    view = project_service.get_project_view(project_id)
    eff_wave_id, _, _ = resolve_governed_write_wave(
        project_service,
        view,
        requested_wave_id=wave_id,
        allow_auto_open=False,
    )
    return eff_wave_id


def require_prior_run_wave_mutable(
    project_service: ProjectService,
    project_id: str,
    run_id: str,
    prior_res: DVModelingResult | None,
    *,
    requested_wave_id: str | None = None,
) -> None:
    """Reject out-of-order resume/horizon operations targeting a SEALED or mismatched wave."""
    if prior_res is None:
        return
    view = project_service.get_project_view(project_id)
    run_wave = next(
        (w for w in view.waves if w.wave_number == prior_res.wave_number),
        None,
    )
    if run_wave is None:
        return
    if run_wave.status == "SEALED":
        raise OpenDVError(
            f"Wave '{run_wave.wave_id}' is SEALED and immutable.",
            error_code=ErrorCode.WAVE_SEALED,
            context={"wave_id": run_wave.wave_id, "run_id": run_id},
            run_id=run_id,
        )
    if requested_wave_id is not None and requested_wave_id != run_wave.wave_id:
        raise OpenDVError(
            f"Run '{run_id}' belongs to wave '{run_wave.wave_id}', not '{requested_wave_id}'.",
            error_code=ErrorCode.VERIFICATION_GATE_FAILED,
            context={
                "wave_id": requested_wave_id,
                "run_wave_id": run_wave.wave_id,
                "run_id": run_id,
            },
            run_id=run_id,
        )


def bind_checkpoint_lease_epoch(modeling_req: DVModelingRequest, lease_epoch: int) -> None:
    """Bind claimed lease_epoch onto ServiceRunCheckpointStore and defer terminal sink events."""
    ckpt_store = modeling_req.checkpoint_store
    if isinstance(ckpt_store, ServiceRunCheckpointStore):
        ckpt_store.expected_lease_epoch = lease_epoch
    sink = modeling_req.event_sink
    if isinstance(sink, ServiceRunEventSink):
        sink.enable_deferred_terminal_events()


def resolve_post_modeling_fence(
    modeling_req: DVModelingRequest,
    run_id: str,
    lease_epoch: int,
) -> tuple[str | None, int | None, bool]:
    """Return (holder_run_id, expected_lease_epoch, ckpt_released) after model_vault."""
    ckpt_store = modeling_req.checkpoint_store
    ckpt_released = bool(
        isinstance(ckpt_store, ServiceRunCheckpointStore)
        and ckpt_store.lease_released_by_checkpoint
    )
    if ckpt_released:
        return None, None, True
    return run_id, lease_epoch, False


def complete_vault_lease_and_state(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    *,
    project_id: str,
    run_id: str,
    target_wave_id: str | None,
    modeling_req: DVModelingRequest,
    final_state: RunStateResp,
    eff_epoch: int | None,
    lease_released: bool,
    will_seal: bool = False,
) -> tuple[RunStateResp, bool]:
    """Release job lease (or seal wave atomically), then write terminal state and flush events."""
    if will_seal and final_state.status == "COMPLETED":
        project_service.seal_wave(
            project_id,
            wave_id=target_wave_id,
            actor="human",
            release_lease_key=active_job_lease_key(project_id),
            holder_run_id=run_id,
        )
        lease_released = True
    elif not lease_released:
        if eff_epoch is not None:
            release_fenced_job_lease(
                project_service,
                project_id,
                run_id,
                expected_lease_epoch=eff_epoch,
            )
        else:
            release_project_job_lease(project_service, project_id, run_id)
        lease_released = True
    record_run_state(runtime_store, project_id, final_state)
    sink = modeling_req.event_sink
    if isinstance(sink, ServiceRunEventSink):
        sink.flush_deferred_events()
    return load_latest_run_state(runtime_store, project_id, run_id), lease_released


def prepare_build_turn_and_lease(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    secret_store: KeyringSecretStore,
    workspace_root: Path,
    ws_settings: WorkspaceSettings,
    *,
    project_id: str,
    req: VaultBuildReq,
    eff_run_id: str,
    effective_policy: CegarPolicy,
    req_wave_id: str | None,
    injected_harness: AgentHarnessPort | None,
    readiness_service: HarnessReadinessService | None,
    parsing_service: ParsingService | None,
    pre_claim_guard: Callable[[], None] | None = None,
) -> tuple[ProjectView, str, DVModelingRequest, RunStateResp, int]:
    """Open wave N+1 if needed, build DVModelingRequest, and claim active_job_lease."""
    check_run_preflight_not_cancelled()
    view, target_wave_id = open_and_commit_governed_wave(
        project_service,
        project_id,
        requested_wave_id=req_wave_id,
        allow_auto_open=True,
    )
    snap = view.settings_snapshot
    raw_harness = resolve_harness(
        snap,
        secret_store,
        injected_harness=injected_harness,
        readiness_service=readiness_service,
    )
    secondary_harness = (
        None
        if effective_policy == "symbolic_only"
        else resolve_secondary_critic_harness(
            snap,
            secret_store,
            injected_harness=injected_harness,
            readiness_service=readiness_service,
        )
    )
    budget = coalesce_snapshot_budget(CEGAR_POLICY_SPECS[effective_policy].budget, snap)
    modeling_req = build_initial_modeling_request(
        project_service,
        runtime_store,
        workspace_root,
        view=view,
        run_id=eff_run_id,
        req=req,
        harness=raw_harness,
        secondary_critic_harness=secondary_harness,
        secret_store=secret_store,
        trusted_workspaces=ws_settings.trusted_workspaces,
        model_overrides=dict(snap.model_overrides) or None,
        parsing_service=parsing_service,
        wave_id=target_wave_id,
    )
    running = RunStateResp(
        run_id=eff_run_id,
        project_id=project_id,
        step="step6",
        status="RUNNING",
        policy=effective_policy,
        phase="cegar_synthesis",
        attempt=0,
        budget_turns_used=0,
        budget_tokens_used=0,
        effective_max_turns=budget.max_turns,
        effective_max_tokens=budget.max_tokens,
        effective_timeout_seconds=budget.timeout_seconds,
    )
    check_run_preflight_not_cancelled()
    lease = acquire_project_job_lease(
        project_service,
        project_id,
        eff_run_id,
        ttl_seconds=compute_job_lease_ttl(budget.max_turns, budget.timeout_seconds),
        harness_provider=snap.harness_provider,
        step="step6",
        pre_claim_guard=pre_claim_guard,
    )
    bind_checkpoint_lease_epoch(modeling_req, lease.lease_epoch)
    try:
        check_run_preflight_not_cancelled()
        record_run_state(runtime_store, project_id, running)
    except Exception:
        with contextlib.suppress(OpenDVError):
            release_project_job_lease(project_service, project_id, eff_run_id)
        raise
    return view, target_wave_id, modeling_req, running, lease.lease_epoch


def prepare_horizon_and_lease(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    secret_store: KeyringSecretStore,
    workspace_root: Path,
    ws_settings: WorkspaceSettings,
    *,
    project_id: str,
    run_id: str,
    prior_res: DVModelingResult,
    horizon_req: HorizonActionReq | None,
    wave_id: str | None,
    injected_harness: AgentHarnessPort | None,
    readiness_service: HarnessReadinessService | None,
    parsing_service: ParsingService | None,
    pre_claim_guard: Callable[[], None] | None = None,
) -> tuple[str | None, str | None, DVModelingRequest, RunStateResp, int]:
    """Validate open wave, claim lease, persist optional assumption, and prep V8 upgrade."""
    check_run_preflight_not_cancelled()
    eff_wave_id = require_open_wave_for_interactive(project_service, project_id, wave_id)
    require_prior_run_wave_mutable(
        project_service,
        project_id,
        run_id,
        prior_res,
        requested_wave_id=wave_id,
    )
    view = project_service.get_project_view(project_id)
    prior_state = load_latest_run_state(runtime_store, project_id, run_id)
    harness = resolve_harness(
        view.settings_snapshot,
        secret_store,
        injected_harness=injected_harness,
        readiness_service=readiness_service,
    )
    secondary_harness = (
        None
        if prior_res.policy == "symbolic_only"
        else resolve_secondary_critic_harness(
            view.settings_snapshot,
            secret_store,
            injected_harness=injected_harness,
            readiness_service=readiness_service,
        )
    )
    ont_rev_id, target_wave_id, modeling_req = prepare_resume_cegar_request(
        project_service,
        runtime_store,
        workspace_root,
        project_id=project_id,
        run_id=run_id,
        policy=prior_res.policy,
        harness=harness,
        prior_res=prior_res,
        secondary_critic_harness=secondary_harness,
        secret_store=secret_store,
        trusted_workspaces=ws_settings.trusted_workspaces,
        model_overrides=dict(view.settings_snapshot.model_overrides) or None,
        prior_state=prior_state,
        parsing_service=parsing_service,
        wave_id=eff_wave_id,
    )
    running_state = prior_state.model_copy(
        update={"status": "RUNNING", "phase": "horizon_review"}
    )
    check_run_preflight_not_cancelled()
    lease = acquire_project_job_lease(
        project_service,
        project_id,
        run_id,
        ttl_seconds=compute_job_lease_ttl(
            prior_state.effective_max_turns,
            prior_state.effective_timeout_seconds,
        ),
        harness_provider=view.settings_snapshot.harness_provider,
        step="step6",
        pre_claim_guard=pre_claim_guard,
    )
    bind_checkpoint_lease_epoch(modeling_req, lease.lease_epoch)
    try:
        check_run_preflight_not_cancelled()
        record_run_state(runtime_store, project_id, running_state)
        if horizon_req is not None:
            saved = save_horizon_assumption_revision(
                project_service,
                project_id,
                horizon_req,
                wave_id=target_wave_id,
                holder_run_id=run_id,
                expected_lease_epoch=lease.lease_epoch,
            )
            modeling_req = modeling_req.model_copy(
                update={"horizon_assumptions": [*modeling_req.horizon_assumptions, saved]}
            )
    except Exception:
        with contextlib.suppress(OpenDVError):
            release_project_job_lease(project_service, project_id, run_id)
        raise
    return ont_rev_id, target_wave_id, modeling_req, running_state, lease.lease_epoch


def prepare_resume_and_lease(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    secret_store: KeyringSecretStore,
    workspace_root: Path,
    ws_settings: WorkspaceSettings,
    *,
    project_id: str,
    run_id: str,
    req: HoldAnswersReq,
    horizon_req: HorizonActionReq | None,
    revert: bool,
    wave_id: str | None,
    injected_harness: AgentHarnessPort | None,
    readiness_service: HarnessReadinessService | None,
    parsing_service: ParsingService | None,
    pre_claim_guard: Callable[[], None] | None = None,
) -> tuple[
    CegarPolicy,
    str | None,
    str | None,
    DVModelingResult | None,
    DVModelingRequest,
    RunStateResp,
    int,
]:
    """Validate Step 6 Hold state + open wave, claim lease, and prep Hold resume request."""
    check_run_preflight_not_cancelled()
    project_service.get_project_view(project_id)
    prior_state = reconcile_orphaned_step6_state(
        project_service,
        runtime_store,
        project_id,
        require_step6_run(runtime_store, project_id, run_id),
    )
    if prior_state.status not in ("HOLD_CHECKPOINTED", "UNCERTIFIED_DRAFT"):
        raise OpenDVError(
            f"Run '{run_id}' cannot accept Hold decisions in status '{prior_state.status}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            run_id=run_id,
        )
    eff_wave_id = require_open_wave_for_interactive(project_service, project_id, wave_id)
    ckpt_store = ServiceRunCheckpointStore(
        runtime_store, project_id, project_service=project_service
    )
    ckpt = ckpt_store.load_checkpoint(run_id)
    prior_res = load_cegar_result(runtime_store, project_id, run_id)
    require_prior_run_wave_mutable(
        project_service,
        project_id,
        run_id,
        prior_res,
        requested_wave_id=wave_id,
    )
    if horizon_req is None and not revert:
        if ckpt is None:
            if prior_state.status == "HOLD_CHECKPOINTED":
                raise OpenDVError(
                    f"Run '{run_id}' has no active checkpoint for Hold answers.",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                    run_id=run_id,
                )
        elif ckpt.phase in ("S6-02", "S6-05"):
            valid_qids = {q.question_id for q in ckpt.pending_questions}
            unknown_qids = [
                qid
                for qid in req.answers
                if qid not in ("action", "__action__") and qid not in valid_qids
            ]
            if unknown_qids:
                raise OpenDVError(
                    f"Unknown hold question_id(s) for run '{run_id}': "
                    f"{', '.join(sorted(unknown_qids))}.",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                    run_id=run_id,
                )
    view = project_service.get_project_view(project_id)
    eff_policy: CegarPolicy = prior_state.policy or view.settings_snapshot.cegar_policy
    harness = resolve_harness(
        view.settings_snapshot,
        secret_store,
        injected_harness=injected_harness,
        readiness_service=readiness_service,
    )
    secondary_harness = (
        None
        if eff_policy == "symbolic_only"
        else resolve_secondary_critic_harness(
            view.settings_snapshot,
            secret_store,
            injected_harness=injected_harness,
            readiness_service=readiness_service,
        )
    )
    ont_rev_id, target_wave_id, modeling_req = prepare_resume_cegar_request(
        project_service,
        runtime_store,
        workspace_root,
        project_id=project_id,
        run_id=run_id,
        policy=eff_policy,
        harness=harness,
        prior_res=prior_res,
        secondary_critic_harness=secondary_harness,
        ckpt_store=ckpt_store,
        checkpoint=ckpt,
        hold_answers=req,
        secret_store=secret_store,
        trusted_workspaces=ws_settings.trusted_workspaces,
        model_overrides=dict(view.settings_snapshot.model_overrides) or None,
        revert_to_pre_steer=revert,
        prior_state=prior_state,
        parsing_service=parsing_service,
        wave_id=eff_wave_id,
    )
    running_state = prior_state.model_copy(update={"status": "RUNNING", "phase": "resuming"})
    check_run_preflight_not_cancelled()
    lease = acquire_project_job_lease(
        project_service,
        project_id,
        run_id,
        ttl_seconds=compute_job_lease_ttl(
            prior_state.effective_max_turns,
            prior_state.effective_timeout_seconds,
        ),
        harness_provider=view.settings_snapshot.harness_provider,
        step="step6",
        pre_claim_guard=pre_claim_guard,
    )
    bind_checkpoint_lease_epoch(modeling_req, lease.lease_epoch)
    try:
        check_run_preflight_not_cancelled()
        if not revert and horizon_req is None:
            recorded = record_decisions_from_hold_answers(
                project_service,
                project_id,
                run_id=run_id,
                wave_id=target_wave_id,
                checkpoint=ckpt,
                hold_answers=req,
                revert=revert,
                holder_run_id=run_id,
                expected_lease_epoch=lease.lease_epoch,
            )
            if recorded:
                refreshed = load_effective_active_decisions(
                    project_service, project_id, wave_id=target_wave_id
                )
                modeling_req = modeling_req.model_copy(
                    update={"active_modeling_decisions": refreshed}
                )
        record_run_state(runtime_store, project_id, running_state)
        if horizon_req is not None and not revert:
            saved = save_horizon_assumption_revision(
                project_service,
                project_id,
                horizon_req,
                wave_id=target_wave_id,
                holder_run_id=run_id,
                expected_lease_epoch=lease.lease_epoch,
            )
            modeling_req = modeling_req.model_copy(
                update={"horizon_assumptions": [*modeling_req.horizon_assumptions, saved]}
            )
    except Exception:
        with contextlib.suppress(OpenDVError):
            release_project_job_lease(project_service, project_id, run_id)
        raise
    return (
        eff_policy,
        ont_rev_id,
        target_wave_id,
        prior_res,
        modeling_req,
        running_state,
        lease.lease_epoch,
    )


__all__ = [
    "bind_checkpoint_lease_epoch",
    "carry_prior_proposals",
    "complete_vault_lease_and_state",
    "prepare_build_turn_and_lease",
    "prepare_horizon_and_lease",
    "prepare_resume_and_lease",
    "reconcile_orphaned_step6_state",
    "require_open_wave_for_interactive",
    "require_prior_run_wave_mutable",
    "require_step6_run",
    "resolve_post_modeling_fence",
]

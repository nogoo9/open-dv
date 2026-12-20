"""Vault run execution, control, and horizon steering helpers split from `vault_svc.py` (D16)."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from opendv.agents import AgentHarnessPort
from opendv.modeling import DVModelingRequest, DVModelingResult, model_vault, run_v8_horizon_review
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.policy import CegarPolicy
from opendv.models.project import WorkspaceSettings
from opendv.models.wire_dtos_discovery import HoldAnswersReq, RunControlReq, RunStateResp
from opendv.models.wire_dtos_vault import HorizonActionReq, VaultBuildReq
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service.parsing_svc import ParsingService
from opendv.service.readiness import HarnessReadinessService
from opendv.service.secrets import KeyringSecretStore
from opendv.service.workflows._discovery_wave_ops import resolve_wave_record
from opendv.service.workflows._run_adapters import (
    await_cancellable_preflight,
    defer_run_preflight,
    enqueue_control_signal,
    load_latest_run_state,
    record_run_state,
    release_lease_and_mark_run_failed,
    release_project_job_lease,
    signal_run_preflight_ready,
    stage1_lease_guard,
)
from opendv.service.workflows._vault_helpers import load_cegar_result, persist_cegar_result
from opendv.service.workflows._vault_run import (
    carry_prior_proposals,
    complete_vault_lease_and_state,
    prepare_build_turn_and_lease,
    prepare_horizon_and_lease,
    prepare_resume_and_lease,
    require_open_wave_for_interactive,
    require_prior_run_wave_mutable,
    require_step6_run,
    resolve_post_modeling_fence,
)


async def execute_and_finalize_vault(
    project: ProjectService,
    runtime: RuntimeCoordinationStore,
    *,
    project_id: str,
    run_id: str,
    policy: CegarPolicy,
    ontology_rev_id: str | None,
    target_wave_id: str | None,
    modeling_req: DVModelingRequest,
    running_state: RunStateResp,
    lease_epoch: int,
    run_fn: Callable[[], Awaitable[DVModelingResult]],
    req_seal: bool = False,
) -> RunStateResp:
    """Execute a modeling run, persist CEGAR outputs, release lease, and flush events."""
    lease_released = False
    try:
        signal_run_preflight_ready()
        result = await run_fn()
        eff_holder, eff_epoch, lease_released = resolve_post_modeling_fence(
            modeling_req, run_id, lease_epoch
        )
        final_state = await asyncio.to_thread(
            persist_cegar_result,
            project,
            runtime,
            project_id=project_id,
            run_id=run_id,
            policy=policy,
            ontology_rev_id=ontology_rev_id,
            target_wave_id=target_wave_id,
            result=result,
            holder_run_id=eff_holder,
            expected_lease_epoch=eff_epoch,
            defer_terminal_state=True,
        )
        final_state, lease_released = await asyncio.to_thread(
            complete_vault_lease_and_state,
            project,
            runtime,
            project_id=project_id,
            run_id=run_id,
            target_wave_id=target_wave_id,
            modeling_req=modeling_req,
            final_state=final_state,
            eff_epoch=eff_epoch,
            lease_released=lease_released,
            will_seal=bool(req_seal and result.status == "CERTIFIED"),
        )
        return final_state
    except Exception as exc:
        lease_released = release_lease_and_mark_run_failed(
            project, runtime, project_id, running_state, exc, lease_released=lease_released
        )
        raise
    finally:
        if not lease_released:
            with contextlib.suppress(OpenDVError):
                release_project_job_lease(project, project_id, run_id)


async def build_vault_op(
    project: ProjectService,
    runtime: RuntimeCoordinationStore,
    secrets: KeyringSecretStore,
    workspace_root: Path,
    ws_settings: WorkspaceSettings,
    *,
    project_id: str,
    req: VaultBuildReq,
    run_id: str | None = None,
    wave_id: str | None = None,
    seal: bool | None = None,
    injected_harness: AgentHarnessPort | None = None,
    readiness_service: HarnessReadinessService | None = None,
    parsing_service: ParsingService | None = None,
    stage1_queue: Any = None,
) -> RunStateResp:
    """Validate preflight, acquire lease, and run Step 6 CEGAR synthesis."""
    req_wave_id = wave_id if wave_id is not None else getattr(req, "wave_id", None)
    req_seal = bool(seal if seal is not None else getattr(req, "seal", False))
    view_pre = project.get_project_view(project_id)
    effective_policy: CegarPolicy = req.policy or view_pre.settings_snapshot.cegar_policy
    if req_seal and effective_policy in ("fast", "symbolic_only"):
        raise OpenDVError(
            f"Cannot seal wave with policy '{effective_policy}'; "
            "requires 'balanced' or 'strict'.",
            error_code=ErrorCode.VERIFICATION_GATE_FAILED,
            context={"policy": effective_policy, "reason": "seal_requires_certified_policy"},
        )
    if req_wave_id is not None:
        req_wave = resolve_wave_record(view_pre, req_wave_id)
        if req_wave is not None and req_wave.status == "SEALED":
            raise OpenDVError(
                f"Wave '{req_wave_id}' is SEALED and immutable.",
                error_code=ErrorCode.WAVE_SEALED,
                context={"wave_id": req_wave_id},
            )
    eff_run_id = run_id or f"run6-{uuid.uuid4().hex[:10]}"
    defer_run_preflight()
    view, target_wave_id, modeling_req, running, lease_epoch = await await_cancellable_preflight(
        asyncio.to_thread(
            prepare_build_turn_and_lease,
            project, runtime, secrets, workspace_root, ws_settings,
            project_id=project_id, req=req, eff_run_id=eff_run_id,
            effective_policy=effective_policy, req_wave_id=req_wave_id,
            injected_harness=injected_harness,
            readiness_service=readiness_service, parsing_service=parsing_service,
            pre_claim_guard=stage1_lease_guard(stage1_queue, project_id),
        ),
        project_service=project, runtime_store=runtime,
        project_id=project_id, run_id=eff_run_id,
    )
    return await execute_and_finalize_vault(
        project, runtime,
        project_id=project_id, run_id=eff_run_id, policy=effective_policy,
        ontology_rev_id=view.active_ontology_rev_id, target_wave_id=target_wave_id,
        modeling_req=modeling_req, running_state=running, lease_epoch=lease_epoch,
        run_fn=lambda: model_vault(modeling_req), req_seal=req_seal,
    )


async def run_horizon_upgrade_op(
    project: ProjectService,
    runtime: RuntimeCoordinationStore,
    secrets: KeyringSecretStore,
    workspace_root: Path,
    ws_settings: WorkspaceSettings,
    *,
    project_id: str,
    run_id: str,
    prior_res: DVModelingResult,
    horizon_req: HorizonActionReq | None = None,
    wave_id: str | None = None,
    injected_harness: AgentHarnessPort | None = None,
    readiness_service: HarnessReadinessService | None = None,
    parsing_service: ParsingService | None = None,
    stage1_queue: Any = None,
) -> RunStateResp:
    """Run an in-place V8 Horizon review upgrade on a completed run."""
    defer_run_preflight()
    ont_rev_id, target_wave_id, modeling_req, running_state, lease_epoch = (
        await await_cancellable_preflight(
            asyncio.to_thread(
                prepare_horizon_and_lease,
                project, runtime, secrets, workspace_root, ws_settings,
                project_id=project_id, run_id=run_id, prior_res=prior_res,
                horizon_req=horizon_req, wave_id=wave_id,
                injected_harness=injected_harness,
                readiness_service=readiness_service, parsing_service=parsing_service,
                pre_claim_guard=stage1_lease_guard(stage1_queue, project_id),
            ),
            project_service=project, runtime_store=runtime,
            project_id=project_id, run_id=run_id,
        )
    )

    async def _run_upgrade() -> DVModelingResult:
        return carry_prior_proposals(
            prior_res, await run_v8_horizon_review(modeling_req, prior_res)
        )

    return await execute_and_finalize_vault(
        project, runtime,
        project_id=project_id, run_id=run_id, policy=prior_res.policy,
        ontology_rev_id=ont_rev_id, target_wave_id=target_wave_id,
        modeling_req=modeling_req, running_state=running_state,
        lease_epoch=lease_epoch, run_fn=_run_upgrade,
    )


async def send_vault_control_op(
    project: ProjectService,
    runtime: RuntimeCoordinationStore,
    secrets: KeyringSecretStore,
    workspace_root: Path,
    ws_settings: WorkspaceSettings,
    *,
    project_id: str,
    run_id: str,
    req: RunControlReq,
    wave_id: str | None = None,
    injected_harness: AgentHarnessPort | None = None,
    readiness_service: HarnessReadinessService | None = None,
    parsing_service: ParsingService | None = None,
    stage1_queue: Any = None,
) -> RunStateResp:
    """Persist a control signal or trigger an in-place V8 Horizon upgrade."""
    req_wave_id = wave_id if wave_id is not None else getattr(req, "wave_id", None)
    if req.action == "horizon-review":
        await asyncio.to_thread(require_open_wave_for_interactive, project, project_id, req_wave_id)
        await asyncio.to_thread(require_step6_run, runtime, project_id, run_id)
        prior_res_ctrl = await asyncio.to_thread(load_cegar_result, runtime, project_id, run_id)
        await asyncio.to_thread(
            require_prior_run_wave_mutable, project, project_id, run_id, prior_res_ctrl,
            requested_wave_id=req_wave_id,
        )
    else:
        await asyncio.to_thread(require_step6_run, runtime, project_id, run_id)
    sig = await asyncio.to_thread(
        enqueue_control_signal, runtime, project_id, run_id, req, project_service=project
    )
    state = await asyncio.to_thread(load_latest_run_state, runtime, project_id, run_id)
    if req.action == "horizon-review" and state.status == "COMPLETED":
        prior_res = await asyncio.to_thread(load_cegar_result, runtime, project_id, run_id)
        if prior_res is not None and prior_res.status in ("CERTIFIED_FAST", "CERTIFIED"):
            return await run_horizon_upgrade_op(
                project, runtime, secrets, workspace_root, ws_settings,
                project_id=project_id, run_id=run_id, prior_res=prior_res, wave_id=req_wave_id,
                injected_harness=injected_harness, readiness_service=readiness_service,
                parsing_service=parsing_service, stage1_queue=stage1_queue,
            )
    if req.action == "pause" and state.status == "RUNNING":
        updated = state.model_copy(
            update={"status": "HOLD_REQUESTED", "phase": f"hold_requested:{sig.signal_id}"}
        )
        await asyncio.to_thread(record_run_state, runtime, project_id, updated)
        return await asyncio.to_thread(load_latest_run_state, runtime, project_id, run_id)
    return state


async def submit_vault_decisions_op(
    project: ProjectService,
    runtime: RuntimeCoordinationStore,
    secrets: KeyringSecretStore,
    workspace_root: Path,
    ws_settings: WorkspaceSettings,
    *,
    project_id: str,
    run_id: str,
    req: HoldAnswersReq,
    horizon_req: HorizonActionReq | None = None,
    revert: bool = False,
    wave_id: str | None = None,
    injected_harness: AgentHarnessPort | None = None,
    readiness_service: HarnessReadinessService | None = None,
    parsing_service: ParsingService | None = None,
    stage1_queue: Any = None,
) -> RunStateResp:
    """Resume a HOLD_CHECKPOINTED Step 6 CEGAR run on the open wave."""
    req_wave_id = wave_id if wave_id is not None else getattr(req, "wave_id", None)
    defer_run_preflight()
    (
        eff_policy, ont_rev_id, target_wave_id, prior_res,
        modeling_req, running_state, lease_epoch,
    ) = await await_cancellable_preflight(
        asyncio.to_thread(
            prepare_resume_and_lease,
            project, runtime, secrets, workspace_root, ws_settings,
            project_id=project_id, run_id=run_id, req=req,
            horizon_req=horizon_req, revert=revert, wave_id=req_wave_id,
            injected_harness=injected_harness,
            readiness_service=readiness_service, parsing_service=parsing_service,
            pre_claim_guard=stage1_lease_guard(stage1_queue, project_id),
        ),
        project_service=project, runtime_store=runtime,
        project_id=project_id, run_id=run_id,
    )

    async def _run_resume() -> DVModelingResult:
        return carry_prior_proposals(prior_res, await model_vault(modeling_req))

    return await execute_and_finalize_vault(
        project, runtime,
        project_id=project_id, run_id=run_id, policy=eff_policy,
        ontology_rev_id=ont_rev_id, target_wave_id=target_wave_id,
        modeling_req=modeling_req, running_state=running_state,
        lease_epoch=lease_epoch, run_fn=_run_resume,
    )


__all__ = [
    "build_vault_op",
    "execute_and_finalize_vault",
    "run_horizon_upgrade_op",
    "send_vault_control_op",
    "submit_vault_decisions_op",
]

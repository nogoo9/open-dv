"""Step 6 CEGAR synthesis, Horizon review, Steward holds/waivers, and Guided UX facade."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from opendv.agents import AgentHarnessPort
from opendv.modeling import DVModelingRequest, DVModelingResult, model_vault, run_v8_horizon_review
from opendv.models.diagnostics import AntiPatternJustification
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.policy import CegarPolicy
from opendv.models.project import WorkspaceSettings
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.wire_dtos_discovery import HoldAnswersReq, RunControlReq, RunStateResp
from opendv.models.wire_dtos_vault import (
    AttemptSnapshotSpec,
    GuidedRunView,
    HorizonActionReq,
    VaultBuildReq,
    VaultRunPreviewResp,
    VaultStatusResp,
    VaultVerifyResp,
    WaiverSubmitReq,
)
from opendv.models.wire_dtos_visibility import VaultZoneId
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service.guided_translator import GuidedUxTranslator
from opendv.service.parsing_svc import ParsingService
from opendv.service.readiness import HarnessReadinessService
from opendv.service.secrets import KeyringSecretStore
from opendv.service.settings_store import SettingsStore
from opendv.service.workflows._discovery_wave_ops import resolve_wave_record
from opendv.service.workflows._run_adapters import (
    await_cancellable_preflight,
    defer_run_preflight,
    enqueue_control_signal,
    list_run_attempts,
    load_latest_run_state,
    record_run_state,
    release_lease_and_mark_run_failed,
    release_project_job_lease,
    signal_run_preflight_ready,
    stage1_lease_guard,
)
from opendv.service.workflows._vault_helpers import (
    build_vault_guided_view,
    build_vault_status,
    load_cegar_result,
    persist_cegar_result,
)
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
from opendv.service.workflows._vault_views import build_vault_run_preview
from opendv.service.workflows._vault_waivers import (
    apply_vault_waivers_op,
    get_vault_ir_for_wave,
    submit_vault_waiver_op,
    verify_vault_for_wave,
)

if TYPE_CHECKING:
    from opendv.service.workflows._stage1_queue import Stage1JobManager


class VaultService:
    """Step 6 Vault CEGAR synthesis, Horizon review, waivers, verification, and Guided UX."""

    def __init__(
        self,
        *,
        project_service: ProjectService,
        runtime_store: RuntimeCoordinationStore,
        secret_store: KeyringSecretStore,
        workspace_root: Path,
        injected_harness: AgentHarnessPort | None = None,
        settings_store: SettingsStore | None = None,
        readiness_service: HarnessReadinessService | None = None,
        parsing_service: ParsingService | None = None,
        stage1_queue: Stage1JobManager | None = None,
    ) -> None:
        self._project = project_service
        self._runtime = runtime_store
        self._secrets = secret_store
        self._workspace_root = workspace_root
        self._injected_harness = injected_harness
        self._settings = settings_store
        self._readiness_service = readiness_service
        self._parsing = parsing_service
        self._stage1_queue = stage1_queue
        self._translator = GuidedUxTranslator()

    def _load_ws_settings(self) -> WorkspaceSettings:
        return self._settings.load_settings() if self._settings is not None else WorkspaceSettings()

    async def _execute_and_finalize_vault(
        self,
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
        lease_released = False
        try:
            signal_run_preflight_ready()
            result = await run_fn()
            eff_holder, eff_epoch, lease_released = resolve_post_modeling_fence(
                modeling_req, run_id, lease_epoch
            )
            final_state = await asyncio.to_thread(
                persist_cegar_result,
                self._project,
                self._runtime,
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
                self._project,
                self._runtime,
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
                self._project, self._runtime, project_id,
                running_state, exc, lease_released=lease_released,
            )
            raise
        finally:
            if not lease_released:
                with contextlib.suppress(OpenDVError):
                    release_project_job_lease(self._project, project_id, run_id)

    async def build_vault(
        self,
        project_id: str,
        req: VaultBuildReq,
        *,
        run_id: str | None = None,
        wave_id: str | None = None,
        seal: bool | None = None,
    ) -> RunStateResp:
        """Execute a Step 6 CEGAR synthesis run, optionally auto-opening Wave N+1 or sealing."""
        req_wave_id = wave_id if wave_id is not None else getattr(req, "wave_id", None)
        req_seal = bool(seal if seal is not None else getattr(req, "seal", False))

        # Synchronous preflight BEFORE any await / lease claim (202 task launch safety)
        view_pre = self._project.get_project_view(project_id)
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
        (
            view,
            target_wave_id,
            modeling_req,
            running,
            lease_epoch,
        ) = await await_cancellable_preflight(
            asyncio.to_thread(
                prepare_build_turn_and_lease,
                self._project,
                self._runtime,
                self._secrets,
                self._workspace_root,
                self._load_ws_settings(),
                project_id=project_id,
                req=req,
                eff_run_id=eff_run_id,
                effective_policy=effective_policy,
                req_wave_id=req_wave_id,
                injected_harness=self._injected_harness,
                readiness_service=self._readiness_service,
                parsing_service=self._parsing,
                pre_claim_guard=stage1_lease_guard(self._stage1_queue, project_id),
            ),
            project_service=self._project,
            runtime_store=self._runtime,
            project_id=project_id,
            run_id=eff_run_id,
        )
        return await self._execute_and_finalize_vault(
            project_id=project_id,
            run_id=eff_run_id,
            policy=effective_policy,
            ontology_rev_id=view.active_ontology_rev_id,
            target_wave_id=target_wave_id,
            modeling_req=modeling_req,
            running_state=running,
            lease_epoch=lease_epoch,
            run_fn=lambda: model_vault(modeling_req),
            req_seal=req_seal,
        )

    def get_vault_run(self, project_id: str, run_id: str) -> RunStateResp:
        """Return latest RunStateResp for a Step 6 Vault run."""
        self._project.get_project_view(project_id)
        return require_step6_run(self._runtime, project_id, run_id)

    def get_vault_status(
        self,
        project_id: str,
        *,
        run_id: str | None = None,
        holds_only: bool = False,
    ) -> VaultStatusResp:
        """Return project vault status, wave pointers, open holds, and waivers."""
        return build_vault_status(
            self._project,
            self._runtime,
            project_id,
            run_id=run_id,
            holds_only=holds_only,
        )

    def list_vault_attempts(self, project_id: str, run_id: str) -> list[AttemptSnapshotSpec]:
        """List recorded CEGAR AttemptSnapshotSpec records for run_id."""
        self._project.get_project_view(project_id)
        require_step6_run(self._runtime, project_id, run_id)
        return list_run_attempts(self._runtime, project_id, run_id)

    async def send_vault_control(
        self,
        project_id: str,
        run_id: str,
        req: RunControlReq,
        *,
        wave_id: str | None = None,
    ) -> RunStateResp:
        """Send a Step 6 control signal or run in-place V8 Horizon review on CERTIFIED_FAST."""
        req_wave_id = wave_id if wave_id is not None else getattr(req, "wave_id", None)
        if req.action == "horizon-review":
            await asyncio.to_thread(
                require_open_wave_for_interactive, self._project, project_id, req_wave_id
            )
            await asyncio.to_thread(require_step6_run, self._runtime, project_id, run_id)
            prior_res_ctrl = await asyncio.to_thread(
                load_cegar_result, self._runtime, project_id, run_id
            )
            await asyncio.to_thread(
                require_prior_run_wave_mutable,
                self._project,
                project_id,
                run_id,
                prior_res_ctrl,
                requested_wave_id=req_wave_id,
            )
        else:
            await asyncio.to_thread(require_step6_run, self._runtime, project_id, run_id)
        sig = await asyncio.to_thread(
            enqueue_control_signal,
            self._runtime,
            project_id,
            run_id,
            req,
            project_service=self._project,
        )
        state = await asyncio.to_thread(load_latest_run_state, self._runtime, project_id, run_id)
        if req.action == "horizon-review" and state.status == "COMPLETED":
            prior_res = await asyncio.to_thread(
                load_cegar_result, self._runtime, project_id, run_id
            )
            if prior_res is not None and prior_res.status in ("CERTIFIED_FAST", "CERTIFIED"):
                return await self._run_horizon_upgrade(
                    project_id, run_id, prior_res, wave_id=req_wave_id
                )
        if req.action == "pause" and state.status == "RUNNING":
            updated = state.model_copy(
                update={"status": "HOLD_REQUESTED", "phase": f"hold_requested:{sig.signal_id}"}
            )
            await asyncio.to_thread(record_run_state, self._runtime, project_id, updated)
            return await asyncio.to_thread(
                load_latest_run_state, self._runtime, project_id, run_id
            )
        return state

    async def _run_horizon_upgrade(
        self,
        project_id: str,
        run_id: str,
        prior_res: DVModelingResult,
        *,
        horizon_req: HorizonActionReq | None = None,
        wave_id: str | None = None,
    ) -> RunStateResp:
        defer_run_preflight()
        (
            ont_rev_id,
            target_wave_id,
            modeling_req,
            running_state,
            lease_epoch,
        ) = await await_cancellable_preflight(
            asyncio.to_thread(
                prepare_horizon_and_lease,
                self._project,
                self._runtime,
                self._secrets,
                self._workspace_root,
                self._load_ws_settings(),
                project_id=project_id,
                run_id=run_id,
                prior_res=prior_res,
                horizon_req=horizon_req,
                wave_id=wave_id,
                injected_harness=self._injected_harness,
                readiness_service=self._readiness_service,
                parsing_service=self._parsing,
                pre_claim_guard=stage1_lease_guard(self._stage1_queue, project_id),
            ),
            project_service=self._project,
            runtime_store=self._runtime,
            project_id=project_id,
            run_id=run_id,
        )
        async def _run_upgrade() -> DVModelingResult:
            return carry_prior_proposals(
                prior_res, await run_v8_horizon_review(modeling_req, prior_res)
            )

        return await self._execute_and_finalize_vault(
            project_id=project_id,
            run_id=run_id,
            policy=prior_res.policy,
            ontology_rev_id=ont_rev_id,
            target_wave_id=target_wave_id,
            modeling_req=modeling_req,
            running_state=running_state,
            lease_epoch=lease_epoch,
            run_fn=_run_upgrade,
        )

    async def submit_vault_decisions(
        self,
        project_id: str,
        run_id: str,
        req: HoldAnswersReq,
        *,
        horizon_req: HorizonActionReq | None = None,
        revert: bool = False,
        wave_id: str | None = None,
    ) -> RunStateResp:
        """Resume a HOLD_CHECKPOINTED Step 6 CEGAR run on the open wave."""
        req_wave_id = wave_id if wave_id is not None else getattr(req, "wave_id", None)
        defer_run_preflight()
        (
            eff_policy,
            ont_rev_id,
            target_wave_id,
            prior_res,
            modeling_req,
            running_state,
            lease_epoch,
        ) = await await_cancellable_preflight(
            asyncio.to_thread(
                prepare_resume_and_lease,
                self._project,
                self._runtime,
                self._secrets,
                self._workspace_root,
                self._load_ws_settings(),
                project_id=project_id,
                run_id=run_id,
                req=req,
                horizon_req=horizon_req,
                revert=revert,
                wave_id=req_wave_id,
                injected_harness=self._injected_harness,
                readiness_service=self._readiness_service,
                parsing_service=self._parsing,
                pre_claim_guard=stage1_lease_guard(self._stage1_queue, project_id),
            ),
            project_service=self._project,
            runtime_store=self._runtime,
            project_id=project_id,
            run_id=run_id,
        )
        async def _run_resume() -> DVModelingResult:
            return carry_prior_proposals(prior_res, await model_vault(modeling_req))

        return await self._execute_and_finalize_vault(
            project_id=project_id,
            run_id=run_id,
            policy=eff_policy,
            ontology_rev_id=ont_rev_id,
            target_wave_id=target_wave_id,
            modeling_req=modeling_req,
            running_state=running_state,
            lease_epoch=lease_epoch,
            run_fn=_run_resume,
        )

    async def submit_horizon_steering(
        self,
        project_id: str,
        run_id: str,
        req: HorizonActionReq,
        *,
        wave_id: str | None = None,
    ) -> RunStateResp:
        """Apply Steward Accept, Steer, or Revert response on the open wave."""
        req_wave_id = wave_id if wave_id is not None else getattr(req, "wave_id", None)
        defer_run_preflight()
        prior_state = await await_cancellable_preflight(
            asyncio.to_thread(self.get_vault_run, project_id, run_id)
        )
        if prior_state.status not in ("HOLD_CHECKPOINTED", "UNCERTIFIED_DRAFT", "COMPLETED"):
            raise OpenDVError(
                f"Run '{run_id}' cannot accept Hold decisions in status '{prior_state.status}'.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                run_id=run_id,
            )
        await await_cancellable_preflight(
            asyncio.to_thread(
                require_open_wave_for_interactive, self._project, project_id, req_wave_id
            )
        )
        prior_res = await await_cancellable_preflight(
            asyncio.to_thread(load_cegar_result, self._runtime, project_id, run_id)
        )
        await await_cancellable_preflight(
            asyncio.to_thread(
                require_prior_run_wave_mutable,
                self._project,
                project_id,
                run_id,
                prior_res,
                requested_wave_id=req_wave_id,
            )
        )
        if prior_state.status == "COMPLETED":
            if prior_res is None:
                raise OpenDVError(
                    f"Run '{run_id}' has no CEGAR result for Horizon upgrade.",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                    run_id=run_id,
                )
            if prior_res.status not in ("CERTIFIED_FAST", "CERTIFIED"):
                raise OpenDVError(
                    f"Run '{run_id}' cannot run Horizon upgrade from '{prior_res.status}'.",
                    error_code=ErrorCode.VERIFICATION_GATE_FAILED,
                    run_id=run_id,
                )
            if req.action == "revert":
                raise OpenDVError(
                    f"Run '{run_id}' cannot revert from COMPLETED without an active Hold.",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                    run_id=run_id,
                )
            return await self._run_horizon_upgrade(
                project_id, run_id, prior_res, horizon_req=req, wave_id=req_wave_id
            )
        if req.action == "revert":
            return await self.submit_vault_decisions(
                project_id,
                run_id,
                HoldAnswersReq(answers={"__action__": "revert", **req.answers}),
                revert=True,
                wave_id=req_wave_id,
            )
        answers = {"hq-v8-low-score": req.action, **req.answers}
        return await self.submit_vault_decisions(
            project_id,
            run_id,
            HoldAnswersReq(answers=answers),
            horizon_req=req,
            wave_id=req_wave_id,
        )

    def get_vault_ir(self, project_id: str, *, wave_id: str | None = None) -> CertifiedVaultIR:
        """Return the active or wave-scoped CertifiedVaultIR (including stale open-wave IR)."""
        return get_vault_ir_for_wave(self._project, project_id, wave_id=wave_id)

    def verify_vault(self, project_id: str, *, wave_id: str | None = None) -> VaultVerifyResp:
        """Execute deterministic V1-V6 + V6b verification, gating stale open-wave IR."""
        return verify_vault_for_wave(
            self._project,
            self._runtime,
            self._workspace_root,
            project_id,
            wave_id=wave_id,
            secret_store=self._secrets,
            parsing_service=self._parsing,
        )

    def submit_vault_waiver(
        self,
        project_id: str,
        req: WaiverSubmitReq,
        *,
        wave_id: str | None = None,
    ) -> AntiPatternJustification:
        """Server-stamp a single WAIV-<sha8> waiver on the open wave."""
        req_wave_id = wave_id if wave_id is not None else getattr(req, "wave_id", None)
        return submit_vault_waiver_op(self._project, project_id, req, wave_id=req_wave_id)

    def apply_vault_waivers(
        self,
        project_id: str,
        waivers: Sequence[WaiverSubmitReq],
        *,
        wave_id: str | None = None,
    ) -> VaultVerifyResp:
        """Server-stamp WAIV-<sha8> waivers onto open wave CertifiedVaultIR and re-verify."""
        return apply_vault_waivers_op(
            self._project,
            self._runtime,
            self._workspace_root,
            project_id,
            waivers,
            wave_id=wave_id,
            secret_store=self._secrets,
            parsing_service=self._parsing,
        )

    def get_guided_view(self, project_id: str, run_id: str | None = None) -> GuidedRunView:
        """Project the latest Step 4/6 state into plain-English GuidedRunView."""
        return build_vault_guided_view(
            self._project, self._runtime, self._translator, project_id, run_id=run_id
        )

    def get_vault_run_preview(
        self,
        project_id: str,
        run_id: str,
        *,
        zone: VaultZoneId | str | None = None,
        q: str | None = None,
        limit: int = 50,
        offset: int = 0,
        focus_entity: str | None = None,
    ) -> VaultRunPreviewResp:
        """Project volatile post-L1 draft preview for an active or paused Step 6 run."""
        return build_vault_run_preview(
            self._project,
            self._runtime,
            project_id,
            run_id,
            zone=zone,
            q=q,
            limit=limit,
            offset=offset,
            focus_entity=focus_entity,
        )

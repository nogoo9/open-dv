"""Step 6 CEGAR synthesis, Horizon review, Steward holds/waivers, and Guided UX facade."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from opendv.agents import AgentHarnessPort
from opendv.modeling import DVModelingResult
from opendv.models import modeling_decisions as _md
from opendv.models.diagnostics import AntiPatternJustification
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.project import WorkspaceSettings
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.wire_dtos_discovery import HoldAnswersReq, RunControlReq, RunStateResp
from opendv.models.wire_dtos_vault import (
    AttemptSnapshotSpec,
    ExplainScopeResp,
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
from opendv.service.workflows import _vault_decisions as _vd
from opendv.service.workflows._conformance_mount_svc import compute_explain_run_scope
from opendv.service.workflows._run_adapters import (
    await_cancellable_preflight,
    defer_run_preflight,
    list_run_attempts,
)
from opendv.service.workflows._vault_helpers import (
    build_vault_guided_view,
    build_vault_status,
    load_cegar_result,
)
from opendv.service.workflows._vault_run import (
    reconcile_orphaned_step6_state,
    require_open_wave_for_interactive,
    require_prior_run_wave_mutable,
    require_step6_run,
)
from opendv.service.workflows._vault_runtime import (
    build_vault_op,
    run_horizon_upgrade_op,
    send_vault_control_op,
    submit_vault_decisions_op,
)
from opendv.service.workflows._vault_views import build_vault_run_preview
from opendv.service.workflows._vault_waivers import (
    apply_vault_waivers_op,
    get_vault_ir_for_wave,
    submit_vault_waiver_op,
    verify_vault_for_wave,
)
from opendv.service.workflows._visibility_freshness import enforce_max_inline_bytes
from opendv.verifier._v25_conf_rules import raise_for_conformance_diagnostics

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

    async def build_vault(
        self,
        project_id: str,
        req: VaultBuildReq,
        *,
        run_id: str | None = None,
        wave_id: str | None = None,
        seal: bool | None = None,
        full_rebuild: bool | None = None,
    ) -> RunStateResp:
        """Execute a Step 6 CEGAR synthesis run, optionally auto-opening Wave N+1 or sealing."""
        eff_req = (
            req.model_copy(update={"full_rebuild": full_rebuild})
            if full_rebuild is not None
            else req
        )
        return await build_vault_op(
            self._project, self._runtime, self._secrets,
            self._workspace_root, self._load_ws_settings(),
            project_id=project_id, req=eff_req, run_id=run_id, wave_id=wave_id, seal=seal,
            injected_harness=self._injected_harness,
            readiness_service=self._readiness_service,
            parsing_service=self._parsing, stage1_queue=self._stage1_queue,
        )

    def explain_run_scope(
        self,
        project_id: str,
        *,
        wave_id: str | None = None,
        full_rebuild: bool = False,
        registry_path: Path | str | None = None,
        is_remote_request: bool = False,
    ) -> ExplainScopeResp:
        """Compute dry-run dirty/clean scope, impacted clusters, Z3 invalidations, and budget."""
        return compute_explain_run_scope(
            self._project,
            self._runtime,
            self._workspace_root,
            project_id,
            wave_id=wave_id,
            full_rebuild=full_rebuild,
            registry_path=registry_path,
            is_remote_request=is_remote_request,
        )

    def get_vault_run(self, project_id: str, run_id: str) -> RunStateResp:
        """Return latest RunStateResp for a Step 6 Vault run."""
        self._project.get_project_view(project_id)
        state = require_step6_run(self._runtime, project_id, run_id)
        return reconcile_orphaned_step6_state(
            self._project, self._runtime, project_id, state
        )

    def get_vault_status(
        self, project_id: str, *, run_id: str | None = None, holds_only: bool = False
    ) -> VaultStatusResp:
        """Return project vault status, wave pointers, open holds, and waivers."""
        return build_vault_status(
            self._project, self._runtime, project_id, run_id=run_id, holds_only=holds_only
        )

    def list_vault_attempts(self, project_id: str, run_id: str) -> list[AttemptSnapshotSpec]:
        """List recorded CEGAR AttemptSnapshotSpec records for run_id."""
        self._project.get_project_view(project_id)
        require_step6_run(self._runtime, project_id, run_id)
        return list_run_attempts(self._runtime, project_id, run_id, project_service=self._project)

    async def send_vault_control(
        self,
        project_id: str,
        run_id: str,
        req: RunControlReq,
        *,
        wave_id: str | None = None,
    ) -> RunStateResp:
        """Send a Step 6 control signal or run in-place V8 Horizon review on CERTIFIED_FAST."""
        return await send_vault_control_op(
            self._project, self._runtime, self._secrets,
            self._workspace_root, self._load_ws_settings(),
            project_id=project_id, run_id=run_id, req=req, wave_id=wave_id,
            injected_harness=self._injected_harness,
            readiness_service=self._readiness_service,
            parsing_service=self._parsing, stage1_queue=self._stage1_queue,
        )

    async def _run_horizon_upgrade(
        self,
        project_id: str,
        run_id: str,
        prior_res: DVModelingResult,
        *,
        horizon_req: HorizonActionReq | None = None,
        wave_id: str | None = None,
    ) -> RunStateResp:
        return await run_horizon_upgrade_op(
            self._project, self._runtime, self._secrets,
            self._workspace_root, self._load_ws_settings(),
            project_id=project_id, run_id=run_id, prior_res=prior_res,
            horizon_req=horizon_req, wave_id=wave_id,
            injected_harness=self._injected_harness,
            readiness_service=self._readiness_service,
            parsing_service=self._parsing, stage1_queue=self._stage1_queue,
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
        return await submit_vault_decisions_op(
            self._project, self._runtime, self._secrets,
            self._workspace_root, self._load_ws_settings(),
            project_id=project_id, run_id=run_id, req=req,
            horizon_req=horizon_req, revert=revert, wave_id=wave_id,
            injected_harness=self._injected_harness,
            readiness_service=self._readiness_service,
            parsing_service=self._parsing, stage1_queue=self._stage1_queue,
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

    def get_vault_ir(
        self,
        project_id: str,
        *,
        wave_id: str | None = None,
        max_inline_bytes: int | None = None,
    ) -> CertifiedVaultIR:
        """Return the active or wave-scoped CertifiedVaultIR (including stale open-wave IR)."""
        ir = get_vault_ir_for_wave(self._project, project_id, wave_id=wave_id)
        enforce_max_inline_bytes(ir, max_inline_bytes)
        return ir

    def verify_vault(
        self,
        project_id: str,
        *,
        wave_id: str | None = None,
        include_contract_violations: bool = False,
    ) -> VaultVerifyResp:
        """Execute deterministic V1-V6 + V6b verification, gating stale open-wave IR."""
        resp = verify_vault_for_wave(
            self._project, self._runtime, self._workspace_root, project_id,
            wave_id=wave_id, secret_store=self._secrets, parsing_service=self._parsing,
        )
        raise_for_conformance_diagnostics(
            resp.diagnostics, include_contract_violations=include_contract_violations
        )
        return resp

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
        resp = apply_vault_waivers_op(
            self._project, self._runtime, self._workspace_root, project_id, waivers,
            wave_id=wave_id, secret_store=self._secrets, parsing_service=self._parsing,
        )
        raise_for_conformance_diagnostics(resp.diagnostics, include_contract_violations=False)
        return resp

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
        max_inline_bytes: int | None = None,
    ) -> VaultRunPreviewResp:
        """Project volatile post-L1 draft preview for an active or paused Step 6 run."""
        resp = build_vault_run_preview(
            self._project, self._runtime, project_id, run_id,
            zone=zone, q=q, limit=limit, offset=offset, focus_entity=focus_entity,
        )
        enforce_max_inline_bytes(resp, max_inline_bytes)
        return resp

    def list_modeling_decisions(
        self,
        project_id: str,
        *,
        status: _md.ModelingDecisionStatus | None = None,
        wave_id: str | None = None,
    ) -> _md.ModelingDecisionsListResp:
        return _vd.list_modeling_decisions(
            self._project, project_id, status=status, wave_id=wave_id
        )

    def create_modeling_decision(
        self, project_id: str, req: _md.ModelingDecisionCreateReq
    ) -> _md.ProjectModelingDecision:
        return _vd.create_modeling_decision(self._project, project_id, req)

    def patch_modeling_decision(
        self, project_id: str, decision_id: str, req: _md.ModelingDecisionPatchReq
    ) -> _md.ProjectModelingDecision:
        return _vd.patch_modeling_decision(self._project, project_id, decision_id, req)

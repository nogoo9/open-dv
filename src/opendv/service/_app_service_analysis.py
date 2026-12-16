"""Vault Lock-In Constraints, Model Quality Scoring, and Patch Simulation Mixin."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from opendv.models._project_staging import HorizonAssumptionSpec
from opendv.models.constraints import (
    ConstraintDomain,
    ConstraintKind,
    VaultConstraintsResp,
)
from opendv.models.diagnostics import ConstraintSeverity
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.scoring import (
    PatchCandidateInput,
    PatchSimulationReport,
    PillarId,
    PreSealBriefReq,
    PreSealBriefResp,
    VaultScoreResp,
)
from opendv.models.wire_dtos_vault import HorizonActionReq
from opendv.service.workflows._run_adapters import validate_project_id_or_error
from opendv.service.workflows._vault_revisions import save_horizon_assumption_revision
from opendv.service.workflows._vault_run import require_open_wave_for_interactive

if TYPE_CHECKING:
    from opendv.agents import AgentHarnessPort
    from opendv.project import ProjectService
    from opendv.project.spi import RuntimeCoordinationStore
    from opendv.service.readiness import HarnessReadinessService
    from opendv.service.secrets import KeyringSecretStore
    from opendv.service.settings_store import SettingsStore
    from opendv.service.vault_analysis_svc import VaultAnalysisService


class _AppServiceAnalysisMixin:
    """Managed Stage-3 constraints, quality scoring, and Bucket-A simulation methods."""

    project_service: ProjectService
    runtime_store: RuntimeCoordinationStore
    secret_store: KeyringSecretStore
    settings_store: SettingsStore
    injected_harness: AgentHarnessPort | None
    _readiness: HarnessReadinessService
    vault_analysis: VaultAnalysisService

    def get_vault_constraints(
        self,
        project_id: str,
        *,
        wave_id: str | None = None,
        kind: ConstraintKind | None = None,
        domain: ConstraintDomain | None = None,
        severity: ConstraintSeverity | None = None,
        entity: str | None = None,
        q: str | None = None,
        include_commitments: bool = True,
        limit: int = 50,
        offset: int = 0,
    ) -> VaultConstraintsResp:
        return self.vault_analysis.analyze_managed(
            self.project_service,
            self.runtime_store,
            project_id,
            wave_id=wave_id,
            kind=kind,
            domain=domain,
            severity=severity,
            entity=entity,
            q=q,
            include_commitments=include_commitments,
            limit=limit,
            offset=offset,
        )

    def get_vault_score(
        self,
        project_id: str,
        *,
        wave_id: str | None = None,
        pillar: PillarId | None = None,
        entity: str | None = None,
        ignore_waivers: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> VaultScoreResp:
        return self.vault_analysis.evaluate_managed(
            self.project_service,
            self.runtime_store,
            project_id,
            wave_id=wave_id,
            pillar=pillar,
            entity=entity,
            ignore_waivers=ignore_waivers,
            limit=limit,
            offset=offset,
        )

    def simulate_vault_patches(
        self,
        project_id: str,
        patches: Sequence[PatchCandidateInput],
        *,
        wave_id: str | None = None,
        waive_all_v6b: bool = False,
        timeout_seconds: float = 15.0,
    ) -> PatchSimulationReport:
        return self.vault_analysis.simulate_managed(
            self.project_service,
            self.runtime_store,
            project_id,
            patches,
            wave_id=wave_id,
            waive_all_v6b=waive_all_v6b,
            timeout_seconds=timeout_seconds,
        )

    async def simulate_vault_patches_async(
        self,
        project_id: str,
        patches: Sequence[PatchCandidateInput],
        *,
        wave_id: str | None = None,
        waive_all_v6b: bool = False,
        timeout_seconds: float = 15.0,
    ) -> PatchSimulationReport:
        return await self.vault_analysis.simulate_managed_async(
            self.project_service,
            self.runtime_store,
            project_id,
            patches,
            wave_id=wave_id,
            waive_all_v6b=waive_all_v6b,
            timeout_seconds=timeout_seconds,
        )

    async def generate_pre_seal_brief(
        self,
        project_id: str,
        req: PreSealBriefReq | None = None,
    ) -> PreSealBriefResp:
        """Generate or return cached opt-in Pre-Seal Executive Brief for a managed project."""
        return await self.vault_analysis.generate_pre_seal_brief_managed(
            self.project_service,
            self.runtime_store,
            self.secret_store,
            project_id,
            req,
            settings_store=self.settings_store,
            injected_harness=self.injected_harness,
            readiness_service=self._readiness,
        )

    def ratify_horizon_assumption(
        self,
        project_id: str,
        req: HorizonActionReq,
    ) -> HorizonAssumptionSpec:
        """Persist Steward acceptance of a V8 Horizon assumption with entity_names & brk_code."""
        if req.action != "accept":
            raise OpenDVError(
                "Horizon ratification requires action='accept'.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        if req.brk_code is None or not req.brk_code.strip():
            raise OpenDVError(
                "Horizon ratification requires a non-blank brk_code.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        clean_pid = validate_project_id_or_error(project_id)
        with self.project_service.project_lock(clean_pid):
            eff_wave_id = require_open_wave_for_interactive(
                self.project_service, clean_pid, req.wave_id
            )
            active_leases = self.runtime_store.list_active_leases(project_id=clean_pid)
            if active_leases:
                lease_key = active_leases[0].lease_key
                raise OpenDVError(
                    f"Project '{clean_pid}' has an active job lease ({lease_key}).",
                    error_code=ErrorCode.PROJECT_JOB_ACTIVE,
                    context={"project_id": clean_pid, "lease_key": lease_key},
                )
            return save_horizon_assumption_revision(
                self.project_service,
                clean_pid,
                req,
                wave_id=eff_wave_id,
                brk_code=req.brk_code,
                entity_names=req.entity_names,
            )

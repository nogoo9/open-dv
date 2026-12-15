"""Vault Lock-In Constraints, Model Quality Scoring, and Patch Simulation Mixin."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from opendv.models.constraints import (
    ConstraintDomain,
    ConstraintKind,
    VaultConstraintsResp,
)
from opendv.models.diagnostics import ConstraintSeverity
from opendv.models.scoring import (
    PatchCandidateInput,
    PatchSimulationReport,
    PillarId,
    VaultScoreResp,
)

if TYPE_CHECKING:
    from opendv.project import ProjectService
    from opendv.project.spi import RuntimeCoordinationStore
    from opendv.service.vault_analysis_svc import VaultAnalysisService


class _AppServiceAnalysisMixin:
    """Managed Stage-3 constraints, quality scoring, and Bucket-A simulation methods."""

    project_service: ProjectService
    runtime_store: RuntimeCoordinationStore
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

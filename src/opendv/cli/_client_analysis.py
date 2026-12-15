"""Dual-mode (in-process & local-project) CLI client mixin for Vault constraints and scoring."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from opendv.cli._client_visibility import _clean_params
from opendv.cli._client_workflows import CliWorkflowMixin, proj_route
from opendv.models.constraints import VaultConstraintsResp
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.scoring import (
    PatchCandidateInput,
    PatchSimulationReport,
    PreSealBriefReq,
    PreSealBriefResp,
    VaultScoreResp,
)


def validate_dual_mode_analysis_args(
    *,
    ir: Path | None,
    project: str | None,
    profile: Path | None,
    ontology: Path | None,
    locks: Path | None,
    wave: str | None,
    is_remote: bool,
) -> bool:
    """Validate mutually exclusive `--ir` vs `--project` flags; return True for stateless mode."""
    if (ir is None) == (project is None):
        raise OpenDVError(
            "Specify exactly one of --ir or --project.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if ir is not None:
        if is_remote:
            raise OpenDVError(
                "Stateless --ir mode cannot be combined with --api-url / OPENDV_API_URL.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        if wave is not None:
            raise OpenDVError(
                "--wave is only supported with --project.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        return True
    if any(p is not None for p in (profile, ontology, locks)):
        raise OpenDVError(
            "--profile, --ontology, and --locks are only supported with --ir.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    return False


class CliAnalysisMixin(CliWorkflowMixin):
    """Client operations for managed Vault lock-in constraints, scoring, and patch simulation."""

    def get_vault_constraints(self, project_id: str, **filters: Any) -> VaultConstraintsResp:
        """Fetch managed Vault lock-in constraints and EVO-01..08 report."""
        params = _clean_params(filters)
        return self._call(
            lambda s: s.get_vault_constraints(project_id, **filters),
            VaultConstraintsResp,
            "GET",
            proj_route(project_id, "/vault/constraints"),
            params=params,
        )

    def get_vault_score(self, project_id: str, **filters: Any) -> VaultScoreResp:
        """Fetch managed 6-pillar Vault model quality score report."""
        params = _clean_params(filters)
        return self._call(
            lambda s: s.get_vault_score(project_id, **filters),
            VaultScoreResp,
            "GET",
            proj_route(project_id, "/vault/score"),
            params=params,
        )

    def simulate_vault_patches(
        self,
        project_id: str,
        patches: Sequence[PatchCandidateInput],
        *,
        wave_id: str | None = None,
    ) -> PatchSimulationReport:
        """Simulate candidate Bucket-A patches against active DraftVaultIR in local project."""
        if self.is_remote:
            raise OpenDVError(
                "`opendv score simulate` is local-only and does not support "
                "--api-url / OPENDV_API_URL.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        return self.service().simulate_vault_patches(project_id, patches, wave_id=wave_id)

    def generate_pre_seal_brief(
        self,
        project_id: str,
        req: PreSealBriefReq | None = None,
    ) -> PreSealBriefResp:
        """Generate or fetch cached opt-in Pre-Seal Executive Brief."""
        payload = req or PreSealBriefReq()
        if self.is_remote:
            return PreSealBriefResp.model_validate(
                self._http(
                    "POST",
                    proj_route(project_id, "/vault/score/brief"),
                    json_body=payload.model_dump(mode="json"),
                ).json()
            )
        return asyncio.run(self.service().generate_pre_seal_brief(project_id, payload))


__all__ = ["CliAnalysisMixin", "validate_dual_mode_analysis_args"]

"""Layer-4 stateless and managed Vault constraints, quality scoring, and patch simulation."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from opendv.constraints import analyze_constraints, evaluate_horizon_v8, get_constraints_spec
from opendv.modeling._interrupt_policy import attach_conflicting_decision_ids
from opendv.modeling.patch_simulator import (
    DEFAULT_PATCH_SIMULATION_TIMEOUT_SECONDS,
    simulate_patch_plan,
)
from opendv.models._project_staging import HorizonAssumptionSpec
from opendv.models.constraints import (
    ConstraintDomain,
    ConstraintKind,
    ConstraintsReport,
    ConstraintsSpecResp,
    VaultConstraintsResp,
)
from opendv.models.diagnostics import (
    AntiPatternJustification,
    ConstraintSeverity,
    HorizonCriticVerdict,
    IRProverReport,
    VerifierDiagnostic,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.evolution_lock import EvolutionLockSpec
from opendv.models.modeling_decisions import ProjectModelingDecision
from opendv.models.ontology import GraphAOntology
from opendv.models.project import OntologyWaiverSpec
from opendv.models.scoring import (
    PatchCandidateInput,
    PatchSimulationReport,
    PillarId,
    ScoreSpecResp,
    VaultScoreReport,
    VaultScoreResp,
)
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir import DraftVaultIR
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.vault_signals import build_vault_signal_index
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.scoring import evaluate_model_score, get_score_spec
from opendv.service._vault_analysis_io import (
    MAX_ANALYSIS_CUMULATIVE_BYTES,
    MAX_ANALYSIS_INPUT_FILE_BYTES,
    filter_constraints,
    filter_entity_scores,
    load_optional_analysis_inputs,
    load_patch_candidates,
    read_bounded_json,
)
from opendv.service.workflows._vault_analysis_context import (
    VaultAnalysisContext,
    load_vault_analysis_context,
)
from opendv.service.workflows._visibility_freshness import build_page_meta, validate_page_bounds
from opendv.verifier import VerifierContext, run_v1_to_v6_gates


def _run_symbolic_gates(
    ir: CertifiedVaultIR,
    ctx: VerifierContext,
    *,
    active_decisions: Sequence[ProjectModelingDecision] = (),
) -> list[VerifierDiagnostic]:
    rep = run_v1_to_v6_gates(ir, ctx, prover=None, include_v6b=True)
    if active_decisions:
        attach_conflicting_decision_ids(
            rep, ir, ontology=ctx.ontology, active_decisions=active_decisions
        )
    return list(rep.all_diagnostics)


def _evaluate_constraints_and_score_core(
    ir: CertifiedVaultIR,
    *,
    profiles: Sequence[SourceProfile],
    ontology: GraphAOntology | None,
    locks: EvolutionLockSpec | None,
    persisted_waivers: Sequence[AntiPatternJustification],
    ontology_waivers: Sequence[OntologyWaiverSpec],
    horizon_assumptions: Sequence[HorizonAssumptionSpec],
    verifier_diagnostics: Sequence[VerifierDiagnostic],
    prover_report: IRProverReport | None,
    prover_matched_sha: bool,
    v8_run_id: str | None,
    v8_verdict: HorizonCriticVerdict | None,
    v8_ir_sha256: str | None,
    wave_status: Literal["OPEN", "SEALED"],
    ignore_waivers: bool,
) -> tuple[ConstraintsReport, VaultScoreReport]:
    constraints_report = analyze_constraints(
        ir,
        profiles,
        ontology=ontology,
        locks=locks,
        justifications=persisted_waivers,
        horizon_assumptions=horizon_assumptions,
        v8_run_id=v8_run_id,
        v8_verdict=v8_verdict,
        v8_ir_sha256=v8_ir_sha256,
        wave_status=wave_status,
        verifier_diagnostics=verifier_diagnostics,
        has_symbolic_verifier=True,
        prover_matched_sha=prover_matched_sha,
    )
    signal_index = build_vault_signal_index(ir, profiles, ontology, locks)
    score_report = evaluate_model_score(
        ir,
        signal_index,
        constraints_report,
        verifier_diagnostics,
        prover_report=prover_report,
        justifications=persisted_waivers,
        ontology_waivers=ontology_waivers,
        horizon_assumptions=horizon_assumptions,
        v8_summary=constraints_report.horizon_summary,
        has_symbolic_verifier=True,
        ignore_waivers=ignore_waivers,
    )
    return constraints_report, score_report


def _evaluate_managed_from_ctx(
    ctx: VaultAnalysisContext,
    *,
    ignore_waivers: bool = False,
) -> tuple[ConstraintsReport, VaultScoreReport]:
    sym_diags = _run_symbolic_gates(
        ctx.ir, ctx.verifier_ctx, active_decisions=ctx.active_decisions
    )
    return _evaluate_constraints_and_score_core(
        ctx.ir,
        profiles=ctx.profiles,
        ontology=ctx.ontology,
        locks=ctx.locks,
        persisted_waivers=ctx.persisted_waivers,
        ontology_waivers=ctx.ontology_waivers,
        horizon_assumptions=ctx.horizon_assumptions,
        verifier_diagnostics=sym_diags,
        prover_report=ctx.prover_report,
        prover_matched_sha=ctx.prover_matched_sha,
        v8_run_id=ctx.v8_run_id,
        v8_verdict=ctx.v8_verdict,
        v8_ir_sha256=ctx.v8_ir_sha256,
        wave_status=ctx.wave_status,
        ignore_waivers=ignore_waivers,
    )


class VaultAnalysisService:
    """Zero-store-capable Layer-4 service for constraints, quality scoring, and simulation."""

    def __init__(
        self,
        *,
        workspace_root: Path | None = None,
        allowed_roots: Sequence[Path | str] | None = None,
    ) -> None:
        self.workspace_root: Path | None = (
            workspace_root.resolve() if workspace_root is not None else None
        )
        self.allowed_roots: tuple[Path | str, ...] | None = (
            tuple(allowed_roots) if allowed_roots is not None else None
        )

    def get_constraints_spec(self) -> ConstraintsSpecResp:
        """Return static catalog specification for CON-* rules, domains, and EVO-01..08."""
        return get_constraints_spec()

    def get_score_spec(self) -> ScoreSpecResp:
        """Return static specification of scoring pillars, severity weights, and grades."""
        return get_score_spec()

    def _load_stateless_ir_and_inputs(
        self,
        ir_path: Path | str,
        *,
        profile_path: Path | str | None,
        ontology_path: Path | str | None,
        locks_path: Path | str | None,
        allowed_roots: Sequence[Path | str] | None,
    ) -> tuple[
        CertifiedVaultIR,
        list[SourceProfile],
        GraphAOntology | None,
        EvolutionLockSpec | None,
        list[VerifierDiagnostic],
    ]:
        eff_roots = allowed_roots if allowed_roots is not None else self.allowed_roots
        cum_bytes = [0]
        raw_ir = read_bounded_json(
            ir_path,
            workspace_root=self.workspace_root,
            allowed_roots=eff_roots,
            cumulative_bytes=cum_bytes,
        )
        try:
            ir = CertifiedVaultIR.model_validate(raw_ir)
        except ValidationError as exc:
            raise OpenDVError(
                f"Invalid CertifiedVaultIR payload: {exc}",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            ) from exc
        profiles, ontology, locks = load_optional_analysis_inputs(
            profile_path=profile_path,
            ontology_path=ontology_path,
            locks_path=locks_path,
            workspace_root=self.workspace_root,
            allowed_roots=eff_roots,
            cumulative_bytes=cum_bytes,
        )
        v_ctx = VerifierContext(
            profiles=profiles,
            ontology=ontology,
            evolution_locks=locks,
            real_row_proving=False,
        )
        sym_diags = _run_symbolic_gates(ir, v_ctx)
        return ir, profiles, ontology, locks, sym_diags

    def analyze_stateless(
        self,
        ir_path: Path | str,
        *,
        profile_path: Path | str | None = None,
        ontology_path: Path | str | None = None,
        locks_path: Path | str | None = None,
        kind: ConstraintKind | str | None = None,
        domain: ConstraintDomain | str | None = None,
        severity: ConstraintSeverity | str | None = None,
        entity: str | None = None,
        q: str | None = None,
        include_commitments: bool = True,
        limit: int = 50,
        offset: int = 0,
        allowed_roots: Sequence[Path | str] | None = None,
    ) -> VaultConstraintsResp:
        """Analyze standalone CertifiedVaultIR JSON files with freshness=None, page=None."""
        eff_limit, eff_offset = validate_page_bounds(limit, offset)
        ir, profiles, ontology, locks, sym_diags = self._load_stateless_ir_and_inputs(
            ir_path,
            profile_path=profile_path,
            ontology_path=ontology_path,
            locks_path=locks_path,
            allowed_roots=allowed_roots,
        )
        report = analyze_constraints(
            ir,
            profiles,
            ontology=ontology,
            locks=locks,
            verifier_diagnostics=sym_diags,
            has_symbolic_verifier=True,
        )
        filtered, _ = filter_constraints(
            report.findings,
            kind=kind,
            domain=domain,
            severity=severity,
            entity=entity,
            q=q,
            include_commitments=include_commitments,
        )
        return VaultConstraintsResp(
            freshness=None,
            page=None,
            report=report,
            items=list(filtered[eff_offset : eff_offset + eff_limit]),
        )

    def evaluate_stateless(
        self,
        ir_path: Path | str,
        *,
        profile_path: Path | str | None = None,
        ontology_path: Path | str | None = None,
        locks_path: Path | str | None = None,
        pillar: PillarId | str | None = None,
        entity: str | None = None,
        ignore_waivers: bool = False,
        limit: int = 50,
        offset: int = 0,
        allowed_roots: Sequence[Path | str] | None = None,
    ) -> VaultScoreResp:
        """Score standalone CertifiedVaultIR JSON files with freshness=None, page=None."""
        eff_limit, eff_offset = validate_page_bounds(limit, offset)
        ir, profiles, ontology, locks, sym_diags = self._load_stateless_ir_and_inputs(
            ir_path,
            profile_path=profile_path,
            ontology_path=ontology_path,
            locks_path=locks_path,
            allowed_roots=allowed_roots,
        )
        _, score_report = _evaluate_constraints_and_score_core(
            ir,
            profiles=profiles,
            ontology=ontology,
            locks=locks,
            persisted_waivers=(),
            ontology_waivers=(),
            horizon_assumptions=(),
            verifier_diagnostics=sym_diags,
            prover_report=None,
            prover_matched_sha=False,
            v8_run_id=None,
            v8_verdict=None,
            v8_ir_sha256=None,
            wave_status="OPEN",
            ignore_waivers=ignore_waivers,
        )
        filtered, _ = filter_entity_scores(
            score_report.entity_scores,
            pillar=pillar,
            entity=entity,
        )
        return VaultScoreResp(
            freshness=None,
            page=None,
            report=score_report,
            entity_items=list(filtered[eff_offset : eff_offset + eff_limit]),
        )

    def simulate_stateless(
        self,
        draft_ir_path: Path | str | None,
        patches: Sequence[PatchCandidateInput] | Path | str,
        *,
        ir_path: Path | str | None = None,
        profile_path: Path | str | None = None,
        ontology_path: Path | str | None = None,
        locks_path: Path | str | None = None,
        waive_all_v6b: bool = False,
        timeout_seconds: float = DEFAULT_PATCH_SIMULATION_TIMEOUT_SECONDS,
        allowed_roots: Sequence[Path | str] | None = None,
    ) -> PatchSimulationReport:
        """Simulate candidate Bucket-A patches on standalone DraftVaultIR JSON files."""
        eff_roots = allowed_roots if allowed_roots is not None else self.allowed_roots
        cum_bytes = [0]

        parsed_patches: list[PatchCandidateInput]
        if isinstance(patches, (Path, str)):
            parsed_patches = load_patch_candidates(
                patches,
                workspace_root=self.workspace_root,
                allowed_roots=eff_roots,
                cumulative_bytes=cum_bytes,
            )
        else:
            parsed_patches = list(patches)

        if draft_ir_path is None:
            return simulate_patch_plan(
                parsed_patches,
                draft_ir=None,
                waive_all_v6b=waive_all_v6b,
                timeout_seconds=timeout_seconds,
            )

        raw_draft = read_bounded_json(
            draft_ir_path,
            workspace_root=self.workspace_root,
            allowed_roots=eff_roots,
            cumulative_bytes=cum_bytes,
        )
        try:
            draft_ir = DraftVaultIR.model_validate(raw_draft)
        except ValidationError as exc:
            raise OpenDVError(
                f"Invalid DraftVaultIR payload: {exc}",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            ) from exc

        baseline_ir: CertifiedVaultIR | None = None
        if ir_path is not None:
            raw_ir = read_bounded_json(
                ir_path,
                workspace_root=self.workspace_root,
                allowed_roots=eff_roots,
                cumulative_bytes=cum_bytes,
            )
            try:
                baseline_ir = CertifiedVaultIR.model_validate(raw_ir)
            except ValidationError as exc:
                raise OpenDVError(
                    f"Invalid CertifiedVaultIR payload: {exc}",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                ) from exc

        profiles, ontology, locks = load_optional_analysis_inputs(
            profile_path=profile_path,
            ontology_path=ontology_path,
            locks_path=locks_path,
            workspace_root=self.workspace_root,
            allowed_roots=eff_roots,
            cumulative_bytes=cum_bytes,
        )
        return simulate_patch_plan(
            parsed_patches,
            draft_ir=draft_ir,
            profiles=profiles,
            ontology=ontology,
            locks=locks,
            baseline_ir=baseline_ir,
            waive_all_v6b=waive_all_v6b,
            timeout_seconds=timeout_seconds,
        )

    def analyze_managed(
        self,
        project_service: ProjectService,
        runtime_store: RuntimeCoordinationStore,
        project_id: str,
        *,
        wave_id: str | None = None,
        kind: ConstraintKind | str | None = None,
        domain: ConstraintDomain | str | None = None,
        severity: ConstraintSeverity | str | None = None,
        entity: str | None = None,
        q: str | None = None,
        include_commitments: bool = True,
        limit: int = 50,
        offset: int = 0,
    ) -> VaultConstraintsResp:
        """Analyze a managed project wave with FreshnessEnvelope and PageMeta facets."""
        ctx = load_vault_analysis_context(
            project_service,
            runtime_store,
            project_id,
            wave_id=wave_id,
            limit=limit,
            offset=offset,
        )
        sym_diags = _run_symbolic_gates(
            ctx.ir, ctx.verifier_ctx, active_decisions=ctx.active_decisions
        )
        report = analyze_constraints(
            ctx.ir,
            ctx.profiles,
            ontology=ctx.ontology,
            locks=ctx.locks,
            justifications=ctx.persisted_waivers,
            horizon_assumptions=ctx.horizon_assumptions,
            v8_run_id=ctx.v8_run_id,
            v8_verdict=ctx.v8_verdict,
            v8_ir_sha256=ctx.v8_ir_sha256,
            wave_status=ctx.wave_status,
            verifier_diagnostics=sym_diags,
            has_symbolic_verifier=True,
            prover_matched_sha=ctx.prover_matched_sha,
        )
        filtered, facets = filter_constraints(
            report.findings,
            kind=kind,
            domain=domain,
            severity=severity,
            entity=entity,
            q=q,
            include_commitments=include_commitments,
        )
        page_meta, sliced = build_page_meta(
            filtered, limit=ctx.limit, offset=ctx.offset, facets=facets
        )
        return VaultConstraintsResp(
            freshness=ctx.freshness,
            page=page_meta,
            report=report,
            items=sliced,
        )

    def evaluate_managed(
        self,
        project_service: ProjectService,
        runtime_store: RuntimeCoordinationStore,
        project_id: str,
        *,
        wave_id: str | None = None,
        pillar: PillarId | str | None = None,
        entity: str | None = None,
        ignore_waivers: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> VaultScoreResp:
        """Score a managed project wave with FreshnessEnvelope and PageMeta facets."""
        ctx = load_vault_analysis_context(
            project_service,
            runtime_store,
            project_id,
            wave_id=wave_id,
            limit=limit,
            offset=offset,
        )
        _, score_report = _evaluate_managed_from_ctx(ctx, ignore_waivers=ignore_waivers)
        filtered, facets = filter_entity_scores(
            score_report.entity_scores,
            pillar=pillar,
            entity=entity,
        )
        page_meta, sliced = build_page_meta(
            filtered, limit=ctx.limit, offset=ctx.offset, facets=facets
        )
        return VaultScoreResp(
            freshness=ctx.freshness,
            page=page_meta,
            report=score_report,
            entity_items=sliced,
        )

    def evaluate_reports_managed(
        self,
        project_service: ProjectService,
        runtime_store: RuntimeCoordinationStore,
        project_id: str,
        *,
        wave_id: str | None = None,
        ir_override: CertifiedVaultIR | None = None,
    ) -> tuple[ConstraintsReport, VaultScoreReport]:
        """Compute unfiltered ConstraintsReport and VaultScoreReport for Guided UX brief."""
        ctx = load_vault_analysis_context(
            project_service,
            runtime_store,
            project_id,
            wave_id=wave_id,
            ir_override=ir_override,
        )
        return _evaluate_managed_from_ctx(ctx, ignore_waivers=False)

    def simulate_managed(
        self,
        project_service: ProjectService,
        runtime_store: RuntimeCoordinationStore,
        project_id: str,
        patches: Sequence[PatchCandidateInput],
        *,
        wave_id: str | None = None,
        waive_all_v6b: bool = False,
        timeout_seconds: float = DEFAULT_PATCH_SIMULATION_TIMEOUT_SECONDS,
    ) -> PatchSimulationReport:
        """Simulate candidate Bucket-A patches against active DraftVaultIR in runtime_store."""
        ctx = load_vault_analysis_context(
            project_service,
            runtime_store,
            project_id,
            wave_id=wave_id,
            include_draft=True,
        )
        v8_summary = evaluate_horizon_v8(
            ctx.ir,
            v8_run_id=ctx.v8_run_id,
            v8_verdict=ctx.v8_verdict,
            v8_ir_sha256=ctx.v8_ir_sha256,
            wave_status=ctx.wave_status,
            ir_sha256=ctx.ir_sha256,
        )
        return simulate_patch_plan(
            patches,
            draft_ir=ctx.draft_ir,
            profiles=ctx.profiles,
            ontology=ctx.ontology,
            locks=ctx.locks,
            prior_ir=ctx.prior_ir,
            modeling_preferences=ctx.modeling_preferences,
            persisted_waivers=ctx.persisted_waivers,
            ontology_waivers=ctx.ontology_waivers,
            horizon_assumptions=ctx.horizon_assumptions,
            baseline_ir=ctx.ir,
            baseline_v6_report=ctx.prover_report,
            v8_summary=v8_summary,
            waive_all_v6b=waive_all_v6b,
            timeout_seconds=timeout_seconds,
            active_modeling_decisions=ctx.active_decisions,
        )

    async def simulate_managed_async(
        self,
        project_service: ProjectService,
        runtime_store: RuntimeCoordinationStore,
        project_id: str,
        patches: Sequence[PatchCandidateInput],
        *,
        wave_id: str | None = None,
        waive_all_v6b: bool = False,
        timeout_seconds: float = DEFAULT_PATCH_SIMULATION_TIMEOUT_SECONDS,
    ) -> PatchSimulationReport:
        """Async wrapper running blocking patch simulation off the event loop."""
        return await asyncio.to_thread(
            self.simulate_managed,
            project_service,
            runtime_store,
            project_id,
            patches,
            wave_id=wave_id,
            waive_all_v6b=waive_all_v6b,
            timeout_seconds=timeout_seconds,
        )


__all__ = [
    "MAX_ANALYSIS_CUMULATIVE_BYTES",
    "MAX_ANALYSIS_INPUT_FILE_BYTES",
    "VaultAnalysisService",
]

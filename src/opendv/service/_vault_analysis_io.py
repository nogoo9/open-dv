"""Bounded local JSON I/O and filtering helpers for VaultAnalysisService."""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final, Literal

from pydantic import ValidationError

from opendv.constraints import analyze_constraints
from opendv.modeling._interrupt_policy import attach_conflicting_decision_ids
from opendv.models.constraints import (
    ConstraintDomain,
    ConstraintFinding,
    ConstraintKind,
    ConstraintsReport,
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
from opendv.models.project import HorizonAssumptionSpec, OntologyWaiverSpec
from opendv.models.scoring import EntityScore, PatchCandidateInput, PillarId, VaultScoreReport
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.vault_signals import build_vault_signal_index
from opendv.scoring import evaluate_model_score
from opendv.service.parsing_svc import resolve_local_source_blob
from opendv.service.workflows._vault_analysis_context import VaultAnalysisContext
from opendv.verifier import VerifierContext, run_v1_to_v6_gates

MAX_ANALYSIS_INPUT_FILE_BYTES: Final[int] = 33_554_432
MAX_ANALYSIS_CUMULATIVE_BYTES: Final[int] = 67_108_864


def read_bounded_json(
    path: Path | str,
    *,
    workspace_root: Path | None,
    allowed_roots: Sequence[Path | str] | None,
    cumulative_bytes: list[int],
) -> Any:
    """Resolve and read a bounded local JSON file enforcing per-file and cumulative caps."""
    raw_str = os.fspath(path)
    if "\x00" in raw_str:
        raise OpenDVError(
            "Source path contains forbidden null byte.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    eff_roots = allowed_roots
    if (
        eff_roots is None
        and not os.environ.get("OPENDV_WORKSPACE_ROOTS", "").strip()
        and "://" not in raw_str
    ):
        cand = Path(raw_str)
        if not cand.is_absolute() and workspace_root is not None:
            cand = workspace_root / cand
        eff_roots = [Path(os.path.realpath(str(cand.parent)))]
    blob_name = Path(raw_str).name or raw_str
    try:
        with resolve_local_source_blob(
            path,
            workspace_root=workspace_root,
            allowed_roots=eff_roots,
            max_bytes=MAX_ANALYSIS_INPUT_FILE_BYTES,
        ) as blob:
            cumulative_bytes[0] += blob.byte_size
            if cumulative_bytes[0] > MAX_ANALYSIS_CUMULATIVE_BYTES:
                raise OpenDVError(
                    f"Cumulative analysis input bytes ({cumulative_bytes[0]}) exceed "
                    f"{MAX_ANALYSIS_CUMULATIVE_BYTES} bytes (64 MiB).",
                    error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
                )
            blob_name = blob.path.name
            raw_text = blob.path.read_text(encoding="utf-8")
        return json.loads(raw_text)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OpenDVError(
            f"Invalid UTF-8 or JSON in '{blob_name}': {exc}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        ) from exc


def load_patch_candidates(
    patches_path: Path | str,
    *,
    workspace_root: Path | None,
    allowed_roots: Sequence[Path | str] | None,
    cumulative_bytes: list[int],
) -> list[PatchCandidateInput]:
    """Read and validate a bounded JSON array of PatchCandidateInput objects."""
    raw_patches = read_bounded_json(
        patches_path,
        workspace_root=workspace_root,
        allowed_roots=allowed_roots,
        cumulative_bytes=cumulative_bytes,
    )
    if not isinstance(raw_patches, list):
        raise OpenDVError(
            "Patches JSON file must contain a JSON array of patch candidates.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    try:
        return [PatchCandidateInput.model_validate(item) for item in raw_patches]
    except ValidationError as exc:
        raise OpenDVError(
            f"Invalid PatchCandidateInput payload: {exc}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        ) from exc


def load_optional_analysis_inputs(
    *,
    profile_path: Path | str | None,
    ontology_path: Path | str | None,
    locks_path: Path | str | None,
    workspace_root: Path | None,
    allowed_roots: Sequence[Path | str] | None,
    cumulative_bytes: list[int],
) -> tuple[list[SourceProfile], GraphAOntology | None, EvolutionLockSpec | None]:
    """Load optional SourceProfile[], GraphAOntology, and EvolutionLockSpec files."""
    profiles: list[SourceProfile] = []
    if profile_path is not None:
        raw_prof = read_bounded_json(
            profile_path,
            workspace_root=workspace_root,
            allowed_roots=allowed_roots,
            cumulative_bytes=cumulative_bytes,
        )
        try:
            if isinstance(raw_prof, list):
                profiles = [SourceProfile.model_validate(item) for item in raw_prof]
            elif (
                isinstance(raw_prof, dict)
                and "profiles" in raw_prof
                and isinstance(raw_prof["profiles"], list)
            ):
                profiles = [SourceProfile.model_validate(item) for item in raw_prof["profiles"]]
            else:
                profiles = [SourceProfile.model_validate(raw_prof)]
        except ValidationError as exc:
            raise OpenDVError(
                f"Invalid SourceProfile payload: {exc}",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            ) from exc

    ontology: GraphAOntology | None = None
    if ontology_path is not None:
        raw_ont = read_bounded_json(
            ontology_path,
            workspace_root=workspace_root,
            allowed_roots=allowed_roots,
            cumulative_bytes=cumulative_bytes,
        )
        try:
            ontology = GraphAOntology.model_validate(raw_ont)
        except ValidationError as exc:
            raise OpenDVError(
                f"Invalid GraphAOntology payload: {exc}",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            ) from exc

    locks: EvolutionLockSpec | None = None
    if locks_path is not None:
        raw_locks = read_bounded_json(
            locks_path,
            workspace_root=workspace_root,
            allowed_roots=allowed_roots,
            cumulative_bytes=cumulative_bytes,
        )
        try:
            locks = EvolutionLockSpec.model_validate(raw_locks)
        except ValidationError as exc:
            raise OpenDVError(
                f"Invalid EvolutionLockSpec payload: {exc}",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            ) from exc

    return profiles, ontology, locks


def filter_constraints(
    findings: Sequence[ConstraintFinding],
    *,
    kind: ConstraintKind | str | None,
    domain: ConstraintDomain | str | None,
    severity: ConstraintSeverity | str | None,
    entity: str | None,
    q: str | None,
    include_commitments: bool,
) -> tuple[list[ConstraintFinding], dict[str, dict[str, int]]]:
    """Filter ConstraintFindings and compute unfiltered facets."""
    facets: dict[str, dict[str, int]] = {
        "kind": {},
        "domain": {},
        "severity": {},
        "blast_radius": {},
        "governance_status": {},
    }
    kind_f = kind.strip().upper() if kind else None
    domain_f = domain.strip().upper() if domain else None
    sev_f = severity.strip().upper() if severity else None
    q_clean = (q or "").strip().lower()
    filtered: list[ConstraintFinding] = []
    for item in findings:
        facets["kind"][item.kind] = facets["kind"].get(item.kind, 0) + 1
        facets["domain"][item.domain] = facets["domain"].get(item.domain, 0) + 1
        facets["severity"][item.severity] = facets["severity"].get(item.severity, 0) + 1
        facets["blast_radius"][item.blast_radius] = (
            facets["blast_radius"].get(item.blast_radius, 0) + 1
        )
        facets["governance_status"][item.governance_status] = (
            facets["governance_status"].get(item.governance_status, 0) + 1
        )
        if not include_commitments and item.kind == "COMMITMENT":
            continue
        if kind_f and item.kind != kind_f:
            continue
        if domain_f and item.domain != domain_f:
            continue
        if sev_f and item.severity != sev_f:
            continue
        if entity and item.entity_name != entity:
            continue
        if (
            q_clean
            and q_clean not in item.rule_id.lower()
            and q_clean not in item.entity_name.lower()
            and q_clean not in item.title.lower()
            and q_clean not in item.summary.lower()
            and q_clean not in (item.attribute_name or "").lower()
            and q_clean not in item.impact.lower()
        ):
            continue
        filtered.append(item)
    return filtered, facets


def filter_entity_scores(
    entity_scores: Sequence[EntityScore],
    *,
    pillar: PillarId | str | None,
    entity: str | None,
) -> tuple[list[EntityScore], dict[str, dict[str, int]]]:
    """Filter EntityScores and compute unfiltered facets."""
    facets: dict[str, dict[str, int]] = {"entity_role": {}, "highest_severity": {}}
    pillar_f = pillar.strip().lower() if pillar else None
    filtered: list[EntityScore] = []
    for es in entity_scores:
        facets["entity_role"][es.entity_role] = facets["entity_role"].get(es.entity_role, 0) + 1
        if es.highest_severity is not None:
            facets["highest_severity"][es.highest_severity] = (
                facets["highest_severity"].get(es.highest_severity, 0) + 1
            )
        if entity and es.entity_name != entity:
            continue
        if pillar_f and pillar_f not in es.pillar_scores:
            continue
        filtered.append(es)
    return filtered, facets


def run_symbolic_gates(
    ir: CertifiedVaultIR,
    ctx: VerifierContext,
    *,
    active_decisions: Sequence[ProjectModelingDecision] = (),
) -> list[VerifierDiagnostic]:
    """Run deterministic V1-V6b symbolic gates with decision-conflict annotations."""
    rep = run_v1_to_v6_gates(ir, ctx, prover=None, include_v6b=True)
    if active_decisions:
        attach_conflicting_decision_ids(
            rep, ir, ontology=ctx.ontology, active_decisions=active_decisions
        )
    return list(rep.all_diagnostics)


def evaluate_constraints_and_score_core(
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
    """Evaluate ConstraintsReport and VaultScoreReport from supplied Layer-1 inputs."""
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


def evaluate_managed_from_ctx(
    ctx: VaultAnalysisContext,
    *,
    ignore_waivers: bool = False,
) -> tuple[ConstraintsReport, VaultScoreReport]:
    """Run symbolic gates and evaluate constraints/score from VaultAnalysisContext."""
    sym_diags = run_symbolic_gates(
        ctx.ir, ctx.verifier_ctx, active_decisions=ctx.active_decisions
    )
    return evaluate_constraints_and_score_core(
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


__all__ = [
    "MAX_ANALYSIS_CUMULATIVE_BYTES",
    "MAX_ANALYSIS_INPUT_FILE_BYTES",
    "evaluate_constraints_and_score_core",
    "evaluate_managed_from_ctx",
    "filter_constraints",
    "filter_entity_scores",
    "load_optional_analysis_inputs",
    "load_patch_candidates",
    "read_bounded_json",
    "run_symbolic_gates",
]

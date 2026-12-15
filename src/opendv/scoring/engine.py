"""Layer-2 deterministic 6-pillar Vault Model Quality Scoring entrypoint."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from opendv.models._project_staging import HorizonAssumptionSpec
from opendv.models.constraints import ConstraintsReport, V8HorizonSummary
from opendv.models.diagnostics import (
    AntiPatternJustification,
    IRProverReport,
    VerifierDiagnostic,
)
from opendv.models.json_hasher import sha256_jcs
from opendv.models.project import OntologyWaiverSpec
from opendv.models.scoring import ScoreSpecResp, VaultScoreReport
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.vault_signals import VaultSignalIndex
from opendv.scoring.calibration import (
    BLOCKER_CAP,
    COVERAGE_WEIGHTS,
    GRADE_CUTOFFS,
    calibrate_overall_score,
    compute_score_input_coverage,
)
from opendv.scoring.pillars import (
    PILLAR_ORDER,
    PILLAR_OWNED_ROLES,
    PILLAR_WEIGHTS,
    SEVERITY_WEIGHTS,
    evaluate_pillars_1_to_5,
)
from opendv.scoring.remediation import build_remediation_clusters
from opendv.scoring.verification_pillar import evaluate_verification_pillar


def evaluate_model_score(
    ir: CertifiedVaultIR,
    signal_index: VaultSignalIndex,
    constraints_report: ConstraintsReport,
    verifier_diagnostics: Sequence[VerifierDiagnostic] = (),
    *,
    prover_report: IRProverReport | None = None,
    justifications: Sequence[AntiPatternJustification] = (),
    ontology_waivers: Sequence[OntologyWaiverSpec] = (),
    horizon_assumptions: Sequence[HorizonAssumptionSpec] = (),
    v8_summary: V8HorizonSummary | None = None,
    has_symbolic_verifier: bool = False,
    ignore_waivers: bool = False,
) -> VaultScoreReport:
    """Evaluate 6-pillar deterministic Vault quality score and remediation clusters."""
    ir_sha256 = sha256_jcs(ir.model_dump(mode="json"))
    eff_v8 = v8_summary or constraints_report.horizon_summary

    has_profiles = (
        constraints_report.input_coverage.has_profiles
        or bool(signal_index.table_profiles)
        or bool(signal_index.column_profiles)
    )
    has_ontology = (
        constraints_report.input_coverage.has_ontology
        or bool(signal_index.concepts_by_uri)
        or bool(signal_index.relationships_by_uri)
        or bool(signal_index.bindings_by_table_col)
    )
    has_symbolic = (
        has_symbolic_verifier
        or constraints_report.input_coverage.has_symbolic_verifier
        or any(d.gate != "V6" for d in verifier_diagnostics)
    )
    has_v6 = (
        prover_report is not None
        or constraints_report.input_coverage.has_matched_v6_prover
    )
    has_v8 = (
        eff_v8.status in ("AVAILABLE", "LOCKED_SEALED")
        and eff_v8.verdict is not None
    )

    input_coverage = compute_score_input_coverage(
        has_profiles=has_profiles,
        has_ontology=has_ontology,
        has_symbolic_verifier=has_symbolic,
        has_matched_v6_prover=has_v6,
        has_matched_v8_horizon=has_v8,
    )

    pillars_1_to_5, entity_scores, deductions, gov_counts = evaluate_pillars_1_to_5(
        ir,
        constraints_report,
        verifier_diagnostics,
        justifications=justifications,
        ontology_waivers=ontology_waivers,
        horizon_assumptions=horizon_assumptions,
        ignore_waivers=ignore_waivers,
    )
    merged_justs = [*ir.justifications, *justifications]
    pillar_6 = evaluate_verification_pillar(
        verifier_diagnostics,
        prover_report=prover_report,
        v8_summary=eff_v8,
        has_symbolic_verifier=has_symbolic,
        has_ontology=has_ontology,
        justifications=merged_justs,
        ontology_waivers=ontology_waivers,
        horizon_assumptions=horizon_assumptions,
        ignore_waivers=ignore_waivers,
    )
    all_pillars = [*pillars_1_to_5, pillar_6]

    overall_score, raw_before_waivers, grade, caps_applied = calibrate_overall_score(
        all_pillars,
        input_coverage,
        verifier_diagnostics,
        justifications=merged_justs,
        ontology_waivers=ontology_waivers,
        horizon_assumptions=horizon_assumptions,
        ignore_waivers=ignore_waivers,
    )
    remediation_clusters = build_remediation_clusters(
        ir, deductions, constraints_report.findings
    )

    return VaultScoreReport(
        ir_sha256=ir_sha256,
        overall_score=overall_score,
        raw_score_before_waivers=raw_before_waivers,
        grade=grade,
        caps_applied=caps_applied,
        waived_count=gov_counts["waived"],
        accepted_count=gov_counts["accepted"],
        legacy_brk_scope_count=gov_counts["legacy_brk_scope"],
        input_coverage=input_coverage,
        pillars=all_pillars,
        entity_scores=entity_scores,
        deductions=deductions,
        remediation_clusters=remediation_clusters,
        v8_horizon_summary=eff_v8,
    )


def get_score_spec() -> ScoreSpecResp:
    """Return static specification of scoring pillars, severity weights, and grades."""
    pillars: list[dict[str, Any]] = [
        {
            "pillar": p,
            "weight": PILLAR_WEIGHTS[p],
            "owned_roles": sorted(PILLAR_OWNED_ROLES[p]),
        }
        for p in PILLAR_ORDER
    ]
    pillars.append(
        {
            "pillar": "verification",
            "weight": PILLAR_WEIGHTS["verification"],
            "owned_roles": [],
            "scope": "vault_run",
        }
    )
    return ScoreSpecResp(
        pillars=pillars,
        severity_weights=dict(SEVERITY_WEIGHTS),
        coverage_weights=dict(COVERAGE_WEIGHTS),
        blocker_cap=BLOCKER_CAP,
        grade_thresholds=dict(GRADE_CUTOFFS),
    )

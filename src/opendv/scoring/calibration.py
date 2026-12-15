"""Score calibration: InputCoverage, Blocker Score Cap, and coverage-gated grades."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Final

from opendv.models._project_staging import HorizonAssumptionSpec
from opendv.models.diagnostics import AntiPatternJustification, VerifierDiagnostic
from opendv.models.project import OntologyWaiverSpec
from opendv.models.scoring import InputCoverage, PillarScore, ScoreGrade
from opendv.scoring.pillars import resolve_diagnostic_governance

COVERAGE_WEIGHTS: Final[dict[str, float]] = {
    "profiles": 0.30,
    "ontology": 0.30,
    "symbolic_verifier": 0.25,
    "v6_prover": 0.10,
    "v8_horizon": 0.05,
}
BLOCKER_CAP: Final[float] = 74.0
GRADE_CUTOFFS: Final[dict[str, float]] = {
    "A": 90.0,
    "B": 80.0,
    "C": 70.0,
    "D": 60.0,
    "F": 0.0,
}
_FULL_COVERAGE_MIN: Final[float] = 0.80
_PROVISIONAL_COVERAGE_MIN: Final[float] = 0.50
_BLOCKER_GATES: Final[frozenset[str]] = frozenset({"V1", "V2", "V3", "V4", "V5", "V6"})


def compute_score_input_coverage(
    *,
    has_profiles: bool,
    has_ontology: bool,
    has_symbolic_verifier: bool,
    has_matched_v6_prover: bool,
    has_matched_v8_horizon: bool,
) -> InputCoverage:
    """Compute weighted InputCoverage across profiles, ontology, symbolic, V6, and V8."""
    checks = (
        ("profiles", has_profiles),
        ("ontology", has_ontology),
        ("symbolic_verifier", has_symbolic_verifier),
        ("v6_prover", has_matched_v6_prover),
        ("v8_horizon", has_matched_v8_horizon),
    )
    ratio = round(sum(COVERAGE_WEIGHTS[name] for name, ok in checks if ok), 2)
    return InputCoverage(
        ratio=ratio,
        has_profiles=has_profiles,
        has_ontology=has_ontology,
        has_symbolic_verifier=has_symbolic_verifier,
        has_matched_v6_prover=has_matched_v6_prover,
        has_matched_v8_horizon=has_matched_v8_horizon,
        missing_inputs=[name for name, ok in checks if not ok],
    )


def _letter_grade(score: float) -> str:
    if score >= GRADE_CUTOFFS["A"]:
        return "A"
    if score >= GRADE_CUTOFFS["B"]:
        return "B"
    if score >= GRADE_CUTOFFS["C"]:
        return "C"
    if score >= GRADE_CUTOFFS["D"]:
        return "D"
    return "F"


def _coverage_gated_grade(score: float, coverage_ratio: float) -> ScoreGrade:
    if coverage_ratio < _PROVISIONAL_COVERAGE_MIN:
        return "INCOMPLETE"
    letter = _letter_grade(score)
    if coverage_ratio < _FULL_COVERAGE_MIN:
        if letter == "A":
            return "PROVISIONAL_B"
        return f"PROVISIONAL_{letter}"  # type: ignore[return-value]
    return letter  # type: ignore[return-value]


def calibrate_overall_score(
    pillars: Sequence[PillarScore],
    input_coverage: InputCoverage,
    verifier_diagnostics: Sequence[VerifierDiagnostic],
    *,
    justifications: Sequence[AntiPatternJustification] = (),
    ontology_waivers: Sequence[OntologyWaiverSpec] = (),
    horizon_assumptions: Sequence[HorizonAssumptionSpec] = (),
    ignore_waivers: bool = False,
) -> tuple[float, float | None, ScoreGrade, list[str]]:
    """Compute overall_score, raw_score_before_waivers, grade, and blocker caps_applied."""
    active_pillars = [
        p
        for p in pillars
        if p.status not in ("NOT_APPLICABLE", "NOT_EVALUATED") and p.score is not None
    ]
    if not active_pillars:
        return 0.0, None, "INCOMPLETE", []

    w_sum = sum(p.weight for p in active_pillars)
    gov_score = round(sum(p.weight * (p.score or 0.0) for p in active_pillars) / w_sum, 2)
    raw_score = round(
        sum(
            p.weight
            * (
                p.raw_score_before_waivers
                if p.raw_score_before_waivers is not None
                else (p.score or 0.0)
            )
            for p in active_pillars
        )
        / w_sum,
        2,
    )

    unwaived_blockers: set[str] = set()
    raw_blockers: set[str] = set()
    for diag in verifier_diagnostics:
        if diag.gate not in _BLOCKER_GATES or diag.severity != "BLOCKER":
            continue
        raw_blockers.add(diag.rule_id)
        gov_status, _ = resolve_diagnostic_governance(
            diag,
            justifications=justifications,
            ontology_waivers=ontology_waivers,
            horizon_assumptions=horizon_assumptions,
        )
        if ignore_waivers or gov_status == "ACTIVE":
            unwaived_blockers.add(diag.rule_id)

    caps_applied: list[str] = []
    if unwaived_blockers:
        gov_score = min(gov_score, BLOCKER_CAP)
        caps_applied = [f"BLOCKER_CAP:{rid}" for rid in sorted(unwaived_blockers)]
    if raw_blockers:
        raw_score = min(raw_score, BLOCKER_CAP)

    gov_score = round(gov_score, 2)
    raw_score = round(raw_score, 2)
    if not (math.isfinite(gov_score) and math.isfinite(raw_score)):
        raise ValueError("Computed score must be finite")

    grade = _coverage_gated_grade(gov_score, input_coverage.ratio)
    raw_out = raw_score if raw_score != gov_score else None
    return gov_score, raw_out, grade, caps_applied

"""Pillar 6 (verification) evaluator combining symbolic V1-V6b, DuckDB V6, and V8."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from opendv.models._project_staging import HorizonAssumptionSpec
from opendv.models.constraints import V8HorizonSummary
from opendv.models.diagnostics import (
    AntiPatternJustification,
    IRProverReport,
    VerifierDiagnostic,
)
from opendv.models.project import OntologyWaiverSpec
from opendv.models.scoring import PillarScore, PillarStatus
from opendv.scoring.pillars import PILLAR_WEIGHTS, resolve_diagnostic_governance

_BASE_SYMBOLIC_RULES: Final[frozenset[str]] = frozenset(
    {
        *(f"DV-STR-{i:03d}" for i in range(1, 24)),
        *(f"DV-COL-{i:03d}" for i in range(1, 14)),
        "REDACTED_PLACEHOLDER_LEAK",
        "DV-EVO-001",
        "DV-EVO-002",
        "DV-EVO-003",
        "DV-EVO-004",
        "DV-EVO-006",
        "DV-EVO-007",
        "DV-EVO-008",
        *(f"DV-AP-{i:03d}" for i in range(1, 11)),
        "DV-AP-012",
    }
)
_ONTOLOGY_SYMBOLIC_RULES: Final[frozenset[str]] = frozenset(
    {f"ONT-AP-{i:03d}" for i in range(1, 6)}
)
_V6_EVALUATED_STATUSES: Final[frozenset[str]] = frozenset(
    {"PASS_FULL", "PASS_SAMPLE_BOUNDED", "FAIL"}
)
_V6_PASS_STATUSES: Final[frozenset[str]] = frozenset({"PASS_FULL", "PASS_SAMPLE_BOUNDED"})
_SYMBOLIC_GROUP_WEIGHT: Final[float] = 70.0
_V6_GROUP_WEIGHT: Final[float] = 20.0
_V8_GROUP_WEIGHT: Final[float] = 10.0


def _compute_symbolic_pass_rate(
    verifier_diagnostics: Sequence[VerifierDiagnostic],
    *,
    has_ontology: bool,
    justifications: Sequence[AntiPatternJustification],
    ontology_waivers: Sequence[OntologyWaiverSpec],
    horizon_assumptions: Sequence[HorizonAssumptionSpec],
    ignore_waivers: bool,
) -> tuple[float, float]:
    sym_diags = [
        d
        for d in verifier_diagnostics
        if d.gate != "V6" and d.severity != "ADVISORY"
    ]
    eval_rules = set(_BASE_SYMBOLIC_RULES)
    if has_ontology:
        eval_rules.update(_ONTOLOGY_SYMBOLIC_RULES)
    for d in sym_diags:
        eval_rules.add(d.rule_id)

    raw_failed: set[str] = set()
    gov_failed: set[str] = set()
    for d in sym_diags:
        raw_failed.add(d.rule_id)
        gov_status, _ = resolve_diagnostic_governance(
            d,
            justifications=justifications,
            ontology_waivers=ontology_waivers,
            horizon_assumptions=horizon_assumptions,
        )
        if ignore_waivers or gov_status == "ACTIVE":
            gov_failed.add(d.rule_id)

    total = max(1, len(eval_rules))
    gov_rate = (total - len(gov_failed)) / total
    raw_rate = (total - len(raw_failed)) / total
    return gov_rate, raw_rate


def _compute_v6_status_ratio(prover_report: IRProverReport | None) -> float | None:
    if prover_report is None:
        return None
    if prover_report.real_data_proof_results:
        evaluated = [
            res
            for res in prover_report.real_data_proof_results.values()
            if res.status in _V6_EVALUATED_STATUSES
        ]
        if evaluated:
            passed = sum(1 for res in evaluated if res.status in _V6_PASS_STATUSES)
            return passed / len(evaluated)
    if prover_report.dyn_results:
        passed_dyn = sum(1 for ok in prover_report.dyn_results.values() if ok)
        return passed_dyn / len(prover_report.dyn_results)
    return None


def _compute_v8_alignment_ratio(v8_summary: V8HorizonSummary | None) -> float | None:
    if (
        v8_summary is not None
        and v8_summary.status in ("AVAILABLE", "LOCKED_SEALED")
        and v8_summary.verdict is not None
    ):
        return v8_summary.verdict.score / 100.0
    return None


def evaluate_verification_pillar(
    verifier_diagnostics: Sequence[VerifierDiagnostic],
    *,
    prover_report: IRProverReport | None = None,
    v8_summary: V8HorizonSummary | None = None,
    has_symbolic_verifier: bool = False,
    has_ontology: bool = False,
    justifications: Sequence[AntiPatternJustification] = (),
    ontology_waivers: Sequence[OntologyWaiverSpec] = (),
    horizon_assumptions: Sequence[HorizonAssumptionSpec] = (),
    ignore_waivers: bool = False,
) -> PillarScore:
    """Evaluate Pillar 6 (verification) across symbolic V1-V6b, DuckDB V6, and V8."""
    sym_gov: float | None = None
    sym_raw: float | None = None
    if has_symbolic_verifier or any(d.gate != "V6" for d in verifier_diagnostics):
        sym_gov, sym_raw = _compute_symbolic_pass_rate(
            verifier_diagnostics,
            has_ontology=has_ontology,
            justifications=justifications,
            ontology_waivers=ontology_waivers,
            horizon_assumptions=horizon_assumptions,
            ignore_waivers=ignore_waivers,
        )

    v6_ratio = _compute_v6_status_ratio(prover_report)
    v8_ratio = _compute_v8_alignment_ratio(v8_summary)

    gov_groups: list[tuple[float, float]] = []
    raw_groups: list[tuple[float, float]] = []
    if sym_gov is not None and sym_raw is not None:
        gov_groups.append((_SYMBOLIC_GROUP_WEIGHT, sym_gov))
        raw_groups.append((_SYMBOLIC_GROUP_WEIGHT, sym_raw))
    if v6_ratio is not None:
        gov_groups.append((_V6_GROUP_WEIGHT, v6_ratio))
        raw_groups.append((_V6_GROUP_WEIGHT, v6_ratio))
    if v8_ratio is not None:
        gov_groups.append((_V8_GROUP_WEIGHT, v8_ratio))
        raw_groups.append((_V8_GROUP_WEIGHT, v8_ratio))

    if not gov_groups:
        return PillarScore(
            pillar="verification",
            weight=PILLAR_WEIGHTS["verification"],
            status="NOT_EVALUATED",
            applicable_entities=0,
            score=None,
            raw_score_before_waivers=None,
            deduction_count=0,
            deductions=[],
        )

    status: PillarStatus = "SCORED" if len(gov_groups) == 3 else "PARTIAL"
    w_total = sum(w for w, _ in gov_groups)
    gov_score = round((sum(w * r for w, r in gov_groups) / w_total) * 100.0, 2)
    raw_score = round((sum(w * r for w, r in raw_groups) / w_total) * 100.0, 2)
    return PillarScore(
        pillar="verification",
        weight=PILLAR_WEIGHTS["verification"],
        status=status,
        applicable_entities=0,
        score=gov_score,
        raw_score_before_waivers=raw_score if raw_score != gov_score else None,
        deduction_count=0,
        deductions=[],
    )

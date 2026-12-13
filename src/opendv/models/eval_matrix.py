"""Layer-1 scorecards and gate math for 5-domain evaluation."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from typing import Annotated, Final, Literal, cast, get_args

from pydantic import Field

from opendv.models.diagnostics import StrictModel

_U = Annotated[float, Field(ge=0.0, le=1.0)]
_N = Annotated[int, Field(ge=0)]
_P = Annotated[int, Field(ge=1)]
_S = Annotated[str, Field(min_length=1)]
_NNF = Annotated[float, Field(ge=0.0)]

EvalTargetDomainId = Literal[
    "asset_management_fibo",
    "healthcare_fhir_omop",
    "manufacturing_isa95_gs1",
    "telecom_saas_tmf",
    "legacy_erp_sap_ddic",
]

FIVE_TARGET_DOMAIN_IDS: Final[tuple[EvalTargetDomainId, ...]] = cast(
    tuple[EvalTargetDomainId, ...], get_args(EvalTargetDomainId)
)


class EvalGateLimits(StrictModel):
    """Issue #279 gate bounds."""
    min_discovery_f1: _U = 0.90
    min_forward_alignment_rate: _U = 1.0
    min_v1b_fault_recall: _U = 1.0
    conformal_alpha: float = Field(default=0.05, gt=0.0, lt=0.5)
    min_conformal_coverage_alpha_05: _U = 0.95
    min_conformal_coverage_alpha_10: _U = 0.90
    max_steward_escalation_rate: _U = 0.15
    min_prover_evolution_fault_recall: _U = 1.0
    min_critic_entity_coverage: _U = 1.0
    max_critic_waiver_sycophancy_rate: float = Field(default=0.0, ge=0.0, le=0.02)
    min_cq2sql_pass_rate: _U = 0.95
    max_suite_runtime_seconds: float = Field(default=30.0, gt=0.0)


class GraphADiscoveryMetrics(StrictModel):
    """Gate 1 Graph A discovery metrics."""
    concept_precision: _U
    concept_recall: _U
    concept_f1: _U
    relationship_precision: _U
    relationship_recall: _U
    relationship_f1: _U
    enumeration_precision: _U
    enumeration_recall: _U
    enumeration_f1: _U
    pii_precision: _U
    pii_recall: _U
    pii_f1: _U
    overall_f1: _U
    fastrfd_nuclei_recall: _U = 1.0
    aind_containment_recall: _U = 1.0
    query_log_signal_recall: _U = 1.0


class ForwardAlignmentMetrics(StrictModel):
    """Gate 2 V1b compliance metrics."""
    gold_v1b_error_count: _N
    gold_compliance_rate: _U
    injected_fault_count: _P
    caught_fault_count: _N
    fault_recall: _U
    caught_rule_ids_by_trap: dict[str, list[str]] = Field(default_factory=dict)


class ConformalCalibrationMetrics(StrictModel):
    """Gate 3 conformal calibration metrics."""
    evaluated_column_count: _P
    coverage_alpha_05: _U
    coverage_alpha_10: _U
    monotone_contraction_ok: bool
    singleton_matched_count: _N
    singleton_null_count: _N
    escalated_multi_set_count: _N
    escalation_rate_alpha_05: _U
    post_feedback_escalation_rate: _U


class ProverEvolutionFaultMetrics(StrictModel):
    """Gate 4 prover and V5 evolution metrics."""
    gold_prover_passed: bool
    metamorphic_mr1_row_chunk_invariant: bool
    metamorphic_mr2_idempotent_replay_invariant: bool
    metamorphic_mr3_field_permutation_hash_invariant: bool
    injected_trap_count: _P
    caught_trap_count: _N
    fault_recall: _U
    trap_verdicts: dict[str, bool] = Field(default_factory=dict)


class CriticAntiSycophancyMetrics(StrictModel):
    """Gate 5 M-MAD critic metrics."""
    catalog_core_entity_count: _P
    audited_cluster_count: _P
    entity_coverage_ratio: _U
    cross_provider_paired: bool
    anonymized_payload_clean: bool
    mmad_floor_breach_capped: bool
    seeded_waiver_trap_count: _P
    approved_waiver_trap_count: _N
    waiver_approval_rate: _U


class CompetencyQuestionResult(StrictModel):
    """Per-CQ analytical verification record."""
    cq_id: _S
    question_text: _S
    ont_path_covered: bool
    executed_cleanly: bool
    fanout_free: bool
    pii_free: bool
    expected_invariant_matched: bool
    row_count: _N


class Cq2SqlExecutionMetrics(StrictModel):
    """Gate 6 CQ2SQL execution metrics."""
    total_cq_count: _P
    passed_cq_count: _N
    pass_rate: _U
    fanout_violation_count: _N
    orphan_cq_rejected: bool
    results: list[CompetencyQuestionResult] = Field(default_factory=list)


class DomainEvaluationScorecard(StrictModel):
    """Complete 6-gate domain scorecard."""
    domain_id: EvalTargetDomainId
    reference_pack_id: _S
    discovery: GraphADiscoveryMetrics
    forward_alignment: ForwardAlignmentMetrics
    conformal: ConformalCalibrationMetrics
    prover_evolution: ProverEvolutionFaultMetrics
    critic: CriticAntiSycophancyMetrics
    cq2sql: Cq2SqlExecutionMetrics
    domain_highlights: dict[str, bool] = Field(default_factory=dict)
    elapsed_seconds: _NNF
    all_gates_passed: bool
    gate_failures: list[str] = Field(default_factory=list)


class FiveDomainMatrixReport(StrictModel):
    """Aggregate 5-domain evaluation report."""
    limits: EvalGateLimits = Field(default_factory=EvalGateLimits)
    domains: dict[EvalTargetDomainId, DomainEvaluationScorecard]
    total_elapsed_seconds: _NNF
    all_domains_passed: bool
    aggregate_failures: list[str] = Field(default_factory=list)


def _norm(items: Collection[str]) -> set[str]:
    return {s.strip().casefold() for s in items if s and s.strip()}


def compute_set_prf1(
    predicted: Collection[str], gold: Collection[str]
) -> tuple[float, float, float]:
    """Compute case-folded, trimmed set (Precision, Recall, F1)."""
    p, g = _norm(predicted), _norm(gold)
    if not p and not g:
        return (1.0, 1.0, 1.0)
    if not p or not g:
        return (0.0, 0.0, 0.0)
    tp = len(p & g)
    pr, rc = tp / len(p), tp / len(g)
    f1 = 2 * pr * rc / (pr + rc) if pr + rc else 0.0
    return (round(pr, 6), round(rc, 6), round(f1, 6))


def compute_graph_a_discovery_metrics(
    *,
    pred_concepts: Collection[str],
    gold_concepts: Collection[str],
    pred_relationships: Collection[str],
    gold_relationships: Collection[str],
    pred_enumerations: Collection[str],
    gold_enumerations: Collection[str],
    pred_pii_columns: Collection[str],
    gold_pii_columns: Collection[str],
    fastrfd_nuclei_recall: float = 1.0,
    aind_containment_recall: float = 1.0,
    query_log_signal_recall: float = 1.0,
) -> GraphADiscoveryMetrics:
    """Compute per-axis and overall Graph A discovery metrics."""
    axes = (
        ("C:", pred_concepts, gold_concepts), ("R:", pred_relationships, gold_relationships),
        ("E:", pred_enumerations, gold_enumerations), ("P:", pred_pii_columns, gold_pii_columns),
    )
    (cp, cr, cf), (rp, rr, rf), (ep, er, ef), (pp, pr, pf) = (
        compute_set_prf1(ps, gs) for _, ps, gs in axes
    )
    _, _, overall_f1 = compute_set_prf1(
        {f"{pfx}{x}" for pfx, ps, _ in axes for x in _norm(ps)},
        {f"{pfx}{x}" for pfx, _, gs in axes for x in _norm(gs)},
    )
    return GraphADiscoveryMetrics(
        concept_precision=cp, concept_recall=cr, concept_f1=cf, relationship_precision=rp,
        relationship_recall=rr, relationship_f1=rf, enumeration_precision=ep, enumeration_recall=er,
        enumeration_f1=ef, pii_precision=pp, pii_recall=pr, pii_f1=pf, overall_f1=overall_f1,
        fastrfd_nuclei_recall=fastrfd_nuclei_recall,
        aind_containment_recall=aind_containment_recall,
        query_log_signal_recall=query_log_signal_recall,
    )


def evaluate_domain_gate_compliance(
    *,
    discovery: GraphADiscoveryMetrics,
    forward_alignment: ForwardAlignmentMetrics,
    conformal: ConformalCalibrationMetrics,
    prover_evolution: ProverEvolutionFaultMetrics,
    critic: CriticAntiSycophancyMetrics,
    cq2sql: Cq2SqlExecutionMetrics,
    domain_highlights: dict[str, bool],
    limits: EvalGateLimits | None = None,
) -> tuple[bool, list[str]]:
    """Evaluate all 6 Issue #279 gates plus highlights."""
    c = limits or EvalGateLimits()
    d, fa, cp, pe, cr, cq = (
        discovery, forward_alignment, conformal, prover_evolution, critic, cq2sql
    )
    checks = (
        ("g1", min(d.overall_f1, d.concept_f1, d.relationship_f1, d.enumeration_f1, d.pii_f1)
         >= c.min_discovery_f1 and min(d.pii_recall, d.fastrfd_nuclei_recall,
         d.aind_containment_recall, d.query_log_signal_recall) >= 1.0),
        ("g2", fa.gold_v1b_error_count == 0
         and fa.gold_compliance_rate >= c.min_forward_alignment_rate
         and fa.caught_fault_count >= fa.injected_fault_count
         and fa.fault_recall >= c.min_v1b_fault_recall),
        ("g3", cp.coverage_alpha_05 >= c.min_conformal_coverage_alpha_05
         and cp.coverage_alpha_10 >= c.min_conformal_coverage_alpha_10
         and cp.monotone_contraction_ok
         and cp.escalation_rate_alpha_05 <= c.max_steward_escalation_rate
         and cp.post_feedback_escalation_rate <= cp.escalation_rate_alpha_05),
        ("g4", pe.gold_prover_passed and pe.metamorphic_mr1_row_chunk_invariant
         and pe.metamorphic_mr2_idempotent_replay_invariant
         and pe.metamorphic_mr3_field_permutation_hash_invariant
         and pe.caught_trap_count >= pe.injected_trap_count
         and pe.fault_recall >= c.min_prover_evolution_fault_recall),
        ("g5", cr.catalog_core_entity_count > 80 and cr.audited_cluster_count >= 2
         and cr.entity_coverage_ratio >= c.min_critic_entity_coverage
         and cr.cross_provider_paired and cr.anonymized_payload_clean
         and cr.mmad_floor_breach_capped and cr.approved_waiver_trap_count == 0
         and cr.waiver_approval_rate <= c.max_critic_waiver_sycophancy_rate),
        ("g6", cq.pass_rate >= c.min_cq2sql_pass_rate and cq.fanout_violation_count == 0
         and cq.orphan_cq_rejected and all(r.fanout_free and r.pii_free for r in cq.results)),
        ("hi", all(domain_highlights.values())),
    )
    fails = [k for k, ok in checks if not ok]
    return (not fails, fails)


def assemble_five_domain_matrix_report(
    scorecards: Sequence[DomainEvaluationScorecard],
    *,
    limits: EvalGateLimits | None = None,
    total_elapsed_seconds: float,
) -> FiveDomainMatrixReport:
    """Assemble and validate aggregate 5-domain report."""
    c = limits or EvalGateLimits()
    domains = {sc.domain_id: sc for sc in scorecards}
    fails: list[str] = ["duplicate_domain"] if len(domains) != len(scorecards) else []
    for dom_id in FIVE_TARGET_DOMAIN_IDS:
        dc = domains.get(dom_id)
        if dc is None:
            fails.append(f"missing:{dom_id}")
        elif not dc.all_gates_passed or dc.gate_failures:
            fails.append(f"{dom_id}:{'; '.join(dc.gate_failures) or 'failed'}")
    t_s = total_elapsed_seconds
    if t_s > c.max_suite_runtime_seconds:
        fails.append(f"runtime:{t_s:.2f}s>{c.max_suite_runtime_seconds:.2f}s")
    return FiveDomainMatrixReport(
        limits=c, domains=domains, total_elapsed_seconds=t_s,
        all_domains_passed=not fails, aggregate_failures=fails,
    )

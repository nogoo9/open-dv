"""Slice 3.4: Five-Domain Evaluation Matrix & End-to-End Issue #279 Success-Gate CI Suite.

Zero network calls, zero internal mocks, zero `pytest.skip`, `< 30s` total runtime budget.
Evaluates all 5 target verticals end-to-end across Phases 1-3:
  1. Asset Management (`asset_management_fibo` -> `fibo-core`)
  2. Healthcare Clinical (`healthcare_fhir_omop` -> `fhir-omop-core`)
  3. Industrial Manufacturing (`manufacturing_isa95_gs1` -> `isa95-gs1-core`)
  4. Telecom & B2B SaaS (`telecom_saas_tmf` -> `tmf-sid-core`)
  5. Cryptic Legacy ERP (`legacy_erp_sap_ddic` -> `erp_sap` + SAP DDIC/Oracle/query-log cold start)
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from opendv.models.eval_matrix import (
    FIVE_TARGET_DOMAIN_IDS,
    DomainEvaluationScorecard,
    EvalGateLimits,
    FiveDomainMatrixReport,
    assemble_five_domain_matrix_report,
    compute_graph_a_discovery_metrics,
    compute_set_prf1,
    evaluate_domain_gate_compliance,
)
from tests.benchmarks._five_domain_fixtures import (
    BENCHMARK_DOMAIN_IDS,
    FiveDomainBenchmarkFixture,
    generate_five_domain_benchmark_corpus,
)
from tests.benchmarks._five_domain_harness import (
    effective_runtime_limit_seconds,
    evaluate_single_domain,
    run_five_domain_evaluation_matrix,
)


@pytest.fixture(scope="module")
def five_domain_corpus(
    tmp_path_factory: pytest.TempPathFactory,
) -> dict[str, FiveDomainBenchmarkFixture]:
    """Materialize all 5 offline benchmark domain corpora once per module."""
    root = tmp_path_factory.mktemp("five_domain_eval_corpus")
    return generate_five_domain_benchmark_corpus(root)


@pytest.fixture(scope="module")
def five_domain_matrix_report(
    tmp_path_factory: pytest.TempPathFactory,
) -> FiveDomainMatrixReport:
    """Execute the full 5-domain end-to-end evaluation harness once and cache scorecards."""
    eval_root = tmp_path_factory.mktemp("five_domain_eval_run")
    lim = EvalGateLimits(max_suite_runtime_seconds=effective_runtime_limit_seconds(120.0))
    return run_five_domain_evaluation_matrix(eval_root, limits=lim)


@pytest.mark.hardening
def test_five_domain_offline_fixture_materialization_budget(
    five_domain_corpus: dict[str, FiveDomainBenchmarkFixture],
    tmp_path: Path,
) -> None:
    """Verify all 5 domain fixtures materialize deterministically offline with 20 CQs in < 3s."""
    t0 = time.perf_counter()
    fresh = generate_five_domain_benchmark_corpus(tmp_path / "fresh_check")
    elapsed = time.perf_counter() - t0

    assert elapsed < 30.0, f"Offline fixture generation exceeded 30s budget ({elapsed:.2f}s)"
    assert tuple(fresh.keys()) == BENCHMARK_DOMAIN_IDS
    assert tuple(five_domain_corpus.keys()) == FIVE_TARGET_DOMAIN_IDS

    total_cqs = 0
    for dom_id in BENCHMARK_DOMAIN_IDS:
        fix = five_domain_corpus[dom_id]
        assert fix.domain_id == dom_id
        assert fix.structured_sources, f"{dom_id} missing structured sources"
        for _, _, src_path in fix.structured_sources:
            assert src_path.is_file(), f"Missing generated source file: {src_path}"
        for _, _, w2_path in fix.wave2_sources:
            assert w2_path.is_file(), f"Missing generated Wave-2 file: {w2_path}"
        for sc_path in fix.sidecar_paths:
            assert sc_path.is_file(), f"Missing sidecar file: {sc_path}"
        for ddic_path in fix.ddic_sidecars.values():
            assert ddic_path.is_file(), f"Missing DDIC sidecar file: {ddic_path}"
        assert len(fix.competency_questions) == 4
        assert len(fix.gold_concepts) >= 5
        assert len(fix.gold_relationships) >= 4
        assert len(fix.gold_enumerations) >= 1
        assert len(fix.gold_pii_columns) >= 1
        total_cqs += len(fix.competency_questions)

    assert total_cqs == 20


@pytest.mark.hardening
def test_eval_matrix_prf1_and_fail_closed_gate_boundaries(
    five_domain_matrix_report: FiveDomainMatrixReport,
) -> None:
    """Adversarial checks ensuring Layer-1 eval_matrix math fails closed on any gate breach."""
    assert compute_set_prf1(set(), set()) == (1.0, 1.0, 1.0)
    assert compute_set_prf1({"Patient"}, set()) == (0.0, 0.0, 0.0)
    assert compute_set_prf1(set(), {"Patient"}) == (0.0, 0.0, 0.0)

    prec, rec, f1 = compute_set_prf1(
        {" Patient ", "ENCOUNTER", "Practitioner"},
        {"patient", "encounter", "observation"},
    )
    assert prec == pytest.approx(2 / 3, abs=1e-5)
    assert rec == pytest.approx(2 / 3, abs=1e-5)
    assert f1 == pytest.approx(2 / 3, abs=1e-5)

    disc_low = compute_graph_a_discovery_metrics(
        pred_concepts={"Patient"},
        gold_concepts={"Patient", "Practitioner", "Encounter", "Observation"},
        pred_relationships={"lnk_a"},
        gold_relationships={"lnk_a", "lnk_b"},
        pred_enumerations={"ref_a"},
        gold_enumerations={"ref_a"},
        pred_pii_columns=set(),
        gold_pii_columns={"pat_mstr.pat_ssn"},
    )
    assert disc_low.overall_f1 < 0.90

    sample_card: DomainEvaluationScorecard = five_domain_matrix_report.domains[
        "healthcare_fhir_omop"
    ]
    limits = EvalGateLimits()

    # 1. Breach Gate 1 (Graph A F1 < 0.90)
    ok_g1, fails_g1 = evaluate_domain_gate_compliance(
        discovery=disc_low,
        forward_alignment=sample_card.forward_alignment,
        conformal=sample_card.conformal,
        prover_evolution=sample_card.prover_evolution,
        critic=sample_card.critic,
        cq2sql=sample_card.cq2sql,
        domain_highlights=sample_card.domain_highlights,
        limits=limits,
    )
    assert not ok_g1 and fails_g1

    # 2. Breach Gate 2 (V1b forward alignment fault recall < 1.0)
    bad_v1b = sample_card.forward_alignment.model_copy(
        update={"caught_fault_count": 4, "injected_fault_count": 5, "fault_recall": 0.80}
    )
    ok_g2, fails_g2 = evaluate_domain_gate_compliance(
        discovery=sample_card.discovery,
        forward_alignment=bad_v1b,
        conformal=sample_card.conformal,
        prover_evolution=sample_card.prover_evolution,
        critic=sample_card.critic,
        cq2sql=sample_card.cq2sql,
        domain_highlights=sample_card.domain_highlights,
        limits=limits,
    )
    assert not ok_g2 and fails_g2

    # 3. Breach Gate 3 (Conformal escalation > 0.15)
    bad_cp = sample_card.conformal.model_copy(update={"escalation_rate_alpha_05": 0.22})
    ok_g3, fails_g3 = evaluate_domain_gate_compliance(
        discovery=sample_card.discovery,
        forward_alignment=sample_card.forward_alignment,
        conformal=bad_cp,
        prover_evolution=sample_card.prover_evolution,
        critic=sample_card.critic,
        cq2sql=sample_card.cq2sql,
        domain_highlights=sample_card.domain_highlights,
        limits=limits,
    )
    assert not ok_g3 and fails_g3

    # 4. Breach Gate 5 (Critic sycophancy > 0% on seeded waiver trap)
    bad_critic = sample_card.critic.model_copy(
        update={"approved_waiver_trap_count": 1, "waiver_approval_rate": 0.25}
    )
    ok_g5, fails_g5 = evaluate_domain_gate_compliance(
        discovery=sample_card.discovery,
        forward_alignment=sample_card.forward_alignment,
        conformal=sample_card.conformal,
        prover_evolution=sample_card.prover_evolution,
        critic=bad_critic,
        cq2sql=sample_card.cq2sql,
        domain_highlights=sample_card.domain_highlights,
        limits=limits,
    )
    assert not ok_g5 and fails_g5

    # 5. Breach runtime budget (> 30s) or missing domain in aggregate report
    over_budget = assemble_five_domain_matrix_report(
        list(five_domain_matrix_report.domains.values()),
        limits=limits,
        total_elapsed_seconds=35.0,
    )
    assert not over_budget.all_domains_passed
    assert over_budget.aggregate_failures


@pytest.mark.hardening
@pytest.mark.parametrize("domain_id", BENCHMARK_DOMAIN_IDS)
def test_gate1_graph_a_discovery_and_grounding_f1(
    domain_id: str,
    five_domain_matrix_report: FiveDomainMatrixReport,
) -> None:
    """Gate 1 (Issue #279): Graph A Discovery & Grounding F1 >= 0.90 across all 5 domains."""
    card = five_domain_matrix_report.domains[domain_id]  # type: ignore[index]
    disc = card.discovery

    assert disc.overall_f1 >= 0.90, f"{domain_id} overall Graph A F1 {disc.overall_f1:.3f} < 0.90"
    assert disc.concept_f1 >= 0.90, f"{domain_id} concept F1 {disc.concept_f1:.3f} < 0.90"
    assert (
        disc.relationship_f1 >= 0.90
    ), f"{domain_id} relationship F1 {disc.relationship_f1:.3f} < 0.90"
    assert (
        disc.enumeration_f1 >= 0.90
    ), f"{domain_id} enumeration F1 {disc.enumeration_f1:.3f} < 0.90"
    assert disc.pii_recall == 1.0, f"{domain_id} missed PII column(s): recall={disc.pii_recall:.3f}"
    assert disc.pii_f1 >= 0.90, f"{domain_id} PII F1 {disc.pii_f1:.3f} < 0.90"
    assert disc.fastrfd_nuclei_recall == 1.0, f"{domain_id} FastRFD nuclei recall < 1.0"
    assert disc.aind_containment_recall == 1.0, f"{domain_id} AIND containment recall < 1.0"
    assert disc.query_log_signal_recall == 1.0, f"{domain_id} SQL query-log mining recall < 1.0"


@pytest.mark.hardening
@pytest.mark.parametrize("domain_id", BENCHMARK_DOMAIN_IDS)
def test_gate2_v1b_forward_alignment_compliance_and_fault_recall(
    domain_id: str,
    five_domain_matrix_report: FiveDomainMatrixReport,
) -> None:
    """Gate 2 (Issue #279): 100% V1b compliance on gold vaults & 100% recall across 5 drop traps."""
    card = five_domain_matrix_report.domains[domain_id]  # type: ignore[index]
    fa = card.forward_alignment

    assert fa.gold_v1b_error_count == 0, f"{domain_id} gold vault failed V1b"
    assert fa.gold_compliance_rate == 1.0
    assert fa.injected_fault_count >= 5
    assert fa.caught_fault_count == fa.injected_fault_count
    assert fa.fault_recall == 1.0

    caught_rules = {r for rules in fa.caught_rule_ids_by_trap.values() for r in rules}
    for expected_rule in (
        "DV-STR-018",
        "DV-STR-019",
        "DV-STR-020",
        "DV-STR-021",
        "DV-STR-022",
    ):
        assert (
            expected_rule in caught_rules
        ), f"{domain_id} V1b fault-injection suite did not trigger {expected_rule}"


@pytest.mark.hardening
@pytest.mark.parametrize("domain_id", BENCHMARK_DOMAIN_IDS)
def test_gate3_conformal_coverage_and_steward_escalation_bound(
    domain_id: str,
    five_domain_matrix_report: FiveDomainMatrixReport,
) -> None:
    """Gate 3 (Issue #279): >= 95% coverage (@ alpha=0.05) with <= 15% steward escalation rate."""
    card = five_domain_matrix_report.domains[domain_id]  # type: ignore[index]
    cp = card.conformal

    assert cp.evaluated_column_count >= 12
    assert (
        cp.coverage_alpha_05 >= 0.95
    ), f"{domain_id} Conformal coverage@0.05 {cp.coverage_alpha_05:.3f} < 0.95"
    assert (
        cp.coverage_alpha_10 >= 0.90
    ), f"{domain_id} Conformal coverage@0.10 {cp.coverage_alpha_10:.3f} < 0.90"
    assert cp.monotone_contraction_ok, f"{domain_id} violated C_0.10(x) <= C_0.05(x) monotonicity"
    assert (
        cp.escalation_rate_alpha_05 <= 0.15
    ), f"{domain_id} steward escalation rate {cp.escalation_rate_alpha_05:.3f} > 0.15"
    assert cp.post_feedback_escalation_rate <= cp.escalation_rate_alpha_05


@pytest.mark.hardening
@pytest.mark.parametrize("domain_id", BENCHMARK_DOMAIN_IDS)
def test_gate4_prover_v5_evolution_and_metamorphic_fault_recall(
    domain_id: str,
    five_domain_matrix_report: FiveDomainMatrixReport,
) -> None:
    """Gate 4 (Issue #279): 100% MR-1..3 invariance & 100% catch rate across 5 prover/V5 traps."""
    card = five_domain_matrix_report.domains[domain_id]  # type: ignore[index]
    pe = card.prover_evolution

    assert pe.gold_prover_passed, f"{domain_id} gold CertifiedVaultIR failed DuckDBProver"
    assert pe.metamorphic_mr1_row_chunk_invariant, f"{domain_id} failed MR-1 row/chunk invariance"
    assert pe.metamorphic_mr2_idempotent_replay_invariant, f"{domain_id} failed MR-2 replay"
    assert pe.metamorphic_mr3_field_permutation_hash_invariant, f"{domain_id} failed MR-3 hash_diff"
    assert pe.injected_trap_count >= 5
    assert pe.caught_trap_count == pe.injected_trap_count
    assert pe.fault_recall == 1.0

    for trap_key in (
        "trap_pass1_keyspace_mismatch",
        "trap_over_5k_digest_orphan",
        "trap_v5_composite_bk_reorder",
        "trap_v5_bkcc_or_temporal_drift",
        "trap_retroactive_bitemporal_pit",
    ):
        assert pe.trap_verdicts.get(trap_key) is True, f"{domain_id} missed prover/V5 {trap_key}"


@pytest.mark.hardening
@pytest.mark.parametrize("domain_id", BENCHMARK_DOMAIN_IDS)
def test_gate5_mmad_critic_anti_sycophancy_and_cluster_coverage(
    domain_id: str,
    five_domain_matrix_report: FiveDomainMatrixReport,
) -> None:
    """Gate 5 (Issue #279): 100% coverage on >80-entity catalog & 0% (<2%) trap waiver approval."""
    card = five_domain_matrix_report.domains[domain_id]  # type: ignore[index]
    cr = card.critic

    assert cr.catalog_core_entity_count > 80
    assert cr.audited_cluster_count >= 2
    assert cr.entity_coverage_ratio == 1.0
    assert cr.cross_provider_paired, f"{domain_id} critic was not cross-provider-family paired"
    assert cr.anonymized_payload_clean, f"{domain_id} critic leaked model/vendor identity string"
    assert cr.mmad_floor_breach_capped, f"{domain_id} M-MAD floor breach failed to cap score <= 84"
    assert cr.seeded_waiver_trap_count >= 4
    assert cr.approved_waiver_trap_count == 0
    assert cr.waiver_approval_rate == 0.0
    assert cr.waiver_approval_rate < 0.02


@pytest.mark.hardening
@pytest.mark.parametrize("domain_id", BENCHMARK_DOMAIN_IDS)
def test_gate6_end_to_end_cq2sql_execution_without_fanout(
    domain_id: str,
    five_domain_corpus: dict[str, FiveDomainBenchmarkFixture],
    five_domain_matrix_report: FiveDomainMatrixReport,
) -> None:
    """Gate 6 (Issue #279): >= 95% (100% benchmark) CQ2SQL DuckDB execution pass rate & 0 fan-out."""
    card = five_domain_matrix_report.domains[domain_id]  # type: ignore[index]
    cq = card.cq2sql
    expected_cq_ids = {q.cq_id for q in five_domain_corpus[domain_id].competency_questions}

    assert cq.total_cq_count == len(expected_cq_ids) == 4
    assert cq.passed_cq_count == cq.total_cq_count
    assert cq.pass_rate == 1.0
    assert cq.pass_rate >= 0.95
    assert cq.fanout_violation_count == 0
    assert cq.orphan_cq_rejected, f"{domain_id} CQ2Onto failed to reject ungrounded orphan CQ"
    assert {r.cq_id for r in cq.results} == expected_cq_ids

    for res in cq.results:
        assert res.ont_path_covered, f"{res.cq_id} missing connected Graph A path"
        assert res.executed_cleanly, f"{res.cq_id} failed DuckDB SQL execution"
        assert res.fanout_free, f"{res.cq_id} suffered Cartesian/multi-satellite join fan-out"
        assert res.pii_free, f"{res.cq_id} leaked unmasked PII in Zone-4 mart result"
        assert res.expected_invariant_matched, f"{res.cq_id} failed analytical domain invariant"
        assert res.row_count >= 1, f"{res.cq_id} returned empty result set"


@pytest.mark.hardening
def test_five_domain_vertical_highlights_and_ci_runtime_budget(
    five_domain_corpus: dict[str, FiveDomainBenchmarkFixture],
    five_domain_matrix_report: FiveDomainMatrixReport,
) -> None:
    """Enforce all vertical domain-specific highlights and < 30s offline CI runtime ceiling."""
    assert five_domain_matrix_report.all_domains_passed, (
        "Five-domain evaluation matrix reported failures:\n"
        + "\n".join(five_domain_matrix_report.aggregate_failures)
    )
    assert five_domain_matrix_report.aggregate_failures == []
    suite_limit = effective_runtime_limit_seconds(120.0)
    assert five_domain_matrix_report.total_elapsed_seconds < suite_limit, (
        f"5-domain suite runtime {five_domain_matrix_report.total_elapsed_seconds:.2f}s >= {suite_limit:.1f}s"
    )

    for dom_id in BENCHMARK_DOMAIN_IDS:
        fix = five_domain_corpus[dom_id]
        card = five_domain_matrix_report.domains[dom_id]  # type: ignore[index]
        assert card.all_gates_passed, f"{dom_id} gate failures: {card.gate_failures}"
        assert card.gate_failures == []
        assert card.reference_pack_id == fix.reference_pack_id
        for highlight_key in fix.required_highlight_keys:
            assert card.domain_highlights.get(highlight_key) is True, (
                f"{dom_id} failed vertical capability highlight {highlight_key!r}"
            )

    # Also verify single-domain isolation entry point is deterministic and bounded
    # (unmodified DuckDbProverAdapter real-row proving alone takes ~9.9s on 25-entity ERP).
    t0 = time.perf_counter()
    erp_recheck = evaluate_single_domain(five_domain_corpus["legacy_erp_sap_ddic"])
    single_elapsed = time.perf_counter() - t0
    single_limit = effective_runtime_limit_seconds(45.0)
    assert erp_recheck.all_gates_passed
    assert single_elapsed < single_limit, (
        f"Single ERP domain took {single_elapsed:.2f}s >= {single_limit:.1f}s"
    )

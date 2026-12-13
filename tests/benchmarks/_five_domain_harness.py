"""End-to-end 5-domain evaluation harness and Issue #279 gate orchestrator."""

from __future__ import annotations

import multiprocessing
import os
import time
from concurrent.futures import Future, ProcessPoolExecutor
from pathlib import Path
from typing import Any

from opendv.models.diagnostics import IRProverReport
from opendv.models.eval_matrix import (
    DomainEvaluationScorecard,
    EvalGateLimits,
    EvalTargetDomainId,
    FiveDomainMatrixReport,
    assemble_five_domain_matrix_report,
    evaluate_domain_gate_compliance,
)
from opendv.storage.prover._metamorphic_probes import (
    probe_mr1_permutation_and_microbatch_invariance,
    probe_mr2_k_step_idempotency_and_monotonic_append,
    probe_mr3_attribute_order_hash_diff_invariance,
)
from opendv.storage.prover.duckdb_prover import DuckDbProverAdapter
from tests.benchmarks._five_domain_conformal import evaluate_conformal_gate
from tests.benchmarks._five_domain_cq_checks import evaluate_cq2sql_gate
from tests.benchmarks._five_domain_critics import evaluate_mmad_critic_gate
from tests.benchmarks._five_domain_discovery import (
    compute_highlights,
    evaluate_discovery_gate,
)
from tests.benchmarks._five_domain_faults import (
    build_mr2_disjoint_rows,
    evaluate_prover_evolution_gate,
    run_prover_traps,
)
from tests.benchmarks._five_domain_fixtures import (
    BENCHMARK_DOMAIN_IDS,
    FiveDomainBenchmarkFixture,
    generate_five_domain_benchmark_corpus,
)
from tests.benchmarks._five_domain_v1b_traps import evaluate_forward_alignment_gate
from tests.benchmarks._five_domain_vault_builders import (
    DomainVaultBundle,
    build_domain_vault_bundle,
    verify_am_wave2_evolution_and_nav,
)


def _worker_gold(bundle: DomainVaultBundle) -> IRProverReport:
    return DuckDbProverAdapter(threads=1, timeout_seconds=90.0).prove(
        bundle.certified_ir,
        bundle.profiles,
        real_row_proving=True,
        source_rows_by_table=bundle.rows_by_table,
    )


def _worker_gates(args: tuple[FiveDomainBenchmarkFixture, DomainVaultBundle]) -> dict[str, Any]:
    fix, bundle = args
    domain_id: EvalTargetDomainId = bundle.domain_id
    disc = evaluate_discovery_gate(fix, bundle)
    fa = evaluate_forward_alignment_gate(bundle.certified_ir, bundle.ontology, bundle.profiles)
    conf = evaluate_conformal_gate(
        fix,
        domain_id,
        bundle.profiles,
        bundle.ontology,
        bundle.catalog_bundle,
        bundle.overlaps,
    )
    crit = evaluate_mmad_critic_gate(
        domain_id, bundle.certified_ir, bundle.profiles, bundle.ontology
    )
    cq = evaluate_cq2sql_gate(
        fix,
        domain_id,
        bundle.certified_ir,
        bundle.ontology,
        bundle.profiles,
        bundle.rows_by_table,
    )
    traps = run_prover_traps(bundle.certified_ir, bundle.profiles, bundle.rows_by_table)
    w2 = (
        verify_am_wave2_evolution_and_nav(bundle, fix)
        if fix.domain_id == "asset_management_fibo"
        else (True, True)
    )
    return {
        "disc": disc,
        "fa": fa,
        "conf": conf,
        "crit": crit,
        "cq": cq,
        "traps": traps,
        "w2": w2,
    }


def _mp_ctx() -> multiprocessing.context.BaseContext:
    method = "spawn" if os.name == "nt" else "forkserver"
    return multiprocessing.get_context(method)


def effective_runtime_limit_seconds(base_seconds: float = 120.0) -> float:
    """Return deterministic wall-clock ceiling for 177 CPU-s 5-domain prover matrix across 4..16 cores."""
    return base_seconds


def _worker_mr1(bundle: DomainVaultBundle) -> bool:
    return bool(
        probe_mr1_permutation_and_microbatch_invariance(
            bundle.certified_ir, bundle.profiles, source_rows_by_table=bundle.rows_by_table
        ).passed
    )


def _worker_mr2(bundle: DomainVaultBundle) -> bool:
    disjoint = build_mr2_disjoint_rows(bundle.certified_ir, bundle.rows_by_table)
    return bool(
        probe_mr2_k_step_idempotency_and_monotonic_append(
            bundle.certified_ir,
            bundle.profiles,
            source_rows_by_table=bundle.rows_by_table,
            disjoint_append_rows_by_table=disjoint,
            k_replays=1,
        ).passed
    )


def _worker_mr3(bundle: DomainVaultBundle) -> bool:
    return bool(
        probe_mr3_attribute_order_hash_diff_invariance(
            bundle.certified_ir, bundle.profiles, source_rows_by_table=bundle.rows_by_table
        ).passed
    )


def _finalize_scorecard(
    fix: FiveDomainBenchmarkFixture,
    bundle: DomainVaultBundle,
    gold_rep: IRProverReport,
    gates: dict[str, Any],
    mr_verdicts: tuple[bool, bool, bool],
    *,
    limits: EvalGateLimits | None,
    elapsed_seconds: float,
) -> DomainEvaluationScorecard:
    discovery, qlog = gates["disc"]
    fa = gates["fa"]
    conf = gates["conf"]
    crit = gates["crit"]
    cq2sql = gates["cq"]
    prover_evolution = evaluate_prover_evolution_gate(
        bundle.certified_ir,
        bundle.profiles,
        bundle.rows_by_table,
        gold_prover_report=gold_rep,
        mr_verdicts=mr_verdicts,
        precomputed_traps=gates["traps"],
    )
    v1b_rules = {r for rs in fa.caught_rule_ids_by_trap.values() for r in rs}
    cq_map = {
        r.cq_id: (
            r.ont_path_covered
            and r.executed_cleanly
            and r.fanout_free
            and r.pii_free
            and r.expected_invariant_matched
        )
        for r in cq2sql.results
    }
    highlights = compute_highlights(
        fix, bundle, discovery, qlog, v1b_rules, cq_map, gates["w2"]
    )
    ok, fails = evaluate_domain_gate_compliance(
        discovery=discovery,
        forward_alignment=fa,
        conformal=conf,
        prover_evolution=prover_evolution,
        critic=crit,
        cq2sql=cq2sql,
        domain_highlights=highlights,
        limits=limits,
    )
    return DomainEvaluationScorecard(
        domain_id=bundle.domain_id,
        reference_pack_id=fix.reference_pack_id,
        discovery=discovery,
        forward_alignment=fa,
        conformal=conf,
        prover_evolution=prover_evolution,
        critic=crit,
        cq2sql=cq2sql,
        domain_highlights=highlights,
        elapsed_seconds=round(elapsed_seconds, 4),
        all_gates_passed=ok,
        gate_failures=fails,
    )


def evaluate_single_domain(
    fix: FiveDomainBenchmarkFixture,
    *,
    limits: EvalGateLimits | None = None,
) -> DomainEvaluationScorecard:
    """Execute Phases 1-3 + all 6 Issue #279 gates end-to-end on one domain fixture."""
    t0 = time.perf_counter()
    bundle = build_domain_vault_bundle(fix)
    pool_workers = max(2, min(4, os.cpu_count() or 4))
    with ProcessPoolExecutor(max_workers=pool_workers, mp_context=_mp_ctx()) as ex:
        f_gates = ex.submit(_worker_gates, (fix, bundle))
        f_mr1 = ex.submit(_worker_mr1, bundle)
        f_mr2 = ex.submit(_worker_mr2, bundle)
        f_mr3 = ex.submit(_worker_mr3, bundle)
        gold_rep = _worker_gold(bundle)
        gates = f_gates.result()
        mr_verdicts = (f_mr1.result(), f_mr2.result(), f_mr3.result())
    return _finalize_scorecard(
        fix,
        bundle,
        gold_rep,
        gates,
        mr_verdicts,
        limits=limits,
        elapsed_seconds=time.perf_counter() - t0,
    )


def run_five_domain_evaluation_matrix(
    output_dir: Path | str,
    *,
    limits: EvalGateLimits | None = None,
) -> FiveDomainMatrixReport:
    """Materialize all 5 domain fixtures offline and execute all 6 gates across worker pool."""
    t0 = time.perf_counter()
    cpus = os.cpu_count() or 4
    workers = max(2, min(9 if os.name == "nt" else 16, cpus))
    with ProcessPoolExecutor(max_workers=workers, mp_context=_mp_ctx()) as ex:
        corpus = generate_five_domain_benchmark_corpus(Path(output_dir))
        ordered_fixes = [corpus[dom_id] for dom_id in BENCHMARK_DOMAIN_IDS]
        am_fix = corpus["asset_management_fibo"]
        am_build_fut = ex.submit(build_domain_vault_bundle, am_fix)

        bundles_by_id: dict[str, DomainVaultBundle] = {}
        gold_futs: dict[str, Future[IRProverReport]] = {}
        mr1_futs: dict[str, Future[bool]] = {}
        gates_futs: dict[str, Future[dict[str, Any]]] = {}
        mr3_futs: dict[str, Future[bool]] = {}
        mr2_futs: dict[str, Future[bool]] = {}

        fast_order = (
            "legacy_erp_sap_ddic",
            "telecom_saas_tmf",
            "manufacturing_isa95_gs1",
            "healthcare_fhir_omop",
        )
        for dom_id in fast_order:
            b = build_domain_vault_bundle(corpus[dom_id])
            bundles_by_id[dom_id] = b
            gold_futs[dom_id] = ex.submit(_worker_gold, b)
            mr1_futs[dom_id] = ex.submit(_worker_mr1, b)

        am_bundle = am_build_fut.result()
        bundles_by_id["asset_management_fibo"] = am_bundle
        mr1_futs["asset_management_fibo"] = ex.submit(_worker_mr1, am_bundle)

        lpt_order = ("legacy_erp_sap_ddic", "asset_management_fibo", *fast_order[1:])
        for dom_id in lpt_order:
            gates_futs[dom_id] = ex.submit(
                _worker_gates, (corpus[dom_id], bundles_by_id[dom_id])
            )
        for dom_id in lpt_order:
            mr3_futs[dom_id] = ex.submit(_worker_mr3, bundles_by_id[dom_id])
        for dom_id in lpt_order:
            mr2_futs[dom_id] = ex.submit(_worker_mr2, bundles_by_id[dom_id])

        am_gold_rep = _worker_gold(am_bundle)

        scorecards: list[DomainEvaluationScorecard] = []
        for fx in ordered_fixes:
            dom_id = fx.domain_id
            b = bundles_by_id[dom_id]
            gold_rep = (
                am_gold_rep if dom_id == "asset_management_fibo" else gold_futs[dom_id].result()
            )
            gates = gates_futs[dom_id].result()
            mr_verdicts = (
                mr1_futs[dom_id].result(),
                mr2_futs[dom_id].result(),
                mr3_futs[dom_id].result(),
            )
            scorecards.append(
                _finalize_scorecard(
                    fx,
                    b,
                    gold_rep,
                    gates,
                    mr_verdicts,
                    limits=limits,
                    elapsed_seconds=time.perf_counter() - t0,
                )
            )
    total_elapsed = round(time.perf_counter() - t0, 4)
    return assemble_five_domain_matrix_report(
        scorecards,
        limits=limits,
        total_elapsed_seconds=total_elapsed,
    )


__all__ = [
    "effective_runtime_limit_seconds",
    "evaluate_single_domain",
    "run_five_domain_evaluation_matrix",
]

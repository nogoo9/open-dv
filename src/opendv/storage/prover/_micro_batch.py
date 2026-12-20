"""Micro-batched offline DuckDB planning, lazy row loading, and verdict aggregation (D16).

Strictly Layer 2a: imports only opendv.models, duckdb, stdlib, and sibling storage modules.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import replace
from typing import Any

import duckdb

from opendv.models.competency import CompetencyQuestionSpec, CqExecutionProofResult
from opendv.models.diagnostics import (
    CqProofStatus,
    IRProverReport,
    RealDataCheckStatus,
    RealDataRuleResult,
    VerifierDiagnostic,
)
from opendv.models.modeling_preferences import ProvingRowStorePort
from opendv.models.ontology import GraphAOntology
from opendv.models.policy import CegarPolicy
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.storage.prover._metamorphic_probes import (
    prepare_bronze_rows,
    run_metamorphic_suite,
    run_vault_batch,
)
from opendv.storage.prover._micro_batch_plan import (
    MICRO_BATCH_TABLE_LIMIT,
    CqResolverFn,
    MicroBatch,
    MicroBatchPlan,
)
from opendv.storage.prover._micro_batch_planner import plan_micro_batches
from opendv.storage.prover._real_data_prover import run_real_data_proof_pass
from opendv.storage.prover.dyn_invariants import run_all_dyn_invariants
from opendv.storage.prover.edge_batches import run_adversarial_batches
from opendv.storage.sql_ast_verifier import SqlAstVerifier
from opendv.storage.sql_compiler._ddl_common import qualify_name
from opendv.storage.sql_compiler.compiler import CompiledSqlBundle, SqlGlotVaultCompiler

_LOGGER = logging.getLogger(__name__)
_RowsMap = Mapping[str, Sequence[Mapping[str, Any]]]
_DigestsMap = Mapping[str, Mapping[str, Sequence[int]]]
_CappedMap = Mapping[str, Sequence[str]]
_CeRow = dict[str, str | int | float | None]
_REAL_RANK: dict[RealDataCheckStatus, int] = {
    "DISABLED_BY_USER": 0, "PASS_FULL": 1, "PASS_SAMPLE_BOUNDED": 2,
    "SKIPPED_PARTIAL_SAMPLE": 3, "FAIL": 4,
}


def _ce_edge_key(ce: Mapping[str, str | int | float | None]) -> tuple[str, str] | None:
    rid, ent = ce.get("rule_id"), ce.get("entity_name")
    tgt = ce.get("hub_name") if rid == "DV-DYN-007" else ce.get("parent_name")
    if isinstance(ent, str) and isinstance(tgt, str) and rid in ("DV-DYN-006", "DV-DYN-007"):
        return (rid, f"{ent}->{tgt}")
    return None


def _load_batch_inputs(
    table_ids: Sequence[str], *, source_rows_by_table: _RowsMap | None,
    table_sample_flags: Mapping[str, bool] | None, target_key_digests_by_table: _DigestsMap | None,
    capped_digest_keys_by_table: _CappedMap | None, proving_salt: bytes | str | None,
    proving_row_store: ProvingRowStorePort | None,
) -> tuple[
    _RowsMap | None,
    Mapping[str, bool] | None,
    _DigestsMap | None,
    _CappedMap | None,
    bytes | str | None,
]:
    tset = set(table_ids)
    if source_rows_by_table is not None:
        return (
            {t: source_rows_by_table[t] for t in table_ids if t in source_rows_by_table} or None,
            {t: table_sample_flags[t] for t in table_ids if t in table_sample_flags}
            if table_sample_flags is not None else None,
            {t: v for t, v in target_key_digests_by_table.items() if t in tset} or None
            if target_key_digests_by_table is not None else None,
            {t: v for t, v in capped_digest_keys_by_table.items() if t in tset} or None
            if capped_digest_keys_by_table is not None else None,
            proving_salt,
        )
    if proving_row_store is None or not table_ids:
        return (
            None, table_sample_flags, target_key_digests_by_table,
            capped_digest_keys_by_table, proving_salt,
        )
    detail_fn = getattr(proving_row_store, "load_sample_details_for_batch", None)
    if callable(detail_fn) and target_key_digests_by_table is None:
        rows, flags, digs, capped = detail_fn(table_ids)
        salt = (
            proving_salt if proving_salt is not None
            else proving_row_store.load_tables_for_batch(())[2]
        )
        return (
            rows or None,
            {**table_sample_flags, **flags} if table_sample_flags is not None else (flags or None),
            digs or None,
            {**capped_digest_keys_by_table, **capped}
            if capped_digest_keys_by_table is not None else (capped or None),
            salt,
        )
    rows, flags, salt = proving_row_store.load_tables_for_batch(table_ids)
    return (
        rows or None,
        {**table_sample_flags, **flags} if table_sample_flags is not None else (flags or None),
        target_key_digests_by_table, capped_digest_keys_by_table,
        proving_salt if proving_salt is not None else salt,
    )


def _merge_real_rule(
    prev: RealDataRuleResult | None, cur: RealDataRuleResult
) -> RealDataRuleResult:
    if prev is None:
        return cur
    winner = cur if _REAL_RANK[cur.status] > _REAL_RANK[prev.status] else prev
    counts = {**prev.table_row_counts, **cur.table_row_counts}
    return RealDataRuleResult(
        status=winner.status, detail=winner.detail, table_row_counts=counts,
        consequence=winner.consequence or prev.consequence or cur.consequence,
        verified_edges=list(dict.fromkeys([*prev.verified_edges, *cur.verified_edges])),
        skipped_edges=list(dict.fromkeys([*prev.skipped_edges, *cur.skipped_edges])),
    )


def _dedup_diags(diags: Sequence[VerifierDiagnostic]) -> list[VerifierDiagnostic]:
    seen: set[tuple[str, str, str, str]] = set()
    out: list[VerifierDiagnostic] = []
    for d in diags:
        if (k := (d.gate, d.rule_id, d.entity_name, d.message)) not in seen:
            seen.add(k)
            out.append(d)
    return out


def _cap_counterexamples(
    primary: Sequence[_CeRow], secondary: Sequence[_CeRow], limit: int = 25
) -> list[_CeRow]:
    """Keep <=limit counterexamples preserving distinct (rule_id, entity) primary FAILs."""
    rows = [*primary, *secondary]
    if len(rows) <= limit:
        return rows
    kept: list[_CeRow] = []
    seen: set[tuple[str, str]] = set()
    rest: list[_CeRow] = []
    for r in rows:
        key = (str(r.get("rule_id") or ""), str(r.get("entity_name") or r.get("entity") or ""))
        if key[0] and key not in seen and len(kept) < limit:
            seen.add(key)
            kept.append(r)
        else:
            rest.append(r)
    kept.extend(rest[: max(0, limit - len(kept))])
    return kept


def _invalid_esat_names(ir: CertifiedVaultIR) -> set[str]:
    links_by_name = {lk.link_name: lk for lk in ir.links}
    bad: set[str] = set()
    for sat in ir.satellites:
        if sat.sat_kind != "ESAT":
            continue
        parent_lnk = links_by_name.get(sat.parent_name)
        parent_fks = {p.fk_col_name for p in parent_lnk.participants} if parent_lnk else set()
        if parent_lnk is None or not sat.driving_keys or not (set(sat.driving_keys) < parent_fks):
            bad.add(sat.sat_name)
    return bad


def _skip_invalid_esat_dml(
    ir: CertifiedVaultIR, bdl: CompiledSqlBundle, bad_esats: Collection[str]
) -> CompiledSqlBundle:
    """Drop load DML for ESATs failing driving_keys ⊂ Link FKs so DV-STR-007 stays primary."""
    if not bad_esats:
        return bdl
    bad_fq = {
        qualify_name(s.zone_id, s.sat_name, bdl.physical_aliases)
        for s in ir.satellites
        if s.sat_name in bad_esats
    }
    kept = [
        stmt
        for stmt in bdl.dml_statements
        if not (
            "_prev_hk" in stmt
            and any(stmt.lstrip().startswith(f"INSERT INTO {fq} ") for fq in bad_fq)
        )
    ]
    return replace(bdl, dml_statements=kept) if len(kept) < len(bdl.dml_statements) else bdl


def execute_micro_batched_proof(
    certified_ir: CertifiedVaultIR, profiles: Sequence[SourceProfile], *,
    compiler: SqlGlotVaultCompiler, ast_verifier: SqlAstVerifier,
    timed_conn: Callable[[float], AbstractContextManager[duckdb.DuckDBPyConnection]],
    timeout_seconds: float, scrub_fn: Callable[[str], str], cq_resolver: CqResolverFn,
    cq_executor: Callable[
        [
            duckdb.DuckDBPyConnection, CompetencyQuestionSpec,
            GraphAOntology, CertifiedVaultIR, Mapping[str, str],
        ],
        CqExecutionProofResult,
    ],
    policy: CegarPolicy = "balanced", source_rows_by_table: _RowsMap | None = None,
    table_sample_flags: Mapping[str, bool] | None = None, real_row_proving: bool = True,
    target_key_digests_by_table: _DigestsMap | None = None,
    capped_digest_keys_by_table: _CappedMap | None = None, proving_salt: bytes | str | None = None,
    proving_row_store: ProvingRowStorePort | None = None, ontology: GraphAOntology | None = None,
    prior_ir: CertifiedVaultIR | None = None, prior_ontology: GraphAOntology | None = None,
    prior_cq_statuses: Mapping[str, CqProofStatus] | None = None,
    carried_forward_cq_ids: Collection[str] = (),
    run_metamorphic: bool = False, max_tables: int = MICRO_BATCH_TABLE_LIMIT,
) -> IRProverReport:
    """Slice IR into <=max_tables batches before compile/AST checks and aggregate verdicts."""
    plan = plan_micro_batches(
        certified_ir, max_tables=max_tables, ontology=ontology,
        carried_forward_cq_ids=carried_forward_cq_ids, prior_ir=prior_ir,
        prior_ontology=prior_ontology, prior_cq_statuses=prior_cq_statuses,
        cq_resolver=cq_resolver,
    )
    pto = max(0.05, timeout_seconds / 2.0 if real_row_proving else timeout_seconds)
    cq_by_id = {cq.cq_id: cq for cq in (ontology.competency_questions if ontology else ())}
    pit_by_name = {pb.object_name: pb for pb in certified_ir.pit_bridges}
    dyn_agg, p1_agg, p2_agg = dict[str, bool](), dict[str, bool](), dict[str, RealDataRuleResult]()
    ast_agg: list[VerifierDiagnostic] = [
        VerifierDiagnostic(
            gate="V6",
            rule_id=(
                "DV-DYN-015"
                if (pb := pit_by_name.get(nm)) is not None and pb.object_kind == "PIT"
                else "DV-DYN-014"
            ),
            severity="ADVISORY",
            entity_name=nm,
            waivable=True,
            message=(
                f"Z3/Z4 object '{nm}' full closure exceeds single-slice table limit "
                f"({max_tables}); deferred to Step-7 estate SQL pack."
            ),
        )
        for nm in plan.deferred_z3_objects
    ]
    smells_agg: list[VerifierDiagnostic] = []
    ce_p1: list[_CeRow] = []
    ce_p2: list[_CeRow] = []
    cq_bools, cq_statuses, mr_agg = dict[str, bool](), dict[str, CqProofStatus](), dict[str, bool]()

    for batch in plan.batches:
        # Slice strictly BEFORE compile() and verify_sql().
        bad_esats = _invalid_esat_names(batch.ir)
        eff_ir = (
            batch.ir.model_copy(
                update={
                    "information_marts": [
                        m
                        for m in batch.ir.information_marts
                        if not (m.view_kind == "ESAT_INTERVALS" and m.root_entity in bad_esats)
                    ]
                }
            )
            if bad_esats
            else batch.ir
        )
        bdl = _skip_invalid_esat_dml(eff_ir, compiler.compile(eff_ir), bad_esats)
        ast_agg.extend(ast_verifier.verify_sql(bdl.full_sql, "duckdb_local", ir=eff_ir))
        fri: dict[str, set[str]] = {}
        try:
            with timed_conn(pto) as c1:
                bs = run_adversarial_batches(
                    c1, eff_ir, profiles, bdl, source_rows_by_table=None, policy=policy,
                )
                p1, ce1 = run_all_dyn_invariants(
                    c1, eff_ir, bdl.physical_aliases, bdl.stg_hd_col_map,
                    bs, failed_ri_edges_out=fri, truncated_parents=batch.truncated_entities,
                )
                smells = bs.empirical_smells
        except duckdb.Error as exc:
            p1 = {"DV-DYN-004": False}
            ce1 = [{"rule_id": "DV-DYN-004", "error": scrub_fn(str(exc))}]
            smells, fri = [], {}

        sr, sf, td, cd, salt = (
            _load_batch_inputs(
                batch.table_ids, source_rows_by_table=source_rows_by_table,
                table_sample_flags=table_sample_flags,
                target_key_digests_by_table=target_key_digests_by_table,
                capped_digest_keys_by_table=capped_digest_keys_by_table,
                proving_salt=proving_salt,
                proving_row_store=proving_row_store if real_row_proving else None,
            )
            if (
                real_row_proving
                or (source_rows_by_table is not None and (batch.cq_ids or run_metamorphic))
            )
            else (None, None, None, None, proving_salt)
        )
        p2: dict[str, RealDataRuleResult] = {}
        ce2: list[_CeRow] = []
        if not real_row_proving:
            p2 = {"DV-DYN-ALL": RealDataRuleResult(
                status="DISABLED_BY_USER",
                detail=(
                    "Real-row proving disabled by caller; duplicate BKs, cast failures, "
                    "unexpected NULLs, and empirical churn will only be caught in Step 7."
                ),
            )}
        elif sr and any(sr.get(b.source_table_id) for b in eff_ir.bronze_tables):
            try:
                with timed_conn(pto) as c2:
                    p2, ce2 = run_real_data_proof_pass(
                        c2, eff_ir, profiles, bdl, source_rows_by_table=sr,
                        table_sample_flags=sf, target_key_digests_by_table=td,
                        capped_digest_keys_by_table=cd, proving_salt=salt,
                        truncated_parents=batch.truncated_entities,
                    )
            except duckdb.Error as exc:
                sc = scrub_fn(str(exc))
                p2["DV-DYN-004"] = RealDataRuleResult(status="FAIL", detail=sc)
                ce2.append({"rule_id": "DV-DYN-004", "error": sc})

        batch_dyn, sup_r, sup_e = dict(p1), set[str](), set[tuple[str, str]]()
        for rid, res in p2.items():
            if res.status == "FAIL":
                batch_dyn[rid] = False
            elif rid in ("DV-DYN-006", "DV-DYN-007"):
                vs = set(res.verified_edges)
                sup_e.update((rid, ek) for ek in vs)
                if res.status == "PASS_FULL":
                    batch_dyn[rid] = True
                    sup_r.add(rid)
                elif fri.get(rid, set()) <= vs:
                    batch_dyn[rid] = True
        fce = (
            [c for c in ce1 if c.get("rule_id") not in sup_r and _ce_edge_key(c) not in sup_e]
            if sup_r or sup_e else ce1
        )
        for rid, ok in p1.items():
            p1_agg[rid] = p1_agg.get(rid, True) and ok
        for rid, ok in batch_dyn.items():
            dyn_agg[rid] = dyn_agg.get(rid, True) and ok
        for rid, res in p2.items():
            p2_agg[rid] = _merge_real_rule(p2_agg.get(rid), res)
        smells_agg.extend(smells)
        ce_p1.extend(fce)
        ce_p2.extend(ce2)

        if ontology is not None and batch.cq_ids:
            brows = prepare_bronze_rows(eff_ir, profiles, sr)
            try:
                with timed_conn(timeout_seconds) as c_cq:
                    run_vault_batch(c_cq, eff_ir, bdl, brows, bdl.dml_statements)
                    for cid in batch.cq_ids:
                        res_cq = cq_executor(
                            c_cq, cq_by_id[cid], ontology, eff_ir, bdl.physical_aliases
                        )
                        cq_bools[cid] = cq_bools.get(cid, True) and res_cq.passed
                        cq_statuses[cid] = "PASSED" if cq_bools[cid] else "FAILED"
            except duckdb.Error as exc:
                ce_p2.append({"rule_id": "DV-DYN-CQ", "error": scrub_fn(str(exc))})
                for cid in batch.cq_ids:
                    cq_bools[cid] = False
                    cq_statuses[cid] = "FAILED"

        if run_metamorphic and not bad_esats:
            suite = run_metamorphic_suite(batch.ir, profiles, source_rows_by_table=sr)
            for mk, mv in suite.results.items():
                mr_agg[mk] = mr_agg.get(mk, True) and mv.passed
        elif run_metamorphic and bad_esats:
            _LOGGER.warning(
                "Skipping metamorphic suite for batch due to invalid ESATs: %s",
                sorted(bad_esats),
            )

    for cid in plan.invalid_cq_ids:
        cq_bools[cid] = False
        cq_statuses[cid] = "FAILED"
    for cid in plan.carried_forward_cq_ids:
        cq_statuses[cid] = "CARRIED_FORWARD_CLEAN"
    for cid in plan.deferred_cq_ids:
        cq_statuses[cid] = "DEFERRED_TO_ESTATE_SQL_PACK"

    return IRProverReport(
        dyn_results=dyn_agg, ast_violations=_dedup_diags(ast_agg),
        empirical_smells=_dedup_diags(smells_agg),
        counterexamples=_cap_counterexamples(ce_p2, ce_p1, limit=25),
        schema_proof_results=p1_agg, real_data_proof_results=p2_agg,
        cq_proof_results=cq_bools, cq_proof_statuses=cq_statuses,
        metamorphic_results=mr_agg,
    )


__all__ = [
    "MICRO_BATCH_TABLE_LIMIT",
    "MicroBatch",
    "MicroBatchPlan",
    "execute_micro_batched_proof",
    "plan_micro_batches",
]

"""Gate 6 CQ2Onto coverage, orphan rejection & DuckDB CQ2SQL proof checks."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import duckdb

from opendv.models.competency import CompetencyQuestionSpec as ModelCqSpec
from opendv.models.eval_matrix import (
    CompetencyQuestionResult,
    Cq2SqlExecutionMetrics,
    EvalTargetDomainId,
)
from opendv.models.ontology import GraphAOntology
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.storage.prover._cq_sql_prover import (
    execute_and_prove_cq_sql,
    verify_raw_cq_sql_against_grain,
)
from opendv.storage.prover._metamorphic_probes import (
    open_duckdb_conn,
    prepare_bronze_rows,
    run_vault_batch,
)
from opendv.storage.prover.duckdb_prover import DuckDbProverAdapter
from opendv.storage.sql_compiler._ddl_common import (
    qualify_name,
    resolve_bridge_hop_columns,
    resolve_pit_bridge_columns,
)
from opendv.verifier._cq_ontology_coverage import verify_cq_ontology_coverage
from tests.benchmarks._five_domain_fixtures import FiveDomainBenchmarkFixture

_Z00 = "UNHEX('0000000000000000000000000000000000000000000000000000000000000000')"
_PII_SENTINELS = (
    "900-12-",
    "@stewardship.example.org",
    "@factory.example.com",
    "@telco.example.com",
    "@erp.example.de",
    "de-tax-",
)


def _qent(ir: CertifiedVaultIR, name: str, aliases: Mapping[str, str]) -> str:
    zone = "Z4"
    for h in ir.hubs:
        if h.hub_name == name:
            zone = h.zone_id
    for k in ir.links:
        if k.link_name == name:
            zone = k.zone_id
    for s in ir.satellites:
        if s.sat_name == name:
            zone = s.zone_id
    for b in ir.business_rule_sats:
        if b.sat_name == name:
            zone = b.zone_id
    for p in ir.pit_bridges:
        if p.object_name == name:
            zone = p.zone_id
    for m in ir.information_marts:
        if m.view_name == name:
            zone = m.zone_id
    return qualify_name(zone, name, aliases)


def _fetch_rows_and_cols(
    conn: duckdb.DuckDBPyConnection, sql: str
) -> tuple[list[str], list[tuple[Any, ...]]]:
    cur = conn.execute(sql)
    cols = [d[0] for d in (cur.description or ())]
    return cols, cur.fetchall()


def _scan_pii_free(
    cols: Sequence[str],
    rows: Sequence[tuple[Any, ...]],
    gold_pii_cols: frozenset[str],
) -> bool:
    pii_names = {c.split(".", 1)[-1].casefold() for c in gold_pii_cols}
    if any(col.casefold() in pii_names or col.casefold().endswith("_pii") for col in cols):
        return False
    for row in rows:
        for val in row:
            if val is not None:
                s = str(val).casefold()
                if any(tok in s for tok in _PII_SENTINELS):
                    return False
    return True


def _build_specialized_sql(
    cq_id: str, ir: CertifiedVaultIR, al: Mapping[str, str]
) -> tuple[str, list[str]]:
    def q(n: str) -> str:
        return _qent(ir, n, al)

    if cq_id == "CQ-AM-01":
        sql = (
            f"SELECT f.filer_cik, s.isin, MAX(m.breach_severity) AS breach_severity "
            f"FROM {q('vw_institutional_filer_current')} f "
            f"JOIN {q('lnk_holding')} lh ON f.hk_institutional_filer = lh.hk_institutional_filer "
            f"JOIN {q('vw_security_current')} s ON lh.hk_security = s.hk_security "
            f"JOIN {q('lnk_security_issuer')} ls ON ls.hk_security = s.hk_security "
            f"JOIN {q('vw_issuer_current')} i ON ls.hk_issuer = i.hk_issuer "
            f"JOIN {q('lnk_esg_security')} les ON les.hk_security = s.hk_security "
            f"JOIN {q('lnk_esg_mandate')} lem ON lem.hk_esg_rating = les.hk_esg_rating "
            f"JOIN {q('vw_mandate_rule_current')} m ON m.hk_mandate_rule = lem.hk_mandate_rule "
            f"WHERE m.breach_severity = 'HARD_BREACH' "
            f"AND f.hk_institutional_filer <> {_Z00} AND s.hk_security <> {_Z00} "
            f"AND i.hk_issuer <> {_Z00} "
            f"GROUP BY f.filer_cik, s.isin"
        )
        return sql, ["filer_cik", "isin"]

    if cq_id == "CQ-AM-03":
        sql = (
            f"SELECT lh.holding_id, CAST(bv.custodian_fee_usd AS DOUBLE) AS custodian_fee_usd, "
            f"CAST(bv.haircut_adj_mv_usd AS DOUBLE) AS haircut_adj_mv_usd "
            f"FROM {q('lnk_holding')} lh "
            f"JOIN {q('bv_sat_holding_economics')} bv ON lh.hk_holding = bv.hk_holding "
            f"WHERE lh.hk_holding <> {_Z00}"
        )
        return sql, ["holding_id"]

    if cq_id == "CQ-HC-02":
        sql = (
            f"SELECT o.observation_id, m.loinc_code, CAST(m.val_num AS DOUBLE) AS val_num, "
            f"m.ucum_cd FROM {q('vw_observation_current')} o "
            f"JOIN {q('mas_observation_component')} m ON o.hk_observation = m.hk_observation "
            f"WHERE o.hk_observation <> {_Z00} AND m.loinc_code IN ('8480-6', '8462-4')"
        )
        return sql, ["observation_id", "loinc_code"]

    if cq_id == "CQ-MFG-01":
        brg = next(p for p in ir.pit_bridges if p.object_kind == "BRIDGE")
        _, root_hk, hops = resolve_bridge_hop_columns(brg, ir, 255)
        comp_hk = hops[0].brg_to_hub_hk_col or "hk_part"
        sql = (
            f"SELECT DISTINCT rp.gtin AS root_gtin, cp.gtin AS component_gtin, b.recursion_depth "
            f"FROM {q(brg.object_name)} b "
            f"JOIN {q('vw_part_current')} rp ON b.{root_hk} = rp.hk_part "
            f"JOIN {q('vw_part_current')} cp ON b.{comp_hk} = cp.hk_part "
            f"WHERE rp.hk_part <> {_Z00} AND cp.hk_part <> {_Z00}"
        )
        return sql, ["root_gtin", "component_gtin", "recursion_depth"]

    if cq_id == "CQ-MFG-02":
        sql = (
            f"SELECT wo.wo_id, CAST(wo.gross_qty AS DOUBLE) AS gross_qty, "
            f"CAST(bv.scrap_yield_ratio AS DOUBLE) AS scrap_yield_ratio "
            f"FROM {q('vw_work_order_current')} wo "
            f"JOIN {q('bv_sat_work_order_yield')} bv ON wo.hk_work_order = bv.hk_work_order "
            f"WHERE wo.hk_work_order <> {_Z00}"
        )
        return sql, ["wo_id"]

    if cq_id == "CQ-TEL-01":
        pit = next(p for p in ir.pit_bridges if p.object_name == "pit_lnk_account_subscription")
        _, root_hk, targets = resolve_pit_bridge_columns(pit, ir, 255)
        t0, t1 = targets[0], targets[1]
        sql = (
            f"SELECT sub.subscription_id, CAST(sc.mrr_usd AS DOUBLE) AS mrr_usd, "
            f"CAST(sl.sla_uptime_pct AS DOUBLE) AS sla_uptime_pct "
            f"FROM {q(pit.object_name)} p "
            f"JOIN {q('lnk_account_subscription')} ls ON p.{root_hk} = ls.hk_account_subscription "
            f"JOIN {q('vw_subscription_current')} sub ON ls.hk_subscription = sub.hk_subscription "
            f"JOIN {q(t0[0])} sc ON p.{t0[1]} = sc.{root_hk} AND p.{t0[2]} = sc.load_dts "
            f"JOIN {q(t1[0])} sl ON p.{t1[1]} = sl.{root_hk} AND p.{t1[2]} = sl.load_dts "
            f"WHERE sub.hk_subscription <> {_Z00} "
            f"QUALIFY ROW_NUMBER() OVER (PARTITION BY sub.subscription_id ORDER BY p.snapshot_dts DESC) = 1"
        )
        return sql, ["subscription_id"]

    if cq_id == "CQ-TEL-02":
        sql = (
            f"SELECT so.msisdn_e164 AS orig_msisdn_e164, d.imei, "
            f"SUM(t.duration_sec) AS duration_sec, SUM(t.bytes_transferred) AS bytes_transferred "
            f"FROM {q('t_lnk_cdr_usage')} t "
            f"JOIN {q('vw_subscriber_current')} so ON t.hk_subscriber_orig = so.hk_subscriber "
            f"JOIN {q('vw_device_current')} d ON t.hk_device = d.hk_device "
            f"WHERE so.hk_subscriber <> {_Z00} AND d.hk_device <> {_Z00} "
            f"GROUP BY so.msisdn_e164, d.imei"
        )
        return sql, ["orig_msisdn_e164", "imei"]

    if cq_id == "CQ-TEL-04":
        sql = (
            f"SELECT a.account_uuid, MAX(a.seat_limit) AS seat_limit, "
            f"SUM(CAST(w.mrr_delta_usd AS DOUBLE)) AS mrr_delta_usd "
            f"FROM {q('vw_account_current')} a "
            f"JOIN {q('lnk_webhook_account')} lw ON a.hk_account = lw.hk_account "
            f"JOIN {q('vw_webhook_event_current')} w ON lw.hk_webhook_event = w.hk_webhook_event "
            f"WHERE a.hk_account <> {_Z00} GROUP BY a.account_uuid"
        )
        return sql, ["account_uuid"]

    raise ValueError(f"Unsupported specialized CQ id: {cq_id}")


def _check_domain_invariant(
    cq_id: str, cols: Sequence[str], rows: Sequence[tuple[Any, ...]]
) -> bool:
    if not rows:
        return False
    idx = {c.casefold(): i for i, c in enumerate(cols)}
    if cq_id == "CQ-AM-02":
        return len(rows) >= 2 and all(float(r[idx["nav_per_share"]]) > 0 for r in rows)
    if cq_id == "CQ-AM-03":
        return len(rows) == 24 and all(float(r[idx["custodian_fee_usd"]]) > 0 for r in rows)
    if cq_id == "CQ-HC-01":
        return len(rows) >= 20
    if cq_id == "CQ-HC-02":
        loincs = {str(r[idx["loinc_code"]]) for r in rows}
        return len(rows) == 60 and loincs == {"8480-6", "8462-4"}
    if cq_id == "CQ-MFG-01":
        depths = [int(r[idx["recursion_depth"]]) for r in rows]
        return bool(depths) and max(depths) <= 6
    if cq_id == "CQ-MFG-02":
        wo1 = [r for r in rows if str(r[idx["wo_id"]]) == "WO-00001"]
        return (
            len(rows) == 24
            and bool(wo1)
            and wo1[0][idx["scrap_yield_ratio"]] is None
            and any(r[idx["scrap_yield_ratio"]] is not None for r in rows)
        )
    if cq_id == "CQ-TEL-01":
        return len(rows) == 18 and all(
            float(r[idx["mrr_usd"]]) > 0 and float(r[idx["sla_uptime_pct"]]) > 99.0 for r in rows
        )
    if cq_id == "CQ-TEL-03":
        tiers = {str(r[idx["msisdn_e164"]]): str(r[idx["service_tier"]]) for r in rows}
        return tiers.get("+14155550103") == "ENTERPRISE"
    if cq_id == "CQ-TEL-04":
        return len(rows) == 6 and all(int(r[idx["seat_limit"]]) >= 50 for r in rows)
    if cq_id == "CQ-ERP-01":
        return any(str(r[idx["kunnr"]]) == "0000100001" for r in rows)
    if cq_id == "CQ-ERP-04":
        return any(str(r[idx["cjk_rank"]]) in ("VIP_A", "STD_B") for r in rows)
    return True


def evaluate_cq2sql_gate(
    fix: FiveDomainBenchmarkFixture,
    domain_id: EvalTargetDomainId,
    ir: CertifiedVaultIR,
    ontology: GraphAOntology,
    profiles: Sequence[SourceProfile],
    rows_by_table: dict[str, list[dict[str, Any]]],
) -> Cq2SqlExecutionMetrics:
    """Evaluate Gate 6: CQ2Onto coverage, orphan CQ rejection, DuckDB CQ2SQL & domain oracles."""
    _ = domain_id
    ont_diags = verify_cq_ontology_coverage(ontology)
    bad_cq_ids = {
        d.entity_name
        for d in ont_diags
        if d.severity in ("ERROR", "BLOCKER") and d.entity_name
    }

    # Verify negative test: orphan CQ lacking Graph A anchor/link edge must raise ONT-AP-006.
    orphan_cq = ModelCqSpec(
        cq_id="CQ-ORPHAN-99",
        question_text="Orphan unmapped metric without Graph A anchor concept.",
        anchor_concept_uri=f"{ontology.domain_namespace}/NonExistentGhostEntity",
        required_concept_uris=[f"{ontology.domain_namespace}/NonExistentGhostEntity"],
        required_relationship_uris=[f"{ontology.domain_namespace}/lnk_missing_ghost"],
    )
    orphan_ont = ontology.model_copy(
        update={"competency_questions": [*ontology.competency_questions, orphan_cq]}
    )
    orphan_rejected = any(
        d.rule_id == "ONT-AP-006" and d.entity_name == "CQ-ORPHAN-99"
        for d in verify_cq_ontology_coverage(orphan_ont)
    )

    specialized = {
        "CQ-AM-01",
        "CQ-AM-03",
        "CQ-HC-02",
        "CQ-MFG-01",
        "CQ-MFG-02",
        "CQ-TEL-01",
        "CQ-TEL-02",
        "CQ-TEL-04",
    }
    prover = DuckDbProverAdapter()
    comp = prover._compiler.compile(ir)
    brows = prepare_bronze_rows(ir, profiles, rows_by_table)

    results: list[CompetencyQuestionResult] = []
    fanout_violations = 0
    conn = open_duckdb_conn()
    try:
        run_vault_batch(conn, ir, comp, brows, comp.dml_statements)
        model_cqs_by_id = {c.cq_id: c for c in ontology.competency_questions}
        for b_cq in fix.competency_questions:
            ont_ok = b_cq.cq_id not in bad_cq_ids
            if b_cq.cq_id in specialized:
                sql_str, grain = _build_specialized_sql(b_cq.cq_id, ir, comp.physical_aliases)
                proof = verify_raw_cq_sql_against_grain(conn, sql_str, grain, cq_id=b_cq.cq_id)
            else:
                mc = model_cqs_by_id[b_cq.cq_id]
                proof = execute_and_prove_cq_sql(
                    conn, mc, ontology, ir, aliases=comp.physical_aliases
                )
            if proof.passed and proof.sql:
                cols, rows = _fetch_rows_and_cols(conn, proof.sql)
                pii_ok = _scan_pii_free(cols, rows, fix.gold_pii_columns)
                inv_ok = _check_domain_invariant(b_cq.cq_id, cols, rows)
            else:
                pii_ok, inv_ok = True, False

            fanout_ok = proof.passed and not proof.fanout_detected
            if not fanout_ok:
                fanout_violations += 1
            results.append(
                CompetencyQuestionResult(
                    cq_id=b_cq.cq_id,
                    question_text=b_cq.question_text,
                    ont_path_covered=ont_ok,
                    executed_cleanly=proof.passed,
                    fanout_free=fanout_ok,
                    pii_free=pii_ok,
                    expected_invariant_matched=inv_ok,
                    row_count=proof.row_count,
                )
            )
    finally:
        conn.close()

    passed_cnt = sum(
        1
        for r in results
        if (
            r.ont_path_covered
            and r.executed_cleanly
            and r.fanout_free
            and r.pii_free
            and r.expected_invariant_matched
            and r.row_count >= 1
        )
    )
    total_cnt = len(results)
    return Cq2SqlExecutionMetrics(
        total_cq_count=total_cnt,
        passed_cq_count=passed_cnt,
        pass_rate=round(passed_cnt / total_cnt, 6),
        fanout_violation_count=fanout_violations,
        orphan_cq_rejected=orphan_rejected,
        results=results,
    )

"""Isolated Gate V6 real-data runtime prover (`real_data_proof`).

Strictly Layer 2a: imports only opendv.models, duckdb, stdlib, and prover/compiler helpers.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import duckdb

from opendv.models.diagnostics import RealDataCheckStatus, RealDataRuleResult
from opendv.models.sources import ColumnProfile, SourceProfile
from opendv.models.vault_ir_certified import (
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedVaultIR,
)
from opendv.storage.prover._batch_probes import exec_statements
from opendv.storage.prover._dyn_sat_checks import (
    _sat_sem_and_where,
    query_counterexamples,
)
from opendv.storage.prover._dyn_sat_hints import (
    build_edge_rule_result as _edge_res,
)
from opendv.storage.prover._dyn_sat_hints import (
    collect_rule_source_table_ids,
    project_pii_token_for_type,
    suggest_sat_004_remediation,
)
from opendv.storage.prover._dyn_sat_hints import (
    make_rule_result as _rr,
)
from opendv.storage.prover._row_insert import (
    collect_downstream_cast_types,
    project_bronze_pii_for_downstream,
)
from opendv.storage.prover.dyn_invariants import run_all_dyn_invariants
from opendv.storage.prover.edge_batches import (
    AdversarialBatchSummary,
    _insert_rows,
    _table_counts,
)
from opendv.storage.sql_compiler._ddl_common import (
    planned_exclusion_sets,
    qualify_name,
)
from opendv.storage.sql_compiler._ddl_common import (
    quote_ident as _qi,
)
from opendv.storage.sql_compiler.compiler import CompiledSqlBundle
from opendv.storage.sql_compiler.dialect_hashing import zero_key_hex_sql


def _all_complete(tids: Sequence[str], flags: Mapping[str, bool]) -> bool:
    return bool(tids) and all(flags.get(t, False) is True for t in tids)


def _rule_pass_status(
    rule_tids: Sequence[str],
    flags: Mapping[str, bool],
    pass_st: RealDataCheckStatus = "PASS_SAMPLE_BOUNDED",
) -> RealDataCheckStatus:
    return "PASS_FULL" if (not rule_tids or _all_complete(rule_tids, flags)) else pass_st


def _eval_004(
    conn: duckdb.DuckDBPyConnection,
    ir: CertifiedVaultIR,
    aliases: Mapping[str, str],
    hd_map: Mapping[tuple[str, str], str],
    profs: Mapping[str, dict[str, ColumnProfile]],
    pii_cols: set[str],
    pass_st: RealDataCheckStatus,
    counts: dict[str, int],
) -> tuple[RealDataRuleResult, list[dict[str, str | int | float | None]]]:
    _, _, excluded_sats = planned_exclusion_sets(ir)
    stg_by_tbl = {s.source_table_id: s for s in ir.staging_views}
    z00, zff = zero_key_hex_sql("duckdb", is_error=False), zero_key_hex_sql("duckdb", is_error=True)
    ce: list[dict[str, str | int | float | None]] = []
    hints: list[str] = []

    for sat in ir.satellites:
        if sat.sat_name in excluded_sats or sat.sat_kind == "MAS" or bool(sat.child_dependent_keys):
            continue
        if sat.sat_kind not in ("STANDARD", "PII", "EXT"):
            continue
        sf, p_hk = qualify_name(sat.zone_id, sat.sat_name, aliases), sat.columns[0].name
        q_phk = _qi(p_hk)
        q_app = _qi(sat.applied_dts_col) if (sat.is_bitemporal and sat.applied_dts_col) else None
        bcol = f", {q_app}" if q_app else ""
        g_cols = f"{q_phk}, load_dts{bcol}"
        sat_dups = query_counterexamples(
            conn,
            f"SELECT {g_cols}, COUNT(*) AS cnt FROM {sf} GROUP BY {g_cols} HAVING COUNT(*) > 1",
            pii_cols,
        )

        stg = stg_by_tbl.get(sat.source_table_id)
        stg_dups: list[dict[str, str | int | float | None]] = []
        stg_f = qualify_name("Z1", stg.view_name, aliases) if stg else ""
        hd_c = hd_map.get((stg.view_name, sat.sat_name), "hash_diff") if stg else "hash_diff"
        q_hdc = _qi(hd_c)
        stg_g = f"src.{q_phk}, src.load_dts" + (f", src.{q_app}" if q_app else "")
        stg_w = f"src.{q_phk} <> {z00} AND src.{q_phk} <> {zff}"
        if stg is not None and sat.hash_recipe is not None:
            _, sem, stg_w = _sat_sem_and_where(sat, stg, p_hk, z00, zff)
            if not (sem and sem.dedup_order_cols):
                stg_dups = query_counterexamples(
                    conn,
                    f"SELECT src.{q_phk} AS parent_hk, COUNT(DISTINCT src.{q_hdc}) "
                    f"AS distinct_variants FROM {stg_f} AS src WHERE {stg_w} "
                    f"GROUP BY {stg_g} HAVING COUNT(DISTINCT src.{q_hdc}) > 1",
                    pii_cols,
                )
        if sat_dups or stg_dups:
            ce.extend({"rule_id": "DV-DYN-004", **r} for r in (sat_dups or stg_dups))
            fix_text, ce_hint = suggest_sat_004_remediation(
                conn,
                sat,
                sf,
                g_cols,
                stg,
                (stg_f, stg_g, stg_w, hd_c),
                (bool(sat_dups), bool(stg_dups)),
                profs.get(sat.source_table_id, {}),
            )
            if fix_text is not None and ce_hint is not None:
                hints.append(fix_text)
                ce.append(ce_hint)

    if ce:
        detail = "Satellite duplicate parent_hk/load_dts detected on real rows." + (
            f" Suggested fix: {hints[0]}" if hints else ""
        )
        return _rr("FAIL", detail, counts), ce
    return _rr(pass_st, "Satellite uniqueness verified across STANDARD/PII/EXT.", counts), []


def _eval_ri_gates(
    conn: duckdb.DuckDBPyConnection,
    ir: CertifiedVaultIR,
    aliases: Mapping[str, str],
    hubs: Mapping[str, CertifiedHubSpec],
    links: Mapping[str, CertifiedLinkSpec],
    flags: Mapping[str, bool],
    pii_cols: set[str],
    pass_st: RealDataCheckStatus,
    counts: dict[str, int],
) -> tuple[RealDataRuleResult, RealDataRuleResult, list[dict[str, str | int | float | None]]]:
    _, _, excluded_sats = planned_exclusion_sets(ir)
    ce: list[dict[str, str | int | float | None]] = []

    d7_ex, d7_sk, d7_fl, d7_ok = 0, 0, 0, True
    d7_verified: list[str] = []
    d7_skipped: list[str] = []
    d7_failed: set[str] = set()
    for lk in links.values():
        lf, hk = qualify_name(lk.zone_id, lk.link_name, aliases), lk.columns[0].name
        c_ok = _all_complete([sb.table_id for sb in lk.source_bindings], flags)
        for p in lk.participants:
            if (hub := hubs.get(p.hub_name)) is None:
                continue
            edge_key = f"{lk.link_name}->{p.hub_name}"
            h_ok = _all_complete([sb.table_id for sb in hub.source_bindings], flags)
            if not h_ok:
                d7_sk += 1
                d7_skipped.append(edge_key)
                continue
            d7_ex += 1
            d7_ok = d7_ok and c_ok
            hf, h_hk = qualify_name(hub.zone_id, hub.hub_name, aliases), hub.columns[0].name
            q_hk, q_fk, q_hhk = _qi(hk), _qi(p.fk_col_name), _qi(h_hk)
            orphans = query_counterexamples(
                conn,
                f"SELECT l.{q_hk} AS link_hk, l.{q_fk} AS missing_fk FROM {lf} AS l "
                f"LEFT JOIN {hf} AS h ON l.{q_fk} = h.{q_hhk} WHERE h.{q_hhk} IS NULL",
                pii_cols,
            )
            if orphans:
                d7_fl += 1
                d7_failed.add(edge_key)
                hint = (
                    f"Link '{lk.link_name}' -> Hub '{p.hub_name}' ({p.fk_col_name}) has "
                    f"orphan FKs: bind every Link source table to Hub '{p.hub_name}' with "
                    "matching BK/BKCC."
                )
                ce.extend(
                    {
                        "rule_id": "DV-DYN-007",
                        "entity_name": lk.link_name,
                        "hub_name": p.hub_name,
                        "fk_col": p.fk_col_name,
                        "remediation_hint": hint,
                        **r,
                    }
                    for r in orphans
                )
            elif c_ok and h_ok:
                d7_verified.append(edge_key)
            else:
                d7_skipped.append(edge_key)

    d7_skipped_u = list(dict.fromkeys(d7_skipped))
    d7_verified_u = [
        e for e in dict.fromkeys(d7_verified) if e not in d7_failed and e not in d7_skipped_u
    ]
    res007 = _edge_res(
        d7_ex,
        d7_sk,
        d7_fl,
        d7_ok,
        pass_st,
        counts,
        "DV-DYN-007 Link->Hub",
        "partial parent sample" if d7_sk else "Link->Hub",
        "Orphan Link FKs referencing unsampled parent Hub rows will only be caught in Step 7.",
        verified_edges=d7_verified_u,
        skipped_edges=d7_skipped_u,
    )

    d6_s, d6_c, d6_sk, d6_fl, d6_ok = 0, 0, 0, 0, True
    d6_verified: list[str] = []
    d6_skipped: list[str] = []
    d6_failed: set[str] = set()
    for sat in ir.satellites:
        if sat.sat_name in excluded_sats:
            continue
        p_h, p_l = hubs.get(sat.parent_name), links.get(sat.parent_name)
        if p_h is not None:
            p_zone, p_name, pk_c = p_h.zone_id, p_h.hub_name, p_h.columns[0].name
            p_tids = [sb.table_id for sb in p_h.source_bindings]
        elif p_l is not None:
            p_zone, p_name, pk_c = p_l.zone_id, p_l.link_name, p_l.columns[0].name
            p_tids = [sb.table_id for sb in p_l.source_bindings]
        else:
            continue
        edge_key = f"{sat.sat_name}->{sat.parent_name}"
        sat_ok = flags.get(sat.source_table_id, False) is True
        is_same, p_ok = sat.source_table_id in set(p_tids), _all_complete(p_tids, flags)
        if not is_same and not p_ok:
            d6_sk += 1
            d6_skipped.append(edge_key)
            continue
        pf = qualify_name(p_zone, p_name, aliases)
        sf, p_hk = qualify_name(sat.zone_id, sat.sat_name, aliases), sat.columns[0].name
        q_phk, q_pkc = _qi(p_hk), _qi(pk_c)
        orphans = query_counterexamples(
            conn,
            f"SELECT s.{q_phk} AS orphan_hk FROM {sf} AS s "
            f"LEFT JOIN {pf} AS p ON s.{q_phk} = p.{q_pkc} WHERE p.{q_pkc} IS NULL",
            pii_cols,
        )
        if orphans:
            d6_fl += 1
            d6_failed.add(edge_key)
            hint = (
                f"Satellite '{sat.sat_name}' -> '{sat.parent_name}' has orphan parent keys: "
                f"bind '{sat.source_table_id}' to '{sat.parent_name}' with matching BK/BKCC."
            )
            ce.extend(
                {
                    "rule_id": "DV-DYN-006",
                    "entity_name": sat.sat_name,
                    "parent_name": sat.parent_name,
                    "remediation_hint": hint,
                    **r,
                }
                for r in orphans
            )
        else:
            if is_same:
                d6_s += 1
                d6_ok = d6_ok and sat_ok
            else:
                d6_c += 1
                d6_ok = d6_ok and sat_ok and p_ok
            if sat_ok and p_ok:
                d6_verified.append(edge_key)
            else:
                d6_skipped.append(edge_key)

    d6_skipped_u = list(dict.fromkeys(d6_skipped))
    d6_verified_u = [
        e for e in dict.fromkeys(d6_verified) if e not in d6_failed and e not in d6_skipped_u
    ]
    res006 = _edge_res(
        d6_s + d6_c,
        d6_sk,
        d6_fl,
        d6_ok,
        pass_st,
        counts,
        "DV-DYN-006 Satellite->Parent",
        f"{d6_s} same-source, {d6_c} cross-source",
        "Cross-source Satellite->Parent RI on partial samples is deferred to Step 7.",
        verified_edges=d6_verified_u,
        skipped_edges=d6_skipped_u,
    )
    return res006, res007, ce


def run_real_data_proof_pass(
    conn: duckdb.DuckDBPyConnection,
    ir: CertifiedVaultIR,
    profiles: Sequence[SourceProfile],
    bundle: CompiledSqlBundle,
    *,
    source_rows_by_table: Mapping[str, Sequence[Mapping[str, Any]]],
    table_sample_flags: Mapping[str, bool] | None = None,
) -> tuple[dict[str, RealDataRuleResult], list[dict[str, str | int | float | None]]]:
    """Execute isolated Gate V6 real-data proof pass against unmodified CertifiedVaultIR."""
    pii_cols: set[str] = {c.name for b in ir.bronze_tables for c in b.columns if c.is_pii}
    cast_targets = collect_downstream_cast_types(ir)
    col_profs: dict[str, dict[str, ColumnProfile]] = {}
    for prof in profiles:
        for tbl in prof.tables:
            col_profs[tbl.table_id] = {c.col_name: c for c in tbl.columns}
            pii_cols.update(cp.col_name for cp in tbl.columns if cp.pii_tags)

    exec_statements(conn, bundle.ddl_statements)
    counts: dict[str, int] = {}
    for b in ir.bronze_tables:
        raw_rows = source_rows_by_table.get(b.source_table_id, ())
        counts[b.source_table_id] = len(raw_rows)
        if raw_rows:
            b_full = qualify_name("Z0", b.table_name, bundle.physical_aliases)
            proj = [
                {
                    c.name: project_pii_token_for_type(
                        project_bronze_pii_for_downstream(
                            r.get(c.name),
                            c.logical_type,
                            cast_targets.get((b.source_table_id, c.name)),
                        ),
                        c.logical_type,
                    )
                    for c in b.columns
                }
                for r in raw_rows
            ]
            _insert_rows(conn, b_full, [c.name for c in b.columns], proj)

    exec_statements(conn, bundle.dml_statements)
    cnt_before = _table_counts(conn, ir, bundle.physical_aliases)
    exec_statements(conn, bundle.dml_statements)
    cnt_after = _table_counts(conn, ir, bundle.physical_aliases)
    deltas = {k: cnt_after.get(k, 0) - cnt_before.get(k, 0) for k in cnt_before}

    summary = AdversarialBatchSummary(
        batch2_deltas=deltas,
        boundary_shift_ok=True,
        bitemporal_proof_ok=True,
        brk02b_ok=True,
        pii_columns=pii_cols,
    )
    dyn_res, base_ce = run_all_dyn_invariants(
        conn,
        ir,
        bundle.physical_aliases,
        bundle.stg_hd_col_map,
        summary,
        skip_rules=frozenset({"DV-DYN-004", "DV-DYN-006", "DV-DYN-007"}),
    )

    flags = dict(table_sample_flags or {})
    pass_st: RealDataCheckStatus = (
        "PASS_FULL"
        if _all_complete([b.source_table_id for b in ir.bronze_tables], flags)
        else "PASS_SAMPLE_BOUNDED"
    )
    rule_tids = collect_rule_source_table_ids(ir)
    results: dict[str, RealDataRuleResult] = {
        rid: RealDataRuleResult(
            status=_rule_pass_status(rule_tids.get(rid, ()), flags, pass_st) if ok else "FAIL",
            detail=f"{rid} {'verified' if ok else 'failed'} on real rows.",
            table_row_counts=counts,
        )
        for rid, ok in sorted(dyn_res.items())
        if rid not in ("DV-DYN-004", "DV-DYN-006", "DV-DYN-007")
    }

    results["DV-DYN-004"], ce004 = _eval_004(
        conn,
        ir,
        bundle.physical_aliases,
        bundle.stg_hd_col_map,
        col_profs,
        pii_cols,
        _rule_pass_status(rule_tids.get("DV-DYN-004", ()), flags, pass_st),
        counts,
    )
    planned_hubs, excluded_links, _ = planned_exclusion_sets(ir)
    hubs = {h.hub_name: h for h in ir.hubs if h.hub_name not in planned_hubs}
    links = {lk.link_name: lk for lk in ir.links if lk.link_name not in excluded_links}
    results["DV-DYN-006"], results["DV-DYN-007"], ri_ce = _eval_ri_gates(
        conn, ir, bundle.physical_aliases, hubs, links, flags, pii_cols, pass_st, counts
    )
    return results, [*ce004, *ri_ce, *(c for c in base_ce if c.get("rule_id") != "DV-DYN-004")][:25]


__all__ = ["project_pii_token_for_type", "run_real_data_proof_pass"]

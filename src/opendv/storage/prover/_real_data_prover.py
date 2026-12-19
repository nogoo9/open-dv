"""Isolated Gate V6 real-data runtime prover (`real_data_proof`).

Strictly Layer 2a: imports only opendv.models, duckdb, stdlib, and prover/compiler helpers.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, TypedDict

import duckdb

from opendv.models.diagnostics import RealDataCheckStatus, RealDataRuleResult
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir_certified import (
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedVaultIR,
)
from opendv.storage.prover._batch_probes import exec_bundle_ddl, exec_statements, q_fed, resolve_fed
from opendv.storage.prover._digest_ri_prover import (
    DigestEdgeResult,
    evaluate_digest_link_to_hub_edge,
    evaluate_digest_sat_to_hub_edge,
)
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
        g_cols = f"{q_phk}, load_dts" + (f", {q_app}" if q_app else "")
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
                conn, sat, sf, g_cols, stg, (stg_f, stg_g, stg_w, hd_c),
                (bool(sat_dups), bool(stg_dups)), profs.get(sat.source_table_id, {}),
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


class _DigestKw(TypedDict):
    source_rows_by_table: Mapping[str, Sequence[Mapping[str, Any]]]
    table_sample_flags: Mapping[str, bool]
    target_key_digests_by_table: Mapping[str, Mapping[str, Sequence[int]]]
    capped_digest_keys_by_table: Mapping[str, Sequence[str]]
    proving_salt: bytes | str
    col_profs_by_table: Mapping[str, Mapping[str, ColumnProfile]]
    tbl_profs_by_id: Mapping[str, TableProfile]
    pii_cols: set[str]


@dataclass(slots=True)
class _RiAcc:
    ok: bool = True
    ex: int = 0
    sk: int = 0
    fl: int = 0
    same: int = 0
    verified: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: set[str] = field(default_factory=set)

    def apply_digest(
        self,
        res: DigestEdgeResult,
        edge: str,
        ce: list[dict[str, str | int | float | None]],
    ) -> None:
        if res.outcome == "PASS_BOUNDED":
            self.ex += 1
            self.ok = False
            self.verified.append(edge)
        elif res.outcome == "FAIL":
            self.ex += 1
            self.fl += 1
            self.failed.add(edge)
            ce.extend(res.counterexamples)
        else:
            self.sk += 1
            self.skipped.append(edge)

    def edges(self) -> tuple[list[str], list[str]]:
        sk_u = list(dict.fromkeys(self.skipped))
        vf_u = [e for e in dict.fromkeys(self.verified) if e not in self.failed and e not in sk_u]
        return vf_u, sk_u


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
    *,
    digest_kw: _DigestKw | None = None,
    truncated_parents: frozenset[str] = frozenset(),
) -> tuple[RealDataRuleResult, RealDataRuleResult, list[dict[str, str | int | float | None]]]:
    _, _, excluded_sats = planned_exclusion_sets(ir)
    fed = resolve_fed(ir)
    ce: list[dict[str, str | int | float | None]] = []

    d7 = _RiAcc()
    for lk in links.values():
        lf, hk = qualify_name(lk.zone_id, lk.link_name, aliases), lk.columns[0].name
        c_ok = _all_complete([sb.table_id for sb in lk.source_bindings], flags)
        for p in lk.participants:
            if (hub := hubs.get(p.hub_name)) is None:
                continue
            edge = f"{lk.link_name}->{p.hub_name}"
            h_trunc = hub.hub_name in truncated_parents
            h_tids = [sb.table_id for sb in hub.source_bindings]
            h_ok = (not h_trunc) and _all_complete(h_tids, flags)
            if not h_ok:
                if not h_trunc and digest_kw is not None:
                    d7.apply_digest(
                        evaluate_digest_link_to_hub_edge(ir, lk, hub, p.fk_col_name, **digest_kw),
                        edge, ce,
                    )
                else:
                    d7.sk += 1
                    d7.skipped.append(edge)
                continue
            d7.ex += 1
            d7.ok = d7.ok and c_ok
            hf, h_hk = q_fed(hub.zone_id, hub.hub_name, aliases, ir, fed), hub.columns[0].name
            q_hk, q_fk, q_hhk = _qi(hk), _qi(p.fk_col_name), _qi(h_hk)
            orphans = query_counterexamples(
                conn,
                f"SELECT l.{q_hk} AS link_hk, l.{q_fk} AS missing_fk FROM {lf} AS l "
                f"LEFT JOIN {hf} AS h ON l.{q_fk} = h.{q_hhk} WHERE h.{q_hhk} IS NULL",
                pii_cols,
            )
            if orphans:
                d7.fl += 1
                d7.failed.add(edge)
                hint = (
                    f"Link '{lk.link_name}' -> Hub '{p.hub_name}' ({p.fk_col_name}) has "
                    f"orphan FKs: bind every Link source table to Hub '{p.hub_name}' with "
                    "matching BK/BKCC."
                )
                ce.extend(
                    {
                        "rule_id": "DV-DYN-007", "entity_name": lk.link_name,
                        "hub_name": p.hub_name, "fk_col": p.fk_col_name,
                        "remediation_hint": hint, **r,
                    }
                    for r in orphans
                )
            elif c_ok and h_ok:
                d7.verified.append(edge)
            else:
                d7.skipped.append(edge)

    d7_vf, d7_sk_u = d7.edges()
    res007 = _edge_res(
        d7.ex, d7.sk, d7.fl, d7.ok, pass_st, counts,
        "DV-DYN-007 Link->Hub",
        "partial parent sample" if d7.sk else "Link->Hub",
        "Orphan Link FKs referencing unsampled parent Hub rows will only be caught in Step 7.",
        verified_edges=d7_vf, skipped_edges=d7_sk_u,
    )

    d6 = _RiAcc()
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
        edge = f"{sat.sat_name}->{sat.parent_name}"
        sat_ok = flags.get(sat.source_table_id, False) is True
        p_trunc = sat.parent_name in truncated_parents
        is_same = sat.source_table_id in set(p_tids)
        p_ok = (not p_trunc) and _all_complete(p_tids, flags)
        if not is_same and not p_ok:
            if p_h is not None and not p_trunc and digest_kw is not None:
                d6.apply_digest(
                    evaluate_digest_sat_to_hub_edge(ir, sat, p_h, **digest_kw), edge, ce
                )
            else:
                d6.sk += 1
                d6.skipped.append(edge)
            continue
        pf = (
            q_fed(p_zone, p_name, aliases, ir, fed)
            if p_h is not None
            else qualify_name(p_zone, p_name, aliases)
        )
        sf, p_hk = qualify_name(sat.zone_id, sat.sat_name, aliases), sat.columns[0].name
        q_phk, q_pkc = _qi(p_hk), _qi(pk_c)
        orphans = query_counterexamples(
            conn,
            f"SELECT s.{q_phk} AS orphan_hk FROM {sf} AS s "
            f"LEFT JOIN {pf} AS p ON s.{q_phk} = p.{q_pkc} WHERE p.{q_pkc} IS NULL",
            pii_cols,
        )
        if orphans:
            d6.fl += 1
            d6.failed.add(edge)
            hint = (
                f"Satellite '{sat.sat_name}' -> '{sat.parent_name}' has orphan parent keys: "
                f"bind '{sat.source_table_id}' to '{sat.parent_name}' with matching BK/BKCC."
            )
            ce.extend(
                {
                    "rule_id": "DV-DYN-006", "entity_name": sat.sat_name,
                    "parent_name": sat.parent_name, "remediation_hint": hint, **r,
                }
                for r in orphans
            )
        else:
            if is_same:
                d6.same += 1
                d6.ok = d6.ok and sat_ok
            else:
                d6.ex += 1
                d6.ok = d6.ok and sat_ok and p_ok
            if sat_ok and p_ok:
                d6.verified.append(edge)
            else:
                d6.skipped.append(edge)

    d6_vf, d6_sk_u = d6.edges()
    res006 = _edge_res(
        d6.same + d6.ex, d6.sk, d6.fl, d6.ok, pass_st, counts,
        "DV-DYN-006 Satellite->Parent",
        f"{d6.same} same-source, {d6.ex} cross-source",
        "Cross-source Satellite->Parent RI on partial samples is deferred to Step 7.",
        verified_edges=d6_vf, skipped_edges=d6_sk_u,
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
    target_key_digests_by_table: Mapping[str, Mapping[str, Sequence[int]]] | None = None,
    capped_digest_keys_by_table: Mapping[str, Sequence[str]] | None = None,
    proving_salt: bytes | str | None = None,
    truncated_parents: frozenset[str] = frozenset(),
) -> tuple[dict[str, RealDataRuleResult], list[dict[str, str | int | float | None]]]:
    """Execute isolated Gate V6 real-data proof pass against unmodified CertifiedVaultIR."""
    pii_cols: set[str] = {c.name for b in ir.bronze_tables for c in b.columns if c.is_pii}
    cast_targets = collect_downstream_cast_types(ir)
    col_profs: dict[str, dict[str, ColumnProfile]] = {}
    tbl_profs: dict[str, TableProfile] = {}
    for prof in profiles:
        for tbl in prof.tables:
            tbl_profs[tbl.table_id] = tbl
            col_profs[tbl.table_id] = {c.col_name: c for c in tbl.columns}
            pii_cols.update(cp.col_name for cp in tbl.columns if cp.pii_tags)

    exec_bundle_ddl(conn, bundle)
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
                            r.get(c.name), c.logical_type,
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
        batch2_deltas=deltas, boundary_shift_ok=True, bitemporal_proof_ok=True,
        brk02b_ok=True, pii_columns=pii_cols,
    )
    dyn_res, base_ce = run_all_dyn_invariants(
        conn, ir, bundle.physical_aliases, bundle.stg_hd_col_map, summary,
        skip_rules=frozenset({"DV-DYN-004", "DV-DYN-006", "DV-DYN-007"}),
        truncated_parents=truncated_parents,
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
        conn, ir, bundle.physical_aliases, bundle.stg_hd_col_map, col_profs, pii_cols,
        _rule_pass_status(rule_tids.get("DV-DYN-004", ()), flags, pass_st), counts,
    )
    planned_hubs, excluded_links, _ = planned_exclusion_sets(ir)
    hubs = {h.hub_name: h for h in ir.hubs if h.hub_name not in planned_hubs}
    links = {lk.link_name: lk for lk in ir.links if lk.link_name not in excluded_links}
    digest_kw: _DigestKw | None = (
        {
            "source_rows_by_table": source_rows_by_table,
            "table_sample_flags": flags,
            "target_key_digests_by_table": target_key_digests_by_table,
            "capped_digest_keys_by_table": capped_digest_keys_by_table or {},
            "proving_salt": proving_salt,
            "col_profs_by_table": col_profs,
            "tbl_profs_by_id": tbl_profs,
            "pii_cols": pii_cols,
        }
        if (target_key_digests_by_table and proving_salt is not None)
        else None
    )
    results["DV-DYN-006"], results["DV-DYN-007"], ri_ce = _eval_ri_gates(
        conn, ir, bundle.physical_aliases, hubs, links, flags, pii_cols, pass_st, counts,
        digest_kw=digest_kw, truncated_parents=truncated_parents,
    )
    return results, [*ce004, *ri_ce, *(c for c in base_ce if c.get("rule_id") != "DV-DYN-004")][:25]


__all__ = ["project_pii_token_for_type", "run_real_data_proof_pass"]

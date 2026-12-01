"""Satellite & ESAT & MAS dynamic invariant checks (`DV-DYN-004, 005, 006, 008, 011, 013`).

Strictly Layer 2a: imports only opendv.models, duckdb, ddl_builders, dialect_hashing, _scalar_exprs.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping

import duckdb

from opendv.models.modeling_preferences import SURROGATE_BK_RE
from opendv.models.sources import ColumnProfile
from opendv.models.vault_ir import ArrayType, MapType
from opendv.models.vault_ir_certified import (
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    LoadSemanticsSpec,
    SourceBindingSpec,
    StagingViewSpec,
)
from opendv.storage.prover.edge_batches import mask_counterexamples
from opendv.storage.sql_compiler._scalar_exprs import predicate_to_sqlglot
from opendv.storage.sql_compiler.ddl_builders import (
    planned_exclusion_sets,
    qualify_name,
)
from opendv.storage.sql_compiler.ddl_builders import (
    quote_cols as _qc,
)
from opendv.storage.sql_compiler.ddl_builders import (
    quote_ident as _qi,
)
from opendv.storage.sql_compiler.dialect_hashing import zero_key_hex_sql


def _sat_sem_and_where(
    sat: CertifiedSatelliteSpec,
    stg: StagingViewSpec,
    p_hk: str,
    zero_00: str,
    zero_ff: str,
    alias: str = "src",
) -> tuple[SourceBindingSpec | None, LoadSemanticsSpec | None, str]:
    sat_sb = next(
        (b for b in sat.source_bindings if b.table_id == stg.source_table_id),
        sat.source_bindings[0] if sat.source_bindings else None,
    )
    sem = (sat_sb.load_semantics if sat_sb else None) or sat.load_semantics
    q_phk = _qi(p_hk)
    where_parts = [f"{alias}.{q_phk} <> {zero_00}", f"{alias}.{q_phk} <> {zero_ff}"]
    if sem and sem.filter_ast is not None:
        where_parts.append(
            predicate_to_sqlglot(sem.filter_ast, table_alias=alias).sql(dialect="duckdb")
        )
    if sem and sem.require_review_status == "APPROVED":
        where_parts.append(f"{alias}.steward_gate_status = 'APPROVED'")
    return sat_sb, sem, " AND ".join(where_parts)


def query_counterexamples(
    conn: duckdb.DuckDBPyConnection,
    sql: str,
    pii_cols: set[str],
) -> list[dict[str, str | int | float | None]]:
    """Execute counterexample query and mask PII columns."""
    rel = conn.sql(sql)
    proj: list[str] = []
    for c, dt in zip(rel.columns, rel.dtypes, strict=True):
        qc = _qi(c)
        dt_u = str(dt).upper()
        if dt_u in ("TIMESTAMP WITH TIME ZONE", "TIMESTAMPTZ"):
            proj.append(f"STRFTIME({qc} AT TIME ZONE 'UTC', '%Y-%m-%dT%H:%M:%S.%fZ') AS {qc}")
        elif "TIME ZONE" in dt_u:
            proj.append(f"CAST({qc} AS VARCHAR) AS {qc}")
        else:
            proj.append(qc)
    cur = conn.execute(f"SELECT {', '.join(proj)} FROM ({sql}) AS _ce_q LIMIT 5")
    cols = [d[0] for d in (cur.description or ())]
    rows = [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]
    return mask_counterexamples(rows, pii_cols, limit=5)


def check_satellite_invariants(
    conn: duckdb.DuckDBPyConnection,
    ir: CertifiedVaultIR,
    aliases: Mapping[str, str],
    hd_col_map: Mapping[tuple[str, str], str],
    hubs_by_name: Mapping[str, CertifiedHubSpec],
    links_by_name: Mapping[str, CertifiedLinkSpec],
    pii_cols: set[str],
    fail_fn: Callable[[str, list[dict[str, str | int | float | None]]], None],
    *,
    skip_rules: frozenset[str] = frozenset(),
) -> None:
    """Evaluate DV-DYN-004, 005, 006, 008, 011, 013 across all non-planned Satellites."""
    _, _, excluded_sats = planned_exclusion_sets(ir)
    stg_by_tbl = {s.source_table_id: s for s in ir.staging_views}
    zero_00 = zero_key_hex_sql("duckdb", is_error=False)
    zero_ff = zero_key_hex_sql("duckdb", is_error=True)

    for sat in ir.satellites:
        if sat.sat_name in excluded_sats:
            continue
        sf = qualify_name(sat.zone_id, sat.sat_name, aliases)
        p_hk = sat.columns[0].name
        q_phk = _qi(p_hk)
        q_app = _qi(sat.applied_dts_col) if (sat.is_bitemporal and sat.applied_dts_col) else None
        eff_order = f"{q_app} ASC, load_dts ASC" if q_app else "load_dts ASC"
        eff_desc = f"{q_app} DESC, load_dts DESC" if q_app else "load_dts DESC"

        is_mas = sat.sat_kind == "MAS" or bool(sat.child_dependent_keys)
        if is_mas:
            cdks = sat.child_dependent_keys or ["load_dts"]
            g_cols = _qc([p_hk, "load_dts", *cdks])
            dups = query_counterexamples(
                conn,
                f"SELECT {g_cols}, COUNT(*) AS cnt FROM {sf} GROUP BY {g_cols} HAVING COUNT(*) > 1",
                pii_cols,
            )
            if dups:
                fail_fn("DV-DYN-005", dups)
        else:
            if "DV-DYN-004" not in skip_rules:
                bitemp_c = f", {q_app}" if q_app else ""
                g_cols = f"{q_phk}, load_dts{bitemp_c}"
                dups = query_counterexamples(
                    conn,
                    f"SELECT {g_cols}, COUNT(*) AS cnt FROM {sf} "
                    f"GROUP BY {g_cols} HAVING COUNT(*) > 1",
                    pii_cols,
                )
                if dups:
                    fail_fn("DV-DYN-004", dups)
                stg = stg_by_tbl.get(sat.source_table_id)
                if sat.sat_kind == "STANDARD" and stg is not None and sat.hash_recipe is not None:
                    _, sem, stg_where = _sat_sem_and_where(sat, stg, p_hk, zero_00, zero_ff)
                    if not (sem and sem.dedup_order_cols):
                        stg_f = qualify_name("Z1", stg.view_name, aliases)
                        hd_c = hd_col_map.get((stg.view_name, sat.sat_name), "hash_diff")
                        q_hdc = _qi(hd_c)
                        stg_g_cols = f"src.{q_phk}, src.load_dts" + (
                            f", src.{q_app}" if q_app else ""
                        )
                        conflicts = query_counterexamples(
                            conn,
                            f"SELECT src.{q_phk} AS parent_hk, "
                            f"COUNT(DISTINCT src.{q_hdc}) AS distinct_variants "
                            f"FROM {stg_f} AS src WHERE {stg_where} "
                            f"GROUP BY {stg_g_cols} HAVING COUNT(DISTINCT src.{q_hdc}) > 1",
                            pii_cols,
                        )
                        if conflicts:
                            fail_fn("DV-DYN-004", conflicts)

        # DV-DYN-006: Sat-to-Parent RI
        p_ent_h = hubs_by_name.get(sat.parent_name)
        p_ent_l = links_by_name.get(sat.parent_name)
        if "DV-DYN-006" not in skip_rules:
            if p_ent_h is not None:
                pf, pk_c = (
                    qualify_name(p_ent_h.zone_id, p_ent_h.hub_name, aliases),
                    p_ent_h.columns[0].name,
                )
            elif p_ent_l is not None:
                pf, pk_c = (
                    qualify_name(p_ent_l.zone_id, p_ent_l.link_name, aliases),
                    p_ent_l.columns[0].name,
                )
            else:
                pf, pk_c = "", ""
            if pf:
                q_pkc = _qi(pk_c)
                orphans = query_counterexamples(
                    conn,
                    f"SELECT s.{q_phk} AS orphan_hk FROM {sf} AS s LEFT JOIN {pf} AS p "
                    f"ON s.{q_phk} = p.{q_pkc} WHERE p.{q_pkc} IS NULL",
                    pii_cols,
                )
                if orphans:
                    hint = (
                        f"Satellite '{sat.sat_name}' -> '{sat.parent_name}' has orphan parent "
                        f"keys: bind '{sat.source_table_id}' to '{sat.parent_name}' with "
                        "matching BK/BKCC."
                    )
                    fail_fn(
                        "DV-DYN-006",
                        [
                            {
                                **r,
                                "entity_name": sat.sat_name,
                                "parent_name": sat.parent_name,
                                "remediation_hint": hint,
                            }
                            for r in orphans
                        ],
                    )

        # DV-DYN-008: Consecutive hash_diff true-delta historization
        if sat.sat_kind != "ESAT" and sat.hash_recipe is not None:
            part_cols = [p_hk, *sat.child_dependent_keys] if is_mas else [p_hk]
            part_csv = _qc(part_cols)
            red = query_counterexamples(
                conn,
                f"SELECT {q_phk} AS parent_hk, load_dts FROM ("
                f"SELECT {q_phk}, load_dts, hash_diff, "
                f"LAG(hash_diff) OVER (PARTITION BY {part_csv} ORDER BY {eff_order}) AS _prev "
                f"FROM {sf} WHERE {q_phk} <> {zero_00}) AS w WHERE _prev = hash_diff",
                pii_cols,
            )
            if red:
                fail_fn("DV-DYN-008", red)

        # DV-DYN-013: ESAT single active relationship per driving key
        if sat.sat_kind == "ESAT":
            dks = list(sat.driving_keys)
            if not dks:
                fail_fn("DV-DYN-013", [{"entity": sat.sat_name, "issue": "missing_driving_keys"}])
            else:
                sat_cols = {c.name for c in sat.columns}
                missing_dks = [dk for dk in dks if dk not in sat_cols]
                lnk_cols = {c.name for c in p_ent_l.columns} if p_ent_l is not None else set()
                if missing_dks and (
                    p_ent_l is None or any(dk not in lnk_cols for dk in missing_dks)
                ):
                    fail_fn(
                        "DV-DYN-013",
                        [
                            {
                                "entity": sat.sat_name,
                                "issue": f"unresolved_driving_keys:{missing_dks}",
                            }
                        ],
                    )
                else:
                    dk_csv = _qc(dks)
                    if missing_dks and p_ent_l is not None:
                        lf = qualify_name(p_ent_l.zone_id, p_ent_l.link_name, aliases)
                        q_lhk = _qi(p_ent_l.columns[0].name)
                        dk_sel = ", ".join(
                            f"s.{_qi(dk)}" if dk in sat_cols else f"l.{_qi(dk)} AS {_qi(dk)}"
                            for dk in dks
                        )
                        dk_part = ", ".join(
                            f"s.{_qi(dk)}" if dk in sat_cols else f"l.{_qi(dk)}" for dk in dks
                        )
                        s_eff_desc = (
                            f"s.{q_app} DESC, s.load_dts DESC" if q_app else "s.load_dts DESC"
                        )
                        src_sql = (
                            f"SELECT {dk_sel}, s.{q_phk}, "
                            f"RANK() OVER (PARTITION BY {dk_part} ORDER BY {s_eff_desc}) AS _rn "
                            f"FROM {sf} AS s INNER JOIN {lf} AS l ON l.{q_lhk} = s.{q_phk} "
                            f"WHERE s.{q_phk} <> {zero_00} AND s.{q_phk} <> {zero_ff}"
                        )
                    else:
                        src_sql = (
                            f"SELECT {dk_csv}, {q_phk}, "
                            f"RANK() OVER (PARTITION BY {dk_csv} ORDER BY {eff_desc}) AS _rn "
                            f"FROM {sf} WHERE {q_phk} <> {zero_00} AND {q_phk} <> {zero_ff}"
                        )
                    bad_esat = query_counterexamples(
                        conn,
                        f"SELECT {dk_csv}, COUNT(DISTINCT {q_phk}) AS active_links "
                        f"FROM ({src_sql}) AS cur "
                        f"WHERE cur._rn = 1 GROUP BY {dk_csv} HAVING COUNT(DISTINCT {q_phk}) > 1",
                        pii_cols,
                    )
                    if bad_esat:
                        fail_fn("DV-DYN-013", bad_esat)

        # DV-DYN-011: Staging-to-Satellite current-state reconciliation
        if sat.sat_kind != "ESAT" and sat.hash_recipe is not None:
            stg = stg_by_tbl.get(sat.source_table_id)
            if stg is None:
                continue
            stg_f = qualify_name("Z1", stg.view_name, aliases)
            hd_c = hd_col_map.get((stg.view_name, sat.sat_name), "hash_diff")
            part_cols = [p_hk, *sat.child_dependent_keys] if is_mas else [p_hk]
            join_cond = " AND ".join(f"stg.{_qi(c)} = sat.{_qi(c)}" for c in part_cols)
            part_csv = _qc(part_cols)
            sat_sb, sem, stg_where = _sat_sem_and_where(sat, stg, p_hk, zero_00, zero_ff)
            sat_col_maps = sat_sb.col_mappings if sat_sb else {}
            dedup_cols = (
                [sat_col_maps.get(c, c) for c in sem.dedup_order_cols]
                if (sem and sem.dedup_order_cols)
                else []
            )
            stg_order = (
                f"{eff_desc}, {', '.join(f'{_qi(c)} DESC' for c in dedup_cols)}"
                if dedup_cols
                else eff_desc
            )
            stg_proj = (
                {f.name for f in stg.projected_fields}
                | set(stg.col_lineage_mappings.keys())
                | {r.target_col for r in stg.hash_recipes}
            )
            stg_part_cols = [
                c
                if (c == p_hk or c in stg_proj)
                else sat_col_maps.get(c, c)
                for c in part_cols
            ]
            stg_part_sel = ", ".join(
                f"src.{_qi(sc)} AS {_qi(c)}" if sc != c else f"src.{_qi(c)}"
                for c, sc in zip(part_cols, stg_part_cols, strict=True)
            )
            stg_part_csv = ", ".join(f"src.{_qi(sc)}" for sc in stg_part_cols)
            mismatch = query_counterexamples(
                conn,
                f"SELECT stg.{q_phk} AS parent_hk FROM ("
                f"SELECT {stg_part_sel}, src.{_qi(hd_c)} AS stg_hd, "
                f"ROW_NUMBER() OVER (PARTITION BY {stg_part_csv} ORDER BY {stg_order}) AS _rn "
                f"FROM {stg_f} AS src WHERE {stg_where}) AS stg "
                f"LEFT JOIN ("
                f"SELECT {part_csv}, hash_diff AS sat_hd, "
                f"ROW_NUMBER() OVER (PARTITION BY {part_csv} ORDER BY {eff_desc}) AS _rn "
                f"FROM {sf} WHERE {q_phk} <> {zero_00}) AS sat "
                f"ON {join_cond} AND sat._rn = 1 "
                f"WHERE stg._rn = 1 AND (sat.sat_hd IS NULL OR sat.sat_hd <> stg.stg_hd)",
                pii_cols,
            )
            if mismatch:
                fail_fn("DV-DYN-011", mismatch)


_TEMPORAL_COL_RE = re.compile(
    r"(?i)(?:^|_)(?:load_dts|applied_dts|effective_from|effective_to|"
    r"valid_from|valid_to|created_at|updated_at|modified_at|deleted_at|ts|dts|date|timestamp)$"
)
_SKIP_CDK_TYPES = ("DATE32", "TIMESTAMP_UTC_US", "FIXED_BINARY_32", "BOOLEAN", "JSON_DOCUMENT")


def _scalar_count(conn: duckdb.DuckDBPyConnection, sql: str) -> int:
    row = conn.execute(sql).fetchone()
    return int(row[0]) if row else 0


def _is_unique_with_col(
    conn: duckdb.DuckDBPyConnection, table_sql: str, col: str, grp_sql: str, agg_expr: str
) -> bool:
    if _scalar_count(conn, f"SELECT COUNT({col}) FROM {table_sql}") == 0:
        return False
    q = (
        f"SELECT COUNT(*) FROM (SELECT 1 FROM {table_sql} "
        f"GROUP BY {grp_sql}, {col} HAVING {agg_expr} > 1)"
    )
    return _scalar_count(conn, q) == 0


def find_candidate_cdk(
    conn: duckdb.DuckDBPyConnection,
    sat: CertifiedSatelliteSpec,
    sf: str,
    g_cols: str,
    stg: StagingViewSpec | None,
    stg_ctx: tuple[str, str, str, str],
    dup_flags: tuple[bool, bool],
    col_profs: Mapping[str, ColumnProfile],
) -> str | None:
    """Find a non-temporal, non-surrogate column restoring Satellite uniqueness."""
    stg_f, stg_g, stg_w, hd_c = stg_ctx
    sat_dup, stg_dup = dup_flags
    sat_sb = (
        next((b for b in sat.source_bindings if b.table_id == stg.source_table_id), None)
        if stg
        else None
    )
    cmaps = sat_sb.col_mappings if sat_sb else {}
    stg_names = (
        {f.name for f in stg.projected_fields}
        | set(stg.col_lineage_mappings)
        | {r.target_col for r in stg.hash_recipes}
        if stg
        else set()
    )
    sys_cols = {sat.columns[0].name, "load_dts", "rec_src", "hash_diff"} | (
        {sat.applied_dts_col} if sat.applied_dts_col else set()
    )
    sat_cols = {c.name for c in sat.columns}
    for a in sat.attributes:
        if (
            a.name in sys_cols
            or _TEMPORAL_COL_RE.search(a.name)
            or a.logical_type in _SKIP_CDK_TYPES
            or isinstance(a.logical_type, (ArrayType, MapType))
            or SURROGATE_BK_RE.match(a.name)
            or ((cp := col_profs.get(a.name)) is not None and cp.surrogate_score >= 0.75)
        ):
            continue
        if stg_dup and stg is not None:
            sc = a.name if a.name in stg_names else cmaps.get(a.name, a.name)
            if (sc not in stg_names and sc not in cmaps.values()) or not _is_unique_with_col(
                conn,
                f"{stg_f} AS src WHERE {stg_w}",
                f"src.{_qi(sc)}",
                stg_g,
                f"COUNT(DISTINCT src.{_qi(hd_c)})",
            ):
                continue
        if sat_dup and (
            a.name not in sat_cols
            or not _is_unique_with_col(conn, sf, _qi(a.name), g_cols, "COUNT(*)")
        ):
            continue
        return a.name
    return None


__all__ = ["check_satellite_invariants", "find_candidate_cdk", "query_counterexamples"]

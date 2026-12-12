"""Batch-4 DuckDB bi-temporal forward, retroactive, and same-applied_dts restatement probes.

Strictly Layer 2a: imports only opendv.models, duckdb, stdlib, and sql_compiler.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Literal

import duckdb

from opendv.models.vault_ir import DecimalType, PortableLogicalType
from opendv.models.vault_ir_certified import (
    BronzeTableSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    PitBridgeSpec,
)
from opendv.storage.sql_compiler._ddl_common import (
    planned_exclusion_sets,
    qualify_name,
    resolve_pit_bridge_columns,
)
from opendv.storage.sql_compiler._ddl_common import (
    quote_cols as _qc,
)
from opendv.storage.sql_compiler._ddl_common import (
    quote_ident as _qi,
)
from opendv.storage.sql_compiler._scalar_exprs import predicate_to_sqlglot
from opendv.storage.sql_compiler._z3_z4_ddl import build_pit_bridge_ddl
from opendv.storage.sql_compiler.compiler import CompiledSqlBundle
from opendv.storage.sql_compiler.dialect_hashing import zero_key_hex_sql


def _exec_stmts(conn: duckdb.DuckDBPyConnection, stmts: Sequence[str]) -> None:
    for stmt in stmts:
        conn.execute(stmt)


def _scalar_count(conn: duckdb.DuckDBPyConnection, sql: str) -> int:
    row = conn.execute(sql).fetchone()
    return int(row[0]) if row else 0


def _bump_staging_clock(
    conn: duckdb.DuckDBPyConnection,
    ir: CertifiedVaultIR,
    aliases: Mapping[str, str],
    source_table_id: str,
    *,
    interval_sql: str = "INTERVAL '1 hour'",
) -> str:
    """Temporarily shift staging CURRENT_TIMESTAMP expressions by `interval_sql`."""
    stg = next((s for s in ir.staging_views if s.source_table_id == source_table_id), None)
    if stg is None:
        return ""
    row_def = conn.execute(
        "SELECT sql FROM duckdb_views() WHERE schema_name = 'staging' AND view_name = ?",
        [aliases.get(stg.view_name, stg.view_name)],
    ).fetchone()
    orig_sql = str(row_def[0]) if row_def else ""
    if "CURRENT_TIMESTAMP" in orig_sql:
        bumped = orig_sql.replace("CURRENT_TIMESTAMP", f"(CURRENT_TIMESTAMP + {interval_sql})")
        conn.execute(bumped.replace("CREATE VIEW ", "CREATE OR REPLACE VIEW ", 1))
        return orig_sql
    return ""


def _restore_staging_clock(conn: duckdb.DuckDBPyConnection, orig_sql: str) -> None:
    """Restore original staging view SQL after a clock-bumped probe pass."""
    if orig_sql:
        conn.execute(orig_sql.replace("CREATE VIEW ", "CREATE OR REPLACE VIEW ", 1))


def _bump_time_sql(
    expr: str,
    ltype: PortableLogicalType,
    *,
    interval_sql: str,
    int_delta: int,
    fallback_suffix: str,
) -> str:
    """Return SQL expression advancing or shifting a date, timestamp, integer, or ISO time."""
    if ltype == "DATE32":
        return f"CAST(COALESCE({expr}, DATE '2026-01-01') + {interval_sql} AS DATE)"
    if ltype == "TIMESTAMP_UTC_US":
        return f"COALESCE({expr}, TIMESTAMPTZ '2026-01-01 00:00:00Z') + {interval_sql}"
    if ltype in ("INT32", "INT64") or isinstance(ltype, DecimalType):
        return f"COALESCE({expr}, 0) + ({int_delta})"
    return (
        f"(CASE WHEN POSITION(':' IN COALESCE(CAST({expr} AS VARCHAR), '')) = 0 "
        f"AND TRY_CAST({expr} AS DATE) IS NOT NULL "
        f"THEN STRFTIME(TRY_CAST({expr} AS DATE) + {interval_sql}, '%Y-%m-%d') "
        f"WHEN TRY_CAST({expr} AS TIMESTAMP) IS NOT NULL "
        f"THEN CAST(TRY_CAST({expr} AS TIMESTAMP) + {interval_sql} AS VARCHAR) "
        f"ELSE COALESCE(CAST({expr} AS VARCHAR), '2026-01-01') || '{fallback_suffix}' END)"
    )


def _mutate_col_sql(col_name: str, ltype: PortableLogicalType) -> str:
    """Return deterministic SQL mutation expression creating a distinct Satellite payload."""
    if ltype in ("INT32", "INT64") or isinstance(ltype, DecimalType):
        return f"COALESCE({col_name}, 0) + 1"
    if ltype == "UTF8_STRING":
        return f"COALESCE({col_name}, '') || '_restated'"
    if ltype == "DATE32":
        return f"CAST(COALESCE({col_name}, DATE '2026-01-01') + INTERVAL '1 day' AS DATE)"
    if ltype == "TIMESTAMP_UTC_US":
        return f"COALESCE({col_name}, TIMESTAMPTZ '2026-01-01 00:00:00Z') + INTERVAL '1 day'"
    return f"NOT COALESCE({col_name}, FALSE)"


def _clone_bronze_insert_sql(
    bronze: BronzeTableSpec,
    b_full: str,
    *,
    app_col: str,
    app_cmp: str,
    valid_flt: str,
    mut_col: str | None,
    b4_where: str,
    order_sql: str,
    app_shift: tuple[Literal["MIN", "MAX"], str, int, str] | None,
    ldts_shift: tuple[str, int, str],
) -> str:
    q_app = _qi(app_col)
    sub_where = f" WHERE {valid_flt}" if valid_flt else ""
    sel_exprs: list[str] = []
    for c in bronze.columns:
        if c.name == app_col and app_shift is not None:
            agg_fn, iv_sql, delta, suf = app_shift
            ord_dir = "DESC" if agg_fn == "MAX" else "ASC"
            pick = (
                f"(SELECT {q_app} FROM {b_full}{sub_where} "
                f"ORDER BY {app_cmp} {ord_dir} LIMIT 1)"
            )
            sel_exprs.append(
                _bump_time_sql(
                    pick,
                    c.logical_type,
                    interval_sql=iv_sql,
                    int_delta=delta,
                    fallback_suffix=suf,
                )
            )
        elif c.name == "load_dts":
            iv_sql, delta, suf = ldts_shift
            sel_exprs.append(
                _bump_time_sql(
                    f"(SELECT MAX(load_dts) FROM {b_full})",
                    c.logical_type,
                    interval_sql=iv_sql,
                    int_delta=delta,
                    fallback_suffix=suf,
                )
            )
        elif c.name == mut_col:
            sel_exprs.append(_mutate_col_sql(_qi(c.name), c.logical_type))
        else:
            sel_exprs.append(_qi(c.name))
    col_csv = _qc([c.name for c in bronze.columns])
    return (
        f"INSERT INTO {b_full} ({col_csv}) SELECT {', '.join(sel_exprs)} "
        f"FROM (SELECT * FROM {b_full}{b4_where} ORDER BY {order_sql} LIMIT 1) AS _b4_base"
    )


def _run_pit_and_dml_step(
    conn: duckdb.DuckDBPyConnection,
    ir: CertifiedVaultIR,
    bundle: CompiledSqlBundle,
    source_table_id: str,
    target_pits: Sequence[PitBridgeSpec],
    *,
    has_z0_load_dts: bool,
    clock_interval: str,
) -> None:
    orig_sql = ""
    if not has_z0_load_dts:
        orig_sql = _bump_staging_clock(
            conn,
            ir,
            bundle.physical_aliases,
            source_table_id,
            interval_sql=clock_interval,
        )
    try:
        for pb in target_pits:
            _exec_stmts(
                conn,
                build_pit_bridge_ddl(pb, ir, bundle.dialect_profile, bundle.physical_aliases),
            )
        _exec_stmts(conn, bundle.dml_statements)
    finally:
        _restore_staging_clock(conn, orig_sql)


def _verify_pit_at_snap(
    conn: duckdb.DuckDBPyConnection,
    ir: CertifiedVaultIR,
    bundle: CompiledSqlBundle,
    sat: CertifiedSatelliteSpec,
    pb: PitBridgeSpec,
    *,
    b_full: str,
    s_full: str,
    zero_00: str,
    agg_fn: Literal["MIN", "MAX"],
    require_max_ldts: bool = False,
) -> bool:
    app_col = sat.applied_dts_col
    if app_col is None:
        return False
    q_phk, q_app = _qi(sat.columns[0].name), _qi(app_col)
    pf = qualify_name("Z3", pb.object_name, bundle.physical_aliases)
    _, _, targets = resolve_pit_bridge_columns(pb, ir, bundle.dialect_profile.max_ident_bytes)
    tgt_info = next((t for t in targets if t[0] == sat.sat_name), None)
    if tgt_info is None:
        return False
    _, hk_col, ldts_col, pit_app_col, app_ltype = tgt_info
    q_hkc, q_ldc = _qi(hk_col), _qi(ldts_col)
    cast_ts = app_ltype in ("DATE32", "UTF8_STRING")
    if app_ltype == "UTF8_STRING":
        has_ts = _scalar_count(
            conn,
            f"SELECT COUNT(*) FROM {b_full} WHERE TRY_CAST({q_app} AS TIMESTAMPTZ) IS NOT NULL",
        )
        if has_ts == 0:
            return True
        snap_expr = f"(SELECT {agg_fn}(TRY_CAST({q_app} AS TIMESTAMPTZ)) FROM {b_full})"
    elif cast_ts:
        snap_expr = f"TRY_CAST((SELECT {agg_fn}({q_app}) FROM {b_full}) AS TIMESTAMPTZ)"
    else:
        snap_expr = f"(SELECT {agg_fn}({q_app}) FROM {b_full})"
    s_app_expr = f"TRY_CAST(s.{q_app} AS TIMESTAMPTZ)" if cast_ts else f"s.{q_app}"
    pit_app_chk = f" AND p.{_qi(pit_app_col)} = s.{q_app}" if pit_app_col else ""
    max_ldts_chk = (
        f" AND p.{q_ldc} = (SELECT MAX(s2.load_dts) FROM {s_full} AS s2 "
        f"WHERE s2.{q_phk} = p.{q_hkc} AND s2.{q_app} = s.{q_app})"
        if require_max_ldts
        else ""
    )
    pit_hit = _scalar_count(
        conn,
        f"SELECT COUNT(*) FROM {pf} AS p INNER JOIN {s_full} AS s "
        f"ON s.{q_phk} = p.{q_hkc} AND s.load_dts = p.{q_ldc} "
        f"WHERE p.snapshot_dts = {snap_expr} AND p.{q_hkc} <> {zero_00} "
        f"AND {s_app_expr} = p.snapshot_dts{pit_app_chk}{max_ldts_chk}",
    )
    return pit_hit >= 1


def probe_batch4_bitemporal(
    conn: duckdb.DuckDBPyConnection,
    ir: CertifiedVaultIR,
    bundle: CompiledSqlBundle,
) -> bool:
    """Batch 4: execute 4a (+31d forward), 4b (-15d retroactive), & 4c (same-applied_dts)."""
    planned_hubs, _, excluded_sats = planned_exclusion_sets(ir)
    bitemp_sats = [
        s
        for s in ir.satellites
        if (
            s.sat_name not in excluded_sats
            and s.sat_kind != "ESAT"
            and s.is_bitemporal
            and s.applied_dts_col
        )
    ]
    if not bitemp_sats:
        return True

    protected_cols = {bk.col_name for h in ir.hubs for bk in h.business_keys} | {
        dk for lk in ir.links for dk in lk.degenerate_keys
    }
    bronze_by_tbl = {b.source_table_id: b for b in ir.bronze_tables}
    zero_00 = zero_key_hex_sql("duckdb", is_error=False)

    for sat in bitemp_sats:
        bronze = bronze_by_tbl.get(sat.source_table_id)
        app_col = sat.applied_dts_col
        if bronze is None or app_col is None:
            return False
        col_by_name = {c.name: c for c in bronze.columns}
        if app_col not in col_by_name:
            return False

        b_full = qualify_name("Z0", bronze.table_name, bundle.physical_aliases)
        s_full = qualify_name(sat.zone_id, sat.sat_name, bundle.physical_aliases)
        q_phk, q_app = _qi(sat.columns[0].name), _qi(app_col)
        if _scalar_count(conn, f"SELECT COUNT(*) FROM {b_full}") == 0:
            continue

        cand_names = (
            list(sat.hash_recipe.source_columns)
            if sat.hash_recipe is not None
            else [a.name for a in sat.attributes]
        )
        mut_col = next(
            (
                cn
                for cn in cand_names
                if cn in col_by_name
                and cn not in protected_cols
                and cn not in (app_col, "load_dts")
                and (
                    col_by_name[cn].logical_type
                    in ("INT32", "INT64", "UTF8_STRING", "DATE32", "TIMESTAMP_UTC_US", "BOOLEAN")
                    or isinstance(col_by_name[cn].logical_type, DecimalType)
                )
            ),
            None,
        )
        sat_sb = next(
            (b for b in sat.source_bindings if b.table_id == sat.source_table_id),
            sat.source_bindings[0] if sat.source_bindings else None,
        )
        sem = (sat_sb.load_semantics if sat_sb else None) or sat.load_semantics
        b4_filters: list[str] = []
        if sem and sem.filter_ast is not None:
            b4_filters.append(predicate_to_sqlglot(sem.filter_ast).sql(dialect="duckdb"))
        if sem and sem.require_review_status == "APPROVED" and "steward_gate_status" in col_by_name:
            b4_filters.append("steward_gate_status = 'APPROVED'")
        is_str_app = col_by_name[app_col].logical_type == "UTF8_STRING"
        ts_valid = (
            _scalar_count(
                conn,
                f"SELECT COUNT(*) FROM {b_full} WHERE TRY_CAST({q_app} AS TIMESTAMPTZ) IS NOT NULL",
            )
            if is_str_app
            else 1
        )
        app_cmp = f"TRY_CAST({q_app} AS TIMESTAMPTZ)" if (is_str_app and ts_valid > 0) else q_app
        valid_flt = (
            f"TRY_CAST({q_app} AS TIMESTAMPTZ) IS NOT NULL"
            if (is_str_app and ts_valid > 0)
            else ""
        )
        base_filters = [*b4_filters, *([valid_flt] if valid_flt else [])]
        b4_where = f" WHERE {' AND '.join(base_filters)}" if base_filters else ""
        has_z0_ldts = "load_dts" in col_by_name
        target_pits = [
            pb
            for pb in ir.pit_bridges
            if pb.object_kind == "PIT"
            and pb.root_hub not in planned_hubs
            and sat.sat_name in pb.target_satellites_or_links
        ]

        # 4a: +31d forward applied_dts advance at +1h load_dts
        before_4a = _scalar_count(conn, f"SELECT COUNT(*) FROM {s_full}")
        conn.execute(
            _clone_bronze_insert_sql(
                bronze,
                b_full,
                app_col=app_col,
                app_cmp=app_cmp,
                valid_flt=valid_flt,
                mut_col=mut_col,
                b4_where=b4_where,
                order_sql=f"{app_cmp} DESC",
                app_shift=("MAX", "INTERVAL '31 days'", 31, "_next"),
                ldts_shift=("INTERVAL '1 hour'", 1, "_v2"),
            )
        )
        _run_pit_and_dml_step(
            conn,
            ir,
            bundle,
            sat.source_table_id,
            target_pits,
            has_z0_load_dts=has_z0_ldts,
            clock_interval="INTERVAL '1 hour'",
        )
        if mut_col is not None and (
            _scalar_count(conn, f"SELECT COUNT(*) FROM {s_full}") <= before_4a
        ):
            return False
        s_app_cmp = f"TRY_CAST({q_app} AS TIMESTAMPTZ)" if (is_str_app and ts_valid > 0) else q_app
        if (
            _scalar_count(
                conn,
                f"SELECT COUNT(*) FROM {s_full} WHERE {q_phk} <> {zero_00} "
                f"AND {s_app_cmp} = (SELECT MAX({app_cmp}) FROM {b_full})",
            )
            < 1
        ):
            return False
        for pb in target_pits:
            if not _verify_pit_at_snap(
                conn,
                ir,
                bundle,
                sat,
                pb,
                b_full=b_full,
                s_full=s_full,
                zero_00=zero_00,
                agg_fn="MAX",
            ):
                return False

        # 4b: -15d retroactive late arrival at +2h load_dts
        before_4b = _scalar_count(conn, f"SELECT COUNT(*) FROM {s_full}")
        conn.execute(
            _clone_bronze_insert_sql(
                bronze,
                b_full,
                app_col=app_col,
                app_cmp=app_cmp,
                valid_flt=valid_flt,
                mut_col=mut_col,
                b4_where=b4_where,
                order_sql=f"{app_cmp} ASC",
                app_shift=("MIN", "INTERVAL '-15 days'", -15, "_prev"),
                ldts_shift=("INTERVAL '2 hours'", 2, "_v3"),
            )
        )
        _run_pit_and_dml_step(
            conn,
            ir,
            bundle,
            sat.source_table_id,
            target_pits,
            has_z0_load_dts=has_z0_ldts,
            clock_interval="INTERVAL '2 hours'",
        )
        if mut_col is not None and (
            _scalar_count(conn, f"SELECT COUNT(*) FROM {s_full}") <= before_4b
        ):
            return False
        if (
            _scalar_count(
                conn,
                f"SELECT COUNT(*) FROM {s_full} WHERE {q_phk} <> {zero_00} "
                f"AND {s_app_cmp} = (SELECT MIN({app_cmp}) FROM {b_full})",
            )
            < 1
        ):
            return False
        for pb in target_pits:
            if not _verify_pit_at_snap(
                conn,
                ir,
                bundle,
                sat,
                pb,
                b_full=b_full,
                s_full=s_full,
                zero_00=zero_00,
                agg_fn="MIN",
            ):
                return False

        # 4c: same-applied_dts restatement at MAX(applied_dts) and +3h load_dts
        if has_z0_ldts:
            conn.execute(
                _clone_bronze_insert_sql(
                    bronze,
                    b_full,
                    app_col=app_col,
                    app_cmp=app_cmp,
                    valid_flt=valid_flt,
                    mut_col=mut_col,
                    b4_where=b4_where,
                    order_sql=f"{app_cmp} DESC, load_dts DESC",
                    app_shift=None,
                    ldts_shift=("INTERVAL '3 hours'", 3, "_v4"),
                )
            )
        elif mut_col is not None:
            upd_filters = [f"{app_cmp} = (SELECT MAX({app_cmp}) FROM {b_full})", *b4_filters]
            conn.execute(
                f"UPDATE {b_full} SET {_qi(mut_col)} = "
                f"{_mutate_col_sql(_qi(mut_col), col_by_name[mut_col].logical_type)} "
                f"WHERE {' AND '.join(upd_filters)}"
            )
        _run_pit_and_dml_step(
            conn,
            ir,
            bundle,
            sat.source_table_id,
            target_pits,
            has_z0_load_dts=has_z0_ldts,
            clock_interval="INTERVAL '3 hours'",
        )
        if mut_col is not None:
            ver_hit = _scalar_count(
                conn,
                f"SELECT COUNT(*) FROM ("
                f"SELECT 1 FROM {s_full} WHERE {q_phk} <> {zero_00} "
                f"AND {s_app_cmp} = (SELECT MAX({app_cmp}) FROM {b_full}) "
                f"GROUP BY {q_phk} HAVING COUNT(DISTINCT load_dts) >= 2"
                f") AS _v4c",
            )
            if ver_hit < 1:
                return False
        for pb in target_pits:
            if not _verify_pit_at_snap(
                conn,
                ir,
                bundle,
                sat,
                pb,
                b_full=b_full,
                s_full=s_full,
                zero_00=zero_00,
                agg_fn="MAX",
                require_max_ldts=True,
            ):
                return False

    return True


__all__ = [
    "_bump_staging_clock",
    "_bump_time_sql",
    "_mutate_col_sql",
    "_restore_staging_clock",
    "_scalar_count",
    "probe_batch4_bitemporal",
]

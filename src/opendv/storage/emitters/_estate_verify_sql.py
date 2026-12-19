"""Deterministic Step-7 Estate Verification SQL & dbt test pack generator (`OBJ-01`).

Strictly Layer 2a: imports opendv.models, duckdb, yaml, dialects, _readonly_sql_guard, sql_compiler.
"""

from __future__ import annotations

import hashlib
import re
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import duckdb

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.evolution_lock import EvolutionLockSpec
from opendv.models.project import DbtSqlDialect
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.storage._readonly_sql_guard import (
    parse_and_validate_readonly_query_pack,
    validate_readonly_query_pack,
)
from opendv.storage.dialects import (
    SqlDialectProfile,
    SqlTargetId,
    assign_physical_aliases,
    get_dialect_profile,
)
from opendv.storage.emitters._estate_verify_dbt import (
    build_dbt_tests_yaml as _build_dbt_tests_yaml,
)
from opendv.storage.emitters._estate_verify_dbt import (
    non_owner_hub_hk as _non_owner_hub_hk,
)
from opendv.storage.sql_compiler._ddl_common import (
    planned_exclusion_sets,
    qualify_name,
    quote_cols,
    quote_ident,
)
from opendv.storage.sql_compiler._dml_common import ts_literal_sql
from opendv.storage.sql_compiler._federation_compiler import (
    qualify_federated_name,
    resolve_federation_context,
)
from opendv.storage.sql_compiler.dialect_hashing import zero_key_hex_sql

_ISO_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|\+00:00)$")
_HEX_EXPR_FMTS: dict[str, str] = {
    "postgres": "ENCODE({c}, 'hex')",
    "snowflake": "LOWER(HEX_ENCODE({c}))",
    "bigquery": "LOWER(TO_HEX({c}))",
    "redshift": "LOWER(TO_HEX({c}))",
    "clickhouse": "lower(hex({c}))",
}

ESTATE_SQL_PREAMBLES: dict[SqlTargetId, str] = {
    "duckdb_local": "",
    "databricks_uc": "SET spark.sql.execution.timeout = 300",
    "snowflake": "ALTER SESSION SET STATEMENT_TIMEOUT_IN_SECONDS = 300",
    "postgres": "SET statement_timeout = '300s'",
    "bigquery": "SET @@maximum_bytes_billed = 1073741824",
    "sqlserver_fabric": "SET LOCK_TIMEOUT 300000",
    "redshift": "SET statement_timeout = '300s'",
    "clickhouse": "",
}


@dataclass(frozen=True, slots=True)
class EstateVerificationPack:
    """Deterministic read-only aggregate verification SQL and dbt data test pack."""

    target_id: str
    dialect: DbtSqlDialect
    preamble_sql: str
    statements: tuple[str, ...]
    sql: str
    dbt_tests_yaml: str
    sha256: str
    high_water_mark: str
    prefix_len: int
    check_count: int


def validate_high_water_mark(high_water_mark: str) -> str:
    """Fail closed unless high_water_mark is a valid ISO-8601 UTC timestamp literal."""
    if not _ISO_UTC_RE.fullmatch(high_water_mark):
        raise OpenDVError(
            f"Invalid high_water_mark ISO-8601 UTC timestamp: {high_water_mark!r}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            context={"field": "high_water_mark"},
        )
    try:
        datetime.fromisoformat(high_water_mark.replace("Z", "+00:00"))
    except ValueError as exc:
        raise OpenDVError(
            f"Invalid high_water_mark calendar timestamp: {high_water_mark!r}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            context={"field": "high_water_mark"},
        ) from exc
    return high_water_mark


def _s(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


def _hk_prefix_expr(col_sql: str, prefix_len: int, dialect: DbtSqlDialect) -> str:
    if dialect == "tsql":
        return f"SUBSTRING(LOWER(CONVERT(VARCHAR(MAX), {col_sql}, 2)), 1, {prefix_len})"
    hex_expr = _HEX_EXPR_FMTS.get(dialect, "LOWER(HEX({c}))").format(c=col_sql)
    return f"SUBSTR({hex_expr}, 1, {prefix_len})"


def _ch(sql: str, dialect: DbtSqlDialect) -> str:
    return f"{sql} SETTINGS max_execution_time = 300" if dialect == "clickhouse" else sql


def _select_checks(
    ir: CertifiedVaultIR,
    profile: SqlDialectProfile,
    aliases: Mapping[str, str],
    hwm_sql: str,
    prefix_len: int,
    core_schema_override: str | None,
) -> list[str]:
    d = profile.sqlglot_dialect or "duckdb"
    z0, zf = zero_key_hex_sql(d, is_error=False), zero_key_hex_sql(d, is_error=True)
    planned_hubs, excluded_links, excluded_sats = planned_exclusion_sets(ir)
    fed = resolve_federation_context(ir, core_schema_override=core_schema_override)
    hubs = {h.hub_name: h for h in ir.hubs if h.hub_name not in planned_hubs}
    links = {lk.link_name: lk for lk in ir.links if lk.link_name not in excluded_links}
    out: list[str] = []

    for h in hubs.values():
        if h.hub_name in fed.non_owner_hubs:
            continue
        hf, qh = qualify_name(h.zone_id, h.hub_name, aliases, d), quote_ident(h.hk_col_name, d)
        pfx = _hk_prefix_expr(qh, prefix_len, d)
        out.append(
            _ch(
                f"SELECT {_s(h.hub_name)} AS entity_name, COUNT(*) AS violation_count "
                f"FROM (SELECT {qh} AS _hk FROM {hf} WHERE {qh} <> {z0} AND {qh} <> {zf} "
                f"AND load_dts > {hwm_sql} GROUP BY {qh} HAVING COUNT(*) > 1) AS _dups",
                d,
            )
        )
        out.append(
            _ch(
                f"SELECT {_s(h.hub_name)} AS entity_name, {pfx} AS hk_prefix, "
                f"COUNT(DISTINCT {qh}) AS violation_count FROM {hf} "
                f"WHERE {qh} <> {z0} AND {qh} <> {zf} AND load_dts > {hwm_sql} "
                f"GROUP BY {pfx} HAVING COUNT(DISTINCT {qh}) > 1",
                d,
            )
        )

    for lk in links.values():
        lf, ql = qualify_name(lk.zone_id, lk.link_name, aliases, d), quote_ident(lk.hk_col_name, d)
        out.append(
            _ch(
                f"SELECT {_s(lk.link_name)} AS entity_name, COUNT(*) AS violation_count "
                f"FROM (SELECT {ql} AS _hk FROM {lf} WHERE {ql} <> {z0} AND {ql} <> {zf} "
                f"AND load_dts > {hwm_sql} GROUP BY {ql} HAVING COUNT(*) > 1) AS _dups",
                d,
            )
        )
        for p in lk.participants:
            hs = hubs.get(p.hub_name)
            if hs is None and p.hub_name not in fed.non_owner_hubs:
                continue
            if p.hub_name in fed.non_owner_hubs:
                hz = "Z2"
                fb = hs.hk_col_name if hs else f"hk_{p.hub_name.removeprefix('hub_')}"
                hh = _non_owner_hub_hk(p.hub_name, fed, fb)
            else:
                assert hs is not None
                hz, hh = hs.zone_id, hs.hk_col_name
            hf = qualify_federated_name(hz, p.hub_name, aliases, d, ir, fed=fed)
            qf, qhh = quote_ident(p.fk_col_name, d), quote_ident(hh, d)
            out.append(
                _ch(
                    f"SELECT {_s(lk.link_name)} AS entity_name, COUNT(*) AS violation_count "
                    f"FROM {lf} AS l LEFT JOIN {hf} AS h ON h.{qhh} = l.{qf} "
                    f"WHERE l.{ql} <> {z0} AND l.{ql} <> {zf} "
                    f"AND l.{qf} <> {z0} AND l.{qf} <> {zf} "
                    f"AND l.load_dts > {hwm_sql} AND h.{qhh} IS NULL",
                    d,
                )
            )
        if lk.link_kind == "SAME_AS" and len(lk.participants) == 2:
            f0, f1 = (
                quote_ident(lk.participants[0].fk_col_name, d),
                quote_ident(lk.participants[1].fk_col_name, d),
            )
            out.append(
                _ch(
                    f"SELECT {_s(lk.link_name)} AS entity_name, COUNT(*) AS violation_count "
                    f"FROM {lf} "
                    f"WHERE {ql} <> {z0} AND {ql} <> {zf} "
                    f"AND load_dts > {hwm_sql} AND {f0} = {f1}",
                    d,
                )
            )

    for sat in ir.satellites:
        if sat.sat_name in excluded_sats:
            continue
        sf = qualify_name(sat.zone_id, sat.sat_name, aliases, d)
        phk = sat.columns[0].name if sat.columns else "parent_hk"
        qp = quote_ident(phk, d)
        pk = [
            phk,
            "load_dts",
            *([sat.applied_dts_col] if (sat.is_bitemporal and sat.applied_dts_col) else []),
            *(
                sat.child_dependent_keys
                if (sat.sat_kind == "MAS" or sat.child_dependent_keys)
                else []
            ),
        ]
        pk_csv = quote_cols(pk, d)
        out.append(
            _ch(
                f"SELECT {_s(sat.sat_name)} AS entity_name, COUNT(*) AS violation_count "
                f"FROM (SELECT {pk_csv} FROM {sf} WHERE {qp} <> {z0} AND {qp} <> {zf} "
                f"AND load_dts > {hwm_sql} GROUP BY {pk_csv} HAVING COUNT(*) > 1) AS _dups",
                d,
            )
        )
        ph, pl = hubs.get(sat.parent_name), links.get(sat.parent_name)
        if ph is not None or sat.parent_name in fed.non_owner_hubs or pl is not None:
            pz = ph.zone_id if ph else (pl.zone_id if pl else "Z2")
            fb_hk = ph.hk_col_name if ph else (pl.hk_col_name if pl else phk)
            prk = (
                _non_owner_hub_hk(sat.parent_name, fed, fb_hk)
                if sat.parent_name in fed.non_owner_hubs
                else fb_hk
            )
            pf = qualify_federated_name(pz, sat.parent_name, aliases, d, ir, fed=fed)
            qpr = quote_ident(prk, d)
            out.append(
                _ch(
                    f"SELECT {_s(sat.sat_name)} AS entity_name, COUNT(*) AS violation_count "
                    f"FROM {sf} AS s LEFT JOIN {pf} AS p ON p.{qpr} = s.{qp} "
                    f"WHERE s.{qp} <> {z0} AND s.{qp} <> {zf} "
                    f"AND s.load_dts > {hwm_sql} AND p.{qpr} IS NULL",
                    d,
                )
            )

    for lp in fed.ports:
        pf = qualify_federated_name("Z3", lp.port_view_name, aliases, d, ir, fed=fed)
        out.append(
            _ch(
                f"SELECT {_s(lp.port_view_name)} AS entity_name, "
                f"COUNT(*) AS port_row_count FROM {pf}",
                d,
            )
        )
    return out


def emit_estate_verification_pack(
    ir: CertifiedVaultIR,
    target_or_dialect: str = "duckdb_local",
    *,
    dbt_sql_dialect: DbtSqlDialect = "duckdb",
    aliases: Mapping[str, str] | None = None,
    locks: EvolutionLockSpec | None = None,
    high_water_mark: str = "1970-01-01T00:00:00Z",
    prefix_len: int = 8,
    core_schema_override: str | None = None,
    output_dir: Path | None = None,
) -> EstateVerificationPack:
    """Compile and AST-validate a cost-fenced aggregate-only Estate Verification SQL pack."""
    if not (1 <= prefix_len <= 64):
        raise OpenDVError(
            f"prefix_len must be in 1..64, got {prefix_len}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            context={"field": "prefix_len"},
        )
    clean_hwm = validate_high_water_mark(high_water_mark)
    base_prof = get_dialect_profile(target_or_dialect)
    eff_prof = (
        get_dialect_profile(dbt_sql_dialect) if base_prof.sqlglot_dialect is None else base_prof
    )
    eff_tid: SqlTargetId = eff_prof.target_id  # type: ignore[assignment]
    dialect: DbtSqlDialect = eff_prof.sqlglot_dialect or "duckdb"
    res_aliases = (
        dict(aliases)
        if aliases is not None
        else assign_physical_aliases(ir, base_prof.target_id, locks=locks)
    )
    hwm_sql = ts_literal_sql(clean_hwm, eff_tid, dialect)
    stmts = _select_checks(ir, eff_prof, res_aliases, hwm_sql, prefix_len, core_schema_override)
    preamble = ESTATE_SQL_PREAMBLES[eff_tid]
    parts = ([preamble] if preamble else []) + stmts
    full_sql = ";\n\n".join(parts) + (";\n" if parts else "")
    if full_sql:
        validate_readonly_query_pack(full_sql, dialect=eff_tid)
    dbt_yaml = _build_dbt_tests_yaml(ir, core_schema_override)
    sha = hashlib.sha256(full_sql.encode("utf-8")).hexdigest()
    if output_dir is not None:
        vdir = output_dir / "verification"
        vdir.mkdir(parents=True, exist_ok=True)
        (vdir / "estate_verification_pack.sql").write_text(full_sql, encoding="utf-8", newline="\n")
        if base_prof.target_id == "dbt":
            (vdir / "estate_schema_tests.yml").write_text(dbt_yaml, encoding="utf-8", newline="\n")
    return EstateVerificationPack(
        target_id=base_prof.target_id,
        dialect=dialect,
        preamble_sql=preamble,
        statements=tuple(stmts),
        sql=full_sql,
        dbt_tests_yaml=dbt_yaml,
        sha256=sha,
        high_water_mark=clean_hwm,
        prefix_len=prefix_len,
        check_count=len(stmts),
    )


def verify_estate_pack_readonly(pack_sql: str, target_id: str) -> str | None:
    """Return error message if pack_sql fails validate_readonly_query_pack, else None."""
    try:
        validate_readonly_query_pack(pack_sql, dialect=target_id)
        return None
    except OpenDVError as exc:
        return str(exc)


def _checked_duckdb_stmts(pack_sql: str, dialect: str) -> list[Any]:
    if dialect not in ("duckdb", "duckdb_local"):
        raise OpenDVError(
            f"DuckDB execution requires 'duckdb'/'duckdb_local', got '{dialect}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            context={"dialect": dialect},
        )
    if not pack_sql.strip():
        return []
    return parse_and_validate_readonly_query_pack(pack_sql, dialect=dialect)


def _run_stmts_on_conn(conn: duckdb.DuckDBPyConnection, stmts: list[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for idx, stmt in enumerate(stmts):
        cur = conn.execute(stmt.sql(dialect="duckdb"))
        rows = [list(r) for r in cur.fetchall()]
        out.append(
            {
                "statement_index": idx,
                "columns": [d[0] for d in (cur.description or ())],
                "rows": rows,
                "row_count": len(rows),
            }
        )
    return out


def execute_estate_pack_on_conn(
    conn: duckdb.DuckDBPyConnection, pack_sql: str, *, dialect: str = "duckdb_local"
) -> list[dict[str, Any]]:
    """Validate pack_sql fail-closed and execute parsed DuckDB SELECT ASTs on conn."""
    return _run_stmts_on_conn(conn, _checked_duckdb_stmts(pack_sql, dialect))


def execute_estate_pack_duckdb(
    db_path: Path,
    pack_sql: str,
    *,
    dialect: str = "duckdb_local",
    timeout_seconds: float = 15.0,
    memory_limit: str = "256MB",
) -> list[dict[str, Any]]:
    """Validate pack_sql fail-closed and run read-only aggregate checks on a local DuckDB file."""
    stmts = _checked_duckdb_stmts(pack_sql, dialect)
    if not db_path.exists():
        raise OpenDVError(
            f"DuckDB database not found: {db_path}", error_code=ErrorCode.RESOURCE_NOT_FOUND
        )
    conn = duckdb.connect(
        str(db_path),
        read_only=True,
        config={
            "memory_limit": memory_limit,
            "threads": 2,
            "enable_external_access": False,
            "lock_configuration": True,
        },
    )
    timer = threading.Timer(timeout_seconds, conn.interrupt)
    timer.daemon = True
    timer.start()
    try:
        return _run_stmts_on_conn(conn, stmts)
    finally:
        timer.cancel()
        conn.close()


def estate_result_violations(results: list[dict[str, Any]]) -> list[str]:
    """Extract human-readable defect strings for any row with violation_count > 0."""
    defects: list[str] = []
    for res in results:
        if "violation_count" not in res["columns"]:
            continue
        vi = res["columns"].index("violation_count")
        defects.extend(
            f"ESTATE-VERIFY violation on {row[0]}: count={int(row[vi] or 0)}"
            for row in res["rows"]
            if int(row[vi] or 0) > 0
        )
    return defects


def collect_estate_pack_defects(
    conn: duckdb.DuckDBPyConnection,
    ir: CertifiedVaultIR,
    *,
    aliases: Mapping[str, str] | None = None,
    high_water_mark: str = "1970-01-01T00:00:00Z",
    prefix_len: int = 8,
    core_schema_override: str | None = None,
) -> list[str]:
    """Run DuckDB estate verification pack on conn and report any non-zero violation counts."""
    pack = emit_estate_verification_pack(
        ir,
        "duckdb_local",
        aliases=aliases,
        high_water_mark=high_water_mark,
        prefix_len=prefix_len,
        core_schema_override=core_schema_override,
    )
    return estate_result_violations(
        execute_estate_pack_on_conn(conn, pack.sql, dialect="duckdb_local")
    )


__all__ = [
    "ESTATE_SQL_PREAMBLES",
    "EstateVerificationPack",
    "collect_estate_pack_defects",
    "emit_estate_verification_pack",
    "estate_result_violations",
    "execute_estate_pack_duckdb",
    "execute_estate_pack_on_conn",
    "validate_high_water_mark",
    "verify_estate_pack_readonly",
]

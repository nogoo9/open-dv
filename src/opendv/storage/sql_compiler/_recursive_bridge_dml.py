"""Cycle-safe bounded recursive hal_* BOM Bridge CTE compiler across all 8 SQL dialects.

Strictly Layer 2a: imports only opendv.models, dialects, _ddl_common, _dml_common, dialect_hashing.
Pre-split from src/opendv/storage/sql_compiler/_z3_z4_dml.py to keep every module < 5,000 tokens.
"""

from __future__ import annotations

from collections.abc import Mapping

from opendv.models.project import DbtSqlDialect
from opendv.models.vault_ir_certified import CertifiedVaultIR, PitBridgeSpec
from opendv.storage.dialects import SqlDialectProfile
from opendv.storage.sql_compiler._ddl_common import (
    qualify_name,
    quote_cols,
    quote_ident,
    resolve_bridge_hop_columns,
)
from opendv.storage.sql_compiler._dml_common import assert_clean_dml
from opendv.storage.sql_compiler.dialect_hashing import zero_key_hex_sql


def _binary_hex_sql(col_sql: str, dialect: DbtSqlDialect) -> str:
    """Return lowercase hex string SQL expression for a FIXED_BINARY_32 hash key."""
    if dialect in ("duckdb", "databricks"):
        return f"LOWER(HEX({col_sql}))"
    if dialect == "snowflake":
        return f"LOWER(HEX_ENCODE({col_sql}))"
    if dialect == "postgres":
        return f"ENCODE({col_sql}, 'hex')"
    if dialect in ("bigquery", "redshift"):
        return f"LOWER(TO_HEX({col_sql}))"
    if dialect == "tsql":
        return f"LOWER(CONVERT(VARCHAR(MAX), {col_sql}, 2))"
    return f"lower(hex({col_sql}))"


def _concat_sql(parts: list[str], dialect: DbtSqlDialect) -> str:
    """Concatenate string SQL fragments across all 8 SQL dialects."""
    if dialect in ("bigquery", "clickhouse", "snowflake", "tsql"):
        fn = "concat" if dialect == "clickhouse" else "CONCAT"
        return f"{fn}({', '.join(parts)})"
    return " || ".join(parts)


def build_recursive_hal_bridge_select_sql(
    pb: PitBridgeSpec,
    ir: CertifiedVaultIR,
    profile: SqlDialectProfile,
    aliases: Mapping[str, str],
) -> tuple[list[str], str] | None:
    """Build `(cols, select_sql)` for a cycle-safe bounded recursive hal_* BOM Bridge."""
    if pb.object_kind != "BRIDGE" or pb.recursive_hal_link is None:
        return None
    dialect = profile.sqlglot_dialect or "duckdb"
    max_depth = pb.max_recursion_depth or 1
    src_root_hk, root_hk, hop_specs = resolve_bridge_hop_columns(
        pb, ir, profile.max_ident_bytes
    )
    hal_lnk = next((lk for lk in ir.links if lk.link_name == pb.recursive_hal_link), None)
    if hal_lnk is None or not hop_specs:
        return None
    hop = hop_specs[0]
    to_fk_col = hop.to_fk_col or hop.from_fk_col
    hub = next((h for h in ir.hubs if h.hub_name == pb.root_hub), None)
    hub_full = qualify_name(hub.zone_id if hub else "Z2", pb.root_hub, aliases, dialect)
    hal_full = qualify_name(hal_lnk.zone_id, hal_lnk.link_name, aliases, dialect)

    zero_00 = zero_key_hex_sql(dialect, is_error=False)
    zero_ff = zero_key_hex_sql(dialect, is_error=True)
    q_srhk = quote_ident(src_root_hk, dialect)
    q_rhk = quote_ident(root_hk, dialect)
    q_slhk = quote_ident(hop.src_link_hk_col, dialect)
    q_blhk = quote_ident(hop.brg_link_hk_col, dialect)
    q_from = quote_ident(hop.from_fk_col, dialect)
    q_to = quote_ident(to_fk_col, dialect)
    bto_name = hop.brg_to_hub_hk_col or to_fk_col
    q_bto = quote_ident(bto_name, dialect)

    with_kw = "WITH" if dialect == "tsql" else "WITH RECURSIVE"
    p0 = _concat_sql(
        [
            "'|'",
            _binary_hex_sql(f"h.{q_srhk}", dialect),
            "'|'",
            _binary_hex_sql(f"l0.{q_to}", dialect),
            "'|'",
        ],
        dialect,
    )
    pn = _concat_sql(
        ["cte._visited_path", _binary_hex_sql(f"ln.{q_to}", dialect), "'|'"],
        dialect,
    )
    if dialect == "tsql":
        p0 = f"CAST({p0} AS VARCHAR(MAX))"
        pn = f"CAST({pn} AS VARCHAR(MAX))"
    elif dialect == "redshift":
        p0 = f"CAST({p0} AS VARCHAR(65535))"
        pn = f"CAST({pn} AS VARCHAR(65535))"
    pat = _concat_sql(["'%|'", _binary_hex_sql(f"ln.{q_to}", dialect), "'|%'"], dialect)

    cte_sql = (
        f"{with_kw} _hal_bom_cte AS (\n"
        f"    SELECT h.{q_srhk} AS {q_rhk}, l0.{q_slhk} AS {q_blhk}, "
        f"l0.{q_to} AS {q_bto}, 1 AS recursion_depth, l0.load_dts AS load_dts, "
        f"{p0} AS _visited_path\n"
        f"    FROM {hub_full} AS h\n"
        f"    INNER JOIN {hal_full} AS l0 ON l0.{q_from} = h.{q_srhk}\n"
        f"    WHERE h.{q_srhk} <> {zero_00} AND h.{q_srhk} <> {zero_ff}\n"
        f"      AND l0.{q_slhk} <> {zero_00} AND l0.{q_slhk} <> {zero_ff}\n"
        f"      AND l0.{q_to} <> {zero_00} AND l0.{q_to} <> {zero_ff}\n"
        f"      AND l0.{q_to} <> h.{q_srhk}\n"
        f"    UNION ALL\n"
        f"    SELECT cte.{q_rhk} AS {q_rhk}, ln.{q_slhk} AS {q_blhk}, "
        f"ln.{q_to} AS {q_bto}, (cte.recursion_depth + 1) AS recursion_depth, "
        f"ln.load_dts AS load_dts, {pn} AS _visited_path\n"
        f"    FROM _hal_bom_cte AS cte\n"
        f"    INNER JOIN {hal_full} AS ln ON ln.{q_from} = cte.{q_bto}\n"
        f"    WHERE cte.recursion_depth < {max_depth}\n"
        f"      AND ln.{q_slhk} <> {zero_00} AND ln.{q_slhk} <> {zero_ff}\n"
        f"      AND ln.{q_to} <> {zero_00} AND ln.{q_to} <> {zero_ff}\n"
        f"      AND cte._visited_path NOT LIKE {pat}\n"
        f")"
    )

    cols = [root_hk, hop.brg_link_hk_col]
    if hop.brg_to_hub_hk_col is not None:
        cols.append(hop.brg_to_hub_hk_col)
    cols.extend(["recursion_depth", "load_dts"])
    outer_cols = ", ".join(f"cte.{quote_ident(c, dialect)}" for c in cols)
    select_sql = f"{cte_sql}\nSELECT DISTINCT {outer_cols}\nFROM _hal_bom_cte AS cte"
    return cols, select_sql


def format_recursive_bridge_insert_sql(
    pb_full: str,
    cols: list[str],
    select_sql: str,
    profile: SqlDialectProfile,
) -> str:
    """Wrap recursive CTE SELECT into dialect-valid INSERT INTO (pre-INSERT WITH on T-SQL)."""
    dialect = profile.sqlglot_dialect or "duckdb"
    cols_csv = quote_cols(cols, dialect)
    if dialect == "tsql":
        cte_part, outer_part = select_sql.split("\nSELECT DISTINCT ", 1)
        sql = f"{cte_part}\nINSERT INTO {pb_full} ({cols_csv})\nSELECT DISTINCT {outer_part};"
        return assert_clean_dml(sql, dialect)
    settings = "\nSETTINGS join_use_nulls = 1" if dialect == "clickhouse" else ""
    sql = f"INSERT INTO {pb_full} ({cols_csv})\n{select_sql}{settings}"
    return assert_clean_dml(sql, dialect)


__all__ = [
    "build_recursive_hal_bridge_select_sql",
    "format_recursive_bridge_insert_sql",
]

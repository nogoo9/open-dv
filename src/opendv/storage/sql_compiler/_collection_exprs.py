"""Algorithm A.5 collection (ArrayType / MapType) SQL normalization helpers.

Strictly Layer 2a: imports only opendv.models and stdlib.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Any

from opendv.models.project import DbtSqlDialect
from opendv.models.vault_ir import ArrayType, DecimalType, MapType, PortableLogicalType, StructType

TSQL_COLLATION = "Latin1_General_100_BIN2_UTF8"

SQL_RESERVED_KEYWORDS: frozenset[str] = frozenset(
    {
        "all", "alter", "analyse", "analyze", "and", "anti", "any", "array", "as", "asc",
        "asof", "asymmetric", "at", "authorization", "begin", "between", "binary", "both",
        "by", "case", "cast", "check", "collate", "collation", "column", "concurrently",
        "constraint", "create", "cross", "current_catalog", "current_date", "current_role",
        "current_time", "current_timestamp", "current_user", "current_user_id", "default",
        "deferrable", "delete", "desc", "describe", "distinct", "do", "drop", "else", "end",
        "except", "exclude", "exists", "explain", "false", "fetch", "filter", "first", "for",
        "force", "foreign", "freeze", "from", "full", "glob", "global", "grant", "group",
        "having", "if", "ilike", "in", "index", "initially", "inner", "insert", "install",
        "intersect", "into", "is", "isnull", "join", "key", "lambda", "last", "lateral",
        "leading", "left", "like", "limit", "localtime", "localtimestamp", "map", "merge",
        "minus", "natural", "next", "not", "notnull", "null", "nulls", "offset", "on", "only",
        "option", "or", "order", "outer", "over", "overlaps", "partition", "pivot",
        "pivot_longer", "pivot_wider", "placing", "positional", "prewhere", "primary",
        "projection", "qualify", "recursive", "references", "regexp", "returning", "revoke",
        "right", "rlike", "rollback", "sample", "select", "semi", "serdeproperties",
        "session_user", "set", "show", "similar", "some", "struct", "summarize", "symmetric",
        "table", "tablesample", "then", "to", "top", "trailing", "true", "uncache", "undrop",
        "union", "unique", "unpack", "unpivot", "update", "user", "using", "values",
        "variadic", "verbose", "view", "when", "where", "window", "with", "xor",
    }
)


def duckdb_decimal_norm_sql(col_sql: str) -> str:
    """Normalize DuckDB DECIMAL into canonical string matching ir_kernel._normalize_decimal."""
    c = f"CAST({col_sql} AS VARCHAR)"
    return (
        f"CASE WHEN {col_sql} IS NULL THEN NULL WHEN {col_sql} = 0 THEN '0' "
        f"WHEN INSTR({c}, '.') > 0 THEN RTRIM(RTRIM({c}, '0'), '.') ELSE {c} END"
    )


def _needs_duckdb_collection_transform(ltype: PortableLogicalType) -> bool:
    if ltype in ("TIMESTAMP_UTC_US", "FIXED_BINARY_32") or isinstance(
        ltype, (DecimalType, MapType, StructType)
    ):
        return True
    if isinstance(ltype, ArrayType):
        return _needs_duckdb_collection_transform(ltype.element_type)
    return False


def _duckdb_map_key_expr(key_sql: str, key_type: PortableLogicalType) -> str:
    if key_type == "UTF8_STRING":
        return key_sql
    if key_type == "BOOLEAN":
        return f"CASE WHEN {key_sql} THEN 'true' ELSE 'false' END"
    if key_type == "TIMESTAMP_UTC_US":
        return (
            f"STRFTIME(CAST({key_sql} AS TIMESTAMPTZ) AT TIME ZONE 'UTC', "
            f"'%Y-%m-%dT%H:%M:%S.%fZ')"
        )
    if key_type == "DATE32":
        return f"STRFTIME(CAST({key_sql} AS DATE), '%Y-%m-%d')"
    if isinstance(key_type, DecimalType):
        return duckdb_decimal_norm_sql(key_sql)
    return f"CAST({key_sql} AS VARCHAR)"


def _duckdb_collection_expr(
    col_sql: str,
    ltype: PortableLogicalType,
    depth: int = 0,
) -> str:
    if ltype == "TIMESTAMP_UTC_US":
        return (
            f"CASE WHEN {col_sql} IS NULL THEN NULL "
            f"ELSE STRFTIME(CAST({col_sql} AS TIMESTAMPTZ) AT TIME ZONE 'UTC', "
            f"'%Y-%m-%dT%H:%M:%S.%fZ') END"
        )
    if ltype == "FIXED_BINARY_32":
        return f"CASE WHEN {col_sql} IS NULL THEN NULL ELSE LOWER(HEX(CAST({col_sql} AS BLOB))) END"
    if isinstance(ltype, DecimalType):
        return duckdb_decimal_norm_sql(col_sql)
    if isinstance(ltype, StructType):
        sorted_fields = sorted(ltype.fields, key=lambda sf: sf.name)
        pack_args = ", ".join(
            f'"{sf.name}" := '
            f"{_duckdb_collection_expr(f'{col_sql}.\"{sf.name}\"', sf.field_type, depth + 1)}"
            for sf in sorted_fields
        )
        return f"CASE WHEN {col_sql} IS NULL THEN NULL ELSE STRUCT_PACK({pack_args}) END"
    if isinstance(ltype, ArrayType):
        if _needs_duckdb_collection_transform(ltype.element_type):
            var = f"_el{depth}"
            inner = _duckdb_collection_expr(var, ltype.element_type, depth + 1)
            return f"LIST_TRANSFORM({col_sql}, lambda {var}: {inner})"
        return col_sql
    if isinstance(ltype, MapType):
        var = f"_kv{depth}"
        if ltype.key_type != "UTF8_STRING" or _needs_duckdb_collection_transform(ltype.value_type):
            k_expr = _duckdb_map_key_expr(f"{var}.key", ltype.key_type)
            v_expr = _duckdb_collection_expr(f"{var}.value", ltype.value_type, depth + 1)
            return (
                f"MAP_FROM_ENTRIES(LIST_SORT(LIST_TRANSFORM(MAP_ENTRIES({col_sql}), "
                f"lambda {var}: STRUCT_PACK(key := {k_expr}, value := {v_expr}))))"
            )
        return f"MAP_FROM_ENTRIES(LIST_SORT(MAP_ENTRIES({col_sql})))"
    return col_sql


def collection_norm_sql(
    col_sql: str,
    logical_type: ArrayType | MapType | StructType,
    dialect: DbtSqlDialect,
) -> str:
    """Render canonical JSON serialization SQL for Array/Map/Struct across 8 SQL dialects."""
    if dialect == "duckdb":
        expr = _duckdb_collection_expr(col_sql, logical_type)
        return f"CAST(TO_JSON({expr}) AS VARCHAR)"
    if dialect == "databricks":
        return f"TO_JSON({col_sql})"
    if dialect == "snowflake":
        return f"CAST(TO_JSON({col_sql}) AS VARCHAR)"
    if dialect == "postgres":
        return f"CAST(TO_JSON({col_sql}) AS TEXT)"
    if dialect == "bigquery":
        return f"TO_JSON_STRING({col_sql})"
    if dialect == "tsql":
        return f"CAST({col_sql} AS VARCHAR(MAX)) COLLATE {TSQL_COLLATION}"
    if dialect == "redshift":
        return f"CAST(JSON_SERIALIZE({col_sql}) AS VARCHAR(65535))"
    return f"toJSONString({col_sql})"


def _split_dt_fields(s: str) -> list[str]:
    out: list[str] = []
    depth, cur, quote = 0, [], ""
    for ch in s:
        if quote:
            cur.append(ch)
            quote = "" if ch == quote else quote
        elif ch in ("'", '"'):
            quote = ch
            cur.append(ch)
        elif ch in "([<":
            depth += 1
            cur.append(ch)
        elif ch in ")]>":
            depth -= 1
            cur.append(ch)
        elif ch == "," and depth == 0:
            if part := "".join(cur).strip():
                out.append(part)
            cur = []
        else:
            cur.append(ch)
    if tail := "".join(cur).strip():
        out.append(tail)
    return out


def duckdb_typed_literal(
    val: Any,
    dtype_str: str,
    scalar_lit_fn: Callable[[Any], str],
) -> str:
    """Render a DuckDB SQL literal cast cleanly to STRUCT, STRUCT[], MAP, or scalar dtype."""
    if val is None:
        return "NULL"
    dt = dtype_str.strip()
    dt_u = dt.upper()
    if dt.endswith("[]") and isinstance(val, (list, tuple)):
        el_dt = dt[:-2].strip()
        els = ", ".join(duckdb_typed_literal(x, el_dt, scalar_lit_fn) for x in val)
        return f"CAST([{els}] AS {dt})"
    if dt_u.startswith("STRUCT(") and dt.endswith(")"):
        if isinstance(val, str):
            try:
                obj: Any = json.loads(val)
            except json.JSONDecodeError:
                obj = val
        else:
            obj = val
        if isinstance(obj, (Mapping, list, tuple)):
            flds = [p.partition(" ") for p in _split_dt_fields(dt[7:-1])]
            pairs: list[str] = []
            for i, (fn_raw, _, ft) in enumerate(flds):
                fn = fn_raw.strip('"')
                fv = (
                    obj.get(fn)
                    if isinstance(obj, Mapping)
                    else (obj[i] if i < len(obj) else None)
                )
                pairs.append(f"'{fn}': {duckdb_typed_literal(fv, ft.strip(), scalar_lit_fn)}")
            return f"CAST({{{', '.join(pairs)}}} AS {dt})"
    if dt_u.startswith("MAP(") and dt.endswith(")") and isinstance(val, Mapping):
        kv = _split_dt_fields(dt[4:-1])
        if len(kv) == 2:
            m_pairs = ", ".join(
                f"{duckdb_typed_literal(k, kv[0], scalar_lit_fn)}: "
                f"{duckdb_typed_literal(v, kv[1], scalar_lit_fn)}"
                for k, v in val.items()
            )
            return f"CAST(MAP {{{m_pairs}}} AS {dt})"
    if isinstance(val, (list, tuple, Mapping)):
        return f"CAST({scalar_lit_fn(val)} AS {dt})"
    if isinstance(val, str) and dt_u.startswith(
        (
            "DECIMAL",
            "TIMESTAMPTZ",
            "TIMESTAMP WITH TIME ZONE",
            "DATE",
            "JSON",
            "BLOB",
            "STRUCT",
            "MAP",
        )
    ):
        return f"CAST({scalar_lit_fn(val)} AS {dt})"
    if isinstance(val, Decimal):
        return f"CAST({scalar_lit_fn(val)} AS {dt})"
    return scalar_lit_fn(val)


__all__ = [
    "SQL_RESERVED_KEYWORDS",
    "TSQL_COLLATION",
    "collection_norm_sql",
    "duckdb_decimal_norm_sql",
    "duckdb_typed_literal",
]

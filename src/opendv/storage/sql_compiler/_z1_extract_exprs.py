"""Zone-1 LateralUnnestSpec & StructuredExtractSpec 8-dialect SQL compiler helpers.

Strictly Layer 2a: imports only opendv.models, dialects, _ddl_common, and stdlib.
"""

from __future__ import annotations

from collections.abc import Mapping

from opendv.models.project import DbtSqlDialect
from opendv.models.vault_ir import (
    ArrayType,
    LateralUnnestSpec,
    MapType,
    PortableLogicalType,
    StructType,
    StructuredExtractSpec,
)
from opendv.models.vault_ir_certified import BronzeTableSpec, StagingViewSpec
from opendv.storage.dialects import SqlDialectProfile, lower_logical_type
from opendv.storage.sql_compiler._ddl_common import qualify_name, quote_ident


def _json_path_str(segments: tuple[str | int, ...]) -> str:
    if not segments:
        return "$"
    parts = ["$"]
    for seg in segments:
        parts.append(f"[{seg}]" if isinstance(seg, int) else f".{seg}")
    return "".join(parts)


def _rel_path_str(segments: tuple[str | int, ...]) -> str:
    out: list[str] = []
    for seg in segments:
        if isinstance(seg, int):
            out.append(f"[{seg}]")
        elif out:
            out.append(f".{seg}")
        else:
            out.append(seg)
    return "".join(out)


def _target_for_dialect(dialect: DbtSqlDialect) -> str:
    return {
        "duckdb": "duckdb_local",
        "databricks": "databricks_uc",
        "snowflake": "snowflake",
        "postgres": "postgres",
        "bigquery": "bigquery",
        "tsql": "sqlserver_fabric",
        "redshift": "redshift",
        "clickhouse": "clickhouse",
    }[dialect]


def _is_bigquery_json(ltype: PortableLogicalType | None) -> bool:
    return ltype is not None and lower_logical_type(ltype, "bigquery") == "JSON"


def compile_lateral_unnest_clause(
    lu: LateralUnnestSpec,
    base_expr: str,
    base_type: PortableLogicalType | None,
    dialect: DbtSqlDialect,
) -> tuple[str, str, str | None]:
    """Compile a single LateralUnnestSpec into `(join_clause, element_ref, ord_expr)`."""
    q_u = quote_ident(lu.unnest_alias, dialect)
    q_ord = quote_ident(lu.ordinality_col, dialect) if lu.ordinality_col else None
    jp = _json_path_str(lu.json_array_path)
    is_json = (
        bool(lu.json_array_path)
        or base_type in ("JSON_DOCUMENT", "UTF8_STRING")
        or (dialect == "bigquery" and _is_bigquery_json(base_type))
    )

    if dialect == "duckdb":
        arr_expr = f"CAST(JSON_EXTRACT({base_expr}, '{jp}') AS JSON[])" if is_json else base_expr
        lat_alias = quote_ident(f"_lat_{lu.unnest_alias}", dialect)
        ord_part = f", GENERATE_SUBSCRIPTS({arr_expr}, 1) AS {q_ord}" if q_ord else ""
        join_kw = "LEFT JOIN" if lu.outer else "CROSS JOIN"
        on_part = " ON TRUE" if lu.outer else ""
        join_clause = (
            f"{join_kw} LATERAL (SELECT UNNEST({arr_expr}) AS {q_u}{ord_part}) "
            f"AS {lat_alias}{on_part}"
        )
        return join_clause, f"{lat_alias}.{q_u}", (f"{lat_alias}.{q_ord}" if q_ord else None)

    if dialect == "databricks":
        if is_json:
            j_src = (
                f"GET_JSON_OBJECT({base_expr}, '{jp}')" if lu.json_array_path else base_expr
            )
            arr_expr = f"CAST({j_src} AS ARRAY<STRING>)"
        else:
            arr_expr = base_expr
        outer_kw = "OUTER " if lu.outer else ""
        lat_alias = quote_ident(f"_lat_{lu.unnest_alias}", dialect)
        if q_ord:
            pos_col = quote_ident(f"_pos_{lu.unnest_alias}", dialect)
            join_clause = (
                f"LATERAL VIEW {outer_kw}POSEXPLODE({arr_expr}) {lat_alias} AS {pos_col}, {q_u}"
            )
            return join_clause, q_u, f"CAST(({pos_col} + 1) AS BIGINT)"
        join_clause = f"LATERAL VIEW {outer_kw}EXPLODE({arr_expr}) {lat_alias} AS {q_u}"
        return join_clause, q_u, None

    if dialect == "snowflake":
        j_src = f"PARSE_JSON({base_expr})" if base_type == "UTF8_STRING" else base_expr
        if lu.json_array_path:
            arr_expr = (
                f"GET_PATH({j_src}, '{_rel_path_str(lu.json_array_path)}')"
                if j_src.startswith("PARSE_JSON(")
                else f"{j_src}:{':'.join(lu.json_array_path)}"
            )
        else:
            arr_expr = j_src
        outer_flag = "TRUE" if lu.outer else "FALSE"
        join_clause = f", LATERAL FLATTEN(INPUT => {arr_expr}, OUTER => {outer_flag}) AS {q_u}"
        ord_expr = f"CAST(({q_u}.index + 1) AS NUMBER(19,0))" if q_ord else None
        return join_clause, f"{q_u}.value", ord_expr

    if dialect == "postgres":
        use_jsonb = is_json or (
            base_type is not None and lower_logical_type(base_type, "postgres") == "JSONB"
        )
        if use_jsonb:
            jb = f"CAST({base_expr} AS JSONB)" if base_type == "UTF8_STRING" else base_expr
            if lu.json_array_path:
                segs = ", ".join(f"'{s}'" for s in lu.json_array_path)
                arr_expr = f"JSONB_EXTRACT_PATH({jb}, {segs})"
            else:
                arr_expr = jb
            fn_call = f"JSONB_ARRAY_ELEMENTS({arr_expr})"
        else:
            fn_call = f"UNNEST({base_expr})"
        if q_ord:
            alias_spec = f"WITH ORDINALITY AS {q_u}({q_u}, {q_ord})"
            pg_ord: str | None = f"{q_u}.{q_ord}"
        else:
            alias_spec = f"AS {q_u}({q_u})"
            pg_ord = None
        join_clause = (
            f"LEFT JOIN LATERAL {fn_call} {alias_spec} ON TRUE"
            if lu.outer
            else f"CROSS JOIN LATERAL {fn_call} {alias_spec}"
        )
        return join_clause, f"{q_u}.{q_u}", pg_ord

    if dialect == "bigquery":
        if is_json:
            jb = f"PARSE_JSON({base_expr})" if base_type == "UTF8_STRING" else base_expr
            arr_expr = f"JSON_QUERY_ARRAY({jb}, '{jp}')"
        else:
            arr_expr = base_expr
        join_kw = "LEFT JOIN" if lu.outer else "CROSS JOIN"
        if q_ord:
            off_alias = quote_ident(f"_off_{lu.unnest_alias}", dialect)
            join_clause = f"{join_kw} UNNEST({arr_expr}) AS {q_u} WITH OFFSET AS {off_alias}"
            return join_clause, q_u, f"({off_alias} + 1)"
        return f"{join_kw} UNNEST({arr_expr}) AS {q_u}", q_u, None

    if dialect == "tsql":
        apply_kw = "OUTER APPLY" if lu.outer else "CROSS APPLY"
        openjson = (
            f"OPENJSON({base_expr}, '{jp}')" if lu.json_array_path else f"OPENJSON({base_expr})"
        )
        ord_expr = f"(CAST({q_u}.[key] AS BIGINT) + 1)" if q_ord else None
        return f"{apply_kw} {openjson} AS {q_u}", f"{q_u}.[value]", ord_expr

    if dialect == "redshift":
        sb = f"JSON_PARSE({base_expr})" if base_type == "UTF8_STRING" else base_expr
        arr_expr = (
            f"{sb}.{'.'.join(quote_ident(s, dialect) for s in lu.json_array_path)}"
            if lu.json_array_path
            else sb
        )
        if q_ord:
            off_alias = quote_ident(f"_off_{lu.unnest_alias}", dialect)
            at_part = f" AT {off_alias}"
            ord_expr = f"({off_alias} + 1)"
        else:
            at_part = ""
            ord_expr = None
        join_clause = (
            f"LEFT JOIN {arr_expr} AS {q_u}{at_part} ON TRUE"
            if lu.outer
            else f", {arr_expr} AS {q_u}{at_part}"
        )
        return join_clause, q_u, ord_expr

    # clickhouse
    if is_json:
        keys = ", ".join(f"'{s}'" for s in lu.json_array_path)
        s_expr = f"toString({base_expr})"
        arr_expr = (
            f"JSONExtractArrayRaw({s_expr}, {keys})" if keys else f"JSONExtractArrayRaw({s_expr})"
        )
    else:
        arr_expr = base_expr
    prefix = "LEFT ARRAY JOIN" if lu.outer else "ARRAY JOIN"
    if q_ord:
        ord_alias = quote_ident(f"_ord_{lu.unnest_alias}", dialect)
        join_clause = f"{prefix} {arr_expr} AS {q_u}, arrayEnumerate({arr_expr}) AS {ord_alias}"
        ord_expr = (
            f"if({ord_alias} = 0, NULL, CAST({ord_alias} AS Nullable(Int64)))"
            if lu.outer
            else f"CAST({ord_alias} AS Int64)"
        )
        return join_clause, q_u, ord_expr
    return f"{prefix} {arr_expr} AS {q_u}", q_u, None


def compile_structured_extract_expr(
    se: StructuredExtractSpec,
    source_expr: str,
    source_type: PortableLogicalType | None,
    target_id: str,
    dialect: DbtSqlDialect,
    *,
    source_is_json: bool = False,
) -> str:
    """Compile a StructuredExtractSpec into a typed dialect-native SQL expression."""
    target_dt = lower_logical_type(se.logical_type, target_id)
    is_json_out = se.logical_type == "JSON_DOCUMENT" or isinstance(
        se.logical_type, (ArrayType, MapType, StructType)
    )
    use_native_struct = (
        se.extract_kind == "STRUCT_FIELD"
        and not source_is_json
        and source_type not in ("JSON_DOCUMENT", "UTF8_STRING")
        and not (dialect == "bigquery" and _is_bigquery_json(source_type))
    )
    segs = se.path_segments
    jp = _json_path_str(segs)

    if dialect == "duckdb":
        if use_native_struct:
            expr = source_expr
            for seg in segs:
                expr = (
                    f"({expr})[{seg + 1}]"
                    if isinstance(seg, int)
                    else f"{expr}.{quote_ident(seg, dialect)}"
                )
            return f"CAST({expr} AS {target_dt})"
        raw = (
            f"JSON_EXTRACT({source_expr}, '{jp}')"
            if is_json_out
            else f"JSON_EXTRACT_STRING({source_expr}, '{jp}')"
        )
        return f"CAST({raw} AS {target_dt})"

    if dialect == "databricks":
        if use_native_struct:
            expr = source_expr
            for seg in segs:
                expr = (
                    f"{expr}[{seg}]"
                    if isinstance(seg, int)
                    else f"{expr}.{quote_ident(seg, dialect)}"
                )
            return f"CAST({expr} AS {target_dt})"
        return f"CAST(GET_JSON_OBJECT({source_expr}, '{jp}') AS {target_dt})"

    if dialect == "snowflake":
        base_v = f"PARSE_JSON({source_expr})" if source_type == "UTF8_STRING" else source_expr
        if not segs:
            return f"CAST({base_v} AS {target_dt})"
        if not any(isinstance(s, int) for s in segs) and not base_v.startswith("PARSE_JSON("):
            nav = f"{base_v}:{':'.join(str(s) for s in segs)}"
        else:
            nav = f"GET_PATH({base_v}, '{_rel_path_str(segs)}')"
        return f"CAST({nav} AS {target_dt})"

    if dialect == "postgres":
        jb = f"CAST({source_expr} AS JSONB)" if source_type == "UTF8_STRING" else source_expr
        if not segs:
            raw = jb if is_json_out else f"({jb} #>> '{{}}')"
        elif any(isinstance(s, int) for s in segs):
            pg_path = "{" + ",".join(str(s) for s in segs) + "}"
            op = "#>" if is_json_out else "#>>"
            raw = f"({jb} {op} '{pg_path}')"
        else:
            args = ", ".join(f"'{s}'" for s in segs)
            fn_pg = "JSONB_EXTRACT_PATH" if is_json_out else "JSONB_EXTRACT_PATH_TEXT"
            raw = f"{fn_pg}({jb}, {args})"
        return f"CAST({raw} AS {target_dt})"

    if dialect == "bigquery":
        if use_native_struct:
            expr = source_expr
            for seg in segs:
                expr = (
                    f"{expr}[OFFSET({seg})]"
                    if isinstance(seg, int)
                    else f"{expr}.{quote_ident(seg, dialect)}"
                )
            return f"CAST({expr} AS {target_dt})"
        jb = f"PARSE_JSON({source_expr})" if source_type == "UTF8_STRING" else source_expr
        fn = "JSON_QUERY" if is_json_out else "JSON_VALUE"
        return f"CAST({fn}({jb}, '{jp}') AS {target_dt})"

    if dialect == "tsql":
        if not segs:
            return f"CAST({source_expr} AS {target_dt})"
        fn = "JSON_QUERY" if is_json_out else "JSON_VALUE"
        return f"CAST({fn}({source_expr}, '{jp}') AS {target_dt})"

    if dialect == "redshift":
        sb = f"JSON_PARSE({source_expr})" if source_type == "UTF8_STRING" else source_expr
        nav = sb
        for seg in segs:
            nav = f"{nav}[{seg}]" if isinstance(seg, int) else f"{nav}.{quote_ident(seg, dialect)}"
        return f"CAST({nav} AS {target_dt})"

    # clickhouse
    ch_dt = target_dt
    if se.nullable and not ch_dt.startswith(("Array(", "Map(", "Tuple(", "JSON", "Nullable(")):
        ch_dt = f"Nullable({ch_dt})"
    if use_native_struct:
        expr = source_expr
        for seg in segs:
            expr = (
                f"{expr}[{seg + 1}]"
                if isinstance(seg, int)
                else f"tupleElement({expr}, '{seg}')"
            )
        return f"CAST({expr} AS {ch_dt})"
    s_expr = f"toString({source_expr})"
    if is_json_out:
        keys = ", ".join(str(s + 1) if isinstance(s, int) else f"'{s}'" for s in segs)
        raw = f"JSONExtractRaw({s_expr}, {keys})" if keys else s_expr
        return f"CAST({raw} AS {ch_dt})"
    keys = ", ".join(str(s + 1) if isinstance(s, int) else f"'{s}'" for s in segs)
    raw = f"JSONExtractString({s_expr}, {keys})" if keys else f"JSONExtractString({s_expr})"
    if se.nullable:
        raw = f"nullIf({raw}, '')"
    return f"CAST({raw} AS {ch_dt})"


def compile_z1_inner_subquery(
    stg: StagingViewSpec,
    bronze: BronzeTableSpec,
    profile: SqlDialectProfile,
    aliases: Mapping[str, str],
) -> tuple[str, dict[str, PortableLogicalType], set[str]]:
    """Build inner `(SELECT _b.<cols>, <ord>, <extracts> FROM <bronze> AS _b <laterals>)` SQL."""
    dialect = profile.sqlglot_dialect or "duckdb"
    target_id = profile.target_id or _target_for_dialect(dialect)
    bronze_full = qualify_name("Z0", bronze.table_name, aliases, dialect)
    inner_types: dict[str, PortableLogicalType] = {c.name: c.logical_type for c in bronze.columns}
    inner_names: set[str] = {c.name for c in bronze.columns}

    overridden = {
        *(lu.ordinality_col for lu in stg.lateral_unnests if lu.ordinality_col),
        *(se.target_col for se in stg.structured_extracts),
    }
    inner_projs: list[str] = [
        f"_b.{quote_ident(c.name, dialect)}" for c in bronze.columns if c.name not in overridden
    ]

    unnest_refs: dict[str, str] = {}
    unnest_types: dict[str, PortableLogicalType | None] = {}
    unnest_is_json: dict[str, bool] = {}
    join_clauses: list[str] = []

    for lu in stg.lateral_unnests:
        if lu.source_col in unnest_refs:
            base_expr = unnest_refs[lu.source_col]
            base_type = unnest_types.get(lu.source_col)
            base_is_json = unnest_is_json.get(lu.source_col, False)
        else:
            base_expr = f"_b.{quote_ident(lu.source_col, dialect)}"
            base_type = inner_types.get(lu.source_col)
            base_is_json = base_type in ("JSON_DOCUMENT", "UTF8_STRING")

        if lu.json_array_path or base_is_json or base_type in ("JSON_DOCUMENT", "UTF8_STRING"):
            elem_type: PortableLogicalType | None = "JSON_DOCUMENT"
            elem_is_json = True
        elif isinstance(base_type, ArrayType):
            elem_type = base_type.element_type
            elem_is_json = elem_type == "JSON_DOCUMENT" or (
                dialect == "bigquery" and _is_bigquery_json(base_type)
            )
        else:
            elem_type = None
            elem_is_json = False

        eff_btype: PortableLogicalType | None = (
            "JSON_DOCUMENT" if base_is_json and base_type is None else base_type
        )
        join_clause, elem_ref, ord_expr = compile_lateral_unnest_clause(
            lu, base_expr, eff_btype, dialect
        )
        join_clauses.append(join_clause)
        unnest_refs[lu.unnest_alias] = elem_ref
        unnest_types[lu.unnest_alias] = elem_type
        unnest_is_json[lu.unnest_alias] = elem_is_json
        if lu.ordinality_col and ord_expr is not None:
            inner_projs.append(f"{ord_expr} AS {quote_ident(lu.ordinality_col, dialect)}")
            inner_types[lu.ordinality_col] = "INT64"
            inner_names.add(lu.ordinality_col)

    extracted_exprs: dict[str, str] = {}
    for se in stg.structured_extracts:
        if se.source_ref in unnest_refs:
            src_expr = unnest_refs[se.source_ref]
            src_type = unnest_types.get(se.source_ref)
            src_is_json = unnest_is_json.get(se.source_ref, False)
        elif se.source_ref in extracted_exprs:
            src_expr = extracted_exprs[se.source_ref]
            src_type = inner_types.get(se.source_ref)
            src_is_json = src_type in ("JSON_DOCUMENT", "UTF8_STRING")
        else:
            src_expr = f"_b.{quote_ident(se.source_ref, dialect)}"
            src_type = inner_types.get(se.source_ref)
            src_is_json = src_type == "JSON_DOCUMENT"

        expr_sql = compile_structured_extract_expr(
            se, src_expr, src_type, target_id, dialect, source_is_json=src_is_json
        )
        extracted_exprs[se.target_col] = expr_sql
        inner_projs.append(f"{expr_sql} AS {quote_ident(se.target_col, dialect)}")
        inner_types[se.target_col] = se.logical_type
        inner_names.add(se.target_col)

    join_sql = "".join(
        jc if jc.startswith(",") else f"\n    {jc}" for jc in join_clauses
    )
    inner_body = (
        f"    SELECT\n"
        f"        {',\n        '.join(inner_projs)}\n"
        f"    FROM {bronze_full} AS _b{join_sql}"
    )
    return f"(\n{inner_body}\n) AS src", inner_types, inner_names


__all__ = [
    "compile_lateral_unnest_clause",
    "compile_structured_extract_expr",
    "compile_z1_inner_subquery",
]

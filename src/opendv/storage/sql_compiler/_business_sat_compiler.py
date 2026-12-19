"""Zero-SQL BusinessExprNode & Zone-3 BusinessRuleSatSpec 8-dialect SQL compiler.

Strictly Layer 2a: imports opendv.models, dialects, and sql_compiler siblings.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal

import opendv.models.business_vault as _bv
from opendv.models.project import DbtSqlDialect
from opendv.models.vault_ir import DecimalType, PortableLogicalType
from opendv.models.vault_ir_certified import (
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    HashRecipeSpec,
    IRField,
)
from opendv.storage.dialects import SqlDialectProfile, lower_logical_type
from opendv.storage.sql_compiler import _ddl_common as _dc
from opendv.storage.sql_compiler import _dml_common as _dm
from opendv.storage.sql_compiler import dialect_hashing as _dh
from opendv.storage.sql_compiler._dbt_esat_dml import (
    bv_input_meta,
    bv_lit_sql,
    bv_pred_sql,
    bv_referenced_cols,
)
from opendv.storage.sql_compiler._federation_compiler import qualify_federated_name
from opendv.storage.sql_compiler._sat_bitemporal_dml import sat_upsert_sql as _sat_upsert_sql
from opendv.storage.sql_compiler.ddl_builders import _wrap_create_table

_ARITH = {"ADD": "+", "SUB": "-", "MUL": "*"}
_BUMP_1US = {
    "bigquery": "TIMESTAMP_ADD({c}, INTERVAL 1 MICROSECOND)",
    "tsql": "DATEADD(microsecond, 1, {c})",
    "snowflake": "DATEADD(microsecond, 1, {c})",
    "redshift": "DATEADD(microsecond, 1, {c})",
    "clickhouse": "addMicroseconds({c}, 1)",
    "databricks": "({c} + INTERVAL 1 MICROSECOND)",
}


def resolve_bv_sat_columns(bv: _bv.BusinessRuleSatSpec) -> list[IRField]:
    """Return certified IRField columns or synthesize canonical Z3 bv_sat columns."""
    if bv.columns:
        return list(bv.columns)
    specs: list[tuple[str, PortableLogicalType, bool, bool, str | None]] = [
        (bv.parent_hk_col, "FIXED_BINARY_32", False, False, "HASH_KEY"),
        ("load_dts", "TIMESTAMP_UTC_US", False, False, "AUDIT_DTS"),
        ("rec_src", "UTF8_STRING", False, False, "AUDIT_SRC"),
        ("hash_diff", "FIXED_BINARY_32", False, False, "HASH_DIFF"),
        *((f.name, f.logical_type, f.nullable, f.is_pii, None) for f in bv.computed_fields),
    ]
    return [
        IRField(field_id=i, name=n, logical_type=lt, nullable=nu, is_pii=pii, classification_tag=t)
        for i, (n, lt, nu, pii, t) in enumerate(specs, start=1)
    ]


def _cast_dt(lt: PortableLogicalType, prof: SqlDialectProfile, *, nullable: bool) -> str:
    d = prof.sqlglot_dialect or "duckdb"
    dt = lower_logical_type(lt, prof.target_id, include_tsql_collation=False)
    if (
        d == "clickhouse"
        and nullable
        and not dt.startswith(("Array(", "Map(", "Tuple(", "JSON", "Nullable("))
    ):
        return f"Nullable({dt})"
    return dt


def _lit_expr_sql(expr: _bv.LiteralExpr, prof: SqlDialectProfile) -> str:
    d, val, lt = prof.sqlglot_dialect or "duckdb", expr.value, expr.logical_type
    if val is None:
        return "NULL" if lt is None else f"CAST(NULL AS {_cast_dt(lt, prof, nullable=True)})"
    if isinstance(val, bool):
        raw = bv_lit_sql(val, d)
        return (
            f"CAST({raw} AS {_cast_dt(lt, prof, nullable=False)})"
            if (lt and lt != "BOOLEAN")
            else raw
        )
    if isinstance(val, (int, float)):
        s = (
            format(Decimal(str(val)), "f")
            if (isinstance(val, float) and isinstance(lt, DecimalType))
            else str(val)
        )
        return f"CAST({s} AS {_cast_dt(lt, prof, nullable=False)})" if lt else s
    if lt == "TIMESTAMP_UTC_US":
        return _dm.ts_literal_sql(str(val), prof.target_id, d)
    ls = bv_lit_sql(str(val), d)
    return (
        f"CAST({ls} AS {_cast_dt(lt, prof, nullable=False)})"
        if (lt and lt != "UTF8_STRING")
        else ls
    )


def compile_business_expr_sql(
    expr: _bv.BusinessExprNode,
    profile: SqlDialectProfile,
    *,
    default_alias: str | None = None,
) -> str:
    """Compile a zero-SQL BusinessExprNode AST into dialect-portable SQL."""
    d = profile.sqlglot_dialect or "duckdb"
    if isinstance(expr, _bv.ColRefExpr):
        return f"{_dc.quote_ident(expr.source_alias, d)}.{_dc.quote_ident(expr.column_name, d)}"
    if isinstance(expr, _bv.LiteralExpr):
        return _lit_expr_sql(expr, profile)
    if isinstance(expr, _bv.BinaryArithExpr):
        lf = compile_business_expr_sql(expr.left, profile, default_alias=default_alias)
        rt = compile_business_expr_sql(expr.right, profile, default_alias=default_alias)
        if expr.op == "DIV_SAFE":
            return f"({lf} / {'nullIf' if d == 'clickhouse' else 'NULLIF'}({rt}, 0))"
        return f"({lf} {_ARITH[expr.op]} {rt})"
    if isinstance(expr, _bv.CoalesceExpr):
        args = ", ".join(
            compile_business_expr_sql(a, profile, default_alias=default_alias) for a in expr.args
        )
        return f"COALESCE({args})"
    if isinstance(expr, _bv.CaseWhenExpr):
        parts = [
            f"WHEN {bv_pred_sql(b.when_predicate, d, default_alias)} "
            f"THEN {compile_business_expr_sql(b.then_expr, profile, default_alias=default_alias)}"
            for b in expr.branches
        ]
        el = compile_business_expr_sql(expr.else_expr, profile, default_alias=default_alias)
        return f"CASE {' '.join(parts)} ELSE {el} END"
    if isinstance(expr, _bv.CastExpr):
        inner = compile_business_expr_sql(expr.expr, profile, default_alias=default_alias)
        return f"CAST({inner} AS {_cast_dt(expr.target_type, profile, nullable=True)})"
    raise TypeError(f"Unsupported BusinessExprNode: {type(expr).__name__}")


def build_business_sat_ddl(
    bv_sat: _bv.BusinessRuleSatSpec,
    profile: SqlDialectProfile,
    aliases: Mapping[str, str],
) -> str:
    """Emit Zone-3 `business_vault.<phys>` CREATE TABLE DDL for BusinessRuleSatSpec."""
    d = profile.sqlglot_dialect or "duckdb"
    full = _dc.qualify_name(bv_sat.zone_id, bv_sat.sat_name, aliases, d)
    cols = [_dc.col_def_sql(c, profile.target_id, d) for c in resolve_bv_sat_columns(bv_sat)]
    pk = [bv_sat.parent_hk_col, "load_dts"]
    return _wrap_create_table(full, cols, pk, profile, order_by_cols=pk)


def _greatest_ldts(terms: list[str], d: DbtSqlDialect) -> str:
    if len(terms) == 1:
        return terms[0]
    if d in ("tsql", "clickhouse"):
        acc = terms[0]
        for nxt in terms[1:]:
            acc = (
                f"CASE WHEN {nxt} > {acc} THEN {nxt} ELSE {acc} END"
                if d == "tsql"
                else f"greatest({acc}, {nxt})"
            )
        return acc
    return f"GREATEST({', '.join(terms)})"


def build_business_sat_select_sql(
    bv_sat: _bv.BusinessRuleSatSpec,
    ir: CertifiedVaultIR,
    profile: SqlDialectProfile,
    aliases: Mapping[str, str],
    *,
    core_schema_override: str | None = None,
) -> str:
    """Build derived-table SELECT (no CTEs) computing fields & Alg A.5 hash_diff."""
    d = profile.sqlglot_dialect or "duckdb"
    z0, zf = _dh.zero_key_hex_sql(d, is_error=False), _dh.zero_key_hex_sql(d, is_error=True)
    anc = next(i for i in bv_sat.inputs if i.join_kind == "ANCHOR")
    az, ahk_def, acols, _, _ = bv_input_meta(anc.entity_name, bv_sat.parent_hk_col, ir)
    anc_full = qualify_federated_name(
        az, anc.entity_name, aliases, d, ir, core_schema_override=core_schema_override
    )
    anc_hk = anc.join_on_hk_col or ahk_def
    qa, qahk = _dc.quote_ident(anc.alias, d), _dc.quote_ident(anc_hk, d)

    ref_cols = bv_referenced_cols(bv_sat)
    ldts_terms = [f"{qa}.load_dts"]
    joins: list[str] = []
    for inp in bv_sat.inputs:
        if inp.join_kind == "ANCHOR":
            continue
        iz, ihk_def, icols, app, has_hd = bv_input_meta(inp.entity_name, bv_sat.parent_hk_col, ir)
        inp_full = qualify_federated_name(
            iz, inp.entity_name, aliases, d, ir, core_schema_override=core_schema_override
        )
        qi = _dc.quote_ident(inp.alias, d)
        hk_pref = inp.join_on_hk_col
        ihk = hk_pref if (hk_pref and (not icols or hk_pref in icols)) else ihk_def
        jhk = hk_pref if (hk_pref and (not acols or hk_pref in acols)) else (
            ihk_def if (not hk_pref and (not acols or ihk_def in acols)) else anc_hk
        )
        qihk, qjhk = _dc.quote_ident(ihk, d), _dc.quote_ident(jhk, d)
        if inp.latest_only and inp.entity_name.startswith(("sat_", "mas_", "esat_", "bv_sat_")):
            scols = list(
                dict.fromkeys([
                    *icols, ihk, "load_dts", "rec_src",
                    *(["hash_diff"] if has_hd else []), *([app] if app else []),
                    *ref_cols.get(inp.alias, ()),
                ])
            )
            ob = [
                *([f"{_dc.quote_ident(app, d)} DESC"] if app else []),
                "load_dts DESC", *(["hash_diff DESC"] if has_hd else []), "rec_src ASC",
            ]
            sub = (
                f"SELECT {_dc.quote_cols(scols, d)}, ROW_NUMBER() OVER (PARTITION BY {qihk} "
                f"ORDER BY {', '.join(ob)}) AS _rn "
                f"FROM {inp_full} WHERE {qihk} <> {z0} AND {qihk} <> {zf}"
            )
            joins.append(
                f"{inp.join_kind} JOIN (\n    {sub}\n) AS {qi} "
                f"ON {qi}.{qihk} = {qa}.{qjhk} AND {qi}._rn = 1"
            )
        else:
            joins.append(f"{inp.join_kind} JOIN {inp_full} AS {qi} ON {qi}.{qihk} = {qa}.{qjhk}")
        dts_col = "snapshot_dts" if inp.entity_name.startswith("pit_") else "load_dts"
        ldts_terms.append(f"COALESCE({qi}.{dts_col}, {qa}.load_dts)")

    q_ohk = _dc.quote_ident(bv_sat.parent_hk_col, d)
    projs = [
        f"{qa}.{qahk} AS {q_ohk}",
        f"{_greatest_ldts(ldts_terms, d)} AS load_dts",
        f"{bv_lit_sql(bv_sat.rule_id, d)} AS rec_src",
    ]
    for cf in bv_sat.computed_fields:
        es = compile_business_expr_sql(cf.expr, profile, default_alias=anc.alias)
        if isinstance(cf.logical_type, (str, DecimalType)) and cf.logical_type != "JSON_DOCUMENT":
            es = f"CAST({es} AS {_cast_dt(cf.logical_type, profile, nullable=cf.nullable)})"
        projs.append(f"{es} AS {_dc.quote_ident(cf.name, d)}")

    wheres = [f"{qa}.{qahk} <> {z0}", f"{qa}.{qahk} <> {zf}"]
    if bv_sat.filter_predicate is not None:
        wheres.append(bv_pred_sql(bv_sat.filter_predicate, d, anc.alias))
    jblk = ("\n" + "\n".join(joins)) if joins else ""
    inner = (
        f"SELECT {', '.join(projs)}\n    FROM {anc_full} AS {qa}{jblk}\n"
        f"    WHERE {' AND '.join(wheres)}"
    )

    hd_recipe = HashRecipeSpec(
        target_col="hash_diff", recipe_kind="SAT_HASH_DIFF",
        source_columns=[cf.name for cf in bv_sat.computed_fields],
        sort_alphabetically=True, key_columns=[bv_sat.parent_hk_col],
    )
    hd_sql = _dh.compile_hash_recipe_sql(
        hd_recipe, d, table_alias="_bv_calc",
        col_types={cf.name: cf.logical_type for cf in bv_sat.computed_fields},
    )
    outer = [
        f"_bv_calc.{q_ohk}", "_bv_calc.load_dts", "_bv_calc.rec_src", f"{hd_sql} AS hash_diff",
        *(f"_bv_calc.{_dc.quote_ident(cf.name, d)}" for cf in bv_sat.computed_fields),
    ]
    return f"SELECT {', '.join(outer)}\nFROM (\n    {inner}\n) AS _bv_calc"


def build_business_sat_dml(
    bv_sat: _bv.BusinessRuleSatSpec,
    ir: CertifiedVaultIR,
    profile: SqlDialectProfile,
    aliases: Mapping[str, str],
    *,
    core_schema_override: str | None = None,
) -> list[str]:
    """Emit Ghost seed insert + idempotent latest-hash_diff delta insert for BusinessRuleSatSpec."""
    d = profile.sqlglot_dialect or "duckdb"
    cols_ir = resolve_bv_sat_columns(bv_sat)
    ghost = _dm.build_sat_ghost_dml(
        CertifiedSatelliteSpec(
            sat_name=bv_sat.sat_name, zone_id=bv_sat.zone_id, sat_kind="STANDARD",
            parent_name=bv_sat.parent_name, source_id=bv_sat.rule_id,
            source_table_id=bv_sat.sat_name, columns=cols_ir, physical_hints=bv_sat.physical_hints,
        ),
        ir.seed_records, profile, aliases,
    )
    bv_full = _dc.qualify_name(bv_sat.zone_id, bv_sat.sat_name, aliases, d)
    q_phk = _dc.quote_ident(bv_sat.parent_hk_col, d)
    z0, zf = _dh.zero_key_hex_sql(d, is_error=False), _dh.zero_key_hex_sql(d, is_error=True)
    all_cols, pk_cols = [c.name for c in cols_ir], [bv_sat.parent_hk_col, "load_dts"]
    sel_sql = build_business_sat_select_sql(
        bv_sat, ir, profile, aliases, core_schema_override=core_schema_override
    )
    bumped = _BUMP_1US.get(d, "({c} + INTERVAL '1 microsecond')").format(c="cur.latest_ldts")
    eff_ldts = (
        f"CASE WHEN cur.{q_phk} IS NOT NULL AND cand.load_dts <= cur.latest_ldts "
        f"THEN {bumped} ELSE cand.load_dts END"
    )
    cand_cols = [
        f"{eff_ldts} AS load_dts" if c == "load_dts" else f"cand.{_dc.quote_ident(c, d)}"
        for c in all_cols
    ]
    if d == "clickhouse":
        cur_sub = (
            f"SELECT {q_phk}, argMax(hash_diff, load_dts) AS latest_hd, max(load_dts) "
            f"AS latest_ldts FROM {bv_full} WHERE {q_phk} <> {z0} AND {q_phk} <> {zf} "
            f"GROUP BY {q_phk}"
        )
        cur_on, anti = f"cand.{q_phk} = cur.{q_phk}", ""
    else:
        cur_sub = (
            f"SELECT {q_phk}, hash_diff AS latest_hd, load_dts AS latest_ldts, "
            f"ROW_NUMBER() OVER (PARTITION BY {q_phk} ORDER BY load_dts DESC) AS _lrn "
            f"FROM {bv_full} WHERE {q_phk} <> {z0} AND {q_phk} <> {zf}"
        )
        cur_on = f"cur.{q_phk} = cand.{q_phk} AND cur._lrn = 1"
        anti = (
            f" AND NOT EXISTS (SELECT 1 FROM {bv_full} AS ex "
            f"WHERE ex.{q_phk} = cand.{q_phk} AND ex.load_dts = {eff_ldts})"
        )
    delta_q = (
        f"SELECT {', '.join(cand_cols)}\nFROM (\n{sel_sql}\n) AS cand\n"
        f"LEFT JOIN (\n    {cur_sub}\n) AS cur ON {cur_on}\n"
        f"WHERE (cur.{q_phk} IS NULL OR cand.hash_diff <> cur.latest_hd){anti}"
    )
    if d == "clickhouse":
        s_cols = ", ".join(f"s.{_dc.quote_ident(c, d)}" for c in all_cols)
        sql = (
            f"INSERT INTO {bv_full} ({_dc.quote_cols(all_cols, d)})\nSELECT {s_cols}\nFROM (\n"
            f"{delta_q}\n) AS s\nLEFT ANTI JOIN {bv_full} AS ex "
            f"ON s.{q_phk} = ex.{q_phk} AND s.load_dts = ex.load_dts\n"
            f"SETTINGS join_use_nulls = 1"
        )
        return [ghost, _dm.assert_clean_dml(sql, d)]
    return [ghost, _sat_upsert_sql(bv_full, all_cols, pk_cols, delta_q, d)]


__all__ = [
    "build_business_sat_ddl",
    "build_business_sat_dml",
    "build_business_sat_select_sql",
    "compile_business_expr_sql",
    "resolve_bv_sat_columns",
]

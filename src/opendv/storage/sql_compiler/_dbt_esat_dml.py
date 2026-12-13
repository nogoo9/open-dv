"""dbt ESAT incremental/view SQL & vault `{{ ref(...) }}` rewriter.

Strictly Layer 2a: imports opendv.models, dialects, _ddl_common, _scalar_exprs, dialect_hashing.
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable, Mapping
from typing import cast

from sqlglot import exp

from opendv.models.business_vault import (
    BinaryArithExpr,
    BusinessExprNode,
    BusinessRuleSatSpec,
    CaseWhenExpr,
    CastExpr,
    CoalesceExpr,
    ColRefExpr,
)
from opendv.models.project import DbtSqlDialect
from opendv.models.vault_ir import PredicateBranch, PredicateLeaf, PredicateNode
from opendv.models.vault_ir_certified import CertifiedSatelliteSpec, CertifiedVaultIR
from opendv.storage.dialects import SqlDialectProfile
from opendv.storage.sql_compiler._ddl_common import (
    jinja_str,
    qualify_name,
)
from opendv.storage.sql_compiler._ddl_common import (
    quote_cols as _qc,
)
from opendv.storage.sql_compiler._ddl_common import (
    quote_ident as _qi,
)
from opendv.storage.sql_compiler._scalar_exprs import predicate_to_sqlglot
from opendv.storage.sql_compiler.dialect_hashing import zero_key_hex_sql

_BV_CMP = {"EQ": "=", "NEQ": "<>", "GT": ">", "GTE": ">=", "LT": "<", "LTE": "<="}


def bv_lit_sql(val: str | int | float | bool, d: DbtSqlDialect) -> str:
    """Format a scalar literal for BusinessExprNode / PredicateNode SQL compilation."""
    if isinstance(val, bool):
        return ("CAST(1 AS BIT)" if val else "CAST(0 AS BIT)") if d == "tsql" else (
            "TRUE" if val else "FALSE"
        )
    return str(val) if isinstance(val, (int, float)) else exp.Literal.string(str(val)).sql(d)


def bv_pred_sql(node: PredicateNode, d: DbtSqlDialect, alias: str | None) -> str:
    """Compile a PredicateNode into dialect SQL, delegating to predicate_to_sqlglot if ready."""
    ps = inspect.signature(predicate_to_sqlglot).parameters
    if "dialect" in ps or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in ps.values()):
        fn = cast(Callable[..., exp.Expr], predicate_to_sqlglot)
        return fn(node, dialect=d, table_alias=alias).sql(dialect=d)
    if isinstance(node, PredicateBranch):
        if not node.children:
            return "1 = 1" if node.op == "AND" else "1 = 0"
        return "(" + f" {node.op} ".join(bv_pred_sql(c, d, alias) for c in node.children) + ")"
    if isinstance(node, PredicateLeaf):
        if "." in node.column:
            t, c = node.column.split(".", 1)
            col = f"{_qi(t, d)}.{_qi(c, d)}"
        else:
            qc = _qi(node.column, d)
            col = f"{_qi(alias, d)}.{qc}" if alias else qc
        if node.op in ("IS_NULL", "IS_NOT_NULL"):
            return f"{col} {'IS NULL' if node.op == 'IS_NULL' else 'IS NOT NULL'}"
        if node.op in ("IN", "NOT_IN"):
            if not node.literals:
                return f"{col} IS NOT NULL" if node.op == "NOT_IN" else "1 = 0"
            kw = "NOT IN" if node.op == "NOT_IN" else "IN"
            return f"{col} {kw} ({', '.join(bv_lit_sql(v, d) for v in node.literals)})"
        if node.literal is None:
            return "1 = 0"
        rhs = (
            ("1" if node.literal else "0")
            if (d == "tsql" and isinstance(node.literal, bool))
            else bv_lit_sql(node.literal, d)
        )
        return f"{col} {_BV_CMP[node.op]} {rhs}"
    raise TypeError(f"Unsupported PredicateNode: {type(node).__name__}")


def bv_referenced_cols(bv: BusinessRuleSatSpec) -> dict[str, list[str]]:
    """Collect distinct referenced column names per declared input alias."""
    out: dict[str, list[str]] = {}
    p_st: list[PredicateNode] = [bv.filter_predicate] if bv.filter_predicate else []
    e_st: list[BusinessExprNode] = [cf.expr for cf in bv.computed_fields]
    while e_st or p_st:
        while p_st:
            pn = p_st.pop()
            if isinstance(pn, PredicateBranch):
                p_st.extend(pn.children)
            elif isinstance(pn, PredicateLeaf) and "." in pn.column:
                a, c = pn.column.split(".", 1)
                out.setdefault(a, []).append(c)
        if e_st:
            en = e_st.pop()
            if isinstance(en, ColRefExpr):
                out.setdefault(en.source_alias, []).append(en.column_name)
            elif isinstance(en, BinaryArithExpr):
                e_st.extend((en.left, en.right))
            elif isinstance(en, CoalesceExpr):
                e_st.extend(en.args)
            elif isinstance(en, CaseWhenExpr):
                p_st.extend(b.when_predicate for b in en.branches)
                e_st.extend(b.then_expr for b in en.branches)
                e_st.append(en.else_expr)
            elif isinstance(en, CastExpr):
                e_st.append(en.expr)
    return {k: list(dict.fromkeys(v)) for k, v in out.items()}


def bv_input_meta(
    ent: str, def_hk: str, ir: CertifiedVaultIR
) -> tuple[str, str, list[str], str | None, bool]:
    """Resolve `(zone_id, hk_col, col_names, applied_dts_col, has_hash_diff)` for a BV input."""
    if (h := next((x for x in ir.hubs if x.hub_name == ent), None)) is not None:
        return h.zone_id, h.hk_col_name, [c.name for c in h.columns], None, False
    if (lk := next((x for x in ir.links if x.link_name == ent), None)) is not None:
        return lk.zone_id, lk.hk_col_name, [c.name for c in lk.columns], None, False
    if (s := next((x for x in ir.satellites if x.sat_name == ent), None)) is not None:
        hk = s.columns[0].name if s.columns else def_hk
        app = s.applied_dts_col if (s.is_bitemporal and s.applied_dts_col) else None
        hd = any(c.name == "hash_diff" for c in s.columns) if s.columns else s.sat_kind != "ESAT"
        return s.zone_id, hk, [c.name for c in s.columns], app, hd
    if (b := next((x for x in ir.business_rule_sats if x.sat_name == ent), None)) is not None:
        bcols = [c.name for c in b.columns] if b.columns else [
            b.parent_hk_col, "load_dts", "rec_src", "hash_diff",
            *(f.name for f in b.computed_fields),
        ]
        return b.zone_id, b.parent_hk_col, bcols, None, True
    if (pb := next((x for x in ir.pit_bridges if x.object_name == ent), None)) is not None:
        return pb.zone_id, (pb.grain_cols[0] if pb.grain_cols else def_hk), [], None, False
    z = "Z3" if ent.startswith(("sal_", "pit_", "brg_", "bv_sat_")) else "Z2"
    return z, def_hk, [], None, not ent.startswith("esat_")


def rewrite_dbt_vault_refs(
    sql: str,
    ir: CertifiedVaultIR,
    aliases: Mapping[str, str],
    dialect: DbtSqlDialect = "duckdb",
) -> str:
    """Rewrite qualified Z2/Z3 vault table references into dbt `{{ ref(...) }}` calls."""
    cte_names: set[str] = {
        m.group(1).strip('"`[]').lower()
        for m in re.finditer(
            r"(?:(?:\bWITH(?:\s+RECURSIVE)?)\s+|,\s*)([\"`\[]?[A-Za-z_][A-Za-z0-9_]*[\"`\]]?)\s+AS\s*\(",
            sql,
            flags=re.IGNORECASE,
        )
    }
    ref_map: dict[str, str] = {}
    for h in ir.hubs:
        if not h.is_planned_concept and h.hub_name.lower() not in cte_names:
            ref_map[qualify_name(h.zone_id, h.hub_name, aliases, dialect)] = h.hub_name
    for lk in ir.links:
        if lk.link_name.lower() not in cte_names:
            ref_map[qualify_name(lk.zone_id, lk.link_name, aliases, dialect)] = lk.link_name
    for s in ir.satellites:
        if s.sat_name.lower() not in cte_names:
            ref_map[qualify_name(s.zone_id, s.sat_name, aliases, dialect)] = s.sat_name
    for pb in ir.pit_bridges:
        if pb.object_name.lower() not in cte_names:
            ref_map[qualify_name(pb.zone_id, pb.object_name, aliases, dialect)] = pb.object_name
    for bv in ir.business_rule_sats:
        if bv.sat_name.lower() not in cte_names:
            ref_map[qualify_name(bv.zone_id, bv.sat_name, aliases, dialect)] = bv.sat_name
    out = sql
    for q_name, logical_name in sorted(ref_map.items(), key=lambda kv: len(kv[0]), reverse=True):
        if q_name.lower() in cte_names:
            continue
        repl = f"{{{{ ref({jinja_str(logical_name)}) }}}}"
        out = re.sub(
            rf"(?<![A-Za-z0-9_\"\`\]]){re.escape(q_name)}(?![A-Za-z0-9_\"\`\[])",
            repl.replace("\\", "\\\\"),
            out,
        )
    return out


def build_dbt_esat_sql(
    sat: CertifiedSatelliteSpec,
    src_model: str,
    ir: CertifiedVaultIR,
    profile: SqlDialectProfile,
    *,
    is_z3_view: bool,
) -> str:
    """Build native incremental Z2 esat_* or Z3 esat_sal_* view SQL for dbt."""
    dialect = profile.sqlglot_dialect or "duckdb"
    parent_hk = sat.columns[0].name if sat.columns else "parent_hk"
    applied_col = sat.applied_dts_col if (sat.is_bitemporal and sat.applied_dts_col) else None
    zero_00 = zero_key_hex_sql(dialect, is_error=False)
    zero_ff = zero_key_hex_sql(dialect, is_error=True)

    sat_col_names = [c.name for c in sat.columns]
    dks = list(sat.driving_keys) or [parent_hk]
    missing_dks = [dk for dk in dks if dk not in sat_col_names]

    stg_obj = next((s for s in ir.staging_views if s.source_table_id == sat.source_table_id), None)
    sat_sb = next(
        (b for b in sat.source_bindings if b.table_id == sat.source_table_id),
        sat.source_bindings[0] if sat.source_bindings else None,
    )
    sat_col_maps = sat_sb.col_mappings if sat_sb else {}
    parent_lnk = next((lk for lk in ir.links if lk.link_name == sat.parent_name), None)
    lnk_sb = (
        next(
            (b for b in parent_lnk.source_bindings if b.table_id == sat.source_table_id),
            parent_lnk.source_bindings[0] if parent_lnk.source_bindings else None,
        )
        if parent_lnk is not None
        else None
    )
    lnk_col_maps = lnk_sb.col_mappings if lnk_sb else {}
    stg_proj = (
        {f.name for f in stg_obj.projected_fields}
        | set(stg_obj.col_lineage_mappings.keys())
        | {r.target_col for r in stg_obj.hash_recipes}
    ) if stg_obj is not None else set()

    src_cols_list: list[str] = []
    for c in sat_col_names:
        qc = _qi(c, dialect)
        if c in stg_proj or c in (parent_hk, "load_dts", "rec_src", applied_col):
            src_cols_list.append(f"src.{qc}")
        else:
            mc = sat_col_maps.get(c, c)
            q_mc = _qi(mc, dialect)
            src_cols_list.append(f"src.{q_mc} AS {qc}" if mc != c else f"src.{qc}")

    dk_src_map: dict[str, str] = {}
    for dk in dks:
        if dk in stg_proj or dk in (parent_hk, "load_dts", "rec_src", applied_col):
            dk_src_map[dk] = dk
        else:
            dk_src_map[dk] = sat_col_maps.get(dk) or lnk_col_maps.get(dk) or dk
    for dk in missing_dks:
        mdk = dk_src_map[dk]
        q_dk, q_mdk = _qi(dk, dialect), _qi(mdk, dialect)
        src_cols_list.append(f"src.{q_mdk} AS {q_dk}" if mdk != dk else f"src.{q_dk}")

    q_phk = _qi(parent_hk, dialect)
    q_app = _qi(applied_col, dialect) if applied_col else None
    where_parts = [f"src.{q_phk} <> {zero_00}", f"src.{q_phk} <> {zero_ff}"]
    sem = (sat_sb.load_semantics if sat_sb else None) or sat.load_semantics
    if sem and sem.filter_ast is not None:
        pred_sql = predicate_to_sqlglot(sem.filter_ast, table_alias="src").sql(dialect=dialect)
        where_parts.append(pred_sql)
    if sem and sem.require_review_status == "APPROVED":
        where_parts.append("src.steward_gate_status = 'APPROVED'")
    where_sql = " AND ".join(where_parts)

    if sem and sem.dedup_order_cols:
        d_cols = [sat_col_maps.get(c, c) for c in sem.dedup_order_cols]
        dedup_order = ", ".join(
            [*(f"src.{_qi(c, dialect)} DESC" for c in d_cols), "src.load_dts ASC"]
        )
    else:
        base_o = (
            [f"src.{q_app} ASC", "src.load_dts ASC"] if q_app else ["src.load_dts ASC"]
        )
        dedup_order = ", ".join([*base_o, f"src.{q_phk} DESC", "src.rec_src ASC"])

    part_dedup = [
        *(f"src.{_qi(dk_src_map[dk], dialect)}" for dk in dks),
        "src.load_dts",
        *([f"src.{q_app}"] if q_app else []),
    ]
    all_cols_csv = _qc(sat_col_names, dialect)
    part_by = _qc(dks, dialect)
    win_base = f"{q_app} ASC, load_dts ASC" if q_app else "load_dts ASC"
    rn_expr = (
        f"ROW_NUMBER() OVER (PARTITION BY {', '.join(part_dedup)} "
        f"ORDER BY {dedup_order}) AS _rn"
    )

    if is_z3_view:
        lag_expr = f"LAG({q_phk}) OVER (PARTITION BY {part_by} ORDER BY {win_base}) AS _prev_hk"
        return (
            "{{ config(materialized='view') }}\n\n"
            f"WITH stg AS (\n"
            f"    SELECT {', '.join(src_cols_list)},\n"
            f"           {rn_expr}\n"
            f"    FROM {{{{ ref({jinja_str(src_model)}) }}}} AS src\n"
            f"    WHERE {where_sql}\n"
            f"),\n"
            f"win AS (\n"
            f"    SELECT {all_cols_csv},\n"
            f"           {lag_expr}\n"
            f"    FROM stg\n"
            f"    WHERE _rn = 1\n"
            f")\n"
            f"SELECT {all_cols_csv}\n"
            f"FROM win\n"
            f"WHERE _prev_hk IS NULL OR _prev_hk <> {q_phk}\n"
        )

    existing_join = ""
    if missing_dks and parent_lnk is not None:
        q_lhk = _qi(parent_lnk.columns[0].name, dialect)
        existing_join = (
            f" INNER JOIN {{{{ ref({jinja_str(parent_lnk.link_name)}) }}}} AS plnk "
            f"ON plnk.{q_lhk} = t.{q_phk}"
        )
        tgt_dk_cols = [f"plnk.{_qi(dk, dialect)}" for dk in missing_dks]
    elif missing_dks:
        tgt_dk_cols = [f"NULL AS {_qi(dk, dialect)}" for dk in missing_dks]
    else:
        tgt_dk_cols = []

    tgt_cols = ", ".join([f"t.{_qi(c, dialect)}" for c in sat_col_names] + tgt_dk_cols)
    new_cols = ", ".join(f"d.{_qi(c, dialect)}" for c in sat_col_names + missing_dks)
    cmb_cols = _qc(sat_col_names + missing_dks, dialect)
    pk_cols = [parent_hk, "load_dts", *([applied_col] if applied_col else [])]
    pk_not_exists = " AND ".join(f"ex.{_qi(k, dialect)} = d.{_qi(k, dialect)}" for k in pk_cols)
    lag_inc = (
        f"LAG({q_phk}) OVER (PARTITION BY {part_by} "
        f"ORDER BY {win_base}, _is_new ASC) AS _prev_hk"
    )

    return (
        "{{ config(materialized='incremental') }}\n\n"
        f"WITH stg AS (\n"
        f"    SELECT {', '.join(src_cols_list)},\n"
        f"           {rn_expr}\n"
        f"    FROM {{{{ ref({jinja_str(src_model)}) }}}} AS src\n"
        f"    WHERE {where_sql}\n"
        f"),\n"
        "{% if is_incremental() %}\n"
        f"existing AS (\n"
        f"    SELECT {tgt_cols}, 0 AS _is_new\n"
        f"    FROM {{{{ this }}}} AS t{existing_join}\n"
        f"    WHERE t.{q_phk} <> {zero_00} AND t.{q_phk} <> {zero_ff}\n"
        f"),\n"
        f"incoming AS (\n"
        f"    SELECT {new_cols}, 1 AS _is_new\n"
        f"    FROM stg AS d\n"
        f"    WHERE d._rn = 1 AND NOT EXISTS (\n"
        f"        SELECT 1 FROM {{{{ this }}}} AS ex WHERE {pk_not_exists}\n"
        f"    )\n"
        f"),\n"
        f"cmb AS (\n"
        f"    SELECT {cmb_cols}, _is_new FROM existing\n"
        f"    UNION ALL\n"
        f"    SELECT {cmb_cols}, _is_new FROM incoming\n"
        f"),\n"
        "{% else %}\n"
        f"cmb AS (\n"
        f"    SELECT {new_cols}, 1 AS _is_new\n"
        f"    FROM stg AS d\n"
        f"    WHERE d._rn = 1\n"
        f"),\n"
        "{% endif %}\n"
        f"win AS (\n"
        f"    SELECT {all_cols_csv}, _is_new,\n"
        f"           {lag_inc}\n"
        f"    FROM cmb\n"
        f")\n"
        f"SELECT {all_cols_csv}\n"
        f"FROM win\n"
        f"WHERE _is_new = 1 AND (_prev_hk IS NULL OR _prev_hk <> {q_phk})\n"
    )


__all__ = [
    "build_dbt_esat_sql",
    "bv_input_meta",
    "bv_lit_sql",
    "bv_pred_sql",
    "bv_referenced_cols",
    "rewrite_dbt_vault_refs",
]

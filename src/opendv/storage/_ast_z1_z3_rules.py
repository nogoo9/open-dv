"""Zone-1 LATERAL UNNEST bounds, hash-expr purity, and DV-AST-006 helpers for SqlAstVerifier.

Strictly Layer 2a: imports only sqlglot, sibling AST rules, and stdlib.
Pre-split from src/opendv/storage/sql_ast_verifier.py to keep every module < 5,000 tokens.
"""

from __future__ import annotations

import re

from sqlglot import exp

from opendv.storage import _sql_ast_checks as _chk

_HASH_DIGEST_FUNCS: frozenset[str] = _chk.HASH_DIGEST_FUNCS

_NONDETERMINISTIC_FUNCS: frozenset[str] = frozenset(
    {
        "NOW", "CURRENT_TIMESTAMP", "SYSDATE", "GETDATE", "GETUTCDATE",
        "RANDOM", "RAND", "UUID", "GEN_RANDOM_UUID", "NEWID",
    }
)

_CHAR_LEN_FUNCS: frozenset[str] = frozenset({"STRLEN", "CHAR_LENGTH", "CHARACTER_LENGTH"})
_BYTE_LEN_FUNCS: frozenset[str] = frozenset({"OCTET_LENGTH", "BYTE_LENGTH", "DATALENGTH", "LENGTH"})

_ALLOWED_Z1_LATERAL_FUNCS: frozenset[str] = frozenset(
    {
        "UNNEST",
        "FLATTEN",
        "EXPLODE",
        "EXPLODE_OUTER",
        "POSEXPLODE",
        "POSEXPLODE_OUTER",
        "OPENJSON",
        "JSONB_ARRAY_ELEMENTS",
        "JSON_ARRAY_ELEMENTS",
    }
)

_ALLOWED_Z1_LATERAL_NODES: tuple[type[exp.Expr], ...] = tuple(
    cls
    for cls in (
        exp.Unnest,
        exp.Explode,
        exp.Posexplode,
        getattr(exp, "ExplodeOuter", None),
        getattr(exp, "PosexplodeOuter", None),
        getattr(exp, "OpenJSON", None),
    )
    if cls is not None
)

_SAFE_JSONPATH_LITERAL_RE = re.compile(r"^\$(?:\.[A-Za-z_][A-Za-z0-9_-]*|\[\d+\])*$")
_SAFE_REL_PATH_LITERAL_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\[\]-]*$")


def check_hash_expr_purity(
    alias_node: exp.Alias,
    dialect: str,
    entity_label: str,
    diags: list[tuple[str, str, str]],
) -> None:
    """Verify Alg A.5 hash expressions use UTF-8 byte lengths, '-1:^^', and deterministic ops."""
    alias_name = alias_node.alias.lower()
    expr_body = alias_node.this
    if isinstance(expr_body, (exp.Column, exp.Literal)):
        return

    has_byte_len = False
    has_null_token = False
    has_hash_func = False
    has_cols = False
    for sub in expr_body.walk():
        if isinstance(sub, exp.Column):
            has_cols = True
        elif isinstance(sub, (exp.Func, exp.Anonymous, exp.CurrentTimestamp)):
            if isinstance(sub, exp.CurrentTimestamp):
                msg = f"Non-deterministic timestamp inside hash expression '{alias_name}'."
                diags.append(("DV-AST-004", entity_label, msg))
                continue
            fname = _chk.func_name(sub)
            if fname in _HASH_DIGEST_FUNCS:
                has_hash_func = True
            if fname in _NONDETERMINISTIC_FUNCS:
                msg = f"Non-deterministic function {fname}() forbidden inside '{alias_name}'."
                diags.append(("DV-AST-004", entity_label, msg))
            if fname in _CHAR_LEN_FUNCS or (fname == "LENGTH" and dialect != "clickhouse"):
                msg = f"Char-length function {fname}() forbidden in Alg A.5 '{alias_name}'."
                diags.append(("DV-AST-002", entity_label, msg))
            if fname in _BYTE_LEN_FUNCS and (fname != "LENGTH" or dialect == "clickhouse"):
                has_byte_len = True
        elif isinstance(sub, exp.Literal) and sub.is_string and sub.this in ("-1:^^", "-2:^^"):
            has_null_token = True

    if has_cols and has_hash_func and not has_byte_len:
        msg = f"Hash expression '{alias_name}' missing UTF-8 byte-length prefix."
        diags.append(("DV-AST-002", entity_label, msg))
    if has_cols and has_hash_func and not has_null_token:
        msg = f"Hash expression '{alias_name}' missing '-1:^^' null token."
        diags.append(("DV-AST-003", entity_label, msg))


def check_sat_dv_ast_006(
    stmt: exp.Insert | exp.Merge,
    rv_targets: list[exp.Table],
    diags: list[tuple[str, str, str]],
) -> None:
    """Enforce DV-AST-006: no top-level GROUP BY/HAVING, PIVOT, or scalar aggs on Satellites."""
    sat_targets = [t for t in rv_targets if (t.name or "").lower().startswith(_chk.SAT_PREFIXES)]
    if not sat_targets:
        return
    sat_lbl = _chk.table_label(sat_targets[0])
    selects, pivots, bad_outer_join = _chk.iter_query_and_cte_selects(stmt)
    has_piv = any(not p.args.get("unpivot") for p in pivots)
    has_sel = any(
        sel.args.get("group") is not None
        or sel.args.get("having") is not None
        or _chk.select_has_scalar_aggregate(sel)
        for sel in selects
    )
    if bad_outer_join or has_piv or has_sel:
        msg = f"Top-level GROUP BY/HAVING or scalar aggregate forbidden on {sat_lbl}."
        diags.append(("DV-AST-006", sat_lbl, msg))


def _collect_rel_aliases(rel: exp.Expr | None, out: set[str]) -> None:
    if rel is None:
        return
    if isinstance(rel, exp.Table):
        if rel.alias:
            out.add(rel.alias.lower())
        elif isinstance(rel.this, exp.Identifier) and not rel.this.quoted and rel.name:
            out.add(rel.name.lower())
        return
    if isinstance(rel, exp.Lateral):
        if rel.alias:
            out.add(rel.alias.lower())
        ta = rel.args.get("alias")
        if isinstance(ta, exp.TableAlias):
            for col_id in ta.columns or ():
                if isinstance(col_id, exp.Identifier) and col_id.name:
                    out.add(col_id.name.lower())
        return
    if rel.alias_or_name:
        out.add(rel.alias_or_name.lower())


def _is_z1_statement(stmt: exp.Expr) -> bool:
    if isinstance(stmt, exp.Create) and str(stmt.args.get("kind") or "").upper() == "VIEW":
        vtgt = _chk.unwrap_target_table(stmt.this)
        if vtgt is None or _chk.is_raw_vault_table(vtgt):
            return False
        vdb = (vtgt.db or "").lower()
        vname = (vtgt.name or "").lower()
        if vdb in ("raw_vault", "business_vault"):
            return False
        return vdb == "staging" or vname.startswith("stg_")
    if isinstance(stmt, exp.Select):
        tbls = list(stmt.find_all(exp.Table))
        return bool(tbls) and all(
            (t.db or "").lower() == "bronze" or (t.name or "").lower().startswith("bronze_")
            for t in tbls
        )
    return False


def is_safe_z1_lateral_unnest(lateral_node: exp.Lateral, stmt: exp.Expr) -> bool:
    """Allow bounded in-memory array/JSON LATERAL unnest ONLY inside Zone-1 staging views."""
    if not _is_z1_statement(stmt):
        return False

    lat_target = lateral_node.this
    while isinstance(lat_target, (exp.Subquery, exp.Paren)):
        lat_target = lat_target.this
    if lat_target is None:
        return False

    is_sel = isinstance(lat_target, (exp.Select, exp.SetOperation))
    is_tvf = isinstance(lat_target, _ALLOWED_Z1_LATERAL_NODES) or (
        isinstance(lat_target, (exp.Func, exp.Anonymous))
        and _chk.func_name(lat_target) in _ALLOWED_Z1_LATERAL_FUNCS
    )
    if not (is_sel or is_tvf):
        return False

    for node in lat_target.walk():
        if isinstance(node, exp.Table):
            return False
        if isinstance(node, exp.Literal) and node.is_string:
            lit_val = str(node.this)
            if not (
                _SAFE_JSONPATH_LITERAL_RE.fullmatch(lit_val)
                or _SAFE_REL_PATH_LITERAL_RE.fullmatch(lit_val)
            ):
                return False

    enc_sel = lateral_node.find_ancestor(exp.Select)
    if enc_sel is None:
        return False
    in_scope: set[str] = set()
    fm = enc_sel.args.get("from_")
    if isinstance(fm, exp.From):
        for rel in ([fm.this] if fm.this is not None else []) + list(fm.expressions or ()):
            if any(n is lateral_node for n in rel.walk()):
                break
            _collect_rel_aliases(rel, in_scope)
    for j in enc_sel.args.get("joins") or ():
        if not isinstance(j, exp.Join):
            continue
        if j.this is not None and any(n is lateral_node for n in j.this.walk()):
            break
        _collect_rel_aliases(j.this, in_scope)
    for lat in enc_sel.args.get("laterals") or ():
        if lat is lateral_node:
            break
        _collect_rel_aliases(lat, in_scope)
    if not in_scope:
        return False

    has_inscope_col = False
    for col in lat_target.find_all(exp.Column):
        qual = col.parts[0].name.lower() if len(col.parts) >= 2 else col.table.lower()
        if qual:
            if qual in in_scope:
                has_inscope_col = True
            elif is_tvf:
                return False
    return has_inscope_col


__all__ = [
    "check_hash_expr_purity",
    "check_sat_dv_ast_006",
    "is_safe_z1_lateral_unnest",
]

"""Zone-0/Zone-1 bypass AST guard (`EVAL-AST-01`) for Unified SQL AST Verifier.

Strictly Layer 2a: imports only opendv.models, sqlglot, _sql_ast_checks, and stdlib.
"""

from __future__ import annotations

from collections.abc import Sequence

from sqlglot import exp

from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.storage import _sql_ast_checks as _chk

ZoneIoTuple = tuple[str, str, tuple[str, ...], tuple[str, ...]]

_Z2_PREFIXES: tuple[str, ...] = (
    "hub_",
    "lnk_",
    "t_lnk_",
    "hal_",
    "sat_",
    "mas_",
    "esat_",
    "sts_",
    "rts_",
)
_Z3_PREFIXES: tuple[str, ...] = ("bv_sat_", "pit_", "brg_", "sal_")
_PURE_BV_PREFIXES: tuple[str, ...] = ("bv_sat_", "pit_", "brg_", "vw_")
_NON_Z0_Z1_SCHEMAS: frozenset[str] = frozenset({"raw_vault", "business_vault", "information_mart"})


def _cte_names_from_with(with_node: object) -> set[str]:
    if not isinstance(with_node, exp.With):
        return set()
    return {
        c.alias_or_name.lower()
        for c in with_node.expressions
        if isinstance(c, exp.CTE) and c.alias_or_name
    }


def _walk_sources(
    node: exp.Expr | None,
    in_scope_ctes: frozenset[str],
    ctes_found: set[str],
    sources_found: set[str],
) -> None:
    if node is None:
        return
    local_ctes = in_scope_ctes
    added = _cte_names_from_with(node.args.get("with_"))
    if added:
        ctes_found.update(added)
        local_ctes = local_ctes | added
    if isinstance(node, exp.Table):
        if node.name:
            tdb = (node.db or "").lower()
            tcat = (node.catalog or "").lower()
            tname = node.name.lower()
            if not (not tdb and not tcat and tname in local_ctes):
                sources_found.add(f"{tdb}.{tname}" if tdb else tname)
        return
    for child in node.iter_expressions():
        _walk_sources(child, local_ctes, ctes_found, sources_found)


def extract_stmt_zone_io(stmt: exp.Expr) -> list[ZoneIoTuple]:
    """Extract `(target_schema, target_name, cte_names, source_names)` per write/view stmt."""
    results: list[ZoneIoTuple] = []
    for node in stmt.walk():
        if isinstance(node, exp.Insert):
            if node.find_ancestor(exp.When) is not None:
                continue
            tgt_expr = node.this.this if isinstance(node.this, exp.Schema) else node.this
            tgt = _chk.unwrap_target_table(tgt_expr)
            roots: list[object] = [node.args.get("with_"), node.expression]
        elif isinstance(node, exp.Create):
            c_kind = str(node.args.get("kind") or node.kind or "").upper()
            is_view = "VIEW" in c_kind
            is_ctas = "TABLE" in c_kind and (
                node.expression is not None or node.args.get("clone") is not None
            )
            if not (is_view or is_ctas):
                continue
            tgt = _chk.unwrap_target_table(node.this)
            roots = [node.args.get("with_"), node.expression, node.args.get("clone")]
        elif isinstance(node, exp.Merge):
            tgt = _chk.unwrap_target_table(node.this)
            roots = [
                node.args.get("with_"),
                node.args.get("using"),
                node.args.get("on"),
                node.args.get("whens"),
            ]
        else:
            continue

        if tgt is None or not tgt.name:
            continue

        ctes_found: set[str] = _cte_names_from_with(node.args.get("with_"))
        sources_found: set[str] = set()
        root_ctes = frozenset(ctes_found)
        for root in roots:
            if isinstance(root, exp.Expr):
                _walk_sources(root, root_ctes, ctes_found, sources_found)
        results.append(
            (
                (tgt.db or "").lower(),
                tgt.name.lower(),
                tuple(sorted(ctes_found)),
                tuple(sorted(sources_found)),
            )
        )
    return results


def check_zone_bypass_io(
    zone_io: Sequence[ZoneIoTuple],
    ir: CertifiedVaultIR | None,
    diags: list[tuple[str, str, str]],
) -> None:
    """Enforce EVAL-AST-01 Zone-0 Bronze & Zone-1 Staging bypass checks over extracted zone I/O."""
    if not zone_io:
        return
    ir_bronze: set[str] = set()
    ir_staging: set[str] = set()
    if ir is not None:
        for b in ir.bronze_tables:
            low = b.table_name.lower()
            ir_bronze.add(low)
            ir_bronze.add(low.rsplit(".", 1)[-1])
        for s in ir.staging_views:
            low = s.view_name.lower()
            ir_staging.add(low)
            ir_staging.add(low.rsplit(".", 1)[-1])

    for target_schema, target_name, _ctes, source_names in zone_io:
        is_z2 = target_schema == "raw_vault" or target_name.startswith(_Z2_PREFIXES)
        is_z3 = target_schema == "business_vault" or target_name.startswith(_Z3_PREFIXES)
        is_z4 = target_schema == "information_mart" or target_name.startswith("vw_")
        if not (is_z2 or is_z3 or is_z4):
            continue

        target_lbl = f"{target_schema}.{target_name}" if target_schema else target_name
        is_pure_bv_or_mart = not target_name.startswith(("sal_", "esat_")) and (
            target_schema == "information_mart" or target_name.startswith(_PURE_BV_PREFIXES)
        )
        has_staging_src = any(
            s.startswith("staging.") or s.partition(".")[2].startswith("stg_")
            for s in source_names
        )
        for src in source_names:
            src_db, _, src_obj = src.partition(".") if "." in src else ("", "", src)
            matched_bronze_name = (
                src_obj.startswith("bronze_") or src in ir_bronze or src_obj in ir_bronze
            )
            is_ref_lookup_for_sal = (
                target_name.startswith("sal_")
                and src_db == "bronze"
                and src_obj.startswith("ref_")
                and not matched_bronze_name
            )
            is_z0_src = (
                src_db not in ("staging", *_NON_Z0_Z1_SCHEMAS) and matched_bronze_name
            ) or (
                src_db == "bronze"
                and not is_ref_lookup_for_sal
                and (is_z3 or is_z4 or matched_bronze_name or not has_staging_src)
            )
            if is_z0_src:
                msg = f"Zone-0 Bronze bypass forbidden into {target_lbl}: {src}."
                diags.append(("EVAL-AST-01", target_lbl, msg))
                continue
            if is_pure_bv_or_mart:
                is_z1_src = src_db == "staging" or (
                    src_db not in ("bronze", *_NON_Z0_Z1_SCHEMAS)
                    and (src_obj.startswith("stg_") or src in ir_staging or src_obj in ir_staging)
                )
                if is_z1_src:
                    msg = f"Zone-1 Staging bypass forbidden into {target_lbl}: {src}."
                    diags.append(("EVAL-AST-01", target_lbl, msg))


def check_zone_bypass_rules(
    stmt: exp.Expr,
    ir: CertifiedVaultIR | None,
    diags: list[tuple[str, str, str]],
) -> None:
    """Enforce EVAL-AST-01 Zone-0 Bronze & Zone-1 Staging bypass prohibition across Z2/Z3/Z4."""
    check_zone_bypass_io(extract_stmt_zone_io(stmt), ir, diags)


__all__ = ["ZoneIoTuple", "check_zone_bypass_io", "check_zone_bypass_rules", "extract_stmt_zone_io"]

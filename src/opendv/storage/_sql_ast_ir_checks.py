"""IR-backed SQL AST parity helpers for `DV-COL-007` and `DV-AST-005` (`sql_ast_verifier.py`).

Strictly Layer 2a: imports only opendv.models, sqlglot, _ast_stmt_rules, and stdlib.
"""

from __future__ import annotations

from collections.abc import Mapping

from sqlglot import exp

from opendv.models.diagnostics import VerifierDiagnostic
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.storage._ast_stmt_rules import func_name


def unwrap_parens(node: exp.Expr) -> exp.Expr:
    """Unwrap nested exp.Paren wrappers."""
    cur = node
    while isinstance(cur, exp.Paren) and cur.this is not None:
        cur = cur.this
    return cur


def is_hex_wrapper(node: exp.Expr) -> bool:
    """Return True if node is a dialect HEX / HEX_ENCODE / TO_HEX / ENCODE(..., 'hex') wrapper."""
    inner = unwrap_parens(node)
    if isinstance(inner, (exp.Hex, exp.LowerHex)):
        return True
    fn = func_name(inner)
    if fn in ("HEX", "HEX_ENCODE", "TO_HEX"):
        return True
    if isinstance(inner, exp.Encode):
        cs = inner.args.get("charset")
        return isinstance(cs, exp.Literal) and cs.is_string and str(cs.this).lower() == "hex"
    if fn == "ENCODE" and isinstance(inner, exp.Anonymous) and len(inner.expressions) >= 2:
        arg2 = inner.expressions[1]
        return isinstance(arg2, exp.Literal) and arg2.is_string and str(arg2.this).lower() == "hex"
    return False


def _v6_diag(rule_id: str, entity_name: str, message: str, *, severity: str) -> VerifierDiagnostic:
    return VerifierDiagnostic(
        gate="V6",
        rule_id=rule_id,
        severity=severity,  # type: ignore[arg-type]
        entity_name=entity_name,
        waivable=False,
        message=message,
    )


def check_ir_ast_parity(
    ir: CertifiedVaultIR,
    aliases: Mapping[str, str],
    hd_folds: list[tuple[str, str, tuple[str, ...]]],
    view_windows: list[tuple[str, tuple[str, ...]]],
    diags: list[VerifierDiagnostic],
) -> None:
    """Emit DV-COL-007 (ERROR) and DV-AST-005 (BLOCKER) against CertifiedVaultIR."""
    if hd_folds:
        tbl_by_rel: dict[str, str] = {}
        for stg in ir.staging_views:
            for nm in (stg.view_name, aliases.get(stg.view_name, stg.view_name)):
                tbl_by_rel[nm.lower()] = stg.source_table_id
                tbl_by_rel[nm.rsplit(".", 1)[-1].lower()] = stg.source_table_id
        for brz in ir.bronze_tables:
            for nm in (brz.table_name, aliases.get(brz.table_name, brz.table_name)):
                tbl_by_rel[nm.lower()] = brz.source_table_id
                tbl_by_rel[nm.rsplit(".", 1)[-1].lower()] = brz.source_table_id

        for sat in ir.satellites:
            if (
                sat.sat_kind == "ESAT"
                or sat.hash_recipe is None
                or sat.hash_recipe.recipe_kind != "SAT_HASH_DIFF"
            ):
                continue
            cmaps = sat.source_bindings[0].col_mappings if sat.source_bindings else {}
            ctypes = {
                **{c.name.lower(): c.logical_type for c in sat.columns},
                **{a.name.lower(): a.logical_type for a in sat.attributes},
            }
            if sat.attributes:
                non_bin = {
                    c.lower()
                    for a in sat.attributes
                    if a.logical_type != "FIXED_BINARY_32"
                    for c in (a.name, cmaps.get(a.name, a.name))
                } | {
                    k.lower()
                    for k in sat.child_dependent_keys
                    if ctypes.get(k.lower()) != "FIXED_BINARY_32"
                }
            else:
                non_bin = {
                    c.lower()
                    for c in sat.hash_recipe.source_columns
                    if ctypes.get(c.lower()) != "FIXED_BINARY_32"
                }
            if not non_bin:
                continue
            sat_low = sat.sat_name.lower()
            for stmt_tbl, alias_low, cols in hd_folds:
                if alias_low.startswith("hash_diff__"):
                    sfx = alias_low.removeprefix("hash_diff__")
                    if sat_low != sfx and not (len(sfx) >= 8 and sat_low.startswith(sfx[:8])):
                        continue
                elif stmt_tbl in tbl_by_rel and tbl_by_rel[stmt_tbl] != sat.source_table_id:
                    continue
                hit = non_bin & set(cols)
                if hit:
                    diags.append(
                        _v6_diag(
                            "DV-COL-007",
                            sat.sat_name,
                            f"Satellite {sat.sat_name} '{alias_low}' folds case on {sorted(hit)}.",
                            severity="ERROR",
                        )
                    )
                    break

    if view_windows:
        win_by_view: dict[str, list[tuple[str, ...]]] = {}
        for vname, pcols in view_windows:
            win_by_view.setdefault(vname, []).append(pcols)
        sats_by_name = {s.sat_name: s for s in ir.satellites}
        for mart in ir.information_marts:
            if mart.view_kind != "ESAT_INTERVALS":
                continue
            esat = sats_by_name.get(mart.root_entity)
            if esat is None or not esat.driving_keys:
                continue
            raw_obj = mart.view_name.split(".", 1)[-1]
            phys_full = aliases.get(mart.view_name, mart.view_name)
            phys_obj = (
                phys_full.split(".", 1)[-1]
                if mart.view_name in aliases
                else (aliases.get(raw_obj) or phys_full.split(".", 1)[-1])
            )
            wins = win_by_view.get(phys_obj.lower()) or win_by_view.get(raw_obj.lower()) or []
            expected = {k.lower() for k in esat.driving_keys}
            for pcols in wins:
                if set(pcols) != expected:
                    diags.append(
                        _v6_diag(
                            "DV-AST-005",
                            esat.sat_name,
                            f"ESAT view '{mart.view_name}' LEAD() PARTITION BY "
                            f"{sorted(pcols)} != driving_keys {sorted(expected)}.",
                            severity="BLOCKER",
                        )
                    )
                    break


__all__ = ["check_ir_ast_parity", "is_hex_wrapper", "unwrap_parens"]

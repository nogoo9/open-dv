"""Gate V2 Satellite hash_diff case-preserving normalization checks (DV-COL-007).

Zero duckdb, sqlglot, or opendv.sources imports.
"""

from __future__ import annotations

import re

from opendv.models.diagnostics import VerifierDiagnostic
from opendv.models.vault_ir_certified import CertifiedVaultIR, HashRecipeSpec, StagingViewSpec

_CASE_FOLD_EXPR_RE = re.compile(r"\b(?:UPPER|LOWER)\s*\(", re.IGNORECASE)


def _v2_col007_diag(entity_name: str, message: str) -> VerifierDiagnostic:
    return VerifierDiagnostic(
        gate="V2",
        rule_id="DV-COL-007",
        severity="ERROR",
        entity_name=entity_name,
        waivable=False,
        message=message,
    )


def _has_bkcc_config(recipe: HashRecipeSpec) -> bool:
    return bool(
        (recipe.bkcc_literal and recipe.bkcc_literal.strip())
        or (recipe.bkcc_col and recipe.bkcc_col.strip())
    )


def check_sat_hash_diff_normalization(ir: CertifiedVaultIR) -> list[VerifierDiagnostic]:
    """Emit DV-COL-007 when non-ESAT SAT_HASH_DIFF sets BKCC or case-folds lineage."""
    diags: list[VerifierDiagnostic] = []
    stg_by_table: dict[str, list[StagingViewSpec]] = {}
    for stg in ir.staging_views:
        stg_by_table.setdefault(stg.source_table_id, []).append(stg)

    non_esat_tables = {
        tid
        for sat in ir.satellites
        if sat.sat_kind != "ESAT"
        for tid in (sat.source_table_id, *(sb.table_id for sb in sat.source_bindings))
        if tid
    }

    for sat in ir.satellites:
        if sat.sat_kind == "ESAT":
            continue
        table_ids = {sat.source_table_id, *(sb.table_id for sb in sat.source_bindings)} - {""}
        stgs = [stg for tid in sorted(table_ids) for stg in stg_by_table.get(tid, ())]

        recipes: list[HashRecipeSpec] = [
            r
            for r in (sat.hash_recipe, *(sb.hash_recipe for sb in sat.source_bindings))
            if r is not None and r.recipe_kind == "SAT_HASH_DIFF"
        ]
        target_col = sat.hash_recipe.target_col if sat.hash_recipe is not None else None
        for stg in stgs:
            for r in stg.hash_recipes:
                if r.recipe_kind == "SAT_HASH_DIFF" and (
                    target_col is None or r.target_col == target_col
                ):
                    recipes.append(r)

        if any(_has_bkcc_config(r) for r in recipes):
            diags.append(
                _v2_col007_diag(
                    sat.sat_name,
                    f"Satellite {sat.sat_name} SAT_HASH_DIFF must preserve payload case and "
                    "forbid bkcc_literal/bkcc_col.",
                )
            )

        sat_cmaps = sat.source_bindings[0].col_mappings if sat.source_bindings else {}
        sat_cols = {a.name for a in sat.attributes} | set(sat.child_dependent_keys)
        if sat.hash_recipe is not None:
            sat_cols |= set(sat.hash_recipe.source_columns) | {sat.hash_recipe.target_col}
        sat_cols |= {sat_cmaps.get(c, c) for c in sat_cols}
        sat_cols_low = {c.lower() for c in sat_cols} | {
            "hash_diff",
            f"hash_diff__{sat.sat_name.lower()}",
        }

        for stg in stgs:
            for col_name, expr in stg.col_lineage_mappings.items():
                col_low = col_name.lower()
                if _CASE_FOLD_EXPR_RE.search(expr) and (
                    col_low in sat_cols_low or col_low.startswith("hash_diff")
                ):
                    diags.append(
                        _v2_col007_diag(
                            sat.sat_name,
                            f"Staging {stg.view_name}.{col_name} applies case-folding "
                            f"({expr!r}) feeding {sat.sat_name} SAT_HASH_DIFF.",
                        )
                    )

    for stg in ir.staging_views:
        if stg.source_table_id in non_esat_tables:
            continue
        for r in stg.hash_recipes:
            if r.recipe_kind == "SAT_HASH_DIFF" and _has_bkcc_config(r):
                diags.append(
                    _v2_col007_diag(
                        stg.view_name,
                        f"Staging {stg.view_name} SAT_HASH_DIFF '{r.target_col}' must forbid "
                        "bkcc_literal/bkcc_col.",
                    )
                )

    return diags


__all__ = ["check_sat_hash_diff_normalization"]

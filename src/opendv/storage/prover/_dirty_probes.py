"""Dirty-data Bronze canonicalization, delimiter boundary, and UTF-8 parity probes (`V6`).

Strictly Layer 2a: imports only opendv.models, duckdb, stdlib, and sql_compiler.
"""

from __future__ import annotations

from collections.abc import Sequence

import duckdb

from opendv.models.ir_kernel import ZERO_KEY_ERROR, ZERO_KEY_UNKNOWN, execute_hash_recipe
from opendv.models.vault_ir import PortableLogicalType
from opendv.models.vault_ir_certified import HashRecipeSpec
from opendv.storage.sql_compiler.dialect_hashing import compile_hash_recipe_sql


def _eval_recipe_parity(
    conn: duckdb.DuckDBPyConnection,
    recipe: HashRecipeSpec,
    col_types: dict[str, PortableLogicalType],
    cols: Sequence[str],
    rows: Sequence[tuple[str | None, ...]],
) -> tuple[list[str], list[str]]:
    expr_sql = compile_hash_recipe_sql(
        recipe, "duckdb", key_tier="TIER_1_GLOBAL_STANDARD", col_types=col_types
    )
    row_sql = "(" + ", ".join("CAST(? AS VARCHAR)" for _ in cols) + ")"
    values_sql = ", ".join([row_sql] * len(rows))
    params: list[str | None] = [val for row in rows for val in row]
    sql = f"SELECT LOWER(HEX({expr_sql})) FROM (VALUES {values_sql}) AS _v({', '.join(cols)})"
    sql_hashes = [str(r[0]).lower() for r in conn.execute(sql, params).fetchall()]
    expected = [
        execute_hash_recipe(
            recipe,
            dict(zip(cols, row, strict=True)),
            key_tier="TIER_1_GLOBAL_STANDARD",
            column_types=col_types,
        )
        for row in rows
    ]
    return sql_hashes, expected


def probe_delimiter_and_utf8_parity(conn: duckdb.DuckDBPyConnection) -> bool:
    """Verify Batch-3 boundary-shift, NULL-shift, leading-zero, and UTF-8 vectors in DuckDB SQL."""
    recipe = HashRecipeSpec(
        target_col="hk_probe",
        recipe_kind="HUB_HK",
        bkcc_literal="GLOBAL",
        source_columns=["col_a", "col_b"],
        sort_alphabetically=False,
        key_columns=["col_a", "col_b"],
    )
    col_types: dict[str, PortableLogicalType] = {"col_a": "UTF8_STRING", "col_b": "UTF8_STRING"}
    expr_sql = compile_hash_recipe_sql(
        recipe, "duckdb", key_tier="TIER_1_GLOBAL_STANDARD", col_types=col_types
    )
    vectors: list[tuple[str | None, str | None]] = [
        ("ANNE||O", "BRIEN"),
        ("ANNE", "O||BRIEN"),
        ("AB", "C"),
        ("A", "BC"),
        (None, "X"),
        ("-1:^^", "X"),
        ("0000909100", None),
        ("909100", None),
        ("Nordisk Suverän Fond", None),
    ]
    values_sql = ", ".join(["(CAST(? AS VARCHAR), CAST(? AS VARCHAR))"] * len(vectors))
    params: list[str | None] = [val for pair in vectors for val in pair]
    sql = f"SELECT LOWER(HEX({expr_sql})) FROM (VALUES {values_sql}) AS _v(col_a, col_b)"
    sql_hashes = [str(r[0]).lower() for r in conn.execute(sql, params).fetchall()]
    expected = [
        execute_hash_recipe(
            recipe,
            {"col_a": a, "col_b": b},
            key_tier="TIER_1_GLOBAL_STANDARD",
            column_types=col_types,
        )
        for a, b in vectors
    ]
    return (
        len(sql_hashes) == len(vectors)
        and len(set(sql_hashes)) == len(vectors)
        and sql_hashes == expected
    )


def probe_dirty_bronze_canonicalization_parity(conn: duckdb.DuckDBPyConnection) -> bool:
    """Verify DuckDB SQL vs Python execute_hash_recipe parity across dirty Bronze inputs."""
    single_recipe = HashRecipeSpec(
        target_col="hk_single",
        recipe_kind="HUB_HK",
        bkcc_literal="GLOBAL",
        source_columns=["bk"],
        sort_alphabetically=False,
        key_columns=["bk"],
    )
    single_types: dict[str, PortableLogicalType] = {"bk": "UTF8_STRING"}
    single_vecs: list[tuple[str | None]] = [
        ("  acme-01 \t\r\n",),
        ("ACME-01",),
        ("\tacme-01  ",),
        ("",),
        ("   ",),
        ("\t\r\n",),
        (None,),
        ("-1",),
        (" -1 ",),
        ("-2",),
        (" -2\n",),
    ]
    s_sql, s_exp = _eval_recipe_parity(conn, single_recipe, single_types, ["bk"], single_vecs)
    if s_sql != s_exp or len({s_sql[0], s_sql[1], s_sql[2]}) != 1:
        return False
    if s_sql[0] in (ZERO_KEY_UNKNOWN, ZERO_KEY_ERROR):
        return False
    if any(h != ZERO_KEY_UNKNOWN for h in s_sql[3:9]):
        return False
    if any(h != ZERO_KEY_ERROR for h in s_sql[9:11]):
        return False

    opt_recipe = HashRecipeSpec(
        target_col="hk_opt",
        recipe_kind="HUB_HK",
        bkcc_literal="GLOBAL",
        source_columns=["bk"],
        sort_alphabetically=False,
        key_columns=["bk"],
        is_optional_inapplicable=True,
    )
    opt_vecs: list[tuple[str | None]] = [("",), ("   ",), (None,)]
    o_sql, o_exp = _eval_recipe_parity(conn, opt_recipe, single_types, ["bk"], opt_vecs)
    if o_sql != o_exp or any(h != ZERO_KEY_ERROR for h in o_sql):
        return False

    sat_recipe = HashRecipeSpec(
        target_col="hd_sat",
        recipe_kind="SAT_HASH_DIFF",
        source_columns=["payload"],
        sort_alphabetically=True,
    )
    sat_types: dict[str, PortableLogicalType] = {"payload": "UTF8_STRING"}
    sat_vecs: list[tuple[str | None]] = [
        ("  Acme Corp\r\nHQ  ",),
        ("Acme Corp\nHQ",),
        ("Acme",),
        ("acme",),
    ]
    hd_sql, hd_exp = _eval_recipe_parity(conn, sat_recipe, sat_types, ["payload"], sat_vecs)
    if hd_sql != hd_exp or hd_sql[0] != hd_sql[1] or hd_sql[2] == hd_sql[3]:
        return False

    comp_recipe = HashRecipeSpec(
        target_col="hk_comp",
        recipe_kind="HUB_HK",
        bkcc_literal="GLOBAL",
        source_columns=["k1", "k2"],
        sort_alphabetically=False,
        key_columns=["k1", "k2"],
    )
    comp_types: dict[str, PortableLogicalType] = {"k1": "UTF8_STRING", "k2": "UTF8_STRING"}
    comp_vecs: list[tuple[str | None, str | None]] = [
        ("  abc ", "   "),
        ("ABC", None),
        (None, "ABC"),
        ("  ", "\t\r\n"),
    ]
    c_sql, c_exp = _eval_recipe_parity(conn, comp_recipe, comp_types, ["k1", "k2"], comp_vecs)
    if c_sql != c_exp or c_sql[0] != c_sql[1] or c_sql[1] == c_sql[2]:
        return False
    if c_sql[0] in (ZERO_KEY_UNKNOWN, ZERO_KEY_ERROR) or c_sql[2] in (
        ZERO_KEY_UNKNOWN,
        ZERO_KEY_ERROR,
    ):
        return False
    return c_sql[3] == ZERO_KEY_UNKNOWN


__all__ = [
    "probe_delimiter_and_utf8_parity",
    "probe_dirty_bronze_canonicalization_parity",
]

"""Parity Gate: Golden Alg A.5 hashes in worked-examples.md vs Python & DuckDB SQL."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import pytest

from opendv.models._ir_kernel_links import (
    compute_participant_link_prehash,
    execute_participant_link_recipe,
)
from opendv.models.diagnostics import KeyTierEnum
from opendv.models.ir_kernel import compute_alg_a5_hash, compute_alg_a5_prehash
from opendv.models.vault_ir import PortableLogicalType
from opendv.models.vault_ir_certified import HashRecipeSpec, LinkParticipantHashSpec
from opendv.storage.sql_compiler.dialect_hashing import compile_hash_recipe_sql, compile_prehash_sql

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKED_EXAMPLES_PATH = (
    REPO_ROOT
    / ".agents"
    / "skills"
    / "data-vault-2-modeling"
    / "references"
    / "worked-examples.md"
)


def _eval_duckdb_hash(
    conn: duckdb.DuckDBPyConnection,
    recipe: HashRecipeSpec,
    row: dict[str, Any],
    *,
    key_tier: KeyTierEnum = "TIER_2_ENTERPRISE_SOR",
    col_types: dict[str, PortableLogicalType] | None = None,
) -> tuple[str, str]:
    tbl = "_golden_row"
    defs = []
    for k, v in row.items():
        if isinstance(v, bool):
            dt = "BOOLEAN"
        elif isinstance(v, Decimal):
            dt = "DECIMAL(18,2)"
        elif isinstance(v, int):
            dt = "INTEGER"
        else:
            dt = "VARCHAR"
        defs.append(f'"{k}" {dt}')
    conn.execute(f"CREATE OR REPLACE TEMP TABLE {tbl} ({', '.join(defs)})")
    placeholders = ", ".join("?" for _ in row)
    conn.execute(f"INSERT INTO {tbl} VALUES ({placeholders})", list(row.values()))

    pre_sql, _ = compile_prehash_sql(
        recipe,
        "duckdb",
        key_tier=key_tier,
        col_types=col_types,
    )
    hk_sql = compile_hash_recipe_sql(
        recipe,
        "duckdb",
        key_tier=key_tier,
        col_types=col_types,
    )
    res = conn.execute(f"SELECT ({pre_sql}), LOWER(HEX({hk_sql})) FROM {tbl}").fetchone()
    assert res is not None
    return str(res[0]), str(res[1])


@pytest.mark.parametrize(
    ("name", "values", "is_bk", "bkcc", "key_tier", "col_types", "exp_prehash", "exp_hex"),
    [
        (
            "crm_id_surrogate_101",
            {"id": "101"},
            True,
            "CRM",
            "TIER_3_LOCAL_SCOPED",
            {"id": "UTF8_STRING"},
            "3:CRM||3:101",
            "ea98a49934a39af66fc4782d7929ffde0fc8cbca461157e5b449dba6669c59a0",
        ),
        (
            "cust_1001_trimmed_upper",
            {"customer_code": "  cust-1001 "},
            True,
            "GLOBAL",
            "TIER_2_ENTERPRISE_SOR",
            {"customer_code": "UTF8_STRING"},
            "6:GLOBAL||9:CUST-1001",
            "7112472dd9456076bea7793baf5beb78170376ddf5ce4bef4302c71734335135",
        ),
        (
            "sat_customer_crm_1001",
            {"loyalty_tier": "GOLD", "marketing_opt_in": True, "signup_channel": "WEB"},
            False,
            None,
            "TIER_2_ENTERPRISE_SOR",
            {
                "loyalty_tier": "UTF8_STRING",
                "marketing_opt_in": "BOOLEAN",
                "signup_channel": "UTF8_STRING",
            },
            "4:GOLD||4:true||3:WEB",
            "dcf11356292c0d73ce491dfef4850a4d871ccb6a1e1af4f4beb3ec4cb09b3d9a",
        ),
        (
            "sat_customer_crm_pii_1001",
            {"email": "ada@shop.example"},
            False,
            None,
            "TIER_2_ENTERPRISE_SOR",
            {"email": "UTF8_STRING"},
            "16:ada@shop.example",
            "469d67bd07f291329c092058e247c6e86b21bb7621bc7112b47515dd4eb99dc1",
        ),
        (
            "sat_customer_erp_1001",
            {
                "credit_limit": Decimal("5000.00"),
                "loyalty_tier": "SILVER",
                "region_code": "US-WEST",
            },
            False,
            None,
            "TIER_2_ENTERPRISE_SOR",
            {
                "credit_limit": "UTF8_STRING",
                "loyalty_tier": "UTF8_STRING",
                "region_code": "UTF8_STRING",
            },
            "4:5000||6:SILVER||7:US-WEST",
            "f9eaf9b6a681767de4a0def0c525f6bd8c40288857124ffaf6c6938c5c2bbb95",
        ),
        (
            "shp_901",
            {"shipment_id": "SHP-901"},
            True,
            "WMS",
            "TIER_3_LOCAL_SCOPED",
            {"shipment_id": "UTF8_STRING"},
            "3:WMS||7:SHP-901",
            "af82f63924eea1f039e64d15a65f2f7d32f17dccaed1d75cf21d363099ed78af",
        ),
        (
            "shp_901_trk_10a",
            {"tracking_no": "TRK-10A"},
            False,
            None,
            "TIER_3_LOCAL_SCOPED",
            {"tracking_no": "UTF8_STRING"},
            "7:TRK-10A",
            "3b06018bd4b5b710b276506bd60cf46292d2a24cf9c7ffb088cc3faa0e4935bc",
        ),
        (
            "shp_901_trk_99z",
            {"tracking_no": "TRK-99Z"},
            False,
            None,
            "TIER_3_LOCAL_SCOPED",
            {"tracking_no": "UTF8_STRING"},
            "7:TRK-99Z",
            "3f92de137ffdca7e1043e35bcb9382d286922f9bfeac387a9ba30bb9749000ce",
        ),
        (
            "shp_902_null_trk",
            {"tracking_no": None},
            False,
            None,
            "TIER_3_LOCAL_SCOPED",
            {"tracking_no": "UTF8_STRING"},
            "-1:^^",
            "ee5d60b1ddcd895a36f37c44f122107e8a452ddb993b9803600f3d5a16e6896b",
        ),
        (
            "sat_order_erp_5001",
            {
                "order_status": "SHIPPED",
                "order_total": Decimal("149.90"),
                "ordered_at": "2026-12-01",
            },
            False,
            None,
            "TIER_2_ENTERPRISE_SOR",
            {
                "order_status": "UTF8_STRING",
                "order_total": "UTF8_STRING",
                "ordered_at": "UTF8_STRING",
            },
            "7:SHIPPED||5:149.9||10:2026-12-01",
            "2be0c77f8815a37c7b763f36fc5b85721cd50a477da790d69b4d6bf5568e4938",
        ),
        (
            "wave2_ext_fulfillment",
            {"fulfillment_channel": "ONLINE_WEB"},
            False,
            None,
            "TIER_2_ENTERPRISE_SOR",
            {"fulfillment_channel": "UTF8_STRING"},
            "10:ONLINE_WEB",
            "aad7dd4c8061479fdf447a724d36fbedd54f37328aa5c5477d8e295e837b3c04",
        ),
        (
            "wave2_ext_loyalty_tier",
            {"loyalty_tier": "GOLD"},
            False,
            None,
            "TIER_2_ENTERPRISE_SOR",
            {"loyalty_tier": "UTF8_STRING"},
            "4:GOLD",
            "57a574455bfeb71b93ac31ce3ed62318984b3ae8a895d6dfcd209b8cc6513180",
        ),
        (
            "delimiter_shift_left",
            {"k1": "ANNE||O", "k2": "BRIEN"},
            True,
            "GLOBAL",
            "TIER_2_ENTERPRISE_SOR",
            {"k1": "UTF8_STRING", "k2": "UTF8_STRING"},
            "6:GLOBAL||7:ANNE||O||5:BRIEN",
            "8ada36e6040d273d8aacff882bd07d0c221ff8615e7a741c7c69fb8b05af4f23",
        ),
        (
            "delimiter_shift_right",
            {"k1": "ANNE", "k2": "O||BRIEN"},
            True,
            "GLOBAL",
            "TIER_2_ENTERPRISE_SOR",
            {"k1": "UTF8_STRING", "k2": "UTF8_STRING"},
            "6:GLOBAL||4:ANNE||8:O||BRIEN",
            "aa4bdd068e59b840d8195dd6aab1331a16387882e3dd74371769c7369468d424",
        ),
        (
            "null_pos_middle",
            {"a": "VAL_X", "b": None, "c": "VAL_Y"},
            False,
            None,
            "TIER_2_ENTERPRISE_SOR",
            {"a": "UTF8_STRING", "b": "UTF8_STRING", "c": "UTF8_STRING"},
            "5:VAL_X||-1:^^||5:VAL_Y",
            "a58e23e8b0f2ee8f43b76df48fc1c0a921682021ea391a99409b74c49c180c9e",
        ),
        (
            "null_pos_end",
            {"a": "VAL_X", "b": "VAL_Y", "c": None},
            False,
            None,
            "TIER_2_ENTERPRISE_SOR",
            {"a": "UTF8_STRING", "b": "UTF8_STRING", "c": "UTF8_STRING"},
            "5:VAL_X||5:VAL_Y||-1:^^",
            "a8b1220f06cccf9a0f16f01d083bdb0989d4878336e831940d3fd927735ce58f",
        ),
    ],
)
def test_worked_examples_scalar_and_hub_hashes_match_python_and_duckdb(
    name: str,
    values: dict[str, Any],
    is_bk: bool,
    bkcc: str | None,
    key_tier: KeyTierEnum,
    col_types: dict[str, PortableLogicalType],
    exp_prehash: str,
    exp_hex: str,
) -> None:
    """Every scalar/Hub/Sat prehash and digest in worked-examples.md matches IR + DuckDB."""
    doc_text = WORKED_EXAMPLES_PATH.read_text(encoding="utf-8")
    assert exp_prehash in doc_text, f"{name}: missing prehash {exp_prehash} in doc"
    assert exp_hex in doc_text, f"{name}: missing digest {exp_hex} in doc"

    pre_py = compute_alg_a5_prehash(
        values,
        is_business_key=is_bk,
        bkcc=bkcc,
        key_tier=key_tier if is_bk else None,
    )
    hk_py = compute_alg_a5_hash(
        values,
        is_business_key=is_bk,
        bkcc=bkcc,
        key_tier=key_tier if is_bk else None,
    )
    assert pre_py == exp_prehash, name
    assert hk_py == exp_hex, name

    if "credit_limit" in values or "order_total" in values:
        # In DuckDB compiler test pass normalized DecimalType so DECIMAL strips trailing zeros.
        from opendv.models.vault_ir import DecimalType

        duck_types: dict[str, PortableLogicalType] = dict(col_types)
        if "credit_limit" in duck_types:
            duck_types["credit_limit"] = DecimalType(precision=18, scale=2)
        if "order_total" in duck_types:
            duck_types["order_total"] = DecimalType(precision=18, scale=2)
    else:
        duck_types = col_types

    cols = list(values.keys())
    recipe = HashRecipeSpec(
        target_col=f"hk_{name}",
        recipe_kind="HUB_HK" if is_bk else "SAT_HASH_DIFF",
        bkcc_literal=bkcc,
        source_columns=cols,
        sort_alphabetically=not is_bk,
        key_columns=cols if is_bk else [],
    )
    conn = duckdb.connect(":memory:")
    try:
        pre_sql, hk_sql = _eval_duckdb_hash(
            conn,
            recipe,
            values,
            key_tier=key_tier,
            col_types=duck_types,
        )
    finally:
        conn.close()
    assert pre_sql == exp_prehash, name
    assert hk_sql == exp_hex, name


def test_worked_examples_link_and_brk02b_hashes_match_python_and_duckdb() -> None:
    """Link and BRK-02b optional -2 prehashes and SHA-256 digests match worked-examples.md."""
    doc_text = WORKED_EXAMPLES_PATH.read_text(encoding="utf-8")
    recipe = HashRecipeSpec(
        target_col="hk_shipment_carrier",
        recipe_kind="LINK_HK",
        source_columns=["shipment_id", "carrier_code"],
        sort_alphabetically=False,
        participant_specs=[
            LinkParticipantHashSpec(
                role_name="SHIPMENT",
                hub_name="hub_shipment",
                key_tier="TIER_3_LOCAL_SCOPED",
                bkcc_literal="WMS",
                source_columns=["shipment_id"],
                is_nullable=False,
            ),
            LinkParticipantHashSpec(
                role_name="CARRIER",
                hub_name="hub_carrier",
                key_tier="TIER_2_ENTERPRISE_SOR",
                bkcc_literal="GLOBAL",
                source_columns=["carrier_code"],
                is_nullable=True,
            ),
        ],
    )
    cases = [
        (
            {"shipment_id": "SHP-901", "carrier_code": "CAR-UPS"},
            "3:WMS||7:SHP-901||6:GLOBAL||7:CAR-UPS",
            "1efeeebab7a4c281dd0f2ea125fb677442fe871b3bacbefd74773c418268dfa9",
        ),
        (
            {"shipment_id": "SHP-901", "carrier_code": "CAR-FEDEX"},
            "3:WMS||7:SHP-901||6:GLOBAL||9:CAR-FEDEX",
            "ab238f3dc65b8baccf7e2cc0bc2525f6494539e53d28d1e753f981ecbf8f1556",
        ),
        (
            {"shipment_id": "SHP-902", "carrier_code": None},
            "3:WMS||7:SHP-902||-2:^^||-2:^^",
            "4cf1a1ebd98385361f1ba3994f58ad471f2f55f35142553a86b0699fbb0832b5",
        ),
    ]
    conn = duckdb.connect(":memory:")
    try:
        for row, exp_pre, exp_hex in cases:
            assert exp_pre in doc_text
            assert exp_hex in doc_text
            pre_py, _ = compute_participant_link_prehash(recipe, row)
            hk_py = execute_participant_link_recipe(recipe, row)
            assert pre_py == exp_pre
            assert hk_py == exp_hex

            pre_sql, hk_sql = _eval_duckdb_hash(
                conn,
                recipe,
                row,
                col_types={"shipment_id": "UTF8_STRING", "carrier_code": "UTF8_STRING"},
            )
            assert pre_sql == exp_pre
            assert hk_sql == exp_hex
    finally:
        conn.close()

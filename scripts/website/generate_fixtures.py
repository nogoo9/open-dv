"""Generate deterministic static JSON fixtures for apps/opendv-website/."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb

from opendv.models.project import DbtSqlDialect
from opendv.models.vault_ir_certified import HashRecipeSpec
from opendv.storage.sql_compiler import compile_hash_recipe_sql, zero_key_hex_sql

REPO_ROOT = Path(__file__).resolve().parents[2]
PUBLIC_AM_DIR = REPO_ROOT / "data" / "public_am"
WEBSITE_DIR = REPO_ROOT / "apps" / "opendv-website"
FIXTURES_DIR = WEBSITE_DIR / "src" / "data" / "fixtures"

_HUB_RECIPE = HashRecipeSpec(
    target_col="hub_filer_hk",
    recipe_kind="HUB_HK",
    bkcc_literal="SEC_13F",
    source_columns=["cik"],
    key_columns=["cik"],
    sort_alphabetically=True,
)
_SAT_RECIPE = HashRecipeSpec(
    target_col="sat_holding_hashdiff",
    recipe_kind="SAT_HASH_DIFF",
    source_columns=["shares", "market_value_usd", "investment_discretion"],
    sort_alphabetically=True,
)
_DIALECTS: tuple[tuple[str, str, DbtSqlDialect], ...] = (
    ("duckdb", "DuckDB", "duckdb"),
    ("snowflake", "Snowflake", "snowflake"),
    ("bigquery", "BigQuery", "bigquery"),
    ("databricks", "Databricks UC", "databricks"),
)


def _json_scalar(value: Any) -> Any:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return value


def _query_rows(
    con: duckdb.DuckDBPyConnection, sql: str, params: list[Any]
) -> list[dict[str, Any]]:
    cur = con.execute(sql, params)
    cols = [desc[0] for desc in cur.description]
    return [
        {col: _json_scalar(val) for col, val in zip(cols, row, strict=True)}
        for row in cur.fetchall()
    ]


def _build_public_am_slice(con: duckdb.DuckDBPyConnection) -> dict[str, Any]:
    holdings = _query_rows(
        con,
        "SELECT holding_id, cik, cusip, ticker, issuer_name, shares, market_value_usd "
        "FROM read_csv_auto(?) ORDER BY holding_id LIMIT 3",
        [str(PUBLIC_AM_DIR / "sec_13f_holdings.csv")],
    )
    securities = _query_rows(
        con,
        "SELECT ticker, cik, company_name, exchange "
        "FROM read_csv_auto(?) WHERE ticker IN ('AAPL', 'NVDA', 'MSFT') ORDER BY ticker",
        [str(PUBLIC_AM_DIR / "sec_security_master.csv")],
    )
    esg = _query_rows(
        con,
        "SELECT esg_rating_id, filer_cik, cusip, esg_provider_code, esg_overall_grade, "
        "scope1_tco2e, mandate_policy_name, vote_cast "
        "FROM read_parquet(?) LIMIT 3",
        [str(PUBLIC_AM_DIR / "am_esg_stewardship_proxy.parquet")],
    )
    eu_lei = _query_rows(
        con,
        "SELECT custody_acct_id, lei_code, isin, swift_bic, settlement_ccy, custodian_fee_bps "
        "FROM read_parquet(?) ORDER BY custody_acct_id LIMIT 2",
        [str(PUBLIC_AM_DIR / "wave2_eu_custody_lei_and_drift.parquet")],
    )
    nav_drift = _query_rows(
        con,
        "SELECT fund_code, share_class, CAST(as_of_date AS VARCHAR) AS as_of_date, "
        "applied_dts, nav_per_share, "
        "restatement_reason FROM read_csv_auto(?, types={'applied_dts': 'VARCHAR'}) "
        "WHERE fund_code = 'AM-CORE-EQ' AND as_of_date = DATE '2026-10-20' "
        "ORDER BY applied_dts LIMIT 2",
        [str(PUBLIC_AM_DIR / "wave2_bitemporal_nav_restatements.csv")],
    )
    return {
        "waves": [
            {
                "id": "wave1",
                "label": "Wave 1 · SEC 13F Holdings & Security Master",
                "sources": ["sec_13f_holdings.csv", "sec_security_master.csv"],
                "collisionCallout": (
                    "Holdings cik=0001067983 identifies the Institutional Filer; "
                    "Security Master cik=0000320193 identifies Issuer AAPL."
                ),
                "rows": holdings,
                "securityRows": securities,
            },
            {
                "id": "wave2",
                "label": "Wave 2 · ESG Stewardship & Custody Policy PDF",
                "sources": [
                    "am_esg_stewardship_proxy.parquet",
                    "am_custody_and_voting_guide.pdf",
                ],
                "rows": esg,
            },
            {
                "id": "wave3",
                "label": "Wave 3 · EU Custody LEI & Bi-Temporal NAV Restatements",
                "note": (
                    "wave2_eu_custody_lei_and_drift.parquet and "
                    "wave2_bitemporal_nav_restatements.csv carry Wave 3 scenarios."
                ),
                "sources": [
                    "wave2_eu_custody_lei_and_drift.parquet",
                    "wave2_bitemporal_nav_restatements.csv",
                ],
                "rows": eu_lei,
                "navRestatements": nav_drift,
            },
        ]
    }


def _render_view_sql(dialect: DbtSqlDialect) -> str:
    hk_sql = compile_hash_recipe_sql(
        _HUB_RECIPE, dialect, key_tier="TIER_3_LOCAL_SCOPED"
    )
    diff_sql = compile_hash_recipe_sql(_SAT_RECIPE, dialect)
    unk_sql = zero_key_hex_sql(dialect, is_error=False)
    return (
        "CREATE OR REPLACE VIEW staging.stg_sec_13f_holdings AS\n"
        "SELECT\n"
        f"  {hk_sql} AS hub_filer_hk,\n"
        f"  {diff_sql} AS sat_holding_hashdiff,\n"
        f"  {unk_sql} AS zero_unknown_hk,\n"
        "  holding_id,\n"
        "  cik AS filer_cik,\n"
        "  cusip,\n"
        "  shares,\n"
        "  market_value_usd,\n"
        "  investment_discretion\n"
        "FROM bronze.brz_sec_13f_holdings;"
    )


def _build_dialect_sql_samples() -> dict[str, Any]:
    tabs: list[dict[str, str]] = [
        {
            "id": tab_id,
            "label": label,
            "language": "sql",
            "sql": _render_view_sql(dialect),
        }
        for tab_id, label, dialect in _DIALECTS
    ]
    dbt_yaml = (
        "# automate_dv 0.11.x metadata for staging.stg_sec_13f_holdings\n"
        "source_model: bronze.brz_sec_13f_holdings\n"
        "derived_columns:\n"
        "  RECORD_SOURCE: '!SEC_13F'\n"
        "  BKCC: '!SEC_13F'\n"
        "hashed_columns:\n"
        "  HUB_FILER_HK:\n"
        "    - BKCC\n"
        "    - cik\n"
        "  SAT_HOLDING_HASHDIFF:\n"
        "    is_hashdiff: true\n"
        "    columns: [shares, market_value_usd, investment_discretion]\n"
        "# Emits Raw Vault hub_filer + sat_holding_position from staging.stg_sec_13f_holdings\n"
    )
    tabs.append(
        {
            "id": "dbt",
            "label": "dbt / automate_dv",
            "language": "yaml",
            "sql": dbt_yaml,
        }
    )
    return {"tabs": tabs}


def _build_sample_proof_rows(con: duckdb.DuckDBPyConnection) -> dict[str, Any]:
    con.execute("CREATE SCHEMA IF NOT EXISTS bronze")
    con.execute("CREATE SCHEMA IF NOT EXISTS staging")
    con.execute(
        "CREATE OR REPLACE TABLE bronze.brz_sec_13f_holdings AS "
        "SELECT holding_id, cik, cusip, shares, market_value_usd, "
        "investment_discretion FROM read_csv_auto(?) LIMIT 3",
        [str(PUBLIC_AM_DIR / "sec_13f_holdings.csv")],
    )
    con.execute(
        "INSERT INTO bronze.brz_sec_13f_holdings VALUES "
        "('HLD_NULL_ZERO', NULL, '000000000', 0, 0, 'NONE')"
    )
    view_sql = _render_view_sql("duckdb")
    con.execute(view_sql)

    staged = _query_rows(
        con,
        "SELECT holding_id, filer_cik, lower(hex(hub_filer_hk)) AS hk_hex, "
        "lower(hex(sat_holding_hashdiff)) AS diff_hex, "
        "lower(hex(zero_unknown_hk)) AS zero_hex "
        "FROM staging.stg_sec_13f_holdings ORDER BY holding_id",
        [],
    )
    con.execute(
        "CREATE OR REPLACE TABLE hub_filer ("
        "hub_filer_hk VARCHAR PRIMARY KEY, filer_cik VARCHAR, bkcc VARCHAR)"
    )
    insert_hub = (
        "INSERT INTO hub_filer SELECT DISTINCT s.hk_hex, "
        "COALESCE(s.filer_cik, '-1'), 'SEC_13F' FROM ("
        "SELECT lower(hex(hub_filer_hk)) AS hk_hex, filer_cik "
        "FROM staging.stg_sec_13f_holdings) s "
        "WHERE NOT EXISTS (SELECT 1 FROM hub_filer h WHERE h.hub_filer_hk = s.hk_hex)"
    )
    con.execute(insert_hub)
    run1_cnt = int(con.execute("SELECT COUNT(*) FROM hub_filer").fetchone()[0])  # type: ignore[index]
    con.execute(insert_hub)
    run2_cnt = int(con.execute("SELECT COUNT(*) FROM hub_filer").fetchone()[0])  # type: ignore[index]

    sample = next(r for r in staged if r["holding_id"] == "HLD_BRK_001")
    null_row = next(r for r in staged if r["holding_id"] == "HLD_NULL_ZERO")
    zones = [
        {
            "zone": "Z0 Bronze",
            "table": "bronze.brz_sec_13f_holdings",
            "pkCols": ["holding_id"],
            "rowPreview": {"holding_id": "HLD_BRK_001", "cik": "0001067983", "cusip": "037833100"},
        },
        {
            "zone": "Z1 Staging",
            "table": "staging.stg_sec_13f_holdings",
            "pkCols": ["hub_filer_hk"],
            "rowPreview": {
                "prehash": "10:0001067983||7:SEC_13F",
                "hub_filer_hk": f"{sample['hk_hex'][:16]}...",
                "sat_hash_diff": f"{sample['diff_hex'][:16]}...",
            },
        },
        {
            "zone": "Z2 Raw Vault",
            "table": "hub_filer / lnk_holding / sat_holding_position",
            "pkCols": ["hub_filer_hk"],
            "rowPreview": {
                "hub_filer_hk": f"{sample['hk_hex'][:16]}...",
                "bkcc": "SEC_13F",
                "shares": 300000000,
                "zero_key_hk": f"{null_row['zero_hex'][:16]}...",
            },
        },
        {
            "zone": "Z3 Business Vault",
            "table": "pit_holding_daily / bsat_holding_rules",
            "pkCols": ["hub_holding_hk", "as_of_dts"],
            "rowPreview": {
                "mandate_policy": "SFDR_ARTICLE_8",
                "ghost_row_fallback": "'-1:^^' -> UNKNOWN",
            },
        },
        {
            "zone": "Z4 Information Mart",
            "table": "vw_holdings_current",
            "pkCols": ["holding_id", "as_of_date"],
            "rowPreview": {
                "holding_id": "HLD_BRK_001",
                "issuer": "Apple Inc.",
                "market_value_usd": 69000000000,
            },
        },
    ]
    faults = [
        {
            "id": "l1-bk-collision",
            "ruleCode": "L1",
            "title": "Filer vs Issuer Business Key Collision",
            "failingRow": "hub_entity(cik='0001067983' & '0000320193', bkcc=NULL)",
            "repairedRow": "hub_filer(bkcc='SEC_13F') + hub_issuer(bkcc='SEC_EDGAR')",
            "proofMessage": (
                "L1 codemod separated Filer CIK and Issuer CIK with disjoint BKCC tokens."
            ),
        },
        {
            "id": "v6b-pii-mixed",
            "ruleCode": "V6b / DV-AP-009",
            "title": "PII Mixed into Core Satellite",
            "failingRow": "sat_holding_position(shares, market_value_usd, contact_email)",
            "repairedRow": (
                "sat_holding_position(shares, market_value_usd) + sat_contact_pii(contact_email)"
            ),
            "proofMessage": (
                "DV-AP-009 isolated contact_email into dedicated PII Satellite table."
            ),
        },
        {
            "id": "v1-hub-to-hub",
            "ruleCode": "V1",
            "title": "Direct Hub-to-Hub Edge",
            "failingRow": "hub_holding.filer_hk -> hub_filer.hub_filer_hk",
            "repairedRow": "lnk_holding(hub_holding_hk, hub_filer_hk, hub_issuer_hk)",
            "proofMessage": (
                "V1 enforces bipartite DAG by routing all Hub associations via Link tables."
            ),
        },
        {
            "id": "v5-drop-locked-col",
            "ruleCode": "V5 / DV-EVO-006",
            "title": "Wave-Locked Column Dropped In-Place",
            "failingRow": "ALTER TABLE sat_holding_position DROP COLUMN shares",
            "repairedRow": "Create sat_holding_ext (epoch=2) while keeping W001 immutable",
            "proofMessage": (
                "DV-EVO-006 blocks destructive ALTER/DROP and appends an EXT companion."
            ),
        },
    ]
    return {
        "zones": zones,
        "duckdbProof": {
            "engine": "duckdb:memory",
            "rowsStaged": len(staged),
            "hubRowsAfterRun1": run1_cnt,
            "hubRowsAfterRun2": run2_cnt,
            "idempotent": run1_cnt == run2_cnt,
            "zeroKeyHex": f"{null_row['zero_hex'][:16]}...",
        },
        "faults": faults,
    }


def render_expected_fixtures() -> dict[Path, str]:
    con = duckdb.connect(":memory:")
    try:
        payloads = {
            FIXTURES_DIR / "public-am-slice.json": _build_public_am_slice(con),
            FIXTURES_DIR / "dialect-sql-samples.json": _build_dialect_sql_samples(),
            FIXTURES_DIR / "sample-proof-rows.json": _build_sample_proof_rows(con),
        }
    finally:
        con.close()
    return {
        path: json.dumps(data, indent=2, sort_keys=True) + "\n"
        for path, data in payloads.items()
    }


def check_fixtures() -> list[str]:
    expected = render_expected_fixtures()
    drifts: list[str] = []
    for path, content in expected.items():
        if not path.is_file():
            drifts.append(f"missing: {path.relative_to(REPO_ROOT).as_posix()}")
            continue
        actual = path.read_text(encoding="utf-8")
        if actual != content:
            drifts.append(f"drifted: {path.relative_to(REPO_ROOT).as_posix()}")
    return drifts


def write_fixtures() -> None:
    expected = render_expected_fixtures()
    FIXTURES_DIR.mkdir(parents=True, exist_ok=True)
    for path, content in expected.items():
        path.write_text(content, encoding="utf-8", newline="\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify checked-in website JSON fixtures match live opendv outputs.",
    )
    args = parser.parse_args(argv)
    if args.check:
        drifts = check_fixtures()
        if drifts:
            print("\n".join(drifts), file=sys.stderr)
            return 1
        print("Website JSON fixtures match data/public_am/ and src/opendv/ cleanly.")
        return 0
    write_fixtures()
    print(f"Wrote 3 deterministic website JSON fixtures -> {FIXTURES_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

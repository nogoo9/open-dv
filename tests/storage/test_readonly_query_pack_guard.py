"""Negative security/AST guard tests for validate_readonly_query_pack() and validate_readonly_query_sql()."""

from __future__ import annotations

import pytest

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.storage import validate_readonly_query_sql
from opendv.storage._readonly_sql_guard import validate_readonly_query_pack


@pytest.mark.parametrize(
    ("dialect", "bad_sql"),
    [
        ("duckdb", ""),
        ("duckdb", "   ;  "),
        ("duckdb", "SELECT FROM (((("),
        ("iceberg", "SELECT 1"),
        ("bogus_dialect", "SELECT 1"),
        ("duckdb", "CREATE TABLE evil (id INT)"),
        ("duckdb", "DROP TABLE raw_vault.hub_instrument"),
        ("duckdb", "ALTER TABLE raw_vault.hub_instrument ADD COLUMN x INT"),
        ("duckdb", "INSERT INTO raw_vault.hub_instrument VALUES (1)"),
        ("duckdb", "UPDATE raw_vault.hub_instrument SET isin = 'X'"),
        ("duckdb", "DELETE FROM raw_vault.hub_instrument"),
        (
            "duckdb",
            "MERGE INTO raw_vault.hub_instrument AS t USING (SELECT 1) AS s "
            "ON 1=1 WHEN NOT MATCHED THEN INSERT VALUES (1)",
        ),
        ("duckdb", "TRUNCATE TABLE raw_vault.hub_instrument"),
        ("duckdb", "COPY raw_vault.hub_instrument TO '/tmp/out.csv'"),
        ("duckdb", "ATTACH '/tmp/evil.db' AS e"),
        ("duckdb", "DETACH e"),
        ("duckdb", "PRAGMA version"),
        ("duckdb", "CALL evil_proc()"),
        ("duckdb", "EXECUTE evil_stmt"),
        ("duckdb", "SELECT 1; DROP TABLE raw_vault.hub_instrument"),
        ("duckdb", "SET statement_timeout = '300s'; SELECT 1"),
        ("postgres", "SET search_path = evil; SELECT 1"),
        ("postgres", "SET statement_timeout = '0s'; SELECT 1"),
        ("postgres", "SET statement_timeout = '999s'; SELECT 1"),
        ("postgres", "SELECT 1; SET statement_timeout = '300s'"),
        ("postgres", "SET statement_timeout = '300s'"),
        ("bigquery", "SET @@maximum_bytes_billed = 9999999999; SELECT 1"),
        ("snowflake", "ALTER SESSION SET USE_CACHED_RESULT = FALSE; SELECT 1"),
        ("databricks_uc", "SET spark.sql.execution.timeout = 999; SELECT 1"),
        ("sqlserver_fabric", "SET LOCK_TIMEOUT 0; SELECT 1"),
        ("clickhouse", "SELECT 1 SETTINGS max_execution_time = 999"),
        ("clickhouse", "SELECT 1 SETTINGS max_execution_time = 10, readonly = 0"),
        ("clickhouse", "SELECT 1 UNION ALL SELECT 2 SETTINGS readonly = 0"),
        ("clickhouse", "SELECT 1 INTO OUTFILE '/tmp/out.csv'"),
        ("duckdb", "SELECT 1 INTO OUTFILE '/tmp/out.csv'"),
        ("duckdb", "SELECT 1 INTO evil_tbl"),
        ("postgres", "SELECT 1 INTO evil_tbl"),
        ("postgres", "WITH x AS (INSERT INTO evil VALUES (1) RETURNING *) SELECT * FROM x"),
        ("postgres", "WITH x AS (DELETE FROM evil RETURNING *) SELECT * FROM x"),
        ("postgres", "SET LOCAL statement_timeout = '300s'; SELECT 1"),
        ("postgres", "SET SESSION statement_timeout = '300s'; SELECT 1"),
        ("duckdb", "/* a */ SELECT 1; /* b */ SELECT 2"),
        ("duckdb", "/* a */ SELECT 1"),
        ("duckdb", "SELECT 1 -- trailing"),
        ("duckdb", "-- c\nSELECT 1; -- evil\nDROP TABLE x"),
        ("tsql", "EXEC xp_cmdshell 'whoami'"),
        ("bigquery", "EXECUTE IMMEDIATE 'DROP TABLE x'"),
        ("postgres", "SELECT 1 SETTINGS max_execution_time = 10"),
        ("duckdb", "SELECT 1 FOR UPDATE"),
        ("duckdb", "SELECT * FROM 'secret.parquet'"),
        ("duckdb", "SELECT * FROM read_csv('secret.csv')"),
        ("duckdb", "SELECT * FROM sqlite_master"),
        ("duckdb", "SELECT getenv('SECRET')"),
        ("duckdb", "SELECT unknown_udf(1)"),
    ],
)
def test_validate_readonly_query_pack_fails_closed(dialect: str, bad_sql: str) -> None:
    """Reject DDL, DML, side-effect functions, mismatched preambles, and unsafe ASTs."""
    with pytest.raises(OpenDVError) as exc_info:
        validate_readonly_query_pack(bad_sql, dialect=dialect)
    assert exc_info.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT


@pytest.mark.parametrize(
    ("dialect", "valid_pack"),
    [
        ("duckdb", "SELECT COUNT(*) AS cnt FROM raw_vault.hub_instrument"),
        (
            "postgres",
            "SET statement_timeout = '300s'; SELECT COUNT(*) AS cnt FROM raw_vault.hub_instrument",
        ),
        (
            "redshift",
            "SET statement_timeout = '300s'; SELECT COUNT(*) AS cnt FROM raw_vault.hub_instrument",
        ),
        (
            "snowflake",
            "ALTER SESSION SET STATEMENT_TIMEOUT_IN_SECONDS = 300; "
            "SELECT COUNT(*) AS cnt FROM raw_vault.hub_instrument",
        ),
        (
            "bigquery",
            "SET @@maximum_bytes_billed = 1073741824; "
            "SELECT COUNT(*) AS cnt FROM raw_vault.hub_instrument",
        ),
        (
            "databricks_uc",
            "SET spark.sql.execution.timeout = 300; "
            "SELECT COUNT(*) AS cnt FROM raw_vault.hub_instrument",
        ),
        (
            "sqlserver_fabric",
            "SET LOCK_TIMEOUT 300000; SELECT COUNT(*) AS cnt FROM raw_vault.hub_instrument",
        ),
        (
            "clickhouse",
            "SELECT COUNT(*) AS cnt FROM raw_vault.hub_instrument SETTINGS max_execution_time = 300",
        ),
    ],
)
def test_validate_readonly_query_pack_accepts_cost_fenced_preambles(
    dialect: str, valid_pack: str
) -> None:
    """Allow exact per-dialect session timeout/bytes-billed preamble followed by read-only SELECT."""
    validate_readonly_query_pack(valid_pack, dialect=dialect)


def test_single_statement_guard_remains_strict_and_rejects_semicolons() -> None:
    """Single-statement validate_readonly_query_sql rejects multi-statement packs and SET."""
    with pytest.raises(OpenDVError):
        validate_readonly_query_sql("SELECT 1; SELECT 2")
    with pytest.raises(OpenDVError):
        validate_readonly_query_sql("SET statement_timeout = '300s'")
    validate_readonly_query_sql("SELECT COUNT(*) FROM raw_vault.hub_instrument")

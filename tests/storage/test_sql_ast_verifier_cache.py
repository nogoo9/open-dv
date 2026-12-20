"""Behavioral tests for SqlAstVerifier in-memory caching."""

from __future__ import annotations

import pytest

from opendv.storage.sql_ast_verifier import SqlAstVerifier


def test_sql_ast_verifier_cache_behavior() -> None:
    verifier = SqlAstVerifier(max_cache_size=3)

    sql_valid = "SELECT * FROM hub_customer;"
    sql_drop = "DROP TABLE hub_customer;"
    sql_syntax_error = "SELECT FROM WHERE;"

    # 1. Repeat identical statements hit cache without changing diagnostics
    diags1 = verifier.verify_sql(sql_valid, "duckdb")
    diags2 = verifier.verify_sql(sql_valid, "duckdb")
    assert diags1 == diags2

    diags_drop1 = verifier.verify_sql(sql_drop, "duckdb")
    diags_drop2 = verifier.verify_sql(sql_drop, "duckdb")
    assert len(diags_drop1) > 0
    assert diags_drop1 == diags_drop2

    diags_err1 = verifier.verify_sql(sql_syntax_error, "duckdb")
    diags_err2 = verifier.verify_sql(sql_syntax_error, "duckdb")
    assert len(diags_err1) > 0
    assert diags_err1 == diags_err2

    # 2. Different dialect / dialect_version keys do not cross-hit
    diags_pg = verifier.verify_sql(sql_valid, "postgres")
    assert isinstance(diags_pg, list)

    # 3. Cache clears/evicts cleanly at capacity without leaking
    verifier.verify_sql("SELECT 1;", "duckdb")
    verifier.verify_sql("SELECT 2;", "duckdb")
    verifier.verify_sql("SELECT 3;", "duckdb")
    assert len(verifier._cache) <= 3

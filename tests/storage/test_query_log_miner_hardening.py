"""Fail-closed hardening tests for storage/query_log_miner.py."""

from __future__ import annotations

import pytest

from opendv.models.sources import ColumnProfile, TableProfile
from opendv.storage.query_log_miner import mine_sql_query_logs


def _sample_tables() -> list[TableProfile]:
    return [
        TableProfile(
            table_id="wh:orders",
            table_name="orders",
            row_count_est=100,
            columns=[
                ColumnProfile(
                    col_name="order_id",
                    sql_type="INT",
                    nullable=False,
                    is_pk=True,
                    pk_ord=1,
                    null_ratio=0.0,
                    distinct_count_est=100,
                ),
                ColumnProfile(
                    col_name="customer_id",
                    sql_type="INT",
                    nullable=False,
                    is_pk=False,
                    null_ratio=0.0,
                    distinct_count_est=25,
                ),
                ColumnProfile(
                    col_name="note",
                    sql_type="VARCHAR",
                    nullable=True,
                    is_pk=False,
                    null_ratio=0.0,
                    distinct_count_est=25,
                ),
            ],
        ),
        TableProfile(
            table_id="wh:customers",
            table_name="customers",
            row_count_est=50,
            columns=[
                ColumnProfile(
                    col_name="customer_id",
                    sql_type="INT",
                    nullable=False,
                    is_pk=True,
                    pk_ord=1,
                    null_ratio=0.0,
                    distinct_count_est=50,
                ),
            ],
        ),
    ]


@pytest.mark.parametrize(
    "bad_sql",
    [
        "SELECT FROM ((( BROKEN",
        "SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id = c.customer_id -- fake",
        "SELECT /* JOIN customers c */ o.order_id FROM orders o JOIN customers c ON o.customer_id = c.customer_id",
        "SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id = c.customer_id */",
        "EXECUTE IMMEDIATE 'SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id = c.customer_id'",
        "EXEC sp_executesql N'SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id = c.customer_id'",
        "PREPARE stmt FROM 'SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id = c.customer_id'",
        "SELECT o.order_id FROM {tbl} o JOIN customers c ON o.customer_id = c.customer_id",
        "SELECT o.order_id FROM %s o JOIN customers c ON o.customer_id = c.customer_id",
        "SELECT o.order_id FROM %(tbl)s o JOIN customers c ON o.customer_id = c.customer_id",
        "DELETE FROM orders WHERE customer_id = 1",
        "INSERT INTO orders SELECT o.order_id, c.customer_id, 'x' FROM orders o JOIN customers c ON o.customer_id = c.customer_id",
        "CREATE VIEW v_ord AS SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id = c.customer_id",
        "WITH d AS (DELETE FROM orders WHERE customer_id = 1 RETURNING *) SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id = c.customer_id",
        "WITH u AS (UPDATE orders SET note = 'x' WHERE customer_id = 1 RETURNING *) SELECT * FROM u",
        "SELECT o.order_id INTO backup_orders FROM orders o JOIN customers c ON o.customer_id = c.customer_id",
        "SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id = c.customer_id // snowflake comment",
        "SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id = c.customer_id WHERE o.note = 'x\\' -- '",
        "SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id = c.customer_id; EXEC sp_executesql N'SELECT 1'",
        "SET search_path = public",
    ],
)
def test_query_log_miner_discards_unsafe_sql_fail_closed(bad_sql: str) -> None:
    """Unparseable, commented, dynamic, placeholder, and non-SELECT SQL emit zero join hints."""
    res = mine_sql_query_logs(bad_sql, _sample_tables(), source_id="wh")
    assert res.parsed_query_count == 0
    assert res.skipped_query_count == 1
    assert res.join_hints == []


def test_query_log_miner_allows_valid_select_with_cte_and_literal_comment_text() -> None:
    """Static SELECT/WITH queries still emit QueryLogJoinHint even if literals hold '--' or '//'."""
    sql = (
        "WITH base AS ("
        "SELECT o.order_id, o.customer_id FROM orders o "
        "WHERE o.note <> 'foo -- bar /* baz */ http://example.com'"
        ") "
        "SELECT b.order_id FROM base b "
        "JOIN orders o2 ON b.order_id = o2.order_id "
        "JOIN customers c ON o2.customer_id = c.customer_id"
    )
    res = mine_sql_query_logs(sql, _sample_tables(), source_id="wh")
    assert res.parsed_query_count == 1
    assert res.skipped_query_count == 0
    assert any(
        {h.left_table_id, h.right_table_id} == {"wh:orders", "wh:customers"}
        for h in res.join_hints
    )


def test_query_log_miner_allows_multi_select_semicolon_script_when_all_safe() -> None:
    """Semicolon-separated entries are mined when every sub-statement is a safe SELECT."""
    sql = (
        "SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id = c.customer_id; "
        "SELECT c.customer_id FROM customers c"
    )
    res = mine_sql_query_logs(sql, _sample_tables(), source_id="wh")
    assert res.parsed_query_count == 2
    assert res.skipped_query_count == 0
    assert len(res.join_hints) == 1

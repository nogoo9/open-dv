"""Databricks Unity Catalog query helpers and per-table sampling routines."""

from __future__ import annotations

import concurrent.futures
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.sources._extractors_files import RawColumnData, RawTableData

_UC_AGG_CHUNK_SIZE: int = 100
_UC_COMPLEX_TYPES: frozenset[str] = frozenset({"MAP", "ARRAY", "STRUCT"})


def _is_complex_uc_type(sql_type: str) -> bool:
    base = sql_type.strip().upper().split("<", 1)[0].split("(", 1)[0].strip()
    return base in _UC_COMPLEX_TYPES


def execute_uc_query(
    cur: Any,
    sql: str,
    *,
    deadline: float | None,
    fetch_mode: str,
) -> Any:
    """Execute a Unity Catalog SQL statement with optional monotonic deadline."""

    def _run() -> Any:
        cur.execute(sql)
        if fetch_mode == "one":
            return cur.fetchone()
        if fetch_mode == "all":
            return cur.fetchall()
        return None

    if deadline is None:
        return _run()

    remaining = deadline - time.monotonic()
    if remaining <= 0.0:
        raise OpenDVError(
            "Databricks UC profiling exceeded query timeout",
            error_code=ErrorCode.INTERNAL_SERVER_ERROR,
        )
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    future = pool.submit(_run)
    try:
        return future.result(timeout=remaining)
    except concurrent.futures.TimeoutError as err:
        future.cancel()
        pool.shutdown(wait=False, cancel_futures=True)
        raise OpenDVError(
            "Databricks UC profiling exceeded query timeout",
            error_code=ErrorCode.INTERNAL_SERVER_ERROR,
        ) from err
    finally:
        pool.shutdown(wait=False)


@dataclass
class DatabricksUcHeaders:
    """Bulk Unity Catalog metadata headers fetched before per-table sampling."""

    conn: Any
    catalog: str
    schema: str
    deadline: float | None
    table_names: list[str]
    tbl_comments: dict[str, str | None]
    cols_by_tbl: dict[str, list[tuple[str, str, bool, str | None]]]
    pii_by_tbl: dict[str, set[str]]
    pk_ords_by_tbl: dict[str, dict[str, int]]
    fk_by_tbl_col: dict[str, dict[str, str]]
    comp_fks_by_tbl: dict[str, list[tuple[tuple[str, ...], str, tuple[str, ...]]]]
    is_injected_conn: bool


def extract_databricks_uc_single_table(
    headers: DatabricksUcHeaders,
    tbl: str,
    *,
    cur: Any,
    sample_limit: int,
    preview_offset: int,
    preview_limit: int,
    shape_sample_limit: int,
    validate_ident_fn: Callable[[str], str],
    deadline: float | None = None,
) -> RawTableData:
    """Sample one Databricks UC table using a caller-owned cursor."""
    eff_deadline = deadline if deadline is not None else headers.deadline
    safe_tbl = validate_ident_fn(tbl)
    parsed_cols = headers.cols_by_tbl.get(tbl, [])
    pii_tagged_cols = headers.pii_by_tbl.get(tbl, set())
    pk_ords = headers.pk_ords_by_tbl.get(tbl, {})
    fk_map = headers.fk_by_tbl_col.get(tbl, {})

    cnt_row = execute_uc_query(
        cur,
        f"SELECT count(*) FROM `{headers.catalog}`.`{headers.schema}`.`{safe_tbl}`",
        deadline=eff_deadline,
        fetch_mode="one",
    )
    total_rows = int((cnt_row or (0,))[0] or 0)

    fetch_limit = max(
        max(0, int(preview_offset)) + max(0, int(preview_limit)),
        max(0, int(shape_sample_limit)),
    )
    all_preview = execute_uc_query(
        cur,
        f"SELECT * FROM `{headers.catalog}`.`{headers.schema}`.`{safe_tbl}` LIMIT {fetch_limit}",
        deadline=eff_deadline,
        fetch_mode="all",
    )
    sliced = all_preview[preview_offset : preview_offset + preview_limit]
    preview_rows = [[None if v is None else str(v) for v in row] for row in sliced]

    agg_stats: list[tuple[int, int]] = []
    for start in range(0, len(parsed_cols), _UC_AGG_CHUNK_SIZE):
        chunk = parsed_cols[start : start + _UC_AGG_CHUNK_SIZE]
        select_exprs: list[str] = []
        for col_name, sql_type, _, _ in chunk:
            select_exprs.append(f"count(*) - count(`{col_name}`)")
            if _is_complex_uc_type(sql_type):
                select_exprs.append("0")
            else:
                select_exprs.append(f"APPROX_COUNT_DISTINCT(`{col_name}`)")
        agg_sql = (
            f"SELECT {', '.join(select_exprs)} "
            f"FROM `{headers.catalog}`.`{headers.schema}`.`{safe_tbl}`"
        )
        agg_row = (
            execute_uc_query(cur, agg_sql, deadline=eff_deadline, fetch_mode="one") or ()
        )
        for c_idx in range(len(chunk)):
            pos = c_idx * 2
            null_cnt = int(agg_row[pos] or 0) if pos < len(agg_row) else 0
            dist_cnt = int(agg_row[pos + 1] or 0) if (pos + 1) < len(agg_row) else 0
            agg_stats.append((null_cnt, dist_cnt))

    cols: list[RawColumnData] = []
    for idx, (col_name, sql_type, nullable, col_comment) in enumerate(parsed_cols):
        null_cnt, dist_cnt = agg_stats[idx]
        null_ratio = float(null_cnt) / float(total_rows) if total_rows > 0 else 0.0
        col_non_null: list[str | None] = [
            str(row[idx])
            for row in all_preview
            if idx < len(row) and row[idx] is not None
        ]
        samples = col_non_null[:sample_limit]
        shape_samples = col_non_null[:shape_sample_limit] if shape_sample_limit > 0 else []
        explicit_tags = ["UC_TAG:PII"] if col_name in pii_tagged_cols else []
        pk_ord = pk_ords.get(col_name)
        is_pk = pk_ord is not None
        cols.append(
            RawColumnData(
                col_name=col_name,
                sql_type=sql_type,
                nullable=nullable and (not is_pk),
                is_pk=is_pk,
                pk_ord=pk_ord,
                fk_ref=fk_map.get(col_name),
                null_ratio=min(1.0, max(0.0, null_ratio)),
                distinct_count_est=dist_cnt,
                raw_samples=samples,
                explicit_pii_tags=explicit_tags,
                shape_samples=shape_samples,
                col_comment=col_comment,
            )
        )
    return RawTableData(
        table_name=safe_tbl,
        row_count_est=total_rows,
        columns=cols,
        preview_rows=preview_rows,
        table_comment=headers.tbl_comments.get(tbl),
        composite_fks=headers.comp_fks_by_tbl.get(tbl, []),
    )


__all__ = [
    "DatabricksUcHeaders",
    "execute_uc_query",
    "extract_databricks_uc_single_table",
]

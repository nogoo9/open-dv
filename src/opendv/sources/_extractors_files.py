"""File-based structured extractors (SQLite, DuckDB/Parquet/CSV, XLSX) for opendv.sources."""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

import duckdb

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.sources._extractors_keys import (
    duckdb_execute_bounded,
    ensure_existing_file,
    extract_local_target_key_values,
    extract_local_target_key_values_for_source,
    filter_selected,
    filter_table_names,
    open_duckdb_or_tabular,
    open_sqlite_ro,
    parse_duckdb_constraints,
    quote_ident,
    read_sqlite_master_meta,
    sqlite_execute_bounded,
)
from opendv.sources._zip_xml_guard import get_xlsx_read_errors, open_validated_xlsx_workbook
from opendv.sources.descriptions import (
    extract_duckdb_comments,
    extract_parquet_comments,
    extract_sqlite_ddl_comments,
)


@dataclass(frozen=True)
class RawColumnData:
    """Extracted column metadata and raw cell sample pool before PII masking."""

    col_name: str
    sql_type: str
    nullable: bool
    is_pk: bool
    pk_ord: int | None
    fk_ref: str | None
    null_ratio: float
    distinct_count_est: int
    raw_samples: list[str | None]
    explicit_pii_tags: list[str] = field(default_factory=list)
    shape_samples: list[str | None] = field(default_factory=list)
    col_comment: str | None = None


@dataclass(frozen=True)
class RawTableData:
    """Extracted table metadata and raw rows before PII masking."""

    table_name: str
    row_count_est: int
    columns: list[RawColumnData]
    preview_rows: list[list[str | None]]
    table_comment: str | None = None
    composite_fks: list[tuple[tuple[str, ...], str, tuple[str, ...]]] = field(default_factory=list)


_WITHOUT_ROWID_RE = re.compile(r"\bWITHOUT\s+ROWID\b", re.IGNORECASE)


def extract_sqlite_single_table(
    cur: sqlite3.Cursor,
    tbl: str,
    tbl_type: str,
    tbl_sql: str,
    *,
    sample_limit: int,
    preview_offset: int,
    preview_limit: int,
    shape_sample_limit: int = 200,
) -> RawTableData:
    """Extract metadata and bounded sample rows for one SQLite table or view."""
    q_tbl = quote_ident(tbl)
    use_rowid = tbl_type == "table" and not bool(_WITHOUT_ROWID_RE.search(tbl_sql))
    cur.execute(f"SELECT count(*) FROM {q_tbl}")
    total_rows = int((cur.fetchone() or (0,))[0] or 0)

    cur.execute(f"PRAGMA foreign_key_list({q_tbl})")
    fk_groups: dict[int, list[tuple[int, str, str, str]]] = defaultdict(list)
    for fk_row in cur.fetchall():
        fk_id = int(fk_row[0])
        seq = int(fk_row[1])
        to_tbl = str(fk_row[2])
        from_col = str(fk_row[3])
        to_col = str(fk_row[4]) if fk_row[4] else from_col
        fk_groups[fk_id].append((seq, from_col, to_tbl, to_col))

    fk_by_col: dict[str, str] = {}
    composite_fks: list[tuple[tuple[str, ...], str, tuple[str, ...]]] = []
    for grp_rows in fk_groups.values():
        grp_sorted = sorted(grp_rows, key=lambda x: x[0])
        for _, from_col, to_tbl, to_col in grp_sorted:
            fk_by_col[from_col] = f"{to_tbl}.{to_col}"
        if len(grp_sorted) >= 2:
            l_cols = tuple(r[1] for r in grp_sorted)
            r_tbl = grp_sorted[0][2]
            r_cols = tuple(r[3] for r in grp_sorted)
            composite_fks.append((l_cols, r_tbl, r_cols))

    cur.execute(f"PRAGMA table_info({q_tbl})")
    col_rows = cur.fetchall()
    col_names = [str(c_row[1]) for c_row in col_rows]
    tbl_comment, col_comments = extract_sqlite_ddl_comments(tbl_sql, tbl, col_names)

    fetched_preview = sqlite_execute_bounded(
        cur,
        f"SELECT * FROM {q_tbl}",
        "LIMIT ? OFFSET ?",
        (preview_limit, preview_offset),
        order_by_rowid=use_rowid,
    )
    preview_rows = [[None if v is None else str(v) for v in row] for row in fetched_preview]

    cols: list[RawColumnData] = []
    for c_row in col_rows:
        col_name = str(c_row[1])
        q_col = quote_ident(col_name)
        sql_type = str(c_row[2] or "TEXT").upper()
        not_null = bool(c_row[3])
        pk_val = int(c_row[5] or 0)
        is_pk = pk_val > 0
        pk_ord = pk_val if is_pk else None
        nullable = (not not_null) and (not is_pk)

        cur.execute(
            f"SELECT count(*) - count({q_col}), count(DISTINCT {q_col}) FROM {q_tbl}"
        )
        null_cnt, dist_cnt = cur.fetchone() or (0, 0)
        null_ratio = float(null_cnt or 0) / float(total_rows) if total_rows > 0 else 0.0

        fetch_limit = max(0, sample_limit, shape_sample_limit)
        sample_rows = sqlite_execute_bounded(
            cur,
            f"SELECT {q_col} FROM {q_tbl} WHERE {q_col} IS NOT NULL",
            "LIMIT ?",
            (fetch_limit,),
            order_by_rowid=use_rowid,
        )
        non_null_fetched: list[str | None] = [str(r[0]) for r in sample_rows]
        samples: list[str | None] = non_null_fetched[:sample_limit]
        shape_samples: list[str | None] = (
            non_null_fetched[:shape_sample_limit] if shape_sample_limit > 0 else []
        )
        if not samples and total_rows > 0:
            fallback_rows = sqlite_execute_bounded(
                cur,
                f"SELECT {q_col} FROM {q_tbl}",
                "LIMIT ?",
                (sample_limit,),
                order_by_rowid=use_rowid,
            )
            samples = [None if r[0] is None else str(r[0]) for r in fallback_rows]

        cols.append(
            RawColumnData(
                col_name=col_name,
                sql_type=sql_type,
                nullable=nullable,
                is_pk=is_pk,
                pk_ord=pk_ord,
                fk_ref=fk_by_col.get(col_name),
                null_ratio=min(1.0, max(0.0, null_ratio)),
                distinct_count_est=int(dist_cnt or 0),
                raw_samples=samples,
                shape_samples=shape_samples,
                col_comment=col_comments.get(col_name),
            )
        )
    return RawTableData(
        table_name=tbl,
        row_count_est=total_rows,
        columns=cols,
        preview_rows=preview_rows,
        table_comment=tbl_comment,
        composite_fks=composite_fks,
    )


def extract_sqlite(
    uri_or_path: str,
    selected_tables: Sequence[str] | None,
    *,
    select_patterns: Sequence[str] = (),
    exclude_patterns: Sequence[str] = (),
    sample_limit: int,
    preview_offset: int,
    preview_limit: int,
    shape_sample_limit: int = 200,
) -> list[RawTableData]:
    path = ensure_existing_file(uri_or_path)
    conn = open_sqlite_ro(path)

    try:
        cur = conn.cursor()
        all_names, meta_by_name = read_sqlite_master_meta(cur)

        tables: list[RawTableData] = []
        for tbl in filter_table_names(
            all_names,
            selected_tables,
            select_patterns=select_patterns,
            exclude_patterns=exclude_patterns,
        ):
            tbl_type, tbl_sql = meta_by_name[tbl]
            tables.append(
                extract_sqlite_single_table(
                    cur,
                    tbl,
                    tbl_type,
                    tbl_sql,
                    sample_limit=sample_limit,
                    preview_offset=preview_offset,
                    preview_limit=preview_limit,
                    shape_sample_limit=shape_sample_limit,
                )
            )
        return tables
    except sqlite3.Error as err:
        raise OpenDVError(
            f"Failed to read SQLite file '{path.name}': {err}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        ) from err
    finally:
        conn.close()


def extract_duckdb_single_table(
    conn: duckdb.DuckDBPyConnection,
    kind: Literal["duckdb", "parquet", "csv"],
    path: Any,
    tbl: str,
    table_type: str,
    tbl_comments: Mapping[str, str],
    col_comments_map: Mapping[tuple[str, str], str],
    *,
    sample_limit: int,
    preview_offset: int,
    preview_limit: int,
    shape_sample_limit: int = 200,
) -> RawTableData:
    """Extract metadata and bounded sample rows for one DuckDB, Parquet, or CSV table."""
    q_tbl = quote_ident(tbl)
    use_rowid = kind == "duckdb" and table_type == "BASE TABLE"
    total_rows = int((conn.execute(f"SELECT count(*) FROM {q_tbl}").fetchone() or (0,))[0])
    desc_rows = conn.execute(f"DESCRIBE {q_tbl}").fetchall()

    pk_ords: dict[str, int] = {}
    fk_by_col: dict[str, str] = {}
    composite_fks: list[tuple[tuple[str, ...], str, tuple[str, ...]]] = []
    if kind == "duckdb":
        pk_ords, fk_by_col, composite_fks = parse_duckdb_constraints(conn, tbl)

    pq_tbl_comment: str | None = None
    pq_col_comments: dict[str, str] = {}
    if kind == "parquet":
        pq_tbl_comment, pq_col_comments = extract_parquet_comments(
            path, [str(d[0]) for d in desc_rows]
        )

    cast_select = ", ".join(
        f"CAST({quote_ident(str(d[0]))} AS VARCHAR)" for d in desc_rows
    )
    preview_rows = (
        [
            [None if v is None else str(v) for v in row]
            for row in duckdb_execute_bounded(
                conn,
                f"SELECT {cast_select} FROM {q_tbl}",
                "LIMIT ? OFFSET ?",
                [preview_limit, preview_offset],
                order_by_rowid=use_rowid,
            )
        ]
        if cast_select
        else []
    )

    cols: list[RawColumnData] = []
    for d_row in desc_rows:
        col_name = str(d_row[0])
        q_col = quote_ident(col_name)
        sql_type = str(d_row[1] or "VARCHAR").upper()
        nullable = str(d_row[2]).upper() != "NO"
        is_pk = col_name in pk_ords or str(d_row[3] or "").upper() == "PRI"
        pk_ord = pk_ords.get(col_name) or (1 if is_pk else None)

        dist_expr = (
            f"count(DISTINCT {q_col})"
            if total_rows <= 100_000
            else f"approx_count_distinct({q_col})"
        )
        null_cnt, dist_cnt = conn.execute(
            f"SELECT count(*) - count({q_col}), {dist_expr} FROM {q_tbl}"
        ).fetchone() or (0, 0)
        null_ratio = float(null_cnt or 0) / float(total_rows) if total_rows > 0 else 0.0

        fetch_limit = max(0, sample_limit, shape_sample_limit)
        fetched: list[str | None] = [
            str(r[0])
            for r in duckdb_execute_bounded(
                conn,
                f"SELECT CAST({q_col} AS VARCHAR) FROM {q_tbl} "
                f"WHERE {q_col} IS NOT NULL",
                "LIMIT ?",
                [fetch_limit],
                order_by_rowid=use_rowid,
            )
        ]
        samples = fetched[:sample_limit]
        shape_samples = fetched[:shape_sample_limit] if shape_sample_limit > 0 else []
        col_comment = (
            col_comments_map.get((tbl, col_name))
            if kind == "duckdb"
            else pq_col_comments.get(col_name)
        )
        cols.append(
            RawColumnData(
                col_name=col_name,
                sql_type=sql_type,
                nullable=nullable and (not is_pk),
                is_pk=is_pk,
                pk_ord=pk_ord,
                fk_ref=fk_by_col.get(col_name),
                null_ratio=min(1.0, max(0.0, null_ratio)),
                distinct_count_est=int(dist_cnt or 0),
                raw_samples=samples,
                shape_samples=shape_samples,
                col_comment=col_comment,
            )
        )
    tbl_comment = tbl_comments.get(tbl) if kind == "duckdb" else pq_tbl_comment
    return RawTableData(
        table_name=tbl,
        row_count_est=total_rows,
        columns=cols,
        preview_rows=preview_rows,
        table_comment=tbl_comment,
        composite_fks=composite_fks,
    )


def extract_duckdb_or_tabular_file(
    kind: Literal["duckdb", "parquet", "csv"],
    uri_or_path: str,
    selected_tables: Sequence[str] | None,
    *,
    select_patterns: Sequence[str] = (),
    exclude_patterns: Sequence[str] = (),
    sample_limit: int,
    preview_offset: int,
    preview_limit: int,
    shape_sample_limit: int = 200,
) -> list[RawTableData]:
    path = ensure_existing_file(uri_or_path)
    conn, mounted_view = open_duckdb_or_tabular(kind, path)

    try:
        table_types: dict[str, str] = {}
        tbl_comments: dict[str, str] = {}
        col_comments_map: dict[tuple[str, str], str] = {}
        if kind == "duckdb":
            rows = conn.execute(
                "SELECT table_name, table_type FROM information_schema.tables "
                "WHERE table_schema = 'main' AND table_type IN ('BASE TABLE', 'VIEW') "
                "ORDER BY table_name"
            ).fetchall()
            table_types = {str(r[0]): str(r[1]).upper() for r in rows}
            table_names = filter_table_names(
                [str(r[0]) for r in rows],
                selected_tables,
                select_patterns=select_patterns,
                exclude_patterns=exclude_patterns,
            )
            tbl_comments, col_comments_map = extract_duckdb_comments(conn)
        else:
            stem = mounted_view or "table"
            table_types = {stem: "VIEW"}
            table_names = filter_table_names(
                [stem],
                selected_tables,
                select_patterns=select_patterns,
                exclude_patterns=exclude_patterns,
            )

        return [
            extract_duckdb_single_table(
                conn,
                kind,
                path,
                tbl,
                table_types.get(tbl, "VIEW"),
                tbl_comments,
                col_comments_map,
                sample_limit=sample_limit,
                preview_offset=preview_offset,
                preview_limit=preview_limit,
                shape_sample_limit=shape_sample_limit,
            )
            for tbl in table_names
        ]
    except duckdb.Error as err:
        raise OpenDVError(
            f"Failed to read {kind} file '{path.name}': {err}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        ) from err
    finally:
        conn.close()


def _infer_sql_type_from_values(values: Sequence[Any]) -> str:
    non_null = [v for v in values if v is not None]
    if not non_null:
        return "VARCHAR"
    if all(isinstance(v, bool) for v in non_null):
        return "BOOLEAN"
    if all(isinstance(v, int) and not isinstance(v, bool) for v in non_null):
        return "BIGINT"
    if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in non_null):
        return "DOUBLE"
    return "VARCHAR"


def extract_xlsx_single_sheet(
    wb: Any,
    sheet_name: str,
    *,
    sample_limit: int,
    preview_offset: int,
    preview_limit: int,
    shape_sample_limit: int = 200,
) -> RawTableData | None:
    """Extract metadata and bounded sample rows for one Excel worksheet."""
    ws = wb[sheet_name]
    row_iter = ws.iter_rows(values_only=True)
    header_raw = next(row_iter, None)
    if not header_raw:
        return None
    headers = [
        str(cell).strip() if cell is not None else f"col_{idx + 1}"
        for idx, cell in enumerate(header_raw)
    ]
    while (
        headers
        and headers[-1].startswith("col_")
        and header_raw[len(headers) - 1] is None
    ):
        headers.pop()
    if not headers:
        return None

    width = len(headers)
    data_rows = [
        tuple(row[:width]) + (None,) * max(0, width - len(row))
        for row in row_iter
        if any(v is not None for v in row[:width])
    ]
    total_rows = len(data_rows)
    preview_slice = data_rows[preview_offset : preview_offset + preview_limit]
    preview_rows = [[None if v is None else str(v) for v in r] for r in preview_slice]

    cols: list[RawColumnData] = []
    for idx, col_name in enumerate(headers):
        col_vals = [r[idx] for r in data_rows]
        non_null = [v for v in col_vals if v is not None]
        null_cnt = total_rows - len(non_null)
        null_ratio = float(null_cnt) / float(total_rows) if total_rows > 0 else 0.0
        samples: list[str | None] = [str(v) for v in non_null[:sample_limit]]
        shape_samples: list[str | None] = (
            [str(v) for v in non_null[:shape_sample_limit]]
            if shape_sample_limit > 0
            else []
        )
        cols.append(
            RawColumnData(
                col_name=col_name,
                sql_type=_infer_sql_type_from_values(col_vals),
                nullable=null_cnt > 0 or total_rows == 0,
                is_pk=False,
                pk_ord=None,
                fk_ref=None,
                null_ratio=null_ratio,
                distinct_count_est=len({str(v) for v in non_null}),
                raw_samples=samples,
                shape_samples=shape_samples,
            )
        )
    return RawTableData(
        table_name=sheet_name,
        row_count_est=total_rows,
        columns=cols,
        preview_rows=preview_rows,
    )


def extract_xlsx(
    uri_or_path: str,
    selected_tables: Sequence[str] | None,
    *,
    select_patterns: Sequence[str] = (),
    exclude_patterns: Sequence[str] = (),
    sample_limit: int,
    preview_offset: int,
    preview_limit: int,
    shape_sample_limit: int = 200,
) -> list[RawTableData]:
    path = ensure_existing_file(uri_or_path)
    wb: Any = None
    try:
        wb = open_validated_xlsx_workbook(path, filename=path.name, read_only=True)
        tables: list[RawTableData] = []
        for sheet_name in filter_table_names(
            list(wb.sheetnames),
            selected_tables,
            select_patterns=select_patterns,
            exclude_patterns=exclude_patterns,
        ):
            tbl = extract_xlsx_single_sheet(
                wb,
                sheet_name,
                sample_limit=sample_limit,
                preview_offset=preview_offset,
                preview_limit=preview_limit,
                shape_sample_limit=shape_sample_limit,
            )
            if tbl is not None:
                tables.append(tbl)
        return tables
    except OpenDVError:
        raise
    except get_xlsx_read_errors() as err:
        raise OpenDVError(
            f"Failed to read Excel file '{path.name}': {err}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        ) from err
    finally:
        if wb is not None:
            wb.close()


__all__ = [
    "RawColumnData",
    "RawTableData",
    "extract_duckdb_or_tabular_file",
    "extract_duckdb_single_table",
    "extract_local_target_key_values",
    "extract_local_target_key_values_for_source",
    "extract_sqlite",
    "extract_sqlite_single_table",
    "extract_xlsx",
    "extract_xlsx_single_sheet",
    "filter_selected",
    "filter_table_names",
]

"""Bulk catalog header retrieval and per-table extraction for metadata-first profiling."""

from __future__ import annotations

import contextlib
import sqlite3
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import duckdb

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.sources import SourceKind
from opendv.sources._extractors import (
    DatabricksConnFactory,
    fetch_databricks_uc_headers,
)
from opendv.sources._extractors_files import (
    RawTableData,
    extract_duckdb_single_table,
    extract_sqlite_single_table,
    extract_xlsx_single_sheet,
    filter_table_names,
)
from opendv.sources._extractors_keys import (
    ensure_existing_file,
    open_duckdb_or_tabular,
    open_sqlite_ro,
    read_sqlite_master_meta,
)
from opendv.sources._extractors_uc import (
    DatabricksUcHeaders,
    extract_databricks_uc_single_table,
)
from opendv.sources._zip_xml_guard import get_xlsx_read_errors, open_validated_xlsx_workbook
from opendv.sources.descriptions import extract_duckdb_comments


@dataclass
class SourceCatalogHeaders:
    """Catalog-level metadata headers enabling concurrent, resumable per-table sampling."""

    kind: SourceKind
    uri_or_path: str
    table_names: list[str]
    source_mtime_ns: int | None = None
    source_size: int | None = None
    resolved_path: Path | None = None
    sqlite_meta: dict[str, tuple[str, str]] = field(default_factory=dict)
    duckdb_conn: duckdb.DuckDBPyConnection | None = None
    duckdb_types: dict[str, str] = field(default_factory=dict)
    duckdb_tbl_comments: dict[str, str] = field(default_factory=dict)
    duckdb_col_comments: dict[tuple[str, str], str] = field(default_factory=dict)
    xlsx_wb: Any = None
    uc_headers: DatabricksUcHeaders | None = None
    validate_ident_fn: Callable[[str], str] | None = None
    timeout_seconds: float = 30.0
    _thread_local: threading.local = field(default_factory=threading.local, init=False)
    _sqlite_conns: list[sqlite3.Connection] = field(default_factory=list, init=False)
    _conn_lock: threading.Lock = field(default_factory=threading.Lock, init=False)

    @property
    def supports_concurrent_cursors(self) -> bool:
        """Return True when this source supports multi-cursor parallel table sampling."""
        if self.kind == "xlsx":
            return False
        if self.kind == "databricks_uc" and self.uc_headers is not None:
            return not self.uc_headers.is_injected_conn
        return len(self.table_names) > 1

    def _get_sqlite_cursor(self) -> sqlite3.Cursor:
        assert self.resolved_path is not None
        conn: sqlite3.Connection | None = getattr(self._thread_local, "sqlite_conn", None)
        if conn is None:
            conn = open_sqlite_ro(self.resolved_path, timeout_seconds=self.timeout_seconds)
            self._thread_local.sqlite_conn = conn
            with self._conn_lock:
                self._sqlite_conns.append(conn)
        return conn.cursor()

    def close(self) -> None:
        """Close all open source connections/workbooks across worker threads."""
        with self._conn_lock:
            for sconn in self._sqlite_conns:
                with contextlib.suppress(sqlite3.Error):
                    sconn.close()
            self._sqlite_conns.clear()
        if self.duckdb_conn is not None:
            with contextlib.suppress(duckdb.Error):
                self.duckdb_conn.close()
            self.duckdb_conn = None
        if self.xlsx_wb is not None:
            with contextlib.suppress(*get_xlsx_read_errors()):
                self.xlsx_wb.close()
            self.xlsx_wb = None

    def __enter__(self) -> SourceCatalogHeaders:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def fetch_structured_catalog_headers(
    kind: SourceKind,
    uri_or_path: str,
    *,
    options: Mapping[str, Any] | None = None,
    access_token: str | None = None,
    secret_refs: Sequence[str] = (),
    selected_tables: Sequence[str] | None = None,
    select_patterns: Sequence[str] = (),
    exclude_patterns: Sequence[str] = (),
    validate_ident_fn: Callable[[str], str],
    open_conn_fn: DatabricksConnFactory,
    timeout_seconds: float = 30.0,
) -> SourceCatalogHeaders:
    """Fetch bulk catalog table headers and apply exact + glob filters upfront."""
    if kind == "sqlite":
        path = ensure_existing_file(uri_or_path)
        st = path.stat()
        conn = open_sqlite_ro(path, timeout_seconds=timeout_seconds)
        try:
            cur = conn.cursor()
            all_names, meta_by_name = read_sqlite_master_meta(cur)
            filtered = filter_table_names(
                all_names,
                selected_tables,
                select_patterns=select_patterns,
                exclude_patterns=exclude_patterns,
            )
            return SourceCatalogHeaders(
                kind=kind,
                uri_or_path=uri_or_path,
                table_names=filtered,
                source_mtime_ns=st.st_mtime_ns,
                source_size=st.st_size,
                resolved_path=path,
                sqlite_meta=meta_by_name,
                timeout_seconds=timeout_seconds,
            )
        except sqlite3.Error as err:
            raise OpenDVError(
                f"Failed to read SQLite catalog '{path.name}': {err}",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            ) from err
        finally:
            conn.close()

    if kind in ("duckdb", "parquet", "csv"):
        path = ensure_existing_file(uri_or_path)
        st = path.stat()
        dconn, mounted_view = open_duckdb_or_tabular(kind, path)
        try:
            if kind == "duckdb":
                rows = dconn.execute(
                    "SELECT table_name, table_type FROM information_schema.tables "
                    "WHERE table_schema = 'main' AND table_type IN ('BASE TABLE', 'VIEW') "
                    "ORDER BY table_name"
                ).fetchall()
                table_types = {str(r[0]): str(r[1]).upper() for r in rows}
                filtered = filter_table_names(
                    [str(r[0]) for r in rows],
                    selected_tables,
                    select_patterns=select_patterns,
                    exclude_patterns=exclude_patterns,
                )
                tbl_comments, col_comments = extract_duckdb_comments(dconn)
            else:
                stem = mounted_view or "table"
                table_types = {stem: "VIEW"}
                filtered = filter_table_names(
                    [stem],
                    selected_tables,
                    select_patterns=select_patterns,
                    exclude_patterns=exclude_patterns,
                )
                tbl_comments, col_comments = {}, {}
            return SourceCatalogHeaders(
                kind=kind,
                uri_or_path=uri_or_path,
                table_names=filtered,
                source_mtime_ns=st.st_mtime_ns,
                source_size=st.st_size,
                resolved_path=path,
                duckdb_conn=dconn,
                duckdb_types=table_types,
                duckdb_tbl_comments=tbl_comments,
                duckdb_col_comments=col_comments,
                timeout_seconds=timeout_seconds,
            )
        except duckdb.Error as err:
            dconn.close()
            raise OpenDVError(
                f"Failed to read {kind} catalog '{path.name}': {err}",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            ) from err

    if kind == "xlsx":
        path = ensure_existing_file(uri_or_path)
        st = path.stat()
        try:
            wb = open_validated_xlsx_workbook(path, filename=path.name, read_only=True)
        except OpenDVError:
            raise
        except get_xlsx_read_errors() as err:
            raise OpenDVError(
                f"Failed to read Excel catalog '{path.name}': {err}",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            ) from err
        filtered = filter_table_names(
            list(wb.sheetnames),
            selected_tables,
            select_patterns=select_patterns,
            exclude_patterns=exclude_patterns,
        )
        return SourceCatalogHeaders(
            kind=kind,
            uri_or_path=uri_or_path,
            table_names=filtered,
            source_mtime_ns=st.st_mtime_ns,
            source_size=st.st_size,
            resolved_path=path,
            xlsx_wb=wb,
            timeout_seconds=timeout_seconds,
        )

    if kind == "databricks_uc":
        uc_headers = fetch_databricks_uc_headers(
            uri_or_path=uri_or_path,
            options=options or {},
            access_token=access_token,
            secret_refs=secret_refs,
            selected_tables=selected_tables,
            select_patterns=select_patterns,
            exclude_patterns=exclude_patterns,
            validate_ident_fn=validate_ident_fn,
            open_conn_fn=open_conn_fn,
            timeout_seconds=timeout_seconds,
        )
        return SourceCatalogHeaders(
            kind=kind,
            uri_or_path=uri_or_path,
            table_names=list(uc_headers.table_names),
            uc_headers=uc_headers,
            validate_ident_fn=validate_ident_fn,
            timeout_seconds=timeout_seconds,
        )

    raise OpenDVError(
        f"Source kind '{kind}' is not a structured tabular adapter",
        error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
    )


def extract_table_from_headers(
    headers: SourceCatalogHeaders,
    table_name: str,
    *,
    sample_limit: int,
    preview_offset: int,
    preview_limit: int,
    shape_sample_limit: int,
) -> RawTableData | None:
    """Sample a single table using pre-fetched catalog headers and a worker cursor."""
    if headers.kind == "sqlite":
        assert headers.resolved_path is not None
        tbl_type, tbl_sql = headers.sqlite_meta[table_name]
        try:
            cur = headers._get_sqlite_cursor()
            return extract_sqlite_single_table(
                cur,
                table_name,
                tbl_type,
                tbl_sql,
                sample_limit=sample_limit,
                preview_offset=preview_offset,
                preview_limit=preview_limit,
                shape_sample_limit=shape_sample_limit,
            )
        except sqlite3.Error as err:
            raise OpenDVError(
                f"Failed to read SQLite table '{table_name}': {err}",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            ) from err

    if headers.kind in ("duckdb", "parquet", "csv"):
        assert headers.duckdb_conn is not None
        assert headers.resolved_path is not None
        cur_conn = headers.duckdb_conn.cursor()
        try:
            return extract_duckdb_single_table(
                cur_conn,
                headers.kind,
                headers.resolved_path,
                table_name,
                headers.duckdb_types.get(table_name, "VIEW"),
                headers.duckdb_tbl_comments,
                headers.duckdb_col_comments,
                sample_limit=sample_limit,
                preview_offset=preview_offset,
                preview_limit=preview_limit,
                shape_sample_limit=shape_sample_limit,
            )
        except duckdb.Error as err:
            raise OpenDVError(
                f"Failed to read {headers.kind} table '{table_name}': {err}",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            ) from err
        finally:
            cur_conn.close()

    if headers.kind == "xlsx":
        assert headers.xlsx_wb is not None
        assert headers.resolved_path is not None
        try:
            with headers._conn_lock:
                return extract_xlsx_single_sheet(
                    headers.xlsx_wb,
                    table_name,
                    sample_limit=sample_limit,
                    preview_offset=preview_offset,
                    preview_limit=preview_limit,
                    shape_sample_limit=shape_sample_limit,
                )
        except OpenDVError:
            raise
        except get_xlsx_read_errors() as err:
            raise OpenDVError(
                f"Failed to read Excel worksheet '{table_name}': {err}",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            ) from err

    if headers.kind == "databricks_uc":
        assert headers.uc_headers is not None
        assert headers.validate_ident_fn is not None
        uc_cur = headers.uc_headers.conn.cursor()
        return extract_databricks_uc_single_table(
            headers.uc_headers,
            table_name,
            cur=uc_cur,
            sample_limit=sample_limit,
            preview_offset=preview_offset,
            preview_limit=preview_limit,
            shape_sample_limit=shape_sample_limit,
            validate_ident_fn=headers.validate_ident_fn,
        )

    raise OpenDVError(
        f"Source kind '{headers.kind}' is not a structured tabular adapter",
        error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
    )


__all__ = [
    "SourceCatalogHeaders",
    "extract_table_from_headers",
    "fetch_structured_catalog_headers",
]

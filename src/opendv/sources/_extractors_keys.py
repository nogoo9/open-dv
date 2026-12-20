"""Local read-only DB openers and bounded distinct target-key extraction."""

from __future__ import annotations

import fnmatch
import re
import sqlite3
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import duckdb

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.sources import SourceKind

_FK_TEXT_RE = re.compile(
    r"FOREIGN\s+KEY\s*\(([^)]+)\)\s+REFERENCES\s+([^(]+)\(([^)]+)\)",
    re.IGNORECASE,
)


def filter_table_names(
    names: Sequence[str],
    selected_tables: Sequence[str] | None = None,
    *,
    select_patterns: Sequence[str] = (),
    exclude_patterns: Sequence[str] = (),
) -> list[str]:
    """Filter catalog table names using exact selection and case-insensitive fnmatch globs."""
    sel_pats = [p.strip().lower() for p in select_patterns if p and p.strip()]
    exc_pats = [p.strip().lower() for p in exclude_patterns if p and p.strip()]
    has_positive = selected_tables is not None or bool(sel_pats)
    allowed = set(selected_tables) if selected_tables is not None else set()

    out: list[str] = []
    for name in names:
        low = name.lower()
        if has_positive:
            in_exact = selected_tables is not None and name in allowed
            in_glob = any(fnmatch.fnmatchcase(low, pat) for pat in sel_pats)
            if not (in_exact or in_glob):
                continue
        if exc_pats and any(fnmatch.fnmatchcase(low, pat) for pat in exc_pats):
            continue
        out.append(name)
    return out


def filter_selected(names: Sequence[str], selected_tables: Sequence[str] | None) -> list[str]:
    """Filter catalog table names by an optional explicit exact-match allowlist."""
    return filter_table_names(names, selected_tables)


def read_sqlite_master_meta(
    cur: sqlite3.Cursor,
) -> tuple[list[str], dict[str, tuple[str, str]]]:
    """Fetch non-system SQLite table/view names and DDL metadata."""
    cur.execute(
        "SELECT name, type, sql FROM sqlite_master "
        "WHERE type IN ('table', 'view') ORDER BY name"
    )
    meta_by_name: dict[str, tuple[str, str]] = {}
    all_names: list[str] = []
    for row in cur.fetchall():
        name = str(row[0])
        if name.lower().startswith("sqlite_"):
            continue
        all_names.append(name)
        meta_by_name[name] = (str(row[1] or "").lower(), str(row[2] or ""))
    return all_names, meta_by_name


def sqlite_execute_bounded(
    cur: sqlite3.Cursor,
    select_prefix: str,
    limit_clause: str,
    params: tuple[int, ...],
    *,
    order_by_rowid: bool,
) -> list[tuple[Any, ...]]:
    if order_by_rowid:
        try:
            cur.execute(f"{select_prefix} ORDER BY rowid {limit_clause}", params)
            return cur.fetchall()
        except sqlite3.OperationalError:
            pass
    cur.execute(f"{select_prefix} {limit_clause}", params)
    return cur.fetchall()


def duckdb_execute_bounded(
    conn: duckdb.DuckDBPyConnection,
    select_prefix: str,
    limit_clause: str,
    params: list[int],
    *,
    order_by_rowid: bool,
) -> list[tuple[Any, ...]]:
    if order_by_rowid:
        try:
            return conn.execute(
                f"{select_prefix} ORDER BY rowid {limit_clause}", params
            ).fetchall()
        except duckdb.Error:
            pass
    return conn.execute(f"{select_prefix} {limit_clause}", params).fetchall()


def parse_duckdb_constraints(
    conn: duckdb.DuckDBPyConnection,
    tbl: str,
) -> tuple[dict[str, int], dict[str, str], list[tuple[tuple[str, ...], str, tuple[str, ...]]]]:
    pk_ords: dict[str, int] = {}
    fk_by_col: dict[str, str] = {}
    composite_fks: list[tuple[tuple[str, ...], str, tuple[str, ...]]] = []
    c_rows = conn.execute(
        "SELECT constraint_index, constraint_type, constraint_column_names, "
        "referenced_table, referenced_column_names, constraint_text "
        "FROM duckdb_constraints() WHERE schema_name = 'main' AND table_name = ? "
        "ORDER BY constraint_index",
        [tbl],
    ).fetchall()
    for _, c_type, c_cols, ref_tbl, ref_cols, c_text in c_rows:
        ctype_str = str(c_type or "").upper()
        col_list = [str(c) for c in c_cols] if isinstance(c_cols, (list, tuple)) else []
        if ctype_str == "PRIMARY KEY":
            for idx, col_n in enumerate(col_list, start=1):
                pk_ords[col_n] = idx
        elif ctype_str == "FOREIGN KEY":
            r_tbl = str(ref_tbl or "").strip().strip('"')
            r_cols = [str(c) for c in ref_cols] if isinstance(ref_cols, (list, tuple)) else []
            if (not r_tbl or not r_cols) and c_text:
                m = _FK_TEXT_RE.search(str(c_text))
                if m:
                    if not col_list:
                        col_list = [x.strip().strip('"') for x in m.group(1).split(",")]
                    r_tbl = r_tbl or m.group(2).strip().strip('"')
                    r_cols = r_cols or [x.strip().strip('"') for x in m.group(3).split(",")]
            if not r_tbl or not col_list:
                continue
            for idx, l_col in enumerate(col_list):
                r_col = r_cols[idx] if idx < len(r_cols) else l_col
                fk_by_col[l_col] = f"{r_tbl}.{r_col}"
            if len(col_list) >= 2:
                norm_r = tuple(
                    r_cols[idx] if idx < len(r_cols) else col_list[idx]
                    for idx in range(len(col_list))
                )
                composite_fks.append((tuple(col_list), r_tbl, norm_r))
    return pk_ords, fk_by_col, composite_fks


def ensure_existing_file(path_str: str) -> Path:
    """Resolve and validate that a local source path points to an existing file."""
    if not path_str or not path_str.strip():
        raise OpenDVError(
            "Source path cannot be empty",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    path = Path(path_str.strip()).resolve()
    if not path.is_file():
        raise OpenDVError(
            f"Source binary file not found: {path}",
            error_code=ErrorCode.SOURCE_BINARY_ABSENT,
        )
    return path


def quote_ident(ident: str) -> str:
    """Double-quote a SQL identifier safely."""
    return '"' + ident.replace('"', '""') + '"'


def open_sqlite_ro(path: Path, *, timeout_seconds: float = 30.0) -> sqlite3.Connection:
    """Open a SQLite database file in read-only URI mode."""
    posix_path = path.as_posix()
    db_uri = (
        f"file:{posix_path}?mode=ro"
        if posix_path.startswith("/")
        else f"file:///{posix_path}?mode=ro"
    )
    try:
        return sqlite3.connect(
            db_uri,
            uri=True,
            check_same_thread=False,
            timeout=max(1.0, float(timeout_seconds)),
        )
    except sqlite3.Error as err:
        raise OpenDVError(
            f"Failed to open SQLite file '{path.name}': {err}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        ) from err


def open_duckdb_or_tabular(
    kind: str,
    path: Path,
) -> tuple[duckdb.DuckDBPyConnection, str | None]:
    """Open a DuckDB file read-only or mount a Parquet/CSV view in :memory: DuckDB."""
    if kind == "duckdb":
        try:
            conn = duckdb.connect(
                str(path),
                read_only=True,
                config={"enable_external_access": False},
            )
            return conn, None
        except duckdb.Error as err:
            raise OpenDVError(
                f"Failed to open DuckDB file '{path.name}': {err}",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            ) from err

    conn = duckdb.connect(":memory:")
    try:
        stem = re.sub(r"[^A-Za-z0-9_]", "_", path.stem) or "table"
        if stem[0].isdigit():
            stem = f"t_{stem}"
        if kind == "parquet":
            conn.read_parquet(str(path)).create_view(stem)
        else:
            conn.read_csv(str(path), sample_size=-1).create_view(stem)
        return conn, stem
    except duckdb.Error as err:
        conn.close()
        raise OpenDVError(
            f"Failed to read {kind} file '{path.name}': {err}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        ) from err


def extract_local_target_key_values_for_source(
    kind: SourceKind,
    uri_or_path: str,
    table_key_specs: Mapping[str, Sequence[Sequence[str]]],
    *,
    max_keys: int = 10_000,
    query_timeout_seconds: float = 30.0,
) -> dict[str, dict[str, tuple[list[tuple[Any, ...]], bool]]]:
    """Extract bounded distinct non-null single/composite key tuples for local sources."""
    if kind not in ("sqlite", "duckdb", "parquet", "csv"):
        raise OpenDVError(
            f"extract_local_target_key_values only supports local tabular kinds, got '{kind}'",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if max_keys < 1:
        raise OpenDVError(
            f"max_keys must be >= 1, got {max_keys}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if not table_key_specs:
        return {}

    path = ensure_existing_file(uri_or_path)
    out: dict[str, dict[str, tuple[list[tuple[Any, ...]], bool]]] = {}

    if kind == "sqlite":
        conn = open_sqlite_ro(path, timeout_seconds=query_timeout_seconds)
        try:
            cur = conn.cursor()
            for tbl_name, key_groups in table_key_specs.items():
                q_tbl = quote_ident(tbl_name)
                tbl_res: dict[str, tuple[list[tuple[Any, ...]], bool]] = {}
                for cols in key_groups:
                    col_list = [str(c) for c in cols if c]
                    if not col_list:
                        continue
                    q_cols = [quote_ident(c) for c in col_list]
                    where_pred = " AND ".join(f"{qc} IS NOT NULL" for qc in q_cols)
                    sql = (
                        f"SELECT DISTINCT {', '.join(q_cols)} FROM {q_tbl} "
                        f"WHERE {where_pred} LIMIT ?"
                    )
                    cur.execute(sql, (max_keys + 1,))
                    fetched = [tuple(r) for r in cur.fetchall()]
                    was_capped = len(fetched) > max_keys
                    tbl_res[",".join(col_list)] = (fetched[:max_keys], was_capped)
                out[tbl_name] = tbl_res
            return out
        except sqlite3.Error as err:
            raise OpenDVError(
                f"Failed to read target keys from SQLite '{path.name}': {err}",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            ) from err
        finally:
            conn.close()

    dconn, _ = open_duckdb_or_tabular(kind, path)
    try:
        for tbl_name, key_groups in table_key_specs.items():
            q_tbl = quote_ident(tbl_name)
            tbl_res = {}
            for cols in key_groups:
                col_list = [str(c) for c in cols if c]
                if not col_list:
                    continue
                q_cols = [quote_ident(c) for c in col_list]
                where_pred = " AND ".join(f"{qc} IS NOT NULL" for qc in q_cols)
                sql = (
                    f"SELECT DISTINCT {', '.join(q_cols)} FROM {q_tbl} "
                    f"WHERE {where_pred} LIMIT ?"
                )
                fetched = [tuple(r) for r in dconn.execute(sql, [max_keys + 1]).fetchall()]
                was_capped = len(fetched) > max_keys
                tbl_res[",".join(col_list)] = (fetched[:max_keys], was_capped)
            out[tbl_name] = tbl_res
        return out
    except duckdb.Error as err:
        raise OpenDVError(
            f"Failed to read target keys from {kind} '{path.name}': {err}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        ) from err
    finally:
        dconn.close()


def extract_local_target_key_values(
    kind: SourceKind,
    uri_or_path: str,
    table_name: str,
    key_col_groups: Sequence[Sequence[str]],
    *,
    max_keys: int = 10_000,
    query_timeout_seconds: float = 30.0,
) -> dict[str, tuple[list[tuple[Any, ...]], bool]]:
    """Extract bounded distinct non-null key tuples for one local table."""
    res = extract_local_target_key_values_for_source(
        kind,
        uri_or_path,
        {table_name: key_col_groups},
        max_keys=max_keys,
        query_timeout_seconds=query_timeout_seconds,
    )
    return res.get(table_name, {})


__all__ = [
    "ensure_existing_file",
    "extract_local_target_key_values",
    "extract_local_target_key_values_for_source",
    "open_duckdb_or_tabular",
    "open_sqlite_ro",
    "quote_ident",
]

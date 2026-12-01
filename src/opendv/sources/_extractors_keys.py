"""Local read-only DB openers and bounded distinct target-key extraction."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import duckdb

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.sources import SourceKind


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

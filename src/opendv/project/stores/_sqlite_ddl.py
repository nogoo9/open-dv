"""SQLite schema checks, ?mode=ro URI recovery, and ephemeral connection helpers."""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from opendv.models._security_guards import (
    _is_reparse_or_symlink,
    reject_symlinks_on_path_and_ancestors,
)
from opendv.models.errors import LEGACY_SQLITE_SCHEMA_RESET_REQUIRED, ErrorCode, OpenDVError
from opendv.project._os.locks import locked_file_access
from opendv.project._os.proc_fs import check_wal_filesystem_safe
from opendv.project.stores._sqlite_schema_ddl import (
    _PRE_SEAL_BRIEF_V5_DDL,
    _SHARD_CACHE_V6_DDL,
    PROJECT_DDL,
    RUNTIME_DDL,
    RUNTIME_USER_VERSION,
    USER_VERSION,
)

_BUSY_TIMEOUT_MS: Final[int] = 5000
_SQLITE_BUSY_CODES: Final[frozenset[int]] = frozenset({5, 6})
_SQLITE_CORRUPT_CODES: Final[frozenset[int]] = frozenset({11, 24, 26})
_SQLITE_WAL_RECOVER_CODES: Final[frozenset[int]] = frozenset({8, 10, 14})


def utc_now() -> datetime:
    """Return current UTC datetime."""
    return datetime.now(tz=UTC)


def utc_now_iso() -> str:
    """Return current UTC ISO-8601 timestamp."""
    return utc_now().isoformat()


def sqlite_primary_code(exc: sqlite3.Error) -> int:
    """Extract the low 8-bit SQLite primary error code."""
    raw = getattr(exc, "sqlite_errorcode", None)
    return (int(raw) & 0xFF) if raw is not None else 0


def is_busy_sqlite_error(exc: sqlite3.Error) -> bool:
    """Return True if exc reflects SQLITE_BUSY or SQLITE_LOCKED contention."""
    if sqlite_primary_code(exc) in _SQLITE_BUSY_CODES:
        return True
    msg = str(exc).lower()
    return "database is locked" in msg or "database table is locked" in msg or "busy" in msg


def is_corrupt_sqlite_error(exc: sqlite3.Error) -> bool:
    """Return True if exc reflects SQLite corruption or non-database bytes."""
    if sqlite_primary_code(exc) in _SQLITE_CORRUPT_CODES:
        return True
    msg = str(exc).lower()
    return any(tok in msg for tok in ("malformed", "not a database", "corrupt"))


def is_wal_recovery_error(exc: sqlite3.Error) -> bool:
    """Return True when a ?mode=ro error is eligible for locked WAL checkpoint recovery."""
    if is_corrupt_sqlite_error(exc) or is_busy_sqlite_error(exc):
        return False
    return sqlite_primary_code(exc) in _SQLITE_WAL_RECOVER_CODES


def map_sqlite_error(
    exc: sqlite3.Error,
    db_name: str,
    *,
    project_id: str | None = None,
) -> OpenDVError:
    """Map SQLite exceptions deterministically to OpenDVError."""
    if is_busy_sqlite_error(exc):
        ctx: dict[str, str | int | bool | None] = {"reason": "sqlite_busy"}
        if project_id is not None:
            ctx["project_id"] = project_id
        return OpenDVError(
            f"SQLite busy on '{db_name}': {exc}",
            error_code=ErrorCode.PROJECT_JOB_ACTIVE,
            context=ctx,
        )
    if is_corrupt_sqlite_error(exc):
        ctx_c: dict[str, str | int | bool | None] = {"reason": "SQLITE_CORRUPT"}
        if project_id is not None:
            ctx_c["project_id"] = project_id
        return OpenDVError(
            f"Corrupt SQLite database '{db_name}': {exc}",
            error_code=ErrorCode.INTERNAL_SERVER_ERROR,
            context=ctx_c,
        )
    return OpenDVError(
        f"SQLite error on '{db_name}': {exc}",
        error_code=ErrorCode.INTERNAL_SERVER_ERROR,
    )


def build_ro_uri(db_path: Path) -> str:
    """Construct a SQLite ?mode=ro file URI using Path.as_uri() without urllib."""
    return Path(os.path.abspath(os.fspath(db_path))).as_uri() + "?mode=ro"


def check_db_symlinks(db_path: Path, stop_roots: Sequence[Path]) -> None:
    """Reject symlinks/reparse points on db_path and existing -wal/-shm sidecars."""
    reject_symlinks_on_path_and_ancestors(db_path, stop_roots=stop_roots)
    for ext in ("-wal", "-shm"):
        sidecar = Path(f"{db_path}{ext}")
        if _is_reparse_or_symlink(sidecar) or sidecar.exists():
            reject_symlinks_on_path_and_ancestors(sidecar, stop_roots=stop_roots)


def open_sqlite_conn(
    db_path: Path,
    *,
    read_only: bool,
    ensure_wal: bool = False,
) -> sqlite3.Connection:
    """Open one ephemeral SQLite connection with busy_timeout and foreign_keys enabled."""
    target = build_ro_uri(db_path) if read_only else os.fspath(db_path)
    conn = sqlite3.connect(
        target,
        uri=read_only,
        timeout=5.0,
        isolation_level=None,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA foreign_keys = ON")
        if ensure_wal and not read_only:
            mode_row = conn.execute("PRAGMA journal_mode").fetchone()
            if mode_row is None or str(mode_row[0]).lower() != "wal":
                conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
    except sqlite3.Error:
        conn.close()
        raise
    return conn


def _rebuild_run_state_records_v4(conn: sqlite3.Connection) -> None:
    """Rebuild run_state_records with v4 CHECK constraint supporting document_scan_pool."""
    conn.execute("DROP TABLE IF EXISTS run_state_records_v4")
    conn.execute(
        """
        CREATE TABLE run_state_records_v4 (
            project_id TEXT NOT NULL,
            run_id TEXT NOT NULL,
            record_kind TEXT NOT NULL CHECK (
                record_kind IN (
                    'run_state',
                    'run_checkpoint',
                    'attempt_snapshot',
                    'cegar_result',
                    'document_scan_pool'
                )
            ),
            seq INTEGER NOT NULL DEFAULT 0,
            attempt_id TEXT,
            payload_json TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (project_id, run_id, record_kind, seq)
        )
        """
    )
    conn.execute(
        """
        INSERT INTO run_state_records_v4 (
            project_id, run_id, record_kind, seq, attempt_id, payload_json, updated_at
        )
        SELECT project_id, run_id, record_kind, seq, attempt_id, payload_json, updated_at
        FROM run_state_records
        """
    )
    conn.execute("DROP TABLE run_state_records")
    conn.execute("ALTER TABLE run_state_records_v4 RENAME TO run_state_records")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_run_state_proj_kind "
        "ON run_state_records(project_id, record_kind, updated_at)"
    )


def assert_project_merkle_schema(conn: sqlite3.Connection, db_name: str) -> None:
    """Fail closed on pre-Phase-1A USER_VERSION=1 project DBs missing Merkle tables."""
    ver = conn.execute("PRAGMA user_version").fetchone()
    if ver is None or int(ver[0]) != USER_VERSION:
        return
    tbls = {
        str(r[0])
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name IN ('projects','artifacts','entity_blobs','entity_lookup')"
        )
    }
    if tbls and not ({"entity_blobs", "entity_lookup"} <= tbls):
        raise OpenDVError(
            f"Legacy project DB '{db_name}' (user_version=1) is missing Merkle tables "
            "('entity_blobs'/'entity_lookup'); reset the workspace to re-initialize.",
            error_code=ErrorCode.INTERNAL_SERVER_ERROR,
            context={"reason": LEGACY_SQLITE_SCHEMA_RESET_REQUIRED},
        )


def ensure_wal_schema(conn: sqlite3.Connection, ddl: tuple[str, ...], db_name: str) -> None:
    """Initialize empty DBs, chain runtime v1..v5 -> v6, and verify user_version."""
    target_version = RUNTIME_USER_VERSION if ddl is RUNTIME_DDL else USER_VERSION
    ver_row = conn.execute("PRAGMA user_version").fetchone()
    version = int(ver_row[0]) if ver_row is not None else 0
    if version == 0:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").fetchone():
            raise OpenDVError(
                f"Incompatible schema in '{db_name}': user_version=0 on non-empty DB.",
                error_code=ErrorCode.INTERNAL_SERVER_ERROR,
            )
        for stmt in ddl:
            conn.execute(stmt)
        conn.execute(f"PRAGMA user_version = {target_version}")
        return
    if ddl is RUNTIME_DDL and 1 <= version < RUNTIME_USER_VERSION:
        if version < 4:
            for stmt in ddl:
                conn.execute(stmt)
            _rebuild_run_state_records_v4(conn)
            version = 4
        if version < 5:
            for stmt in _PRE_SEAL_BRIEF_V5_DDL:
                conn.execute(stmt)
        if version < 6:
            for stmt in _SHARD_CACHE_V6_DDL:
                conn.execute(stmt)
        conn.execute(f"PRAGMA user_version = {RUNTIME_USER_VERSION}")
        return
    if version != target_version:
        raise OpenDVError(
            f"Unsupported schema user_version={version} in '{db_name}'.",
            error_code=ErrorCode.INTERNAL_SERVER_ERROR,
        )
    if ddl is PROJECT_DDL:
        assert_project_merkle_schema(conn, db_name)


def recover_wal_readonly(
    db_path: Path,
    *,
    stop_roots: Sequence[Path],
    recovery_lock_path: Path,
    project_id: str | None = None,
) -> None:
    """Checkpoint an unrecovered WAL file briefly under an OS lock before retrying ?mode=ro."""
    check_wal_filesystem_safe(db_path.parent)
    with locked_file_access(recovery_lock_path, owner_only=True, stop_roots=stop_roots):
        check_db_symlinks(db_path, stop_roots)
        conn: sqlite3.Connection | None = None
        try:
            conn = open_sqlite_conn(db_path, read_only=False, ensure_wal=False)
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error as exc:
            raise map_sqlite_error(exc, db_path.name, project_id=project_id) from exc
        except OSError as exc:
            raise OpenDVError(
                f"WAL recovery failed for '{db_path.name}': {exc}",
                error_code=ErrorCode.INTERNAL_SERVER_ERROR,
            ) from exc
        finally:
            if conn is not None:
                conn.close()


def run_ro_query[T](
    db_path: Path,
    fn: Callable[[sqlite3.Connection], T],
    *,
    stop_roots: Sequence[Path],
    recovery_lock_path: Path,
    project_id: str | None = None,
) -> T:
    """Run fn on an ephemeral ?mode=ro connection with locked WAL recovery fallback."""
    check_db_symlinks(db_path, stop_roots)
    for attempt in range(2):
        conn: sqlite3.Connection | None = None
        try:
            conn = open_sqlite_conn(db_path, read_only=True, ensure_wal=False)
            assert_project_merkle_schema(conn, db_path.name)
            return fn(conn)
        except sqlite3.Error as exc:
            if attempt == 0 and is_wal_recovery_error(exc):
                if conn is not None:
                    conn.close()
                    conn = None
                recover_wal_readonly(
                    db_path,
                    stop_roots=stop_roots,
                    recovery_lock_path=recovery_lock_path,
                    project_id=project_id,
                )
                continue
            raise map_sqlite_error(exc, db_path.name, project_id=project_id) from exc
        finally:
            if conn is not None:
                conn.close()
    raise OpenDVError(
        f"Unreachable WAL recovery retry exhaustion on '{db_path.name}'.",
        error_code=ErrorCode.INTERNAL_SERVER_ERROR,
    )


@contextmanager
def rw_transaction(
    db_path: Path,
    *,
    stop_roots: Sequence[Path],
    init_ddl: tuple[str, ...] | None = None,
    project_id: str | None = None,
) -> Iterator[sqlite3.Connection]:
    """Open an ephemeral RW connection, enter BEGIN IMMEDIATE, and close unconditionally."""
    check_wal_filesystem_safe(db_path.parent)
    if init_ddl is not None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
    check_db_symlinks(db_path, stop_roots)

    conn: sqlite3.Connection | None = None
    try:
        conn = open_sqlite_conn(db_path, read_only=False, ensure_wal=(init_ddl is not None))
        conn.execute("BEGIN IMMEDIATE")
        if init_ddl is not None:
            ensure_wal_schema(conn, init_ddl, db_path.name)
        else:
            assert_project_merkle_schema(conn, db_path.name)
        yield conn
        conn.execute("COMMIT")
    except OpenDVError:
        if conn is not None and conn.in_transaction:
            with suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
        raise
    except sqlite3.Error as exc:
        if conn is not None and conn.in_transaction:
            with suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
        raise map_sqlite_error(exc, db_path.name, project_id=project_id) from exc
    finally:
        if conn is not None:
            conn.close()


__all__ = [
    "PROJECT_DDL",
    "RUNTIME_DDL",
    "RUNTIME_USER_VERSION",
    "USER_VERSION",
    "assert_project_merkle_schema",
    "build_ro_uri",
    "check_db_symlinks",
    "ensure_wal_schema",
    "is_busy_sqlite_error",
    "is_corrupt_sqlite_error",
    "is_wal_recovery_error",
    "map_sqlite_error",
    "open_sqlite_conn",
    "recover_wal_readonly",
    "run_ro_query",
    "rw_transaction",
    "sqlite_primary_code",
    "utc_now",
    "utc_now_iso",
]

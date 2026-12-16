"""SQLite schemas, ?mode=ro URI recovery, and ephemeral connection helpers."""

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
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.project._os.locks import locked_file_access
from opendv.project._os.proc_fs import check_wal_filesystem_safe

USER_VERSION: Final[int] = 1
RUNTIME_USER_VERSION: Final[int] = 5
_BUSY_TIMEOUT_MS: Final[int] = 5000

_SQLITE_BUSY_CODES: Final[frozenset[int]] = frozenset({5, 6})
_SQLITE_CORRUPT_CODES: Final[frozenset[int]] = frozenset({11, 24, 26})
_SQLITE_WAL_RECOVER_CODES: Final[frozenset[int]] = frozenset({8, 10, 14})

PROJECT_DDL: Final[tuple[str, ...]] = (
    """
    CREATE TABLE IF NOT EXISTS projects (
        project_id TEXT PRIMARY KEY,
        domain_namespace TEXT NOT NULL,
        open_wave_id TEXT,
        latest_sealed_wave_id TEXT,
        active_ontology_rev_id TEXT,
        active_vault_ir_rev_id TEXT,
        settings_snapshot_json TEXT NOT NULL,
        lease_fence_epoch INTEGER NOT NULL DEFAULT 0,
        deleting_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS waves (
        wave_id TEXT PRIMARY KEY,
        wave_number INTEGER NOT NULL UNIQUE,
        status TEXT NOT NULL CHECK (status IN ('OPEN', 'SEALED')),
        certification_status TEXT CHECK (
            certification_status IN ('CERTIFIED_FAST', 'CERTIFIED')
            OR certification_status IS NULL
        ),
        ontology_rev_id TEXT,
        active_vault_ir_rev_id TEXT,
        evolution_lock_rev_id TEXT,
        frozen_consent_json TEXT,
        sealed_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_waves_single_open "
    "ON waves(status) WHERE status = 'OPEN'",
    """
    CREATE TABLE IF NOT EXISTS artifacts (
        seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
        revision_id TEXT NOT NULL UNIQUE,
        kind TEXT NOT NULL,
        artifact_key TEXT NOT NULL,
        wave_id TEXT REFERENCES waves(wave_id) ON DELETE SET NULL,
        run_id TEXT,
        parent_rev_id TEXT,
        content_sha256 TEXT NOT NULL,
        payload_json TEXT,
        input_provenance_json TEXT,
        attachment_ref TEXT,
        metadata_json TEXT NOT NULL,
        is_active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_artifacts_active_key
    ON artifacts(kind, artifact_key) WHERE is_active = 1
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_artifacts_kind_wave_seq
    ON artifacts(kind, wave_id, seq_id)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_artifacts_run_seq
    ON artifacts(run_id, seq_id) WHERE run_id IS NOT NULL
    """,
    """
    CREATE TABLE IF NOT EXISTS wave_pinned_revisions (
        wave_id TEXT NOT NULL REFERENCES waves(wave_id) ON DELETE CASCADE,
        revision_id TEXT NOT NULL REFERENCES artifacts(revision_id),
        role TEXT NOT NULL,
        source_id TEXT,
        PRIMARY KEY (wave_id, revision_id, role)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_wave_pins_revision
    ON wave_pinned_revisions(revision_id)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_wave_pins_source
    ON wave_pinned_revisions(source_id, wave_id) WHERE source_id IS NOT NULL
    """,
    """
    CREATE TABLE IF NOT EXISTS sources (
        source_id TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        uri_or_filename TEXT NOT NULL,
        binary_sha256 TEXT,
        connector_config_json TEXT NOT NULL,
        status TEXT NOT NULL,
        table_count INTEGER NOT NULL DEFAULT 0,
        page_count INTEGER NOT NULL DEFAULT 0,
        active_profile_rev_id TEXT,
        active_doc_map_rev_id TEXT,
        tables_index_json TEXT NOT NULL,
        approved_scan_pages_json TEXT NOT NULL DEFAULT '[]',
        attached_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_sources_status ON sources(status)",
)

_PRE_SEAL_BRIEF_V5_DDL: Final[tuple[str, ...]] = (
    """
    CREATE TABLE IF NOT EXISTS pre_seal_brief_cache (
        project_id TEXT NOT NULL,
        cache_key TEXT NOT NULL,
        wave_id TEXT NOT NULL,
        vault_ir_sha256 TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (project_id, cache_key)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_pre_seal_brief_proj_lru
    ON pre_seal_brief_cache(project_id, updated_at)
    """,
)

RUNTIME_DDL: Final[tuple[str, ...]] = (
    """
    CREATE TABLE IF NOT EXISTS leases (
        lease_key TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        lease_kind TEXT NOT NULL CHECK (
            lease_kind IN ('active_job_lease', 'duckdb_write', 'duckdb_export_read')
        ),
        target_id TEXT,
        holder_run_id TEXT NOT NULL,
        holder_pid INTEGER NOT NULL,
        process_start_ts INTEGER NOT NULL,
        host_id TEXT NOT NULL,
        lease_epoch INTEGER NOT NULL DEFAULT 0,
        harness_provider TEXT,
        step TEXT,
        heartbeat_at TEXT NOT NULL,
        expires_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_leases_project ON leases(project_id, lease_kind)",
    """
    CREATE TABLE IF NOT EXISTS control_signals (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id TEXT NOT NULL,
        run_id TEXT NOT NULL,
        signal_id TEXT NOT NULL UNIQUE,
        payload_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_ctrl_proj_run_seq ON control_signals(project_id, run_id, seq)",
    """
    CREATE TABLE IF NOT EXISTS run_events (
        project_id TEXT NOT NULL,
        run_id TEXT NOT NULL,
        seq INTEGER NOT NULL,
        ts TEXT NOT NULL,
        event_type TEXT NOT NULL,
        step TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        PRIMARY KEY (project_id, run_id, seq)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS run_state_records (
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
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_run_state_proj_kind
    ON run_state_records(project_id, record_kind, updated_at)
    """,
    """
    CREATE TABLE IF NOT EXISTS sample_proof_cache (
        project_id TEXT NOT NULL,
        cache_key TEXT NOT NULL,
        wave_id TEXT NOT NULL,
        vault_ir_sha256 TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (project_id, cache_key)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS wave_verify_receipts (
        project_id TEXT NOT NULL,
        wave_id TEXT NOT NULL,
        ir_sha256 TEXT NOT NULL,
        report_json TEXT NOT NULL,
        verified_at TEXT NOT NULL,
        PRIMARY KEY (project_id, wave_id, ir_sha256)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS run_draft_previews (
        project_id TEXT NOT NULL,
        run_id TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (project_id, run_id)
    )
    """,
    *_PRE_SEAL_BRIEF_V5_DDL,
)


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


def ensure_wal_schema(conn: sqlite3.Connection, ddl: tuple[str, ...], db_name: str) -> None:
    """Initialize DDL on empty DBs, upgrade runtime v1..v4 -> v5, and verify user_version."""
    target_version = RUNTIME_USER_VERSION if ddl is RUNTIME_DDL else USER_VERSION
    ver_row = conn.execute("PRAGMA user_version").fetchone()
    version = int(ver_row[0]) if ver_row is not None else 0
    if version == 0:
        has_tables = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' LIMIT 1"
        ).fetchone()
        if has_tables is not None:
            raise OpenDVError(
                f"Incompatible schema in '{db_name}': user_version=0 on non-empty DB.",
                error_code=ErrorCode.INTERNAL_SERVER_ERROR,
            )
        for stmt in ddl:
            conn.execute(stmt)
        conn.execute(f"PRAGMA user_version = {target_version}")
        return
    if ddl is RUNTIME_DDL and version in (1, 2, 3):
        for stmt in ddl:
            conn.execute(stmt)
        _rebuild_run_state_records_v4(conn)
        conn.execute(f"PRAGMA user_version = {RUNTIME_USER_VERSION}")
        return
    if ddl is RUNTIME_DDL and version == 4:
        for stmt in _PRE_SEAL_BRIEF_V5_DDL:
            conn.execute(stmt)
        conn.execute(f"PRAGMA user_version = {RUNTIME_USER_VERSION}")
        return
    if version != target_version:
        raise OpenDVError(
            f"Unsupported schema user_version={version} in '{db_name}'.",
            error_code=ErrorCode.INTERNAL_SERVER_ERROR,
        )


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

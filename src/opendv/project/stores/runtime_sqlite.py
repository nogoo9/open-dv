"""Volatile workspace runtime SQLite store implementing `RuntimeCoordinationStore`."""

from __future__ import annotations

import os
import shutil
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from opendv.models._security_guards import (
    _is_reparse_or_symlink,
    build_stop_roots,
    reject_symlinks_on_path_and_ancestors,
    validate_containment,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import ControlSignalRecord, RunEventLogPage, RunStreamEvent
from opendv.models.project import validate_project_id
from opendv.models.project_spi import LeaseKind, LeaseRecord, RunRecordKind, RunStateRecord
from opendv.project._os.acl import replace_with_retry
from opendv.project.stores._runtime_queries import (
    append_run_event_tx,
    check_duckdb_lease_conflicts,
    get_draft_preview_query,
    is_lease_row_live,
    lease_conflict_error,
    list_run_states_query,
    row_to_lease,
    row_to_run_state,
    tail_run_events_query,
    upsert_draft_preview_tx,
)
from opendv.project.stores._sqlite_ddl import (
    RUNTIME_DDL,
    run_ro_query,
    rw_transaction,
    utc_now,
    utc_now_iso,
)


class SqliteRuntimeStore:
    """Volatile workspace SQLite adapter at `.opendv/.runtime/runtime.sqlite`."""

    def __init__(self, opendv_home: Path | str, *, host_id: str | None = None) -> None:
        self.opendv_home: Path = Path(opendv_home)
        self.runtime_dir: Path = self.opendv_home / ".runtime"
        self.projects_runtime_dir: Path = self.runtime_dir / "projects"
        self.db_path: Path = self.runtime_dir / "runtime.sqlite"
        self.locks_dir: Path = self.opendv_home / ".locks"
        self.recovery_lock_path: Path = self.locks_dir / "_runtime.lock"
        self.stop_roots: tuple[Path, ...] = build_stop_roots([self.opendv_home])
        self.host_id: str = (
            host_id
            or os.environ.get("COMPUTERNAME")
            or os.environ.get("HOSTNAME")
            or "local-host"
        )

    def _validate_pid(self, project_id: str) -> str:
        try:
            return validate_project_id(project_id)
        except ValueError as exc:
            raise OpenDVError(str(exc), error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT) from exc

    def claim_lease(
        self,
        project_id: str,
        *,
        lease_key: str,
        lease_kind: LeaseKind,
        target_id: str | None,
        holder_run_id: str,
        holder_pid: int,
        process_start_ts: int,
        host_id: str,
        ttl_seconds: int,
        harness_provider: str | None = None,
        step: str | None = None,
        lease_epoch: int = 0,
    ) -> LeaseRecord:
        pid = self._validate_pid(project_id)
        if ttl_seconds < 1:
            raise OpenDVError(
                f"ttl_seconds must be >= 1, got {ttl_seconds}.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        now = utc_now()
        now_iso = now.isoformat()
        expires_iso = (now + timedelta(seconds=ttl_seconds)).isoformat()

        with rw_transaction(
            self.db_path, stop_roots=self.stop_roots, init_ddl=RUNTIME_DDL, project_id=pid
        ) as conn:
            existing = conn.execute(
                "SELECT * FROM leases WHERE lease_key = ?", (lease_key,)
            ).fetchone()
            if (
                existing is not None
                and str(existing["holder_run_id"]) != holder_run_id
                and is_lease_row_live(existing, now, self.host_id)
            ):
                raise lease_conflict_error(
                    f"Lease '{lease_key}' is currently active for '{existing['holder_run_id']}'.",
                    existing,
                    reason="lease_active",
                )
            check_duckdb_lease_conflicts(
                conn,
                project_id=pid,
                lease_key=lease_key,
                lease_kind=lease_kind,
                target_id=target_id,
                holder_run_id=holder_run_id,
                now=now,
                local_host_id=self.host_id,
            )
            conn.execute(
                """
                INSERT INTO leases (
                    lease_key, project_id, lease_kind, target_id, holder_run_id,
                    holder_pid, process_start_ts, host_id, lease_epoch,
                    harness_provider, step, heartbeat_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(lease_key) DO UPDATE SET
                    project_id = excluded.project_id,
                    lease_kind = excluded.lease_kind,
                    target_id = excluded.target_id,
                    holder_run_id = excluded.holder_run_id,
                    holder_pid = excluded.holder_pid,
                    process_start_ts = excluded.process_start_ts,
                    host_id = excluded.host_id,
                    lease_epoch = excluded.lease_epoch,
                    harness_provider = excluded.harness_provider,
                    step = excluded.step,
                    heartbeat_at = excluded.heartbeat_at,
                    expires_at = excluded.expires_at
                """,
                (
                    lease_key,
                    pid,
                    lease_kind,
                    target_id,
                    holder_run_id,
                    holder_pid,
                    process_start_ts,
                    host_id,
                    lease_epoch,
                    harness_provider,
                    step,
                    now_iso,
                    expires_iso,
                ),
            )
            saved = conn.execute(
                "SELECT * FROM leases WHERE lease_key = ?", (lease_key,)
            ).fetchone()
            assert saved is not None
            return row_to_lease(saved)

    def renew_lease(
        self,
        project_id: str,
        *,
        lease_key: str,
        holder_run_id: str,
        ttl_seconds: int,
    ) -> LeaseRecord:
        pid = self._validate_pid(project_id)
        if ttl_seconds < 1:
            raise OpenDVError(
                f"ttl_seconds must be >= 1, got {ttl_seconds}.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        now = utc_now()
        now_iso = now.isoformat()
        expires_iso = (now + timedelta(seconds=ttl_seconds)).isoformat()

        with rw_transaction(
            self.db_path, stop_roots=self.stop_roots, init_ddl=RUNTIME_DDL, project_id=pid
        ) as conn:
            row = conn.execute(
                "SELECT * FROM leases WHERE lease_key = ? AND project_id = ?",
                (lease_key, pid),
            ).fetchone()
            if row is None:
                raise OpenDVError(
                    f"Lease '{lease_key}' does not exist for project '{pid}'.",
                    error_code=ErrorCode.PROJECT_JOB_ACTIVE,
                    context={"lease_key": lease_key, "reason": "lease_missing_or_expired"},
                )
            try:
                exp_dt = datetime.fromisoformat(str(row["expires_at"]))
                if exp_dt.tzinfo is None:
                    exp_dt = exp_dt.replace(tzinfo=UTC)
            except ValueError:
                exp_dt = now - timedelta(seconds=1)
            if now >= exp_dt:
                raise lease_conflict_error(
                    f"Lease '{lease_key}' has expired.",
                    row,
                    reason="lease_missing_or_expired",
                )
            if str(row["holder_run_id"]) != holder_run_id:
                raise lease_conflict_error(
                    f"Lease '{lease_key}' is held by '{row['holder_run_id']}', "
                    f"not '{holder_run_id}'.",
                    row,
                    reason="holder_mismatch",
                )
            conn.execute(
                "UPDATE leases SET heartbeat_at = ?, expires_at = ? "
                "WHERE lease_key = ? AND project_id = ?",
                (now_iso, expires_iso, lease_key, pid),
            )
            updated = conn.execute(
                "SELECT * FROM leases WHERE lease_key = ?", (lease_key,)
            ).fetchone()
            assert updated is not None
            return row_to_lease(updated)

    def release_lease(
        self,
        project_id: str,
        *,
        lease_key: str,
        holder_run_id: str | None = None,
    ) -> None:
        pid = self._validate_pid(project_id)
        if not self.db_path.is_file():
            return
        with rw_transaction(self.db_path, stop_roots=self.stop_roots, project_id=pid) as conn:
            if holder_run_id is None:
                conn.execute(
                    "DELETE FROM leases WHERE lease_key = ? AND project_id = ?",
                    (lease_key, pid),
                )
            else:
                conn.execute(
                    "DELETE FROM leases "
                    "WHERE lease_key = ? AND project_id = ? AND holder_run_id = ?",
                    (lease_key, pid, holder_run_id),
                )

    def list_active_leases(self, *, project_id: str | None = None) -> list[LeaseRecord]:
        if project_id is not None:
            project_id = self._validate_pid(project_id)
        if not self.db_path.is_file():
            return []
        now = utc_now()

        def _query(conn: sqlite3.Connection) -> list[LeaseRecord]:
            if project_id is not None:
                rows = conn.execute(
                    "SELECT * FROM leases WHERE project_id = ? ORDER BY lease_key ASC",
                    (project_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM leases ORDER BY lease_key ASC").fetchall()
            return [row_to_lease(r) for r in rows if is_lease_row_live(r, now, self.host_id)]

        return run_ro_query(
            self.db_path,
            _query,
            stop_roots=self.stop_roots,
            recovery_lock_path=self.recovery_lock_path,
            project_id=project_id,
        )

    def get_lease(self, lease_key: str) -> LeaseRecord | None:
        if not self.db_path.is_file():
            return None
        return run_ro_query(
            self.db_path,
            lambda c: (
                row_to_lease(r)
                if (
                    r := c.execute(
                        "SELECT * FROM leases WHERE lease_key = ?", (lease_key,)
                    ).fetchone()
                )
                is not None
                else None
            ),
            stop_roots=self.stop_roots,
            recovery_lock_path=self.recovery_lock_path,
        )

    def append_control_signal(self, project_id: str, signal: ControlSignalRecord) -> int:
        pid = self._validate_pid(project_id)
        now_iso = utc_now_iso()
        with rw_transaction(
            self.db_path, stop_roots=self.stop_roots, init_ddl=RUNTIME_DDL, project_id=pid
        ) as conn:
            try:
                cur = conn.execute(
                    """
                    INSERT INTO control_signals (
                        project_id, run_id, signal_id, payload_json, created_at
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (pid, signal.run_id, signal.signal_id, signal.model_dump_json(), now_iso),
                )
            except sqlite3.IntegrityError as exc:
                raise OpenDVError(
                    f"Duplicate control signal_id '{signal.signal_id}': {exc}",
                    error_code=ErrorCode.REVISION_CONFLICT,
                ) from exc
            return int(cur.lastrowid or 0)

    def poll_control_signals(
        self,
        project_id: str,
        run_id: str,
        *,
        after_seq: int = 0,
    ) -> list[ControlSignalRecord]:
        pid = self._validate_pid(project_id)
        if not self.db_path.is_file():
            return []
        return run_ro_query(
            self.db_path,
            lambda c: [
                ControlSignalRecord.model_validate_json(str(r["payload_json"]))
                for r in c.execute(
                    "SELECT payload_json FROM control_signals "
                    "WHERE project_id = ? AND run_id = ? AND seq > ? ORDER BY seq ASC",
                    (pid, run_id, after_seq),
                ).fetchall()
            ],
            stop_roots=self.stop_roots,
            recovery_lock_path=self.recovery_lock_path,
            project_id=pid,
        )

    def append_run_event(self, project_id: str, event: RunStreamEvent) -> int:
        pid = self._validate_pid(project_id)
        with rw_transaction(
            self.db_path, stop_roots=self.stop_roots, init_ddl=RUNTIME_DDL, project_id=pid
        ) as conn:
            return append_run_event_tx(conn, pid, event)

    def tail_run_events(
        self,
        project_id: str,
        run_id: str,
        *,
        since_seq: int = 0,
        limit: int | None = None,
    ) -> RunEventLogPage:
        pid = self._validate_pid(project_id)
        if limit is not None and limit < 1:
            raise OpenDVError(
                f"limit must be >= 1, got {limit}.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        if not self.db_path.is_file():
            return RunEventLogPage(events=[], next_since_seq=None)
        return run_ro_query(
            self.db_path,
            lambda c: tail_run_events_query(c, pid, run_id, since_seq=since_seq, limit=limit),
            stop_roots=self.stop_roots,
            recovery_lock_path=self.recovery_lock_path,
            project_id=pid,
        )

    def upsert_run_state(self, record: RunStateRecord) -> None:
        pid = self._validate_pid(record.project_id)
        with rw_transaction(
            self.db_path, stop_roots=self.stop_roots, init_ddl=RUNTIME_DDL, project_id=pid
        ) as conn:
            conn.execute(
                """
                INSERT INTO run_state_records (
                    project_id, run_id, record_kind, seq, attempt_id, payload_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(project_id, run_id, record_kind, seq) DO UPDATE SET
                    attempt_id = excluded.attempt_id,
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at
                """,
                (
                    pid,
                    record.run_id,
                    record.record_kind,
                    record.seq,
                    record.attempt_id,
                    record.payload_json,
                    record.updated_at,
                ),
            )

    def get_run_state(
        self,
        project_id: str,
        run_id: str,
        record_kind: RunRecordKind,
    ) -> RunStateRecord | None:
        pid = self._validate_pid(project_id)
        if not self.db_path.is_file():
            return None
        return run_ro_query(
            self.db_path,
            lambda c: (
                row_to_run_state(r)
                if (
                    r := c.execute(
                        "SELECT * FROM run_state_records "
                        "WHERE project_id = ? AND run_id = ? AND record_kind = ? "
                        "ORDER BY seq DESC LIMIT 1",
                        (pid, run_id, record_kind),
                    ).fetchone()
                )
                is not None
                else None
            ),
            stop_roots=self.stop_roots,
            recovery_lock_path=self.recovery_lock_path,
            project_id=pid,
        )

    def list_run_states(
        self,
        project_id: str,
        record_kind: RunRecordKind,
        *,
        run_id: str | None = None,
    ) -> list[RunStateRecord]:
        pid = self._validate_pid(project_id)
        if not self.db_path.is_file():
            return []
        return run_ro_query(
            self.db_path,
            lambda c: list_run_states_query(c, pid, record_kind, run_id=run_id),
            stop_roots=self.stop_roots,
            recovery_lock_path=self.recovery_lock_path,
            project_id=pid,
        )

    @staticmethod
    def _has_table(conn: sqlite3.Connection, table_name: str) -> bool:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table_name,),
        ).fetchone()
        return row is not None

    def get_sample_proof(self, project_id: str, cache_key: str) -> str | None:
        pid = self._validate_pid(project_id)
        if not self.db_path.is_file():
            return None

        def _query(conn: sqlite3.Connection) -> str | None:
            if not self._has_table(conn, "sample_proof_cache"):
                return None
            row = conn.execute(
                "SELECT payload_json FROM sample_proof_cache "
                "WHERE project_id = ? AND cache_key = ?",
                (pid, cache_key),
            ).fetchone()
            return str(row["payload_json"]) if row is not None else None

        return run_ro_query(
            self.db_path,
            _query,
            stop_roots=self.stop_roots,
            recovery_lock_path=self.recovery_lock_path,
            project_id=pid,
        )

    def upsert_sample_proof(
        self,
        project_id: str,
        *,
        cache_key: str,
        wave_id: str,
        vault_ir_sha256: str,
        payload_json: str,
    ) -> None:
        pid = self._validate_pid(project_id)
        with rw_transaction(
            self.db_path, stop_roots=self.stop_roots, init_ddl=RUNTIME_DDL, project_id=pid
        ) as conn:
            conn.execute(
                """
                INSERT INTO sample_proof_cache (
                    project_id, cache_key, wave_id, vault_ir_sha256, payload_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(project_id, cache_key) DO UPDATE SET
                    wave_id = excluded.wave_id,
                    vault_ir_sha256 = excluded.vault_ir_sha256,
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at
                """,
                (pid, cache_key, wave_id, vault_ir_sha256, payload_json, utc_now_iso()),
            )

    def get_verify_receipt(
        self, project_id: str, wave_id: str, ir_sha256: str
    ) -> str | None:
        pid = self._validate_pid(project_id)
        if not self.db_path.is_file():
            return None

        def _query(conn: sqlite3.Connection) -> str | None:
            if not self._has_table(conn, "wave_verify_receipts"):
                return None
            row = conn.execute(
                "SELECT report_json FROM wave_verify_receipts "
                "WHERE project_id = ? AND wave_id = ? AND ir_sha256 = ?",
                (pid, wave_id, ir_sha256),
            ).fetchone()
            return str(row["report_json"]) if row is not None else None

        return run_ro_query(
            self.db_path,
            _query,
            stop_roots=self.stop_roots,
            recovery_lock_path=self.recovery_lock_path,
            project_id=pid,
        )

    def upsert_verify_receipt(
        self,
        project_id: str,
        *,
        wave_id: str,
        ir_sha256: str,
        report_json: str,
    ) -> None:
        pid = self._validate_pid(project_id)
        with rw_transaction(
            self.db_path, stop_roots=self.stop_roots, init_ddl=RUNTIME_DDL, project_id=pid
        ) as conn:
            conn.execute(
                """
                INSERT INTO wave_verify_receipts (
                    project_id, wave_id, ir_sha256, report_json, verified_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(project_id, wave_id, ir_sha256) DO UPDATE SET
                    report_json = excluded.report_json,
                    verified_at = excluded.verified_at
                """,
                (pid, wave_id, ir_sha256, report_json, utc_now_iso()),
            )

    def get_draft_preview(self, project_id: str, run_id: str) -> str | None:
        pid = self._validate_pid(project_id)
        if not self.db_path.is_file():
            return None

        def _query(conn: sqlite3.Connection) -> str | None:
            if not self._has_table(conn, "run_draft_previews"):
                return None
            return get_draft_preview_query(conn, pid, run_id)

        return run_ro_query(
            self.db_path,
            _query,
            stop_roots=self.stop_roots,
            recovery_lock_path=self.recovery_lock_path,
            project_id=pid,
        )

    def upsert_draft_preview(
        self,
        project_id: str,
        run_id: str,
        payload_json: str,
        *,
        updated_at: str,
    ) -> None:
        pid = self._validate_pid(project_id)
        with rw_transaction(
            self.db_path, stop_roots=self.stop_roots, init_ddl=RUNTIME_DDL, project_id=pid
        ) as conn:
            upsert_draft_preview_tx(
                conn,
                pid,
                run_id,
                payload_json,
                updated_at=updated_at,
            )

    def runtime_project_dir(self, project_id: str) -> Path:
        pid = self._validate_pid(project_id)
        target = self.projects_runtime_dir / pid
        reject_symlinks_on_path_and_ancestors(target, stop_roots=self.stop_roots)
        validate_containment(self.projects_runtime_dir, target)
        return target

    def remove_runtime_project_dir(self, project_id: str) -> None:
        target = self.runtime_project_dir(project_id)
        if _is_reparse_or_symlink(target):
            raise OpenDVError(
                f"Refusing to remove symlinked runtime directory for '{project_id}'.",
                error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
            )
        if not target.exists():
            return
        trash = self.projects_runtime_dir / f".trash-rt-{uuid.uuid4().hex[:12]}"
        replace_with_retry(target, trash)
        shutil.rmtree(trash, ignore_errors=True)

    def purge_project_runtime_state(self, project_id: str) -> None:
        pid = self._validate_pid(project_id)
        if self.db_path.is_file():
            with rw_transaction(
                self.db_path, stop_roots=self.stop_roots, project_id=pid
            ) as conn:
                for table in (
                    "leases",
                    "control_signals",
                    "run_events",
                    "run_state_records",
                    "run_draft_previews",
                    "sample_proof_cache",
                    "wave_verify_receipts",
                ):
                    if self._has_table(conn, table):
                        conn.execute(f"DELETE FROM {table} WHERE project_id = ?", (pid,))
        self.remove_runtime_project_dir(pid)

    def close(self) -> None:
        """No-op for ephemeral per-call SQLite connections."""
        return None


__all__ = ["SqliteRuntimeStore"]

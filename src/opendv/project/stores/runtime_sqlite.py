"""Volatile workspace runtime SQLite store implementing `RuntimeCoordinationStore`."""

from __future__ import annotations

import os
import shutil
import sqlite3
import uuid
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
from opendv.project.stores._runtime_lease_ops import claim_lease_tx, renew_lease_tx
from opendv.project.stores._runtime_queries import (
    append_run_event_tx,
    get_draft_preview_query,
    get_pre_seal_brief_query,
    get_sample_proof_query,
    get_shard_cache_query,
    get_verify_receipt_query,
    has_table,
    is_lease_row_live,
    list_run_states_query,
    list_runtime_ir_roots_query,
    max_run_event_seq_query,
    purge_project_runtime_tables_tx,
    put_shard_cache_tx,
    row_to_lease,
    row_to_run_state,
    tail_run_events_query,
    upsert_draft_preview_tx,
    upsert_pre_seal_brief_tx,
    upsert_run_state_tx,
    upsert_sample_proof_tx,
    upsert_verify_receipt_tx,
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
        with rw_transaction(
            self.db_path, stop_roots=self.stop_roots, init_ddl=RUNTIME_DDL, project_id=pid
        ) as conn:
            return claim_lease_tx(
                conn,
                pid,
                local_host_id=self.host_id,
                lease_key=lease_key,
                lease_kind=lease_kind,
                target_id=target_id,
                holder_run_id=holder_run_id,
                holder_pid=holder_pid,
                process_start_ts=process_start_ts,
                host_id=host_id,
                ttl_seconds=ttl_seconds,
                harness_provider=harness_provider,
                step=step,
                lease_epoch=lease_epoch,
            )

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
        with rw_transaction(
            self.db_path, stop_roots=self.stop_roots, init_ddl=RUNTIME_DDL, project_id=pid
        ) as conn:
            return renew_lease_tx(
                conn, pid, lease_key=lease_key, holder_run_id=holder_run_id, ttl_seconds=ttl_seconds
            )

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

    def max_run_event_seq(self, project_id: str, run_id: str) -> int:
        pid = self._validate_pid(project_id)
        if not self.db_path.is_file():
            return 0
        return run_ro_query(
            self.db_path,
            lambda c: max_run_event_seq_query(c, pid, run_id),
            stop_roots=self.stop_roots,
            recovery_lock_path=self.recovery_lock_path,
            project_id=pid,
        )

    def get_shard_cache(self, cache_key: str) -> bytes | None:
        if not self.db_path.is_file():
            return None
        return run_ro_query(
            self.db_path,
            lambda c: get_shard_cache_query(c, cache_key),
            stop_roots=self.stop_roots,
            recovery_lock_path=self.recovery_lock_path,
        )

    def put_shard_cache(
        self, cache_key: str, project_id: str, run_id: str,
        cluster_id: str, input_sha256: str, payload_jcs: bytes,
    ) -> None:
        pid = self._validate_pid(project_id)
        with rw_transaction(
            self.db_path, stop_roots=self.stop_roots, init_ddl=RUNTIME_DDL, project_id=pid
        ) as conn:
            put_shard_cache_tx(
                conn, cache_key, pid, run_id, cluster_id,
                input_sha256, payload_jcs, created_at=utc_now_iso(),
            )

    def list_runtime_ir_roots(self, project_id: str) -> set[str]:
        """Return live runtime `ir_sha256` and `draft_ir_sha256` roots for `project_id`."""
        pid = self._validate_pid(project_id)
        if not self.db_path.is_file():
            return set()
        return run_ro_query(
            self.db_path,
            lambda c: list_runtime_ir_roots_query(c, pid),
            stop_roots=self.stop_roots,
            recovery_lock_path=self.recovery_lock_path,
            project_id=pid,
        )

    def upsert_run_state(self, record: RunStateRecord) -> None:
        pid = self._validate_pid(record.project_id)
        with rw_transaction(
            self.db_path, stop_roots=self.stop_roots, init_ddl=RUNTIME_DDL, project_id=pid
        ) as conn:
            upsert_run_state_tx(conn, pid, record)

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
        return has_table(conn, table_name)

    def get_sample_proof(self, project_id: str, cache_key: str) -> str | None:
        pid = self._validate_pid(project_id)
        if not self.db_path.is_file():
            return None
        return run_ro_query(
            self.db_path,
            lambda c: get_sample_proof_query(c, pid, cache_key),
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
            upsert_sample_proof_tx(
                conn,
                pid,
                cache_key=cache_key,
                wave_id=wave_id,
                vault_ir_sha256=vault_ir_sha256,
                payload_json=payload_json,
                updated_at=utc_now_iso(),
            )

    def get_verify_receipt(
        self, project_id: str, wave_id: str, ir_sha256: str
    ) -> str | None:
        pid = self._validate_pid(project_id)
        if not self.db_path.is_file():
            return None
        return run_ro_query(
            self.db_path,
            lambda c: get_verify_receipt_query(c, pid, wave_id, ir_sha256),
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
            upsert_verify_receipt_tx(
                conn,
                pid,
                wave_id=wave_id,
                ir_sha256=ir_sha256,
                report_json=report_json,
                verified_at=utc_now_iso(),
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

    def get_pre_seal_brief(self, project_id: str, cache_key: str) -> str | None:
        pid = self._validate_pid(project_id)
        if not self.db_path.is_file():
            return None
        return run_ro_query(
            self.db_path,
            lambda c: get_pre_seal_brief_query(c, pid, cache_key),
            stop_roots=self.stop_roots,
            recovery_lock_path=self.recovery_lock_path,
            project_id=pid,
        )

    def upsert_pre_seal_brief(
        self,
        project_id: str,
        *,
        cache_key: str,
        wave_id: str,
        vault_ir_sha256: str,
        payload_json: str,
        max_entries_per_project: int = 32,
    ) -> None:
        pid = self._validate_pid(project_id)
        if max_entries_per_project < 1:
            raise OpenDVError(
                f"max_entries_per_project must be >= 1, got {max_entries_per_project}.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        with rw_transaction(
            self.db_path, stop_roots=self.stop_roots, init_ddl=RUNTIME_DDL, project_id=pid
        ) as conn:
            upsert_pre_seal_brief_tx(
                conn,
                pid,
                cache_key=cache_key,
                wave_id=wave_id,
                vault_ir_sha256=vault_ir_sha256,
                payload_json=payload_json,
                updated_at=utc_now_iso(),
                max_entries_per_project=max_entries_per_project,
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
                purge_project_runtime_tables_tx(conn, pid)
        self.remove_runtime_project_dir(pid)

    def close(self) -> None:
        """No-op for ephemeral per-call SQLite connections."""
        return None


__all__ = ["SqliteRuntimeStore"]

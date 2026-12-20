"""Row mapping, DuckDB conflict checks, and run-event/state queries for `runtime.sqlite`."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import Any, Final, cast

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import RunEventLogPage, RunStreamEvent
from opendv.models.project_spi import LeaseKind, LeaseRecord, RunRecordKind, RunStateRecord
from opendv.project._os.proc_fs import ProcessLiveness, probe_process_liveness
from opendv.project.stores._runtime_queries_ext import (
    get_shard_cache_query,
    list_runtime_ir_roots_query,
    max_run_event_seq_query,
    put_shard_cache_tx,
)

RUN_EVENTS_MAX_ROWS: Final[int] = 10_000
RUN_EVENTS_PRUNE_INTERVAL: Final[int] = 100
DOC_SCAN_POOL_KEEP_LIMIT: Final[int] = 10
_ACTIVE_RUN_STATUSES: Final[frozenset[str]] = frozenset(
    {"RUNNING", "HOLD_CHECKPOINTED", "QUEUED"}
)


def row_to_lease(row: sqlite3.Row) -> LeaseRecord:
    """Convert a SQLite leases row to LeaseRecord."""
    return LeaseRecord(
        lease_key=str(row["lease_key"]),
        project_id=str(row["project_id"]),
        lease_kind=cast(LeaseKind, str(row["lease_kind"])),
        target_id=str(row["target_id"]) if row["target_id"] is not None else None,
        holder_run_id=str(row["holder_run_id"]),
        holder_pid=int(row["holder_pid"]),
        process_start_ts=int(row["process_start_ts"]),
        host_id=str(row["host_id"]),
        lease_epoch=int(row["lease_epoch"]),
        harness_provider=(
            str(row["harness_provider"]) if row["harness_provider"] is not None else None
        ),
        step=str(row["step"]) if row["step"] is not None else None,
        heartbeat_at=str(row["heartbeat_at"]),
        expires_at=str(row["expires_at"]),
    )


def row_to_run_state(row: sqlite3.Row) -> RunStateRecord:
    """Convert a SQLite run_state_records row to RunStateRecord."""
    return RunStateRecord(
        project_id=str(row["project_id"]),
        run_id=str(row["run_id"]),
        record_kind=cast(RunRecordKind, str(row["record_kind"])),
        seq=int(row["seq"]),
        attempt_id=str(row["attempt_id"]) if row["attempt_id"] is not None else None,
        payload_json=str(row["payload_json"]),
        updated_at=str(row["updated_at"]),
    )


def lease_conflict_error(message: str, row: sqlite3.Row, *, reason: str) -> OpenDVError:
    """Build a 409 PROJECT_JOB_ACTIVE error carrying full lease context."""
    return OpenDVError(
        message,
        error_code=ErrorCode.PROJECT_JOB_ACTIVE,
        context={
            "lease_key": str(row["lease_key"]),
            "holder_run_id": str(row["holder_run_id"]),
            "holder_pid": int(row["holder_pid"]),
            "host_id": str(row["host_id"]),
            "heartbeat_at": str(row["heartbeat_at"]),
            "expires_at": str(row["expires_at"]),
            "reason": reason,
        },
    )


def is_lease_row_live(row: sqlite3.Row, now: datetime, local_host_id: str) -> bool:
    """Evaluate TTL + cross-host/tri-state OS liveness for a lease row."""
    try:
        expires_dt = datetime.fromisoformat(str(row["expires_at"]))
    except ValueError:
        return False
    if expires_dt.tzinfo is None:
        expires_dt = expires_dt.replace(tzinfo=UTC)
    if now >= expires_dt:
        return False
    if str(row["host_id"]) != local_host_id:
        return True
    pid = int(row["holder_pid"])
    start_ts = int(row["process_start_ts"])
    if pid <= 0 or start_ts <= 0:
        return False
    state, _ = probe_process_liveness(pid, start_ts)
    return state != ProcessLiveness.DEAD


def check_duckdb_lease_conflicts(
    conn: sqlite3.Connection,
    *,
    project_id: str,
    lease_key: str,
    lease_kind: LeaseKind,
    target_id: str | None,
    holder_run_id: str,
    now: datetime,
    local_host_id: str,
) -> None:
    """Enforce mutual exclusion between duckdb_write and duckdb_export_read."""
    if lease_kind == "duckdb_write":
        rows = conn.execute(
            """
            SELECT * FROM leases
            WHERE project_id = ?
              AND lease_kind IN ('duckdb_write', 'duckdb_export_read')
              AND (target_id IS ? OR target_id = ?)
            """,
            (project_id, target_id, target_id),
        ).fetchall()
        for row in rows:
            if not is_lease_row_live(row, now, local_host_id):
                continue
            is_reader = str(row["lease_kind"]) == "duckdb_export_read"
            diff_holder = str(row["holder_run_id"]) != holder_run_id
            if (is_reader or diff_holder) and str(row["lease_key"]) != lease_key:
                raise lease_conflict_error(
                    f"DuckDB write blocked by active lease '{row['lease_key']}'.",
                    row,
                    reason="duckdb_conflict",
                )
    elif lease_kind == "duckdb_export_read":
        rows = conn.execute(
            """
            SELECT * FROM leases
            WHERE project_id = ?
              AND lease_kind = 'duckdb_write'
              AND (target_id IS ? OR target_id = ?)
            """,
            (project_id, target_id, target_id),
        ).fetchall()
        for row in rows:
            if is_lease_row_live(row, now, local_host_id):
                raise lease_conflict_error(
                    f"DuckDB export read blocked by active write lease '{row['lease_key']}'.",
                    row,
                    reason="duckdb_conflict",
                )


def append_run_event_tx(
    conn: sqlite3.Connection,
    project_id: str,
    event: RunStreamEvent,
) -> int:
    """Insert RunStreamEvent and prune per-run history at 100-row intervals past 10,000."""
    max_row = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) FROM run_events WHERE project_id = ? AND run_id = ?",
        (project_id, event.run_id),
    ).fetchone()
    cur_max = int(max_row[0]) if max_row is not None else 0
    seq = max(event.seq, cur_max + 1)
    stored_event = event if event.seq == seq else event.model_copy(update={"seq": seq})
    conn.execute(
        """
        INSERT INTO run_events (
            project_id, run_id, seq, ts, event_type, step, payload_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            project_id,
            event.run_id,
            seq,
            stored_event.ts,
            stored_event.event_type,
            stored_event.step,
            stored_event.model_dump_json(),
        ),
    )
    if seq > RUN_EVENTS_MAX_ROWS and seq % RUN_EVENTS_PRUNE_INTERVAL == 0:
        conn.execute(
            """
            DELETE FROM run_events
            WHERE project_id = ? AND run_id = ?
              AND event_type NOT IN ('STAGE_UPDATE', 'RUN_COMPLETED', 'RUN_FAILED')
              AND seq <= (
                  SELECT seq FROM run_events
                  WHERE project_id = ? AND run_id = ?
                  ORDER BY seq DESC LIMIT 1 OFFSET ?
              )
            """,
            (project_id, event.run_id, project_id, event.run_id, RUN_EVENTS_MAX_ROWS),
        )
    return seq


def tail_run_events_query(
    conn: sqlite3.Connection,
    project_id: str,
    run_id: str,
    *,
    since_seq: int,
    limit: int | None,
) -> RunEventLogPage:
    """Query paginated RunStreamEvent rows strictly after since_seq."""
    if limit is None:
        rows = conn.execute(
            """
            SELECT payload_json FROM run_events
            WHERE project_id = ? AND run_id = ? AND seq > ?
            ORDER BY seq ASC
            """,
            (project_id, run_id, since_seq),
        ).fetchall()
        events = [RunStreamEvent.model_validate_json(str(r["payload_json"])) for r in rows]
        return RunEventLogPage(events=events, next_since_seq=None)

    rows = conn.execute(
        """
        SELECT seq, payload_json FROM run_events
        WHERE project_id = ? AND run_id = ? AND seq > ?
        ORDER BY seq ASC
        LIMIT ?
        """,
        (project_id, run_id, since_seq, limit + 1),
    ).fetchall()
    has_more = len(rows) > limit
    page_rows = rows[:limit]
    events = [RunStreamEvent.model_validate_json(str(r["payload_json"])) for r in page_rows]
    next_seq = int(page_rows[-1]["seq"]) if has_more and page_rows else None
    return RunEventLogPage(events=events, next_since_seq=next_seq)


def list_run_states_query(
    conn: sqlite3.Connection,
    project_id: str,
    record_kind: RunRecordKind,
    *,
    run_id: str | None,
) -> list[RunStateRecord]:
    """Query RunStateRecord rows filtered by project_id, record_kind, and optional run_id."""
    clauses = ["project_id = ?", "record_kind = ?", "run_id NOT LIKE '__ir_blob__:%'"]
    params: list[Any] = [project_id, record_kind]
    if run_id is not None:
        clauses.append("run_id = ?")
        params.append(run_id)
    rows = conn.execute(
        f"SELECT * FROM run_state_records WHERE {' AND '.join(clauses)} "
        "ORDER BY updated_at ASC, seq ASC",
        params,
    ).fetchall()
    return [row_to_run_state(r) for r in rows]


def get_draft_preview_query(
    conn: sqlite3.Connection,
    project_id: str,
    run_id: str,
) -> str | None:
    """Return persisted DraftPreviewRecord JSON for (project_id, run_id) or None."""
    row = conn.execute(
        "SELECT payload_json FROM run_draft_previews WHERE project_id = ? AND run_id = ?",
        (project_id, run_id),
    ).fetchone()
    return str(row["payload_json"]) if row is not None else None


def upsert_draft_preview_tx(
    conn: sqlite3.Connection,
    project_id: str,
    run_id: str,
    payload_json: str,
    *,
    updated_at: str,
) -> None:
    """Insert or replace the single O(1) draft preview row for (project_id, run_id)."""
    conn.execute(
        """
        INSERT INTO run_draft_previews (
            project_id, run_id, payload_json, updated_at
        ) VALUES (?, ?, ?, ?)
        ON CONFLICT(project_id, run_id) DO UPDATE SET
            payload_json = excluded.payload_json,
            updated_at = excluded.updated_at
        """,
        (project_id, run_id, payload_json, updated_at),
    )


def prune_document_scan_pools_tx(
    conn: sqlite3.Connection,
    project_id: str,
    *,
    keep_limit: int = DOC_SCAN_POOL_KEEP_LIMIT,
) -> int:
    """Prune old document_scan_pool rows past keep_limit while sparing active runs."""
    pool_rows = conn.execute(
        """
        SELECT run_id, seq, updated_at
        FROM run_state_records
        WHERE project_id = ? AND record_kind = 'document_scan_pool'
        ORDER BY updated_at DESC, run_id DESC, seq DESC
        """,
        (project_id,),
    ).fetchall()
    if len(pool_rows) <= keep_limit:
        return 0

    latest_runs = conn.execute(
        """
        SELECT r.run_id, r.payload_json
        FROM run_state_records r
        JOIN (
            SELECT run_id, MAX(seq) AS max_seq
            FROM run_state_records
            WHERE project_id = ? AND record_kind = 'run_state'
            GROUP BY run_id
        ) latest ON r.run_id = latest.run_id AND r.seq = latest.max_seq
        WHERE r.project_id = ? AND r.record_kind = 'run_state'
        """,
        (project_id, project_id),
    ).fetchall()
    active_run_ids: set[str] = set()
    for row in latest_runs:
        try:
            payload = json.loads(str(row["payload_json"]))
        except ValueError:
            continue
        if isinstance(payload, dict) and payload.get("status") in _ACTIVE_RUN_STATUSES:
            active_run_ids.add(str(row["run_id"]))

    deleted = 0
    for row in pool_rows[keep_limit:]:
        rid = str(row["run_id"])
        if rid in active_run_ids:
            continue
        conn.execute(
            """
            DELETE FROM run_state_records
            WHERE project_id = ? AND run_id = ? AND record_kind = 'document_scan_pool' AND seq = ?
            """,
            (project_id, rid, int(row["seq"])),
        )
        deleted += 1
    return deleted


def upsert_run_state_tx(
    conn: sqlite3.Connection,
    project_id: str,
    record: RunStateRecord,
) -> None:
    """Upsert RunStateRecord and prune old inactive document_scan_pool rows when applicable."""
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
            project_id,
            record.run_id,
            record.record_kind,
            record.seq,
            record.attempt_id,
            record.payload_json,
            record.updated_at,
        ),
    )
    if record.record_kind == "document_scan_pool":
        prune_document_scan_pools_tx(conn, project_id)


def has_table(conn: sqlite3.Connection, table_name: str) -> bool:
    """Return True if table_name exists in sqlite_master."""
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def get_pre_seal_brief_query(
    conn: sqlite3.Connection,
    project_id: str,
    cache_key: str,
) -> str | None:
    """Return cached PreSealBriefResp JSON for (project_id, cache_key) or None."""
    if not has_table(conn, "pre_seal_brief_cache"):
        return None
    row = conn.execute(
        "SELECT payload_json FROM pre_seal_brief_cache WHERE project_id = ? AND cache_key = ?",
        (project_id, cache_key),
    ).fetchone()
    return str(row["payload_json"]) if row is not None else None


def upsert_pre_seal_brief_tx(
    conn: sqlite3.Connection,
    project_id: str,
    *,
    cache_key: str,
    wave_id: str,
    vault_ir_sha256: str,
    payload_json: str,
    updated_at: str,
    max_entries_per_project: int,
) -> None:
    """Upsert cached PreSealBriefResp JSON and prune oldest rows beyond max_entries_per_project."""
    conn.execute(
        """
        INSERT INTO pre_seal_brief_cache (
            project_id, cache_key, wave_id, vault_ir_sha256, payload_json, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(project_id, cache_key) DO UPDATE SET
            wave_id = excluded.wave_id,
            vault_ir_sha256 = excluded.vault_ir_sha256,
            payload_json = excluded.payload_json,
            updated_at = excluded.updated_at
        """,
        (project_id, cache_key, wave_id, vault_ir_sha256, payload_json, updated_at),
    )
    conn.execute(
        """
        DELETE FROM pre_seal_brief_cache
        WHERE project_id = ?
          AND cache_key NOT IN (
              SELECT cache_key FROM pre_seal_brief_cache
              WHERE project_id = ?
              ORDER BY updated_at DESC, cache_key DESC
              LIMIT ?
          )
        """,
        (project_id, project_id, max_entries_per_project),
    )


def get_sample_proof_query(
    conn: sqlite3.Connection,
    project_id: str,
    cache_key: str,
) -> str | None:
    """Return cached SampleProofResp JSON for (project_id, cache_key) or None."""
    if not has_table(conn, "sample_proof_cache"):
        return None
    row = conn.execute(
        "SELECT payload_json FROM sample_proof_cache WHERE project_id = ? AND cache_key = ?",
        (project_id, cache_key),
    ).fetchone()
    return str(row["payload_json"]) if row is not None else None


def upsert_sample_proof_tx(
    conn: sqlite3.Connection,
    project_id: str,
    *,
    cache_key: str,
    wave_id: str,
    vault_ir_sha256: str,
    payload_json: str,
    updated_at: str,
) -> None:
    """Insert or refresh cached SampleProofResp JSON in sample_proof_cache."""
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
        (project_id, cache_key, wave_id, vault_ir_sha256, payload_json, updated_at),
    )


def get_verify_receipt_query(
    conn: sqlite3.Connection,
    project_id: str,
    wave_id: str,
    ir_sha256: str,
) -> str | None:
    """Return persisted VerifierReport JSON for (project_id, wave_id, ir_sha256)."""
    if not has_table(conn, "wave_verify_receipts"):
        return None
    row = conn.execute(
        "SELECT report_json FROM wave_verify_receipts "
        "WHERE project_id = ? AND wave_id = ? AND ir_sha256 = ?",
        (project_id, wave_id, ir_sha256),
    ).fetchone()
    return str(row["report_json"]) if row is not None else None


def upsert_verify_receipt_tx(
    conn: sqlite3.Connection,
    project_id: str,
    *,
    wave_id: str,
    ir_sha256: str,
    report_json: str,
    verified_at: str,
) -> None:
    """Persist or refresh wave-scoped VerifierReport JSON in wave_verify_receipts."""
    conn.execute(
        """
        INSERT INTO wave_verify_receipts (
            project_id, wave_id, ir_sha256, report_json, verified_at
        ) VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(project_id, wave_id, ir_sha256) DO UPDATE SET
            report_json = excluded.report_json,
            verified_at = excluded.verified_at
        """,
        (project_id, wave_id, ir_sha256, report_json, verified_at),
    )


def purge_project_runtime_tables_tx(conn: sqlite3.Connection, project_id: str) -> None:
    """Delete all runtime SQLite rows belonging to project_id across existing tables."""
    for table in (
        "leases",
        "control_signals",
        "run_events",
        "run_state_records",
        "run_draft_previews",
        "sample_proof_cache",
        "wave_verify_receipts",
        "pre_seal_brief_cache",
        "shard_synthesis_cache",
    ):
        if has_table(conn, table):
            conn.execute(f"DELETE FROM {table} WHERE project_id = ?", (project_id,))


__all__ = [
    "DOC_SCAN_POOL_KEEP_LIMIT",
    "RUN_EVENTS_MAX_ROWS",
    "RUN_EVENTS_PRUNE_INTERVAL",
    "append_run_event_tx",
    "check_duckdb_lease_conflicts",
    "get_draft_preview_query",
    "get_pre_seal_brief_query",
    "get_sample_proof_query",
    "get_shard_cache_query",
    "get_verify_receipt_query",
    "has_table",
    "is_lease_row_live",
    "lease_conflict_error",
    "list_run_states_query",
    "list_runtime_ir_roots_query",
    "max_run_event_seq_query",
    "prune_document_scan_pools_tx",
    "purge_project_runtime_tables_tx",
    "put_shard_cache_tx",
    "row_to_lease",
    "row_to_run_state",
    "tail_run_events_query",
    "upsert_draft_preview_tx",
    "upsert_pre_seal_brief_tx",
    "upsert_run_state_tx",
    "upsert_sample_proof_tx",
    "upsert_verify_receipt_tx",
]

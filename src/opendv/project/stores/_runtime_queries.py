"""Row mapping, DuckDB conflict checks, and run-event/state queries for `runtime.sqlite`."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from typing import Any, Final, cast

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import RunEventLogPage, RunStreamEvent
from opendv.models.project_spi import LeaseKind, LeaseRecord, RunRecordKind, RunStateRecord
from opendv.project._os.proc_fs import ProcessLiveness, probe_process_liveness

RUN_EVENTS_MAX_ROWS: Final[int] = 10_000
RUN_EVENTS_PRUNE_INTERVAL: Final[int] = 100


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
    clauses = ["project_id = ?", "record_kind = ?"]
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

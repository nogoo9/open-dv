"""Transactional lease claim and renewal helpers extracted from `runtime_sqlite.py` (D16)."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.project_spi import LeaseKind, LeaseRecord
from opendv.project.stores._runtime_queries import (
    check_duckdb_lease_conflicts,
    is_lease_row_live,
    lease_conflict_error,
    row_to_lease,
)
from opendv.project.stores._sqlite_ddl import utc_now


def claim_lease_tx(
    conn: sqlite3.Connection,
    pid: str,
    *,
    local_host_id: str,
    lease_key: str,
    lease_kind: LeaseKind,
    target_id: str | None,
    holder_run_id: str,
    holder_pid: int,
    process_start_ts: int,
    host_id: str,
    ttl_seconds: int,
    harness_provider: str | None,
    step: str | None,
    lease_epoch: int,
) -> LeaseRecord:
    """Claim or reclaim a lease inside an active BEGIN IMMEDIATE transaction."""
    now = utc_now()
    now_iso = now.isoformat()
    expires_iso = (now + timedelta(seconds=ttl_seconds)).isoformat()
    existing = conn.execute(
        "SELECT * FROM leases WHERE lease_key = ?", (lease_key,)
    ).fetchone()
    if (
        existing is not None
        and str(existing["holder_run_id"]) != holder_run_id
        and is_lease_row_live(existing, now, local_host_id)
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
        local_host_id=local_host_id,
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
    saved = conn.execute("SELECT * FROM leases WHERE lease_key = ?", (lease_key,)).fetchone()
    assert saved is not None
    return row_to_lease(saved)


def renew_lease_tx(
    conn: sqlite3.Connection,
    pid: str,
    *,
    lease_key: str,
    holder_run_id: str,
    ttl_seconds: int,
) -> LeaseRecord:
    """Renew an existing, unexpired, holder-matched lease inside an active transaction."""
    now = utc_now()
    now_iso = now.isoformat()
    expires_iso = (now + timedelta(seconds=ttl_seconds)).isoformat()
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
            f"Lease '{lease_key}' is held by '{row['holder_run_id']}', not '{holder_run_id}'.",
            row,
            reason="holder_mismatch",
        )
    conn.execute(
        "UPDATE leases SET heartbeat_at = ?, expires_at = ? "
        "WHERE lease_key = ? AND project_id = ?",
        (now_iso, expires_iso, lease_key, pid),
    )
    updated = conn.execute("SELECT * FROM leases WHERE lease_key = ?", (lease_key,)).fetchone()
    assert updated is not None
    return row_to_lease(updated)


__all__ = ["claim_lease_tx", "renew_lease_tx"]

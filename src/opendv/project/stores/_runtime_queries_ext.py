"""Extended query helpers extracted from `_runtime_queries.py` (D16)."""

from __future__ import annotations

import json
import sqlite3
from typing import Any


def _has_table(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def max_run_event_seq_query(
    conn: sqlite3.Connection, project_id: str, run_id: str
) -> int:
    """Return highest persisted run_events seq for (project_id, run_id), or 0."""
    if not _has_table(conn, "run_events"):
        return 0
    row = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) FROM run_events WHERE project_id = ? AND run_id = ?",
        (project_id, run_id),
    ).fetchone()
    return int(row[0]) if row is not None else 0


def get_shard_cache_query(conn: sqlite3.Connection, cache_key: str) -> bytes | None:
    """Return cached canonical JCS bytes for shard cache_key or None."""
    if not _has_table(conn, "shard_synthesis_cache"):
        return None
    row = conn.execute(
        "SELECT payload_jcs FROM shard_synthesis_cache WHERE cache_key = ?",
        (cache_key,),
    ).fetchone()
    return bytes(row["payload_jcs"]) if row is not None else None


def put_shard_cache_tx(
    conn: sqlite3.Connection,
    cache_key: str,
    project_id: str,
    run_id: str,
    cluster_id: str,
    input_sha256: str,
    payload_jcs: bytes,
    *,
    created_at: str,
) -> None:
    """Insert or replace canonical JCS bytes in shard_synthesis_cache."""
    conn.execute(
        """
        INSERT INTO shard_synthesis_cache (
            cache_key, project_id, run_id, cluster_id, input_sha256, payload_jcs, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(cache_key) DO UPDATE SET
            project_id = excluded.project_id,
            run_id = excluded.run_id,
            cluster_id = excluded.cluster_id,
            input_sha256 = excluded.input_sha256,
            payload_jcs = excluded.payload_jcs,
            created_at = excluded.created_at
        """,
        (cache_key, project_id, run_id, cluster_id, input_sha256, bytes(payload_jcs), created_at),
    )


def _extract_snapshot_roots(obj: Any, roots: set[str]) -> None:
    if not isinstance(obj, dict):
        return
    ir_sha = obj.get("ir_sha256")
    if isinstance(ir_sha, str) and ir_sha:
        roots.add(ir_sha)
    summary = obj.get("summary_json")
    if isinstance(summary, dict):
        draft_sha = summary.get("draft_ir_sha256")
        if isinstance(draft_sha, str) and draft_sha:
            roots.add(draft_sha)


def list_runtime_ir_roots_query(conn: sqlite3.Connection, project_id: str) -> set[str]:
    """Collect all live runtime `ir_sha256` and `draft_ir_sha256` roots for `project_id`."""
    roots: set[str] = set()
    if _has_table(conn, "run_draft_previews"):
        for row in conn.execute(
            "SELECT payload_json FROM run_draft_previews "
            "WHERE project_id = ? AND run_id NOT LIKE '__ir_blob__:%'",
            (project_id,),
        ):
            try:
                _extract_snapshot_roots(json.loads(str(row["payload_json"])), roots)
            except ValueError:
                continue
    if _has_table(conn, "run_state_records"):
        for row in conn.execute(
            "SELECT record_kind, payload_json FROM run_state_records "
            "WHERE project_id = ? AND record_kind IN ('attempt_snapshot', 'cegar_result') "
            "AND run_id NOT LIKE '__ir_blob__:%'",
            (project_id,),
        ):
            try:
                parsed = json.loads(str(row["payload_json"]))
            except ValueError:
                continue
            if str(row["record_kind"]) == "attempt_snapshot":
                _extract_snapshot_roots(parsed, roots)
            elif isinstance(parsed, dict) and isinstance(parsed.get("attempts"), list):
                for snap in parsed["attempts"]:
                    _extract_snapshot_roots(snap, roots)
    return roots


__all__ = [
    "get_shard_cache_query",
    "list_runtime_ir_roots_query",
    "max_run_event_seq_query",
    "put_shard_cache_tx",
]

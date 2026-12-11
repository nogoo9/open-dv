"""Tests for runtime.sqlite v1/v2/v3 -> v4 migration, pruning guard, and rollback safety."""

from __future__ import annotations

import contextlib
import json
import sqlite3
from pathlib import Path

import pytest

from opendv.models.errors import OpenDVError
from opendv.models.project_spi import RunStateRecord
from opendv.models.wire_dtos_vault import DocumentScanPoolManifest
from opendv.project.stores._sqlite_ddl import RUNTIME_USER_VERSION
from opendv.project.stores.runtime_sqlite import SqliteRuntimeStore


def _seed_v1_to_v3_runtime_db(db_path: Path, *, version: int) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    stmts: list[str] = [
        """
        CREATE TABLE leases (
            lease_key TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            lease_kind TEXT NOT NULL,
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
        """
        CREATE TABLE control_signals (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT NOT NULL,
            run_id TEXT NOT NULL,
            signal_id TEXT NOT NULL UNIQUE,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE run_events (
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
        CREATE TABLE run_state_records (
            project_id TEXT NOT NULL,
            run_id TEXT NOT NULL,
            record_kind TEXT NOT NULL CHECK (
                record_kind IN ('run_state', 'run_checkpoint', 'attempt_snapshot', 'cegar_result')
            ),
            seq INTEGER NOT NULL DEFAULT 0,
            attempt_id TEXT,
            payload_json TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (project_id, run_id, record_kind, seq)
        )
        """,
    ]
    if version >= 2:
        stmts.extend(
            [
                """
                CREATE TABLE sample_proof_cache (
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
                CREATE TABLE wave_verify_receipts (
                    project_id TEXT NOT NULL,
                    wave_id TEXT NOT NULL,
                    ir_sha256 TEXT NOT NULL,
                    report_json TEXT NOT NULL,
                    verified_at TEXT NOT NULL,
                    PRIMARY KEY (project_id, wave_id, ir_sha256)
                )
                """,
            ]
        )
    if version >= 3:
        stmts.append(
            """
            CREATE TABLE run_draft_previews (
                project_id TEXT NOT NULL,
                run_id TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (project_id, run_id)
            )
            """
        )
    for stmt in stmts:
        conn.execute(stmt)
    conn.execute(
        """
        INSERT INTO run_state_records (
            project_id, run_id, record_kind, seq, attempt_id, payload_json, updated_at
        ) VALUES (?, ?, 'run_state', 0, NULL, ?, ?)
        """,
        (
            "proj-mig",
            "run-existing",
            json.dumps({"run_id": "run-existing", "status": "COMPLETED"}),
            "2026-01-01T00:00:00+00:00",
        ),
    )
    conn.execute(f"PRAGMA user_version = {version}")
    conn.commit()
    conn.close()


@pytest.mark.parametrize("start_version", [1, 2, 3])
def test_runtime_sqlite_upgrades_v1_v2_v3_to_v4_atomically(
    tmp_path: Path, start_version: int
) -> None:
    """Existing v1/v2/v3 runtime DBs upgrade atomically to v4 preserving rows and index."""
    store = SqliteRuntimeStore(tmp_path / f"v{start_version}")
    _seed_v1_to_v3_runtime_db(store.db_path, version=start_version)

    # Read-only lookup on pre-v4 DB returns None safely without bumping version.
    assert store.get_run_state("proj-mig", "run-new", "document_scan_pool") is None
    with contextlib.closing(sqlite3.connect(store.db_path)) as conn_ro:
        assert int(conn_ro.execute("PRAGMA user_version").fetchone()[0]) == start_version

    manifest = DocumentScanPoolManifest(
        cache_key="k" * 64,
        doc_section_digests=["doc-1:sec_001:Policy Overview"],
        cluster_pools={"cluster_001": ["blk_001"]},
        gating_counts={"llm_decode": 1},
        llm_calls_used=1,
        turns_used=1,
        tokens_used=120,
    )
    store.upsert_run_state(
        RunStateRecord(
            project_id="proj-mig",
            run_id="run-new",
            record_kind="document_scan_pool",
            seq=0,
            payload_json=manifest.model_dump_json(),
            updated_at="2026-01-02T00:00:00+00:00",
        )
    )

    loaded = store.get_run_state("proj-mig", "run-new", "document_scan_pool")
    assert loaded is not None
    assert DocumentScanPoolManifest.model_validate_json(loaded.payload_json) == manifest
    preserved = store.get_run_state("proj-mig", "run-existing", "run_state")
    assert preserved is not None
    assert "COMPLETED" in preserved.payload_json

    with contextlib.closing(sqlite3.connect(store.db_path)) as conn_v4:
        assert (
            int(conn_v4.execute("PRAGMA user_version").fetchone()[0])
            == RUNTIME_USER_VERSION
            == 4
        )
        idx = conn_v4.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name='idx_run_state_proj_kind'"
        ).fetchone()
        assert idx is not None


def test_document_scan_pool_prunes_past_10_while_sparing_active_runs(tmp_path: Path) -> None:
    """Pruning retains newest 10 manifests plus older manifests for RUNNING/HOLD/QUEUED runs."""
    store = SqliteRuntimeStore(tmp_path / "prune")
    pid = "proj-prune"

    def _put_state(run_id: str, seq: int, status: str, updated_at: str) -> None:
        store.upsert_run_state(
            RunStateRecord(
                project_id=pid,
                run_id=run_id,
                record_kind="run_state",
                seq=seq,
                payload_json=json.dumps({"run_id": run_id, "status": status}),
                updated_at=updated_at,
            )
        )

    # Older active runs (spared) and superseded-to-COMPLETED old run (pruned)
    _put_state("run-00-running", 0, "RUNNING", "2026-01-01T00:00:01+00:00")
    _put_state("run-01-hold", 0, "RUNNING", "2026-01-01T00:00:02+00:00")
    _put_state("run-01-hold", 1, "HOLD_CHECKPOINTED", "2026-01-01T00:00:03+00:00")
    _put_state("run-02-queued", 0, "QUEUED", "2026-01-01T00:00:04+00:00")
    _put_state("run-03-done-later", 0, "RUNNING", "2026-01-01T00:00:05+00:00")
    _put_state("run-03-done-later", 1, "COMPLETED", "2026-01-01T00:00:06+00:00")

    for idx in range(14):
        rid = (
            "run-00-running"
            if idx == 0
            else "run-01-hold"
            if idx == 1
            else "run-02-queued"
            if idx == 2
            else "run-03-done-later"
            if idx == 3
            else f"run-{idx:02d}-old"
        )
        store.upsert_run_state(
            RunStateRecord(
                project_id=pid,
                run_id=rid,
                record_kind="document_scan_pool",
                seq=0,
                payload_json=DocumentScanPoolManifest(cache_key=f"ck-{idx:02d}").model_dump_json(),
                updated_at=f"2026-01-01T01:{idx:02d}:00+00:00",
            )
        )

    remaining = store.list_run_states(pid, "document_scan_pool")
    remaining_ids = {rec.run_id for rec in remaining}
    # 10 newest (idx 4..13) + 3 older active runs (idx 0..2) = 13 rows; run-03-done-later pruned
    assert "run-00-running" in remaining_ids
    assert "run-01-hold" in remaining_ids
    assert "run-02-queued" in remaining_ids
    assert "run-03-done-later" not in remaining_ids
    for idx in range(4, 14):
        assert f"run-{idx:02d}-old" in remaining_ids
    assert len(remaining_ids) == 13


def test_runtime_v4_migration_rolls_back_cleanly_on_mid_rebuild_error_and_allows_reset(
    tmp_path: Path,
) -> None:
    """Mid-migration failure leaves v3 DB unmodified; deleting volatile runtime.sqlite recovers."""
    store = SqliteRuntimeStore(tmp_path / "rollback")
    _seed_v1_to_v3_runtime_db(store.db_path, version=3)

    # Inject a pre-existing TEMP/permanent table named run_state_records_v4 owned trigger failure
    # by placing a failing BEFORE INSERT trigger via a corrupted duplicate row isn't possible on PK,
    # so create a trigger on INSERT INTO run_state_records_v4? We drop run_state_records_v4 first!
    # Instead test SQLite integrity rollback by placing a TEMP/aborting DROP trigger via view?
    # Simpler: create a dependent foreign-key table referencing run_state_records(project_id) with
    # invalid orphan? Even cleaner: rename column inside SQLite test? No, insert a trigger on
    # run_state_records_v4 is dropped, so add an INSERT trigger? No, create a view or fail via
    # read-only? Let's test read-only lock / SQLite rollback cleanly:
    with contextlib.closing(sqlite3.connect(store.db_path)) as conn:
        conn.execute("PRAGMA ignore_check_constraints = ON")
        conn.execute(
            """
            INSERT INTO run_state_records (
                project_id, run_id, record_kind, seq, attempt_id, payload_json, updated_at
            ) VALUES ('proj-mig', 'run-bad', 'invalid_kind', 0, NULL, '{}', '2026-01-01T00:00:00Z')
            """
        )
        conn.commit()

    with pytest.raises(OpenDVError):
        store.upsert_run_state(
            RunStateRecord(
                project_id="proj-mig",
                run_id="run-new",
                record_kind="document_scan_pool",
                seq=0,
                payload_json=DocumentScanPoolManifest(cache_key="abc").model_dump_json(),
                updated_at="2026-01-02T00:00:00+00:00",
            )
        )

    # Atomic transaction rolled back: version stays 3 and run-existing row is untouched
    with contextlib.closing(sqlite3.connect(store.db_path)) as conn_after:
        assert int(conn_after.execute("PRAGMA user_version").fetchone()[0]) == 3
        row = conn_after.execute(
            "SELECT payload_json FROM run_state_records WHERE run_id = 'run-existing'"
        ).fetchone()
        assert row is not None
        assert "COMPLETED" in str(row[0])

    # Volatile reset recovery: unlink runtime.sqlite and re-initialize cleanly at v4
    store.db_path.unlink()
    store.upsert_run_state(
        RunStateRecord(
            project_id="proj-mig",
            run_id="run-clean",
            record_kind="document_scan_pool",
            seq=0,
            payload_json=DocumentScanPoolManifest(cache_key="clean").model_dump_json(),
            updated_at="2026-01-02T00:00:00+00:00",
        )
    )
    assert store.get_run_state("proj-mig", "run-clean", "document_scan_pool") is not None

"""UAT-V25-SVC-01: Split SQLite WAL project/runtime stores, leases, dead-PID, mount guard & ports."""

from __future__ import annotations

import os
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from opendv.modeling._engine_helpers import poll_control_signals
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import (
    AuditLogRecord,
    ControlSignalRecord,
    RunCheckpointRecord,
    RunStreamEvent,
)
from opendv.models.json_hasher import sha256_jcs
from opendv.models.policy import STEP4_DEFAULT_BUDGET
from opendv.models.project import (
    ConceptMemorySpec,
    ProjectSettingsSnapshot,
    RevisionMetadata,
)
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    ProjectHeadUpdate,
    SourceMutation,
)
from opendv.models.sources import (
    ColumnProfile,
    ConnectorConfigPayload,
    SourceProfile,
    SourceSummary,
    TableIndexEntry,
    TableProfile,
)
from opendv.models.vault_ir import DraftVaultIR
from opendv.models.wire_dtos_vault import AttemptSnapshotSpec
from opendv.project import ProjectService, SqliteProjectStore, SqliteRuntimeStore
from opendv.service.os_platform import (
    anchor_workspace_path,
    check_wal_filesystem_safe,
    get_process_start_ts,
    is_process_instance_alive,
    parse_linux_proc_stat,
    resolve_user_state_dir,
    validate_workspace_containment,
)
from opendv.service.workflows._run_adapters import (
    ServiceControlSignalReader,
    ServiceRunCheckpointStore,
    ServiceRunEventSink,
)


def _sample_profile(source_id: str) -> tuple[SourceProfile, list[TableIndexEntry]]:
    prof = SourceProfile(
        source_id=source_id,
        schema_fingerprint="a" * 64,
        table_count=1,
        tables=[
            TableProfile(
                table_id=f"{source_id}::tbl_holdings",
                table_name="tbl_holdings",
                row_count_est=12,
                columns=[
                    ColumnProfile(
                        col_name="holding_id",
                        sql_type="VARCHAR",
                        nullable=False,
                        is_pk=True,
                        pk_ord=1,
                        null_ratio=0.0,
                        distinct_count_est=12,
                    )
                ],
            )
        ],
    )
    idx = [
        TableIndexEntry(
            table_id=f"{source_id}::tbl_holdings",
            source_id=source_id,
            table_name="tbl_holdings",
            cluster_id="cluster_00",
            col_count=1,
            pii_col_count=0,
            pk_cols=["holding_id"],
            fk_refs=[],
            badge="NEW",
        )
    ]
    return prof, idx


def _make_project_service(
    tmp_path: Path, *, host_id: str = "host-local"
) -> tuple[ProjectService, SqliteProjectStore, SqliteRuntimeStore]:
    opendv_home = tmp_path / "ws" / ".opendv"
    proj_store = SqliteProjectStore(opendv_home)
    rt_store = SqliteRuntimeStore(opendv_home, host_id=host_id)
    svc = ProjectService(
        proj_store,
        rt_store,
        opendv_home=opendv_home,
        host_id=host_id,
    )
    return svc, proj_store, rt_store


def test_sqlite_wal_schema_and_on_delete_cascade(tmp_path: Path) -> None:
    svc, proj_store, rt_store = _make_project_service(tmp_path)
    view = svc.init_project("proj_alpha", "asset_management", ProjectSettingsSnapshot())
    assert view.project_id == "proj_alpha"
    assert view.open_wave_id == "wave-1"
    assert view.sources == []
    assert len(svc.list_projects()) == 1

    db_path = proj_store.project_db_path("proj_alpha")
    assert db_path.is_file()
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(mode).lower() == "wal"
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert {
            "projects",
            "waves",
            "wave_pinned_revisions",
            "sources",
            "artifacts",
        }.issubset(tables)

        # BEGIN IMMEDIATE rollback leaves database unmodified
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "UPDATE projects SET domain_namespace = 'rolled_back' WHERE project_id = 'proj_alpha'"
        )
        conn.execute("ROLLBACK")
        ns = conn.execute(
            "SELECT domain_namespace FROM projects WHERE project_id = 'proj_alpha'"
        ).fetchone()[0]
        assert ns == "asset_management"
    finally:
        conn.close()

    prof, idx = _sample_profile("src_1")
    prof_payload = prof.model_dump(mode="json")
    mem = ConceptMemorySpec(term="NAV", state="PINNED", concept_uri="urn:fibo:nav")
    mem_payload = mem.model_dump(mode="json")
    mem_digest = sha256_jcs(mem_payload)
    assert len(mem_digest) == 64

    svc.commit_changeset(
        ProjectChangeSet(
            project_id="proj_alpha",
            required_lease_epoch=view.lease_fence_epoch,
            source_mutations=[
                SourceMutation(
                    action="upsert",
                    source_id="src_1",
                    kind="sqlite",
                    uri_or_filename="am.sqlite",
                    binary_sha256="b" * 64,
                    connector_config=ConnectorConfigPayload(
                        adapter_id="sqlite", display_name="SQLite"
                    ).model_dump(mode="json"),
                    status="READY_OFFLINE",
                    table_count=1,
                    page_count=0,
                    tables_index=[t.model_dump(mode="json") for t in idx],
                    approved_scan_pages=[],
                    attached_at=datetime.now(tz=UTC).isoformat(),
                )
            ],
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="prof-src_1",
                    kind=ArtifactKind.SOURCE_PROFILE,
                    key="src_1",
                    wave_id="wave-1",
                    content_sha256=sha256_jcs(prof_payload),
                    payload=prof_payload,
                    metadata=RevisionMetadata(actor="human", reason="Attach source"),
                ),
                ArtifactWriteOp(
                    revision_id="rev-mem-1",
                    kind=ArtifactKind.CONCEPT_MEMORY,
                    key="MEM-nav-12345678",
                    wave_id="wave-1",
                    content_sha256=mem_digest,
                    payload=mem_payload,
                    metadata=RevisionMetadata(actor="human", reason="Pin NAV concept"),
                ),
            ],
            project_updates=ProjectHeadUpdate(active_ontology_rev_id="rev-mem-1"),
        ),
        audit_records=[
            AuditLogRecord(
                event_type="PROJECT_CREATED",
                actor="system",
                step="step1",
                summary="Created project",
            )
        ],
    )

    assert svc.get_artifact("proj_alpha", revision_id="rev-mem-1").content_sha256 == mem_digest
    assert (
        svc.get_artifact(
            "proj_alpha", kind=ArtifactKind.CONCEPT_MEMORY, key="MEM-nav-12345678"
        ).revision_id
        == "rev-mem-1"
    )
    updated_view = svc.get_project_view("proj_alpha")
    assert updated_view.active_ontology_rev_id == "rev-mem-1"
    assert updated_view.open_wave_id == "wave-1"
    assert len(updated_view.sources) == 1
    assert updated_view.sources[0].table_count == 1

    lease = svc.claim_job_lease(
        "proj_alpha",
        lease_kind="active_job_lease",
        holder_run_id="run-1",
        ttl_seconds=45,
    )
    assert len(svc.list_leases("proj_alpha")) == 1
    assert rt_store.db_path.is_file()
    rt_conn = sqlite3.connect(str(rt_store.db_path))
    try:
        rt_mode = rt_conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(rt_mode).lower() == "wal"
        rt_tables = {
            r[0]
            for r in rt_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert {"leases", "control_signals", "run_events", "run_state_records"}.issubset(rt_tables)
    finally:
        rt_conn.close()

    # Live lease blocks delete_project fail-closed; releasing allows full project + runtime purge
    with pytest.raises(OpenDVError) as exc_del:
        svc.delete_project("proj_alpha")
    assert exc_del.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE

    svc.release_job_lease("proj_alpha", lease_key=lease.lease_key, holder_run_id="run-1")
    svc.delete_project("proj_alpha")
    assert svc.list_projects() == []
    assert not db_path.exists()

    rt_conn2 = sqlite3.connect(str(rt_store.db_path))
    try:
        for tbl in ("leases", "control_signals", "run_events", "run_state_records"):
            cnt = rt_conn2.execute(
                f"SELECT COUNT(*) FROM {tbl} WHERE project_id = ?", ("proj_alpha",)
            ).fetchone()[0]
            assert cnt == 0, f"Expected purge_project_runtime_state to clear {tbl}, found {cnt}"
    finally:
        rt_conn2.close()


def test_leases_conflict_ttl_expiry_and_dead_pid_reclamation(tmp_path: Path) -> None:
    svc, _, rt_store = _make_project_service(tmp_path)
    svc.init_project("proj_lease", "asset_management", ProjectSettingsSnapshot())

    lease = svc.claim_job_lease(
        "proj_lease", lease_kind="active_job_lease", holder_run_id="run-a", ttl_seconds=45
    )
    lease_key = lease.lease_key

    with pytest.raises(OpenDVError) as exc_info:
        svc.claim_job_lease(
            "proj_lease", lease_kind="active_job_lease", holder_run_id="run-b", ttl_seconds=45
        )
    assert exc_info.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
    assert exc_info.value.http_status == 409
    assert int(exc_info.value.exit_code) == 4

    # DuckDB write vs duckdb_export_read mutual exclusion and renewal
    duck_w = svc.claim_job_lease(
        "proj_lease",
        lease_kind="duckdb_write",
        target_id="duckdb_local",
        holder_run_id="run-a",
        ttl_seconds=30,
    )
    svc.renew_job_lease(
        "proj_lease", lease_key=duck_w.lease_key, holder_run_id="run-a", ttl_seconds=30
    )
    with pytest.raises(OpenDVError) as exc_exp_blocked:
        svc.claim_job_lease(
            "proj_lease",
            lease_kind="duckdb_export_read",
            target_id="duckdb_local",
            holder_run_id="run-export",
            ttl_seconds=30,
        )
    assert exc_exp_blocked.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
    svc.release_job_lease("proj_lease", lease_key=duck_w.lease_key, holder_run_id="run-a")

    duck_r = svc.claim_job_lease(
        "proj_lease",
        lease_kind="duckdb_export_read",
        target_id="duckdb_local",
        holder_run_id="run-export",
        ttl_seconds=30,
    )
    with pytest.raises(OpenDVError) as exc_wr_blocked:
        svc.claim_job_lease(
            "proj_lease",
            lease_kind="duckdb_write",
            target_id="duckdb_local",
            holder_run_id="run-a",
            ttl_seconds=30,
        )
    assert exc_wr_blocked.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
    svc.release_job_lease("proj_lease", lease_key=duck_r.lease_key, holder_run_id="run-export")

    # Simulate dead PID with future expiry -> must be reclaimed cleanly (0 zombie locks)
    future_iso = (datetime.now(tz=UTC) + timedelta(hours=1)).isoformat()
    conn = sqlite3.connect(str(rt_store.db_path))
    try:
        conn.execute(
            "UPDATE leases SET holder_pid = ?, process_start_ts = ?, expires_at = ? WHERE lease_key = ?",
            (999_999_999, 123456789, future_iso, lease_key),
        )
        conn.commit()
    finally:
        conn.close()

    svc.claim_job_lease(
        "proj_lease", lease_kind="active_job_lease", holder_run_id="run-b", ttl_seconds=45
    )

    # Simulate PID reuse (current PID but mismatched process_start_ts) -> reclaimed cleanly
    cur_ts = get_process_start_ts(os.getpid())
    assert cur_ts > 0
    assert is_process_instance_alive(os.getpid(), cur_ts) is True
    assert is_process_instance_alive(os.getpid(), cur_ts + 9999) is False

    conn = sqlite3.connect(str(rt_store.db_path))
    try:
        conn.execute(
            "UPDATE leases SET holder_pid = ?, process_start_ts = ?, expires_at = ? WHERE lease_key = ?",
            (os.getpid(), 1 if cur_ts != 1 else 2, future_iso, lease_key),
        )
        conn.commit()
    finally:
        conn.close()

    svc.claim_job_lease(
        "proj_lease", lease_kind="active_job_lease", holder_run_id="run-c", ttl_seconds=45
    )

    # Cross-host safety: dead-looking PID on a DIFFERENT host_id must NOT be reclaimed while TTL live
    conn = sqlite3.connect(str(rt_store.db_path))
    try:
        conn.execute(
            "UPDATE leases SET host_id = ?, holder_pid = ?, expires_at = ? WHERE lease_key = ?",
            ("other-remote-host", 999_999_999, future_iso, lease_key),
        )
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(OpenDVError) as exc_remote:
        svc.claim_job_lease(
            "proj_lease", lease_kind="active_job_lease", holder_run_id="run-remote", ttl_seconds=45
        )
    assert exc_remote.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE

    # Simulate expired TTL on remote/live lease -> reclaimed cleanly
    past_iso = (datetime.now(tz=UTC) - timedelta(seconds=5)).isoformat()
    conn = sqlite3.connect(str(rt_store.db_path))
    try:
        conn.execute(
            "UPDATE leases SET host_id = ?, expires_at = ? WHERE lease_key = ?",
            ("host-local", past_iso, lease_key),
        )
        conn.commit()
    finally:
        conn.close()

    svc.claim_job_lease(
        "proj_lease", lease_kind="active_job_lease", holder_run_id="run-d", ttl_seconds=45
    )
    svc.release_job_lease("proj_lease", lease_key=lease_key, holder_run_id="run-d")


def test_wal_mount_guard_and_proc_stat_parsing(tmp_path: Path) -> None:
    linux_mounts = "\n".join(
        [
            "/dev/nvme0n1p2 / ext4 rw,relatime 0 0",
            "tmpfs /tmp tmpfs rw,nosuid,nodev 0 0",
            "/dev/nvme1n1 /mnt/local_ssd ext4 rw,relatime 0 0",
            "nas.corp:/exports/dv /mnt/nas_share nfs4 rw 0 0",
            "//fileserver/team /media/smb cifs rw 0 0",
            "C:\\ /mnt/c drvfs rw,noatime 0 0",
            "drvfs /mnt/d 9p rw 0 0",
        ]
    )
    # Safe local paths (no false positives on /tmp or local /mnt/local_ssd)
    check_wal_filesystem_safe("/tmp/opendv_ws", mounts_text=linux_mounts, platform_name="linux")
    check_wal_filesystem_safe(
        "/mnt/local_ssd/opendv_ws", mounts_text=linux_mounts, platform_name="linux"
    )

    for unsafe in ("/mnt/nas_share/proj", "/media/smb/proj", "/mnt/c/Users/dev/proj", "/mnt/d/work"):
        with pytest.raises(OpenDVError) as exc_info:
            check_wal_filesystem_safe(unsafe, mounts_text=linux_mounts, platform_name="linux")
        assert exc_info.value.error_code == ErrorCode.UNSAFE_WAL_FILESYSTEM

    # Windows paths: UNC & DRIVE_REMOTE/DRIVE_CDROM blocked; \\?\C:\... allowed
    check_wal_filesystem_safe(
        "C:\\Users\\dev\\proj",
        drive_type_fn=lambda _root: 3,
        platform_name="win32",
    )
    check_wal_filesystem_safe(
        "\\\\?\\C:\\Users\\dev\\proj",
        drive_type_fn=lambda _root: 3,
        platform_name="win32",
    )
    for unc in (
        "\\\\fileserver\\share\\proj",
        "//fileserver/share/proj",
        "\\\\?\\UNC\\srv\\s",
        "\\\\?\\unc\\server\\share\\ws",
        "\\\\?\\Unc\\server\\share\\ws",
        "//?/unc/server/share/ws",
        "//?/Unc/server/share/ws",
    ):
        with pytest.raises(OpenDVError) as exc_info:
            check_wal_filesystem_safe(unc, drive_type_fn=lambda _r: 3, platform_name="win32")
        assert exc_info.value.error_code == ErrorCode.UNSAFE_WAL_FILESYSTEM

    for bad_drive_type in (4, 5):
        with pytest.raises(OpenDVError) as exc_info:
            check_wal_filesystem_safe(
                "Z:\\proj",
                drive_type_fn=lambda _r, dt=bad_drive_type: dt,
                platform_name="win32",
            )
        assert exc_info.value.error_code == ErrorCode.UNSAFE_WAL_FILESYSTEM

    # Verify /proc/<pid>/stat parsing handles process names with spaces & parens via rfind(")")
    stat_line = (
        "4242 (my (weird) proc) S 1 4242 4242 0 -1 4194304 100 0 0 0 1 0 0 0 20 0 1 0 "
        "987654321 1024 10 0 0 0 0 0 0 0 0 0 0 0 0 17 0 0 0 0 0 0"
    )
    assert parse_linux_proc_stat(stat_line) == ("S", 987654321)


def test_sqlite_run_events_pagination_pruning_and_agent_ports(tmp_path: Path) -> None:
    svc, _, rt_store = _make_project_service(tmp_path)
    svc.init_project("proj_ports", "asset_management", ProjectSettingsSnapshot())

    sink = ServiceRunEventSink(rt_store, "proj_ports")
    reader = ServiceControlSignalReader(rt_store, "proj_ports")
    ckpt_store = ServiceRunCheckpointStore(rt_store, "proj_ports", project_service=svc)

    for seq in (1, 2, 3):
        sink.emit(
            RunStreamEvent(
                seq=seq,
                run_id="run-x",
                ts=datetime.now(tz=UTC).isoformat(),
                event_type="STAGE_UPDATE",
                step="step6",
                payload={"attempt": seq},
            )
        )

    page1 = rt_store.tail_run_events("proj_ports", "run-x", since_seq=0, limit=2)
    assert [e.seq for e in page1.events] == [1, 2]
    assert page1.next_since_seq == 2

    page2 = rt_store.tail_run_events("proj_ports", "run-x", since_seq=2, limit=2)
    assert [e.seq for e in page2.events] == [3]
    assert page2.next_since_seq is None

    # 10,000-row retention pruned at 100-row intervals (seq > 10_000 and seq % 100 == 0),
    # while exempting milestone STAGE_UPDATE / RUN_COMPLETED / RUN_FAILED events.
    base_ev = RunStreamEvent(
        seq=1,
        run_id="run-prune",
        ts="2026-01-01T00:00:00Z",
        event_type="TEXT_DELTA",
        step="step6",
        payload={},
    )
    rt_store.append_run_event("proj_ports", base_ev)
    conn = sqlite3.connect(str(rt_store.db_path))
    try:
        rows = [
            (
                "proj_ports",
                "run-prune",
                s,
                "2026-01-01T00:00:00Z",
                "TEXT_DELTA",
                "step6",
                base_ev.model_copy(update={"seq": s}).model_dump_json(),
            )
            for s in range(2, 10_100)
        ]
        conn.executemany(
            "INSERT INTO run_events (project_id, run_id, seq, ts, event_type, step, payload_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.commit()
    finally:
        conn.close()

    last_seq = rt_store.append_run_event(
        "proj_ports", base_ev.model_copy(update={"seq": 10_100})
    )
    assert last_seq == 10_100
    pruned_page = rt_store.tail_run_events("proj_ports", "run-prune", since_seq=0)
    assert len(pruned_page.events) == 10_000
    assert pruned_page.events[0].seq == 101
    assert pruned_page.events[-1].seq == 10_100

    # ControlSignalReader must track per-run offset monotonically without replay
    sig1 = ControlSignalRecord(
        signal_id="sig-1",
        run_id="run-x",
        action="hint",
        hint="Use ISIN",
        created_at=datetime.now(tz=UTC).isoformat(),
    )
    sig2 = ControlSignalRecord(
        signal_id="sig-2",
        run_id="run-x",
        action="pause",
        created_at=datetime.now(tz=UTC).isoformat(),
    )
    rt_store.append_control_signal("proj_ports", sig1)
    rt_store.append_control_signal("proj_ports", sig2)

    last_sig_seq = [0]
    hints: list[str] = []
    paused, _, _, _, _ = poll_control_signals(
        reader,
        run_id="run-x",
        last_signal_seq=last_sig_seq,
        budget=STEP4_DEFAULT_BUDGET,
        hints=hints,
    )
    assert paused is True
    assert hints == ["Use ISIN"]
    assert last_sig_seq[0] == 2

    # Second poll MUST return empty (no replay!)
    paused2, _, _, _, _ = poll_control_signals(
        reader,
        run_id="run-x",
        last_signal_seq=last_sig_seq,
        budget=STEP4_DEFAULT_BUDGET,
        hints=hints,
    )
    assert paused2 is False
    assert hints == ["Use ISIN"]

    # RunCheckpointStore + lease release via ProjectService
    svc.claim_job_lease(
        "proj_ports", lease_kind="active_job_lease", holder_run_id="run-x", ttl_seconds=60
    )
    ckpt = RunCheckpointRecord(
        run_id="run-x",
        step="step6",
        phase="S6-02",
        status="HOLD_CHECKPOINTED",
        last_seq=3,
        ontology_rev_id="v1.0.0",
        sources_fingerprint="c" * 64,
        pending_questions=[],
        budget_turns_used=1,
        budget_tokens_used=100,
        token_count_source="estimated",
    )
    ckpt_store.save_checkpoint(ckpt)
    loaded = ckpt_store.load_checkpoint("run-x")
    assert loaded is not None and loaded.status == "HOLD_CHECKPOINTED"

    snap = AttemptSnapshotSpec(
        attempt=1,
        ir_sha256="d" * 64,
        energy_e=0,
        draft_ir=DraftVaultIR(project_id="proj_ports", ontology_version="1.0.0", wave_number=1),
    )
    ckpt_store.save_attempt_snapshot("run-x", snap)
    ckpt_store.release_active_lease("run-x")
    assert svc.list_leases("proj_ports") == []


def test_user_state_env_and_workspace_containment(tmp_path: Path) -> None:
    win_dir = resolve_user_state_dir(
        env={"LOCALAPPDATA": "C:\\Users\\alice\\AppData\\Local"},
        platform_name="nt",
    )
    assert win_dir == Path("C:\\Users\\alice\\AppData\\Local") / "opendv"

    linux_dir = resolve_user_state_dir(
        env={"XDG_STATE_HOME": "/var/lib/alice-state"},
        platform_name="posix",
    )
    assert linux_dir == Path("/var/lib/alice-state/opendv")

    ws_root = tmp_path / "allowed"
    ws_root.mkdir()
    target = ws_root / "sub"
    target.mkdir()
    assert validate_workspace_containment(target, allowed_roots=[ws_root]) == Path(
        os.path.realpath(target)
    )

    outside = tmp_path / "outside"
    outside.mkdir()
    with pytest.raises(OpenDVError) as exc_info:
        validate_workspace_containment(outside, allowed_roots=[ws_root])
    assert exc_info.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    with pytest.raises(OpenDVError) as remote_exc:
        validate_workspace_containment(target, allowed_roots=[ws_root], is_remote_request=True)
    assert remote_exc.value.error_code == ErrorCode.LOOPBACK_ORIGIN_FORBIDDEN


def test_sqlite_run_events_unicode_and_corrupt_payload_handling(tmp_path: Path) -> None:
    svc, _, rt_store = _make_project_service(tmp_path)
    svc.init_project("proj_utf8", "asset_management", ProjectSettingsSnapshot())

    rt_store.append_run_event(
        "proj_utf8",
        RunStreamEvent(
            seq=1,
            run_id="run-utf8",
            ts="2026-01-01T00:00:00Z",
            event_type="STAGE_UPDATE",
            step="step6",
            payload={"m": "\u20ac"},
        ),
    )

    page = rt_store.tail_run_events("proj_utf8", "run-utf8", since_seq=0, limit=10)
    assert [e.seq for e in page.events] == [1]
    assert page.events[0].payload == {"m": "\u20ac"}

    # A corrupt payload_json row in run_events must fail closed rather than be silently skipped
    conn = sqlite3.connect(str(rt_store.db_path))
    try:
        conn.execute(
            "INSERT INTO run_events (project_id, run_id, seq, ts, event_type, step, payload_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("proj_utf8", "run-utf8", 2, "2026-01-01T00:00:01Z", "STAGE_UPDATE", "step6", "{corrupt"),
        )
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(ValidationError):
        rt_store.tail_run_events("proj_utf8", "run-utf8", since_seq=0, limit=10)

    # Corrupt middle row followed by a valid row must also fail closed
    rt_store.append_run_event(
        "proj_utf8",
        RunStreamEvent(
            seq=3,
            run_id="run-utf8",
            ts="2026-01-01T00:00:02Z",
            event_type="STAGE_UPDATE",
            step="step6",
            payload={"ok": True},
        ),
    )
    with pytest.raises(ValidationError):
        rt_store.tail_run_events("proj_utf8", "run-utf8", since_seq=0, limit=10)


def test_anchor_workspace_path_and_containment_drive_relative_unc_whitespace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GAP-R12-2 & GAP-R12-3: anchor_workspace_path and containment reject drive-relative & whitespace UNC."""
    from opendv.service.workflows._modeling_stateless_helpers import read_trusted_guide_file
    from opendv.service.workflows._source_docs import resolve_local_source_path
    from opendv.service.workflows.modeling_stateless import profile_sources_stateless

    ws = tmp_path / "ws"
    ws.mkdir()
    src_csv = ws / "src.csv"
    src_csv.write_text("id,val\n1,ok\n", encoding="utf-8")
    guide_md = ws / "guide.md"
    guide_md.write_text("# Domain Guide\n", encoding="utf-8")

    monkeypatch.chdir(ws)
    for roots_env in (None, str(ws)):
        if roots_env is None:
            monkeypatch.delenv("OPENDV_WORKSPACE_ROOTS", raising=False)
        else:
            monkeypatch.setenv("OPENDV_WORKSPACE_ROOTS", roots_env)

        assert anchor_workspace_path("  src.csv", ws) == ws / "src.csv"
        assert resolve_local_source_path("  src.csv", ws) == Path(os.path.realpath(src_csv))
        assert read_trusted_guide_file("  guide.md", ws) == "# Domain Guide\n"

        for bad_path in (
            "C:src.csv",
            "  C:src.csv",
            "//unc/share/x.zip",
            "  //unc/share/x.zip",
            "\\\\unc\\share\\x.zip",
            "  \\\\unc\\share\\x.zip",
        ):
            with pytest.raises(OpenDVError) as exc_vc:
                validate_workspace_containment(bad_path, allowed_roots=[ws])
            assert exc_vc.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

            with pytest.raises(OpenDVError) as exc_src:
                resolve_local_source_path(bad_path, ws)
            assert exc_src.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

            with pytest.raises(OpenDVError) as exc_guide:
                read_trusted_guide_file(bad_path, ws)
            assert exc_guide.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

            for roots_arg in (None, [ws]):
                with pytest.raises(OpenDVError) as exc_stateless:
                    profile_sources_stateless(
                        sources=[f"csv:{bad_path}"],
                        workspace_root=ws,
                        allowed_roots=roots_arg,
                    )
                assert exc_stateless.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

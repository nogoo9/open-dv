"""Conformance tests for `SqliteProjectStore` and `SqliteRuntimeStore` (`ProjectStore` & `RuntimeCoordinationStore`)."""

from __future__ import annotations

import errno
import hashlib
import os
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import ControlSignalRecord, RunStreamEvent
from opendv.models.json_hasher import sha256_jcs
from opendv.models.project import ActorKind, ProjectSettingsSnapshot, RevisionMetadata
from opendv.models.project_spi import (
    ArtifactDeleteOp,
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    ProjectHeadUpdate,
    RunRecordKind,
    RunStateRecord,
    SourceMutation,
    WaveMutation,
    WavePinOp,
    WaveRecord,
)
from opendv.project import (
    ProjectStore,
    RuntimeCoordinationStore,
    SqliteProjectStore,
    SqliteRuntimeStore,
)
from opendv.project._os.acl import replace_with_retry, verify_owner_only_permissions
from opendv.project._os.proc_fs import ProcessLiveness, current_process_start_ts, local_host_id


def _now_iso() -> str:
    return datetime.now(tz=UTC).isoformat()


def _meta(actor: ActorKind = "human", reason: str = "test") -> RevisionMetadata:
    return RevisionMetadata(actor=actor, reason=reason)


def _wave1(now: str) -> WaveRecord:
    return WaveRecord(
        wave_id="wave-1",
        wave_number=1,
        status="OPEN",
        created_at=now,
        updated_at=now,
    )


def _init_basic_project(
    store: SqliteProjectStore,
    project_id: str = "proj-alpha",
    namespace: str = "finance",
) -> None:
    now = _now_iso()
    store.replace_project(
        project_id,
        namespace,
        ProjectSettingsSnapshot(),
        waves=[_wave1(now)],
        allow_new=True,
    )


def test_spi_runtime_checkable_and_sqlite_pragmas(tmp_path: Path) -> None:
    opendv_home = tmp_path / ".opendv"
    proj_store = SqliteProjectStore(opendv_home)
    rt_store = SqliteRuntimeStore(opendv_home)

    assert isinstance(proj_store, ProjectStore)
    assert isinstance(rt_store, RuntimeCoordinationStore)

    _init_basic_project(proj_store)
    db_path = proj_store.project_db_path("proj-alpha")

    conn = sqlite3.connect(os.fspath(db_path))
    try:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == 1
        assert str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "wal"
    finally:
        conn.close()

    # Every ephemeral open inside _sqlite_ddl configures foreign_keys=ON
    with pytest.raises(OpenDVError):
        proj_store.commit_changeset(
            ProjectChangeSet(
                project_id="proj-alpha",
                required_lease_epoch=0,
                pin_revisions=[
                    WavePinOp(
                        wave_id="wave-1",
                        revision_id="missing-rev",
                        role="ontology",
                    )
                ],
            )
        )

    # idx_waves_single_open blocks a second OPEN wave
    with pytest.raises(OpenDVError) as exc_open:
        proj_store.commit_changeset(
            ProjectChangeSet(
                project_id="proj-alpha",
                required_lease_epoch=0,
                wave_mutations=[
                    WaveMutation(
                        action="insert",
                        wave_id="wave-2",
                        wave_number=2,
                        status="OPEN",
                    )
                ],
            )
        )
    assert exc_open.value.error_code == ErrorCode.REVISION_CONFLICT

    proj_store.close()
    rt_store.close()


def test_ro_reads_never_create_db_and_recover_unrecovered_wal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opendv_home = tmp_path / ".opendv"
    proj_store = SqliteProjectStore(opendv_home)
    rt_store = SqliteRuntimeStore(opendv_home)

    # Missing DB reads return empty or 404 without creating files
    assert proj_store.list_projects() == []
    assert rt_store.list_active_leases() == []
    assert rt_store.get_lease("missing") is None
    assert rt_store.poll_control_signals("proj-missing", "run-1") == []
    assert rt_store.tail_run_events("proj-missing", "run-1").events == []
    assert rt_store.get_run_state("proj-missing", "run-1", "run_state") is None
    assert rt_store.list_run_states("proj-missing", "run_state") == []

    with pytest.raises(OpenDVError) as exc_missing:
        proj_store.get_project_view("proj-missing")
    assert exc_missing.value.error_code == ErrorCode.RESOURCE_NOT_FOUND
    assert not (opendv_home / "projects" / "proj-missing").exists()
    assert not rt_store.db_path.exists()

    # Simulate unrecovered -wal on ?mode=ro by removing -shm while WAL has uncheckpointed frames
    _init_basic_project(proj_store, "proj-wal")
    db_path = proj_store.project_db_path("proj-wal")
    raw_conn = sqlite3.connect(os.fspath(db_path), isolation_level=None)
    raw_conn.execute("PRAGMA journal_mode=WAL")
    raw_conn.execute("PRAGMA wal_autocheckpoint=0")
    raw_conn.execute("BEGIN IMMEDIATE")
    raw_conn.execute(
        "UPDATE projects SET domain_namespace = 'wal_recovered' WHERE project_id = 'proj-wal'"
    )
    raw_conn.execute("COMMIT")
    raw_conn.close()

    shm_path = Path(f"{db_path}-shm")
    if shm_path.exists():
        shm_path.unlink()

    view = proj_store.get_project_view("proj-wal")
    assert view.domain_namespace == "wal_recovered"

    # Simulated ?mode=ro SQLITE_CANTOPEN triggers recover_wal_readonly -> UNSAFE_WAL_FILESYSTEM
    from opendv.project._os import proc_fs

    orig_connect = sqlite3.connect

    def _cantopen_ro_connect(target: object, *args: Any, **kwargs: Any) -> sqlite3.Connection:
        if kwargs.get("uri") and "proj-wal" in str(target):
            err = sqlite3.OperationalError("unable to open database file")
            err.sqlite_errorcode = 14
            raise err
        return orig_connect(target, *args, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr("sqlite3.connect", _cantopen_ro_connect)
    if sys.platform == "win32":
        orig_k32 = proc_fs._KERNEL32

        class _RemoteDriveKernel32:
            def GetDriveTypeW(self, _root: object) -> int:  # noqa: N802
                return 4  # DRIVE_REMOTE

            def __getattr__(self, name: str) -> object:
                return getattr(orig_k32, name)

        monkeypatch.setattr(proc_fs, "_KERNEL32", _RemoteDriveKernel32())
    else:
        orig_read_text = Path.read_text

        def _nfs_mounts(self: Path, *args: Any, **kwargs: Any) -> str:
            if str(self) == "/proc/mounts":
                return "nfs-server:/exports / nfs rw 0 0\n"
            return orig_read_text(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", _nfs_mounts)

    with pytest.raises(OpenDVError) as exc_wal:
        proj_store.get_project_view("proj-wal")
    assert exc_wal.value.error_code == ErrorCode.UNSAFE_WAL_FILESYSTEM

    # Unwritable WAL recovery (PermissionError on RW checkpoint open) -> INTERNAL_SERVER_ERROR
    monkeypatch.undo()

    def _cantopen_ro_then_perm_rw(
        target: object, *args: Any, **kwargs: Any
    ) -> sqlite3.Connection:
        if "proj-wal" in str(target):
            if kwargs.get("uri"):
                err = sqlite3.OperationalError("unable to open database file")
                err.sqlite_errorcode = 14
                raise err
            raise PermissionError("read-only filesystem")
        return orig_connect(target, *args, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr("sqlite3.connect", _cantopen_ro_then_perm_rw)
    with pytest.raises(OpenDVError) as exc_perm:
        proj_store.get_project_view("proj-wal")
    assert exc_perm.value.error_code == ErrorCode.INTERNAL_SERVER_ERROR


def test_commit_changeset_epoch_cas_waves_sources_artifacts_and_attachments(
    tmp_path: Path,
) -> None:
    opendv_home = tmp_path / ".opendv"
    store = SqliteProjectStore(opendv_home)
    _init_basic_project(store, "proj-commit", "general")

    # Stale epoch -> 409 PROJECT_JOB_ACTIVE without partial mutation
    with pytest.raises(OpenDVError) as exc_stale:
        store.commit_changeset(
            ProjectChangeSet(
                project_id="proj-commit",
                required_lease_epoch=99,
                project_updates=ProjectHeadUpdate(domain_namespace="should_not_apply"),
            )
        )
    assert exc_stale.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
    assert exc_stale.value.context is not None
    assert exc_stale.value.context["reason"] == "stale_lease_epoch"
    assert store.get_project_view("proj-commit").domain_namespace == "general"

    # Write source, JSON artifact, binary attachment (bytes + staged), and audit_log (append_only)
    ont_payload = {"concepts": ["Customer"]}
    ont_sha = sha256_jcs(ont_payload)
    prof_payload = {"source_id": "src-1", "tables": []}
    prof_sha = sha256_jcs(prof_payload)
    csv_bytes = b"id,name\n1,Alice\n"
    csv_sha = hashlib.sha256(csv_bytes).hexdigest()
    staged_file = tmp_path / "staged.pdf"
    staged_bytes = b"%PDF-1.4\n%test\n"
    staged_file.write_bytes(staged_bytes)
    staged_sha = hashlib.sha256(staged_bytes).hexdigest()

    audit_payload = {"event": "init"}
    audit_sha = sha256_jcs(audit_payload)

    res1 = store.commit_changeset(
        ProjectChangeSet(
            project_id="proj-commit",
            required_lease_epoch=0,
            bump_lease_epoch=True,
            expected_revisions={"core.ontology:default": None},
            source_mutations=[
                SourceMutation(
                    action="upsert",
                    source_id="src-1",
                    kind="csv",
                    uri_or_filename="customers.csv",
                    connector_config={"adapter_id": "csv", "display_name": "CSV"},
                    status="READY_OFFLINE",
                    table_count=1,
                    page_count=2,
                    approved_scan_pages=[1],
                )
            ],
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="ont-r1",
                    kind=ArtifactKind.ONTOLOGY,
                    key="default",
                    wave_id="wave-1",
                    content_sha256=ont_sha,
                    payload=ont_payload,
                    metadata=_meta(),
                ),
                ArtifactWriteOp(
                    revision_id="prof-r1",
                    kind=ArtifactKind.SOURCE_PROFILE,
                    key="src-1",
                    wave_id="wave-1",
                    content_sha256=prof_sha,
                    payload=prof_payload,
                    metadata=_meta(),
                ),
                ArtifactWriteOp(
                    revision_id="att-r1",
                    kind=ArtifactKind.SOURCE_ATTACHMENT,
                    key="src-1",
                    wave_id="wave-1",
                    content_sha256=csv_sha,
                    attachment_bytes=csv_bytes,
                    attachment_filename="customers.csv",
                    metadata=_meta(),
                ),
                ArtifactWriteOp(
                    revision_id="att-r2",
                    kind=ArtifactKind.SOURCE_ATTACHMENT,
                    key="src-2",
                    wave_id="wave-1",
                    content_sha256=staged_sha,
                    staged_attachment_path=str(staged_file),
                    attachment_filename="report.pdf",
                    metadata=_meta(),
                ),
                ArtifactWriteOp(
                    revision_id="aud-1",
                    kind=ArtifactKind.AUDIT_LOG,
                    key="audit-1",
                    content_sha256=audit_sha,
                    payload=audit_payload,
                    metadata=_meta("system"),
                ),
            ],
            pin_revisions=[
                WavePinOp(
                    wave_id="wave-1",
                    revision_id="prof-r1",
                    role="source_profile",
                    source_id="src-1",
                )
            ],
            project_updates=ProjectHeadUpdate(active_ontology_rev_id="ont-r1"),
        ),
        derived_heads=ProjectHeadUpdate(source_head_updates={"src-1": ("prof-r1", None)}),
    )
    assert res1.lease_fence_epoch == 1
    assert len(res1.committed_revisions) == 5

    # Verify attachment permissions, stream read, and traversal rejection
    att_env = store.get_artifact("proj-commit", revision_id="att-r1")
    assert att_env.attachment_ref == "sources/src-1/att-r1/customers.csv"
    att_disk = store.project_dir("proj-commit") / "sources" / "src-1" / "att-r1" / "customers.csv"
    assert verify_owner_only_permissions(att_disk) is True
    with store.open_attachment("proj-commit", att_env.attachment_ref) as fh:
        assert fh.read() == csv_bytes
    att_staged = store.get_artifact("proj-commit", revision_id="att-r2")
    assert att_staged.attachment_ref is not None
    with store.open_attachment("proj-commit", att_staged.attachment_ref) as fh2:
        assert fh2.read() == staged_bytes

    with pytest.raises(OpenDVError) as exc_trav:
        store.open_attachment("proj-commit", "sources/../project.sqlite")
    assert exc_trav.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    # Open-wave pin does NOT lock source (`locked_in_wave` is None strictly until SEALED)
    view1 = store.get_project_view("proj-commit")
    assert view1.lease_fence_epoch == 1
    assert view1.sources[0].locked_in_wave is None
    assert view1.sources[0].page_count == 2
    assert view1.sources[0].approved_scan_pages == [1]

    # append_only stored with is_active=False and rejected on (kind, key) get_artifact
    aud_env = store.get_artifact("proj-commit", revision_id="aud-1")
    assert aud_env.is_active is False
    with pytest.raises(OpenDVError) as exc_append:
        store.get_artifact("proj-commit", kind=ArtifactKind.AUDIT_LOG, key="audit-1")
    assert exc_append.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    # CAS mismatch -> 409 REVISION_CONFLICT
    with pytest.raises(OpenDVError) as exc_cas:
        store.commit_changeset(
            ProjectChangeSet(
                project_id="proj-commit",
                required_lease_epoch=1,
                expected_revisions={"core.ontology:default": "wrong-rev"},
            )
        )
    assert exc_cas.value.error_code == ErrorCode.REVISION_CONFLICT

    # Seal wave-1, verify WaveMutation model_fields_set clearing/preserving, and ArtifactDeleteOp FK guard
    now = _now_iso()
    res_seal = store.commit_changeset(
        ProjectChangeSet(
            project_id="proj-commit",
            required_lease_epoch=1,
            wave_mutations=[
                WaveMutation(
                    action="update",
                    wave_id="wave-1",
                    status="SEALED",
                    certification_status="CERTIFIED",
                    ontology_rev_id="ont-r1",
                    frozen_source_consent={"src-1": [1]},
                    sealed_at=now,
                )
            ],
            source_mutations=[
                SourceMutation(
                    action="update_consent",
                    source_id="src-1",
                    approved_scan_pages=[1, 2],
                )
            ],
            project_updates=ProjectHeadUpdate(
                open_wave_id=None,
                latest_sealed_wave_id="wave-1",
            ),
        )
    )
    assert res_seal.sealed_wave_id == "wave-1"

    view2 = store.get_project_view("proj-commit")
    assert view2.open_wave_id is None
    assert view2.latest_sealed_wave_id == "wave-1"
    assert view2.sources[0].locked_in_wave == "wave-1"
    assert view2.sources[0].approved_scan_pages == [1, 2]
    assert view2.waves[0].frozen_source_consent == {"src-1": [1]}

    # Deleting pinned revision blocked by wave_pinned_revisions FK -> 409 WAVE_SEALED
    with pytest.raises(OpenDVError) as exc_del_pin:
        store.commit_changeset(
            ProjectChangeSet(
                project_id="proj-commit",
                required_lease_epoch=1,
                artifact_deletes=[ArtifactDeleteOp(revision_id="prof-r1")],
            )
        )
    assert exc_del_pin.value.error_code == ErrorCode.WAVE_SEALED

    # Deleting unpinned revision succeeds, and clearing nullable field via model_fields_set works
    store.commit_changeset(
        ProjectChangeSet(
            project_id="proj-commit",
            required_lease_epoch=1,
            artifact_deletes=[ArtifactDeleteOp(revision_id="aud-1")],
            wave_mutations=[
                WaveMutation(
                    action="update",
                    wave_id="wave-1",
                    evolution_lock_rev_id=None,
                )
            ],
        )
    )
    assert store.get_project_view("proj-commit").waves[0].certification_status == "CERTIFIED"


def test_list_artifacts_pagination_and_wave_pins(tmp_path: Path) -> None:
    store = SqliteProjectStore(tmp_path / ".opendv")
    _init_basic_project(store, "proj-page")
    writes = [
        ArtifactWriteOp(
            revision_id=f"aud-{i}",
            kind=ArtifactKind.AUDIT_LOG,
            key=f"k-{i}",
            wave_id="wave-1",
            run_id="run-a" if i % 2 == 0 else "run-b",
            content_sha256=sha256_jcs({"n": i}),
            payload={"n": i},
            metadata=_meta(),
        )
        for i in range(5)
    ]
    store.commit_changeset(
        ProjectChangeSet(
            project_id="proj-page",
            required_lease_epoch=0,
            artifact_writes=writes,
            pin_revisions=[
                WavePinOp(wave_id="wave-1", revision_id="aud-0", role="vault_waiver")
            ],
        )
    )
    p1 = store.list_artifacts("proj-page", kind=ArtifactKind.AUDIT_LOG, limit=2)
    assert len(p1.items) == 2
    assert p1.total_count == 5
    assert p1.next_cursor is not None
    assert p1.items[0].payload is None

    p2 = store.list_artifacts(
        "proj-page", kind=ArtifactKind.AUDIT_LOG, cursor=p1.next_cursor, limit=2, include_payload=True
    )
    assert len(p2.items) == 2
    assert p2.items[0].payload == {"n": 2}
    assert p2.next_cursor is not None

    p3 = store.list_artifacts("proj-page", kind=ArtifactKind.AUDIT_LOG, cursor=p2.next_cursor, limit=2)
    assert len(p3.items) == 1
    assert p3.next_cursor is None

    assert len(store.list_artifacts("proj-page", run_id="run-a").items) == 3
    assert store.list_wave_pins("proj-page", "wave-1") == [
        WavePinOp(wave_id="wave-1", revision_id="aud-0", role="vault_waiver", source_id=None)
    ]

    with pytest.raises(OpenDVError) as exc_bad_cursor:
        store.list_artifacts("proj-page", cursor="not-valid-base64!")
    assert exc_bad_cursor.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT


def test_replace_project_swap_and_rollback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = SqliteProjectStore(tmp_path / ".opendv")
    with pytest.raises(OpenDVError) as exc_missing:
        store.replace_project("proj-rep", "finance", ProjectSettingsSnapshot(), allow_new=False)
    assert exc_missing.value.error_code == ErrorCode.RESOURCE_NOT_FOUND

    now = _now_iso()
    v1 = store.replace_project(
        "proj-rep",
        "finance",
        ProjectSettingsSnapshot(),
        waves=[_wave1(now)],
        allow_new=True,
    )
    assert v1.lease_fence_epoch == 0

    # Existing project replacement bumps epoch and swaps atomically
    v2 = store.replace_project(
        "proj-rep",
        "healthcare",
        ProjectSettingsSnapshot(),
        waves=[_wave1(now)],
        required_lease_epoch=0,
        allow_new=False,
    )
    assert v2.domain_namespace == "healthcare"
    assert v2.lease_fence_epoch == 1

    # Simulated failure on staging -> target swap rolls back .backup-replace-* cleanly
    orig_replace = os.replace

    def _fail_second_swap(src: Any, dst: Any) -> None:
        if Path(src).name.startswith(".staging-") and Path(dst).name == "proj-rep":
            raise OSError(errno.EXDEV, "simulated rename failure")
        orig_replace(src, dst)

    monkeypatch.setattr(os, "replace", _fail_second_swap)
    with pytest.raises(OSError, match="simulated rename failure"):
        store.replace_project(
            "proj-rep",
            "should_rollback",
            ProjectSettingsSnapshot(),
            waves=[_wave1(now)],
            allow_new=False,
        )
    monkeypatch.undo()
    assert store.get_project_view("proj-rep").domain_namespace == "healthcare"
    assert list(store.projects_root.glob(".backup-replace-*")) == []
    assert list(store.projects_root.glob(".staging-*")) == []


def test_delete_corrupt_busy_diagnostics_and_verify_integrity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opendv_home = tmp_path / ".opendv"
    store = SqliteProjectStore(opendv_home)
    _init_basic_project(store, "proj-ok")

    # Healthy delete + resumed deleting_at IS NOT NULL delete
    _init_basic_project(store, "proj-del")
    db_del = store.project_db_path("proj-del")
    conn = sqlite3.connect(os.fspath(db_del))
    conn.execute("UPDATE projects SET deleting_at = ? WHERE project_id = 'proj-del'", (_now_iso(),))
    conn.commit()
    conn.close()
    # Tombstoned projects raise 404 on get_project_view and are skipped by list_projects
    assert [p.project_id for p in store.list_projects()] == ["proj-ok"]
    with pytest.raises(OpenDVError) as exc_tomb:
        store.get_project_view("proj-del")
    assert exc_tomb.value.error_code == ErrorCode.RESOURCE_NOT_FOUND
    store.mark_deleting_and_remove("proj-del", allow_corrupt=False)
    assert not (store.projects_root / "proj-del").exists()

    # Corrupt DB: allow_corrupt=False fails; allow_corrupt=True quarantines
    _init_basic_project(store, "proj-bad")
    bad_db = store.project_db_path("proj-bad")
    bad_db.write_bytes(b"NOT A SQLITE DATABASE HEADER AT ALL")
    assert [p.project_id for p in store.list_projects()] == ["proj-ok"]
    with pytest.raises(OpenDVError) as exc_corrupt_view:
        store.get_project_view("proj-bad")
    assert exc_corrupt_view.value.error_code == ErrorCode.INTERNAL_SERVER_ERROR
    with pytest.raises(OpenDVError):
        store.mark_deleting_and_remove("proj-bad", allow_corrupt=False)

    # Leftover dirs + obsolete root sqlite surfaced in diagnostics()
    (store.projects_root / ".trash-old").mkdir()
    (store.projects_root / ".staging-old").mkdir()
    (store.projects_root / ".backup-replace-old").mkdir()
    (opendv_home / "project.sqlite").write_bytes(b"")
    diag = store.diagnostics()
    assert diag.total_projects == 1
    assert len(diag.degraded_projects) == 1
    assert diag.degraded_projects[0].project_id == "proj-bad"
    assert diag.leftover_trash_dirs == [".trash-old"]
    assert diag.leftover_staging_dirs == [".staging-old"]
    assert diag.leftover_backup_dirs == [".backup-replace-old"]
    assert diag.obsolete_root_sqlite is True

    store.mark_deleting_and_remove("proj-bad", allow_corrupt=True)
    assert not (store.projects_root / "proj-bad").exists()

    # SQLITE_BUSY must NEVER be treated as corrupt even when allow_corrupt=True
    orig_connect = sqlite3.connect

    def _busy_open(target: object, *args: Any, **kwargs: Any) -> sqlite3.Connection:
        if "proj-ok" in str(target):
            err = sqlite3.OperationalError("database is locked")
            err.sqlite_errorcode = 5
            raise err
        return orig_connect(target, *args, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr("sqlite3.connect", _busy_open)
    with pytest.raises(OpenDVError) as exc_busy:
        store.mark_deleting_and_remove("proj-ok", allow_corrupt=True)
    assert exc_busy.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
    monkeypatch.undo()
    assert (store.projects_root / "proj-ok").exists()

    # verify_integrity detects JCS & attachment tampering
    payload = {"a": 1}
    att_bytes = b"raw-data"

    store.commit_changeset(
        ProjectChangeSet(
            project_id="proj-ok",
            required_lease_epoch=0,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="ont-1",
                    kind=ArtifactKind.ONTOLOGY,
                    key="default",
                    content_sha256=sha256_jcs(payload),
                    payload=payload,
                    metadata=_meta(),
                ),
                ArtifactWriteOp(
                    revision_id="att-1",
                    kind=ArtifactKind.SOURCE_ATTACHMENT,
                    key="s1",
                    content_sha256=hashlib.sha256(att_bytes).hexdigest(),
                    attachment_bytes=att_bytes,
                    attachment_filename="a.csv",
                    metadata=_meta(),
                ),
            ],
        )
    )
    ok, errs = store.verify_integrity("proj-ok")
    assert ok is True
    assert errs == []

    # Tamper attachment on disk and JSON payload in SQLite
    att_file = store.project_dir("proj-ok") / "sources" / "s1" / "att-1" / "a.csv"
    att_file.write_bytes(b"tampered")
    c2 = sqlite3.connect(os.fspath(store.project_db_path("proj-ok")))
    c2.execute("UPDATE artifacts SET payload_json = '{\"a\":999}' WHERE revision_id = 'ont-1'")
    c2.commit()
    c2.close()
    ok2, errs2 = store.verify_integrity("proj-ok")
    assert ok2 is False
    assert len(errs2) == 2


def test_runtime_store_leases_signals_events_pruning_and_purge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opendv_home = tmp_path / ".opendv"
    host_a = local_host_id(state_dir=tmp_path / "state")
    rt = SqliteRuntimeStore(opendv_home, host_id=host_a)
    start_ts = current_process_start_ts()
    pid = os.getpid()

    # Claim active_job_lease
    lease1 = rt.claim_lease(
        "proj-rt",
        lease_key="active_job_lease:proj-rt",
        lease_kind="active_job_lease",
        target_id=None,
        holder_run_id="run-1",
        holder_pid=pid,
        process_start_ts=start_ts,
        host_id=host_a,
        ttl_seconds=60,
        harness_provider="agy",
        step="step6",
        lease_epoch=1,
    )
    assert lease1.holder_run_id == "run-1"
    assert len(rt.list_active_leases(project_id="proj-rt")) == 1

    # Conflict from different run_id
    with pytest.raises(OpenDVError) as exc_conf:
        rt.claim_lease(
            "proj-rt",
            lease_key="active_job_lease:proj-rt",
            lease_kind="active_job_lease",
            target_id=None,
            holder_run_id="run-2",
            holder_pid=pid,
            process_start_ts=start_ts,
            host_id=host_a,
            ttl_seconds=60,
        )
    assert exc_conf.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE

    # Cross-host lease stays TTL-governed (even with fake PID)
    rt.claim_lease(
        "proj-rt",
        lease_key="active_job_lease:proj-foreign",
        lease_kind="active_job_lease",
        target_id=None,
        holder_run_id="run-foreign",
        holder_pid=99999999,
        process_start_ts=123,
        host_id="remote-host-uuid",
        ttl_seconds=60,
    )
    assert rt.get_lease("active_job_lease:proj-foreign") is not None
    assert any(l.lease_key == "active_job_lease:proj-foreign" for l in rt.list_active_leases())

    # Same-host INACCESSIBLE probe stays TTL-governed; DEAD probe allows reclaim
    from opendv.project._os import proc_fs

    inacc_pid = 888_888
    with sqlite3.connect(os.fspath(rt.db_path)) as rt_conn:
        rt_conn.execute(
            "UPDATE leases SET holder_pid = ? WHERE lease_key = 'active_job_lease:proj-rt'",
            (inacc_pid,),
        )
        rt_conn.commit()

    if sys.platform == "win32":
        orig_k32 = proc_fs._KERNEL32

        class _InaccessibleKernel32:
            def OpenProcess(self, access: object, inherit: object, probe_pid: int) -> int:  # noqa: N802
                import ctypes

                if int(probe_pid) == inacc_pid:
                    ctypes.set_last_error(5)  # ERROR_ACCESS_DENIED
                    return 0
                return int(orig_k32.OpenProcess(access, inherit, probe_pid))

            def __getattr__(self, name: str) -> object:
                return getattr(orig_k32, name)

        monkeypatch.setattr(proc_fs, "_KERNEL32", _InaccessibleKernel32())
    else:
        orig_read_text = Path.read_text

        def _eperm_read_text(self: Path, *args: Any, **kwargs: Any) -> str:
            if str(self) == f"/proc/{inacc_pid}/stat":
                raise PermissionError("EPERM")
            return orig_read_text(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", _eperm_read_text)

    with pytest.raises(OpenDVError):
        rt.claim_lease(
            "proj-rt",
            lease_key="active_job_lease:proj-rt",
            lease_kind="active_job_lease",
            target_id=None,
            holder_run_id="run-2",
            holder_pid=pid,
            process_start_ts=start_ts,
            host_id=host_a,
            ttl_seconds=60,
        )
    monkeypatch.undo()

    dead_proc = subprocess.Popen([sys.executable, "-c", "pass"])
    dead_proc.wait(timeout=10)
    with sqlite3.connect(os.fspath(rt.db_path)) as rt_conn:
        rt_conn.execute(
            "UPDATE leases SET holder_pid = ? WHERE lease_key = 'active_job_lease:proj-rt'",
            (dead_proc.pid,),
        )
        rt_conn.commit()

    reclaimed = rt.claim_lease(
        "proj-rt",
        lease_key="active_job_lease:proj-rt",
        lease_kind="active_job_lease",
        target_id=None,
        holder_run_id="run-2",
        holder_pid=pid,
        process_start_ts=start_ts,
        host_id=host_a,
        ttl_seconds=60,
    )
    assert reclaimed.holder_run_id == "run-2"

    # renew_lease: fail-closed on missing, mismatch, or expired
    renewed = rt.renew_lease(
        "proj-rt",
        lease_key="active_job_lease:proj-rt",
        holder_run_id="run-2",
        ttl_seconds=120,
    )
    assert renewed.holder_run_id == "run-2"
    with pytest.raises(OpenDVError) as exc_miss:
        rt.renew_lease("proj-rt", lease_key="nope", holder_run_id="run-2", ttl_seconds=60)
    assert exc_miss.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
    assert exc_miss.value.context == {"lease_key": "nope", "reason": "lease_missing_or_expired"}
    with pytest.raises(OpenDVError) as exc_mismatch:
        rt.renew_lease(
            "proj-rt",
            lease_key="active_job_lease:proj-rt",
            holder_run_id="wrong",
            ttl_seconds=60,
        )
    assert exc_mismatch.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE

    # Force expiry in DB and confirm renew_lease fails closed
    expired_iso = (datetime.now(tz=UTC) - timedelta(seconds=10)).isoformat()
    c_rt = sqlite3.connect(os.fspath(rt.db_path))
    c_rt.execute(
        "UPDATE leases SET expires_at = ? WHERE lease_key = 'active_job_lease:proj-rt'",
        (expired_iso,),
    )
    c_rt.commit()
    c_rt.close()
    with pytest.raises(OpenDVError) as exc_exp:
        rt.renew_lease(
            "proj-rt",
            lease_key="active_job_lease:proj-rt",
            holder_run_id="run-2",
            ttl_seconds=60,
        )
    assert exc_exp.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
    assert exc_exp.value.context is not None
    assert exc_exp.value.context["reason"] == "lease_missing_or_expired"

    # Multi-reader duckdb_export_read coexistence vs duckdb_write mutual exclusion
    rt.claim_lease(
        "proj-rt",
        lease_key="duckdb_export_read:proj-rt:t1:r1",
        lease_kind="duckdb_export_read",
        target_id="t1",
        holder_run_id="reader-1",
        holder_pid=pid,
        process_start_ts=start_ts,
        host_id=host_a,
        ttl_seconds=60,
    )
    rt.claim_lease(
        "proj-rt",
        lease_key="duckdb_export_read:proj-rt:t1:r2",
        lease_kind="duckdb_export_read",
        target_id="t1",
        holder_run_id="reader-2",
        holder_pid=pid,
        process_start_ts=start_ts,
        host_id=host_a,
        ttl_seconds=60,
    )
    with pytest.raises(OpenDVError) as exc_dw:
        rt.claim_lease(
            "proj-rt",
            lease_key="duckdb_write:proj-rt:t1",
            lease_kind="duckdb_write",
            target_id="t1",
            holder_run_id="writer-1",
            holder_pid=pid,
            process_start_ts=start_ts,
            host_id=host_a,
            ttl_seconds=60,
        )
    assert exc_dw.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE

    rt.release_lease("proj-rt", lease_key="duckdb_export_read:proj-rt:t1:r1")
    rt.release_lease("proj-rt", lease_key="duckdb_export_read:proj-rt:t1:r2")
    rt.claim_lease(
        "proj-rt",
        lease_key="duckdb_write:proj-rt:t1",
        lease_kind="duckdb_write",
        target_id="t1",
        holder_run_id="writer-1",
        holder_pid=pid,
        process_start_ts=start_ts,
        host_id=host_a,
        ttl_seconds=60,
    )
    with pytest.raises(OpenDVError):
        rt.claim_lease(
            "proj-rt",
            lease_key="duckdb_export_read:proj-rt:t1:r3",
            lease_kind="duckdb_export_read",
            target_id="t1",
            holder_run_id="reader-3",
            holder_pid=pid,
            process_start_ts=start_ts,
            host_id=host_a,
            ttl_seconds=60,
        )

    # control_signals
    s1 = rt.append_control_signal(
        "proj-rt",
        ControlSignalRecord(signal_id="sig-1", run_id="run-1", action="pause", created_at=_now_iso()),
    )
    s2 = rt.append_control_signal(
        "proj-rt",
        ControlSignalRecord(signal_id="sig-2", run_id="run-1", action="hint", hint="go", created_at=_now_iso()),
    )
    assert s2 > s1
    assert [s.signal_id for s in rt.poll_control_signals("proj-rt", "run-1")] == ["sig-1", "sig-2"]
    assert [s.signal_id for s in rt.poll_control_signals("proj-rt", "run-1", after_seq=s1)] == ["sig-2"]

    # run_state_records across all 4 kinds
    run_kinds: tuple[RunRecordKind, ...] = (
        "run_state",
        "run_checkpoint",
        "attempt_snapshot",
        "cegar_result",
    )
    for idx, kind in enumerate(run_kinds):
        rt.upsert_run_state(
            RunStateRecord(
                project_id="proj-rt",
                run_id="run-1",
                record_kind=kind,
                seq=idx,
                payload_json="{}",
                updated_at=_now_iso(),
            )
        )
        assert rt.get_run_state("proj-rt", "run-1", kind) is not None
        assert len(rt.list_run_states("proj-rt", kind, run_id="run-1")) == 1

    # run_events pagination & 10,000-row pruning at seq=10_100
    for seq in range(1, 5):
        rt.append_run_event(
            "proj-rt",
            RunStreamEvent(
                seq=seq,
                run_id="run-page",
                ts=_now_iso(),
                event_type="STAGE_UPDATE",
                step="step6",
                payload={"i": seq},
            ),
        )
    ev_p1 = rt.tail_run_events("proj-rt", "run-page", since_seq=0, limit=2)
    assert [e.seq for e in ev_p1.events] == [1, 2]
    assert ev_p1.next_since_seq == 2
    ev_p2 = rt.tail_run_events("proj-rt", "run-page", since_seq=2, limit=2)
    assert [e.seq for e in ev_p2.events] == [3, 4]
    assert ev_p2.next_since_seq is None

    # Seed 10,099 rows for run-prune then trigger seq=10_100 via append_run_event
    c_prune = sqlite3.connect(os.fspath(rt.db_path))
    c_prune.executemany(
        "INSERT INTO run_events (project_id, run_id, seq, ts, event_type, step, payload_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (
                "proj-rt",
                "run-prune",
                seq,
                _now_iso(),
                "TEXT_DELTA",
                "step6",
                RunStreamEvent(
                    seq=seq,
                    run_id="run-prune",
                    ts=_now_iso(),
                    event_type="TEXT_DELTA",
                    step="step6",
                    payload={},
                ).model_dump_json(),
            )
            for seq in range(1, 10_100)
        ],
    )
    c_prune.commit()
    c_prune.close()
    pruned_seq = rt.append_run_event(
        "proj-rt",
        RunStreamEvent(
            seq=10_100,
            run_id="run-prune",
            ts=_now_iso(),
            event_type="RUN_COMPLETED",
            step="step6",
            payload={},
        ),
    )
    assert pruned_seq == 10_100
    c_check = sqlite3.connect(os.fspath(rt.db_path))
    cnt = int(
        c_check.execute(
            "SELECT COUNT(*), MIN(seq), MAX(seq) FROM run_events "
            "WHERE project_id = 'proj-rt' AND run_id = 'run-prune'"
        ).fetchone()[0]
    )
    min_max = c_check.execute(
        "SELECT MIN(seq), MAX(seq) FROM run_events "
        "WHERE project_id = 'proj-rt' AND run_id = 'run-prune'"
    ).fetchone()
    c_check.close()
    assert cnt == 10_000
    assert (int(min_max[0]), int(min_max[1])) == (101, 10_100)

    # purge_project_runtime_state isolates proj-other
    rt.append_control_signal(
        "proj-other",
        ControlSignalRecord(signal_id="sig-other", run_id="run-x", action="pause", created_at=_now_iso()),
    )
    rt_dir = rt.runtime_project_dir("proj-rt")
    (rt_dir / "targets").mkdir(parents=True, exist_ok=True)
    (rt_dir / "targets" / "out.sql").write_text("SELECT 1;", encoding="utf-8")

    rt.purge_project_runtime_state("proj-rt")
    assert not rt_dir.exists()
    assert rt.list_active_leases(project_id="proj-rt") == []
    assert rt.poll_control_signals("proj-rt", "run-1") == []
    assert rt.tail_run_events("proj-rt", "run-page").events == []
    assert rt.list_run_states("proj-rt", "run_state") == []
    assert len(rt.poll_control_signals("proj-other", "run-x")) == 1


def test_commit_changeset_staged_attachment_junction_parent_allowed_and_staged_symlink_rejected(
    tmp_path: Path,
) -> None:
    store = SqliteProjectStore(tmp_path / ".opendv")
    _init_basic_project(store, "proj-junc")

    real_parent = tmp_path / "real_stage_parent"
    real_sub = real_parent / "nested"
    real_sub.mkdir(parents=True)
    direct_bytes = b"direct-under-junction"
    nested_bytes = b"nested-under-junction"
    (real_parent / "direct.csv").write_bytes(direct_bytes)
    real_nested_file = real_sub / "payload.bin"
    real_nested_file.write_bytes(nested_bytes)

    junc_parent = tmp_path / "junc_stage_parent"
    if sys.platform == "win32":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", os.fspath(junc_parent), os.fspath(real_parent)],
            check=True,
            capture_output=True,
            text=True,
        )
    else:
        os.symlink(real_parent, junc_parent)

    res = store.commit_changeset(
        ProjectChangeSet(
            project_id="proj-junc",
            required_lease_epoch=0,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="att-junc-direct",
                    kind=ArtifactKind.SOURCE_ATTACHMENT,
                    key="src-1",
                    wave_id="wave-1",
                    content_sha256=hashlib.sha256(direct_bytes).hexdigest(),
                    staged_attachment_path=str(junc_parent / "direct.csv"),
                    attachment_filename="direct.csv",
                    metadata=_meta(),
                ),
                ArtifactWriteOp(
                    revision_id="att-junc-nested",
                    kind=ArtifactKind.SOURCE_ATTACHMENT,
                    key="src-2",
                    wave_id="wave-1",
                    content_sha256=hashlib.sha256(nested_bytes).hexdigest(),
                    staged_attachment_path=str(junc_parent / "nested" / "payload.bin"),
                    attachment_filename="payload.bin",
                    metadata=_meta(),
                ),
            ],
        )
    )
    assert res.committed_revisions == ["att-junc-direct", "att-junc-nested"]
    with store.open_attachment("proj-junc", "sources/src-1/att-junc-direct/direct.csv") as fh1:
        assert fh1.read() == direct_bytes
    with store.open_attachment("proj-junc", "sources/src-2/att-junc-nested/payload.bin") as fh2:
        assert fh2.read() == nested_bytes

    # A symlink or NTFS reparse junction at staged itself must still fail closed with 422
    staged_link = tmp_path / "staged_link.bin"
    try:
        os.symlink(real_nested_file, staged_link)
    except OSError:
        junc_target_dir = tmp_path / "staged_link_target"
        junc_target_dir.mkdir()
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", os.fspath(staged_link), os.fspath(junc_target_dir)],
            check=True,
            capture_output=True,
            text=True,
        )

    with pytest.raises(OpenDVError) as exc_sym:
        store.commit_changeset(
            ProjectChangeSet(
                project_id="proj-junc",
                required_lease_epoch=0,
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id="att-junc-self",
                        kind=ArtifactKind.SOURCE_ATTACHMENT,
                        key="src-3",
                        wave_id="wave-1",
                        content_sha256=hashlib.sha256(nested_bytes).hexdigest(),
                        staged_attachment_path=str(staged_link),
                        attachment_filename="evil.bin",
                        metadata=_meta(),
                    )
                ],
            )
        )
    assert exc_sym.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
    assert exc_sym.value.http_status == 422
    assert not (store.project_dir("proj-junc") / "sources" / "src-3").exists()


@pytest.mark.parametrize(
    "bad_revision_id",
    ["rev/nested", "CON", "rev.", "rev:ads", "rev\\win", "..", "rev*bad", "rev~1"],
)
def test_commit_changeset_invalid_revision_id_rejected_atomically(
    tmp_path: Path, bad_revision_id: str
) -> None:
    store = SqliteProjectStore(tmp_path / ".opendv")
    _init_basic_project(store, "proj-bad-rev", "general")
    payload = b"id,val\n1,2\n"
    sha = hashlib.sha256(payload).hexdigest()

    with pytest.raises(OpenDVError) as exc_info:
        store.commit_changeset(
            ProjectChangeSet(
                project_id="proj-bad-rev",
                required_lease_epoch=0,
                source_mutations=[
                    SourceMutation(
                        action="upsert",
                        source_id="src-1",
                        kind="csv",
                        uri_or_filename="data.csv",
                        connector_config={"adapter_id": "csv", "display_name": "CSV"},
                        status="READY_OFFLINE",
                    )
                ],
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id=bad_revision_id,
                        kind=ArtifactKind.SOURCE_ATTACHMENT,
                        key="src-1",
                        wave_id="wave-1",
                        content_sha256=sha,
                        attachment_bytes=payload,
                        attachment_filename="data.csv",
                        metadata=_meta(),
                    )
                ],
            )
        )
    assert exc_info.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
    assert exc_info.value.http_status == 422
    view = store.get_project_view("proj-bad-rev")
    assert view.sources == []
    assert store.list_artifacts("proj-bad-rev").items == []
    assert not (store.project_dir("proj-bad-rev") / "sources").exists()

    with pytest.raises(OpenDVError) as exc_replace:
        store.replace_project(
            "proj-bad-rev",
            "general",
            ProjectSettingsSnapshot(),
            waves=[_wave1(_now_iso())],
            artifacts=[
                ArtifactWriteOp(
                    revision_id=bad_revision_id,
                    kind=ArtifactKind.SOURCE_ATTACHMENT,
                    key="src-1",
                    wave_id="wave-1",
                    content_sha256=sha,
                    attachment_bytes=payload,
                    attachment_filename="data.csv",
                    metadata=_meta(),
                )
            ],
            allow_new=False,
        )
    assert exc_replace.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
    assert list(store.projects_root.glob(".staging-*")) == []

    if "/" not in bad_revision_id:
        with pytest.raises(OpenDVError) as exc_open:
            store.open_attachment("proj-bad-rev", f"sources/src-1/{bad_revision_id}/data.csv")
        assert exc_open.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION


def test_duplicate_revision_id_preserves_committed_binary_attachment(tmp_path: Path) -> None:
    store = SqliteProjectStore(tmp_path / ".opendv")
    _init_basic_project(store, "proj-dup-att", "general")
    orig_bytes = b"a,b\n1,2\n"
    orig_sha = hashlib.sha256(orig_bytes).hexdigest()

    store.commit_changeset(
        ProjectChangeSet(
            project_id="proj-dup-att",
            required_lease_epoch=0,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="rev-valid",
                    kind=ArtifactKind.SOURCE_ATTACHMENT,
                    key="src-valid",
                    wave_id="wave-1",
                    content_sha256=orig_sha,
                    attachment_bytes=orig_bytes,
                    attachment_filename="good.csv",
                    metadata=_meta(),
                )
            ],
        )
    )
    orig_path = store.project_dir("proj-dup-att") / "sources" / "src-valid" / "rev-valid" / "good.csv"
    assert orig_path.read_bytes() == orig_bytes

    # Re-committing duplicate revision_id must fail 409 without overwriting or deleting orig_path
    overwrite_bytes = b"OVERWRITTEN"
    with pytest.raises(OpenDVError) as exc_dup:
        store.commit_changeset(
            ProjectChangeSet(
                project_id="proj-dup-att",
                required_lease_epoch=0,
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id="rev-valid",
                        kind=ArtifactKind.SOURCE_ATTACHMENT,
                        key="src-valid",
                        wave_id="wave-1",
                        content_sha256=hashlib.sha256(overwrite_bytes).hexdigest(),
                        attachment_bytes=overwrite_bytes,
                        attachment_filename="good.csv",
                        metadata=_meta(),
                    )
                ],
            )
        )
    assert exc_dup.value.error_code == ErrorCode.REVISION_CONFLICT
    assert exc_dup.value.http_status == 409
    assert orig_path.exists()
    assert orig_path.read_bytes() == orig_bytes
    assert store.verify_integrity("proj-dup-att") == (True, [])

    # Multi-op batch with a new op followed by a duplicate op cleans up new op but preserves orig_path
    new_bytes = b"new-op-bytes"
    with pytest.raises(OpenDVError) as exc_batch:
        store.commit_changeset(
            ProjectChangeSet(
                project_id="proj-dup-att",
                required_lease_epoch=0,
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id="rev-new-1",
                        kind=ArtifactKind.SOURCE_ATTACHMENT,
                        key="src-valid",
                        wave_id="wave-1",
                        content_sha256=hashlib.sha256(new_bytes).hexdigest(),
                        attachment_bytes=new_bytes,
                        attachment_filename="new.csv",
                        metadata=_meta(),
                        deactivate_prior_active=False,
                    ),
                    ArtifactWriteOp(
                        revision_id="rev-valid",
                        kind=ArtifactKind.SOURCE_ATTACHMENT,
                        key="src-valid",
                        wave_id="wave-1",
                        content_sha256=hashlib.sha256(overwrite_bytes).hexdigest(),
                        attachment_bytes=overwrite_bytes,
                        attachment_filename="good.csv",
                        metadata=_meta(),
                        deactivate_prior_active=False,
                    ),
                ],
            )
        )
    assert exc_batch.value.error_code == ErrorCode.REVISION_CONFLICT
    new_path = store.project_dir("proj-dup-att") / "sources" / "src-valid" / "rev-new-1" / "new.csv"
    assert not new_path.exists()
    assert orig_path.exists()
    assert orig_path.read_bytes() == orig_bytes
    assert store.verify_integrity("proj-dup-att") == (True, [])

    # Direct write_attachment_for_op guard never overwrites pre-existing dest
    from opendv.project.stores._sqlite_mutations import write_attachment_for_op

    with pytest.raises(OpenDVError) as exc_preexisting:
        write_attachment_for_op(
            store.project_dir("proj-dup-att"),
            ArtifactWriteOp(
                revision_id="rev-valid",
                kind=ArtifactKind.SOURCE_ATTACHMENT,
                key="src-valid",
                wave_id="wave-1",
                content_sha256=hashlib.sha256(overwrite_bytes).hexdigest(),
                attachment_bytes=overwrite_bytes,
                attachment_filename="good.csv",
                metadata=_meta(),
            ),
            store.stop_roots,
        )
    assert exc_preexisting.value.error_code == ErrorCode.REVISION_CONFLICT
    assert orig_path.read_bytes() == orig_bytes


def test_missing_or_directory_staged_attachment_raises_opendv_error(tmp_path: Path) -> None:
    store = SqliteProjectStore(tmp_path / ".opendv")
    _init_basic_project(store, "proj-staged-err", "general")
    missing_path = tmp_path / "does-not-exist.csv"
    dir_path = tmp_path / "staged-dir"
    dir_path.mkdir()
    dummy_sha = hashlib.sha256(b"placeholder").hexdigest()

    for bad_staged, expected_code, expected_status in (
        (missing_path, ErrorCode.RESOURCE_NOT_FOUND, 404),
        (dir_path, ErrorCode.ARCHIVE_SECURITY_VIOLATION, 422),
    ):
        op = ArtifactWriteOp(
            revision_id="rev-bad-staged",
            kind=ArtifactKind.SOURCE_ATTACHMENT,
            key="src-1",
            wave_id="wave-1",
            content_sha256=dummy_sha,
            staged_attachment_path=str(bad_staged),
            attachment_filename="input.csv",
            metadata=_meta(),
        )
        with pytest.raises(OpenDVError) as exc_commit:
            store.commit_changeset(
                ProjectChangeSet(
                    project_id="proj-staged-err",
                    required_lease_epoch=0,
                    artifact_writes=[op],
                )
            )
        assert exc_commit.value.error_code == expected_code
        assert exc_commit.value.http_status == expected_status
        assert store.list_artifacts("proj-staged-err").items == []
        assert not (store.project_dir("proj-staged-err") / "sources").exists()

        with pytest.raises(OpenDVError) as exc_replace:
            store.replace_project(
                "proj-staged-err",
                "general",
                ProjectSettingsSnapshot(),
                waves=[_wave1(_now_iso())],
                artifacts=[op],
                allow_new=False,
            )
        assert exc_replace.value.error_code == expected_code
        assert exc_replace.value.http_status == expected_status
        assert list(store.projects_root.glob(".staging-*")) == []


def test_short_8_3_names_and_non_canonical_attachment_refs_rejected(tmp_path: Path) -> None:
    store = SqliteProjectStore(tmp_path / ".opendv")
    _init_basic_project(store, "proj-83-ref", "general")
    payload = b"x,y\n1,2\n"
    sha = hashlib.sha256(payload).hexdigest()

    for key, rev, fname in (
        ("src-1", "rev~1", "data.csv"),
        ("src~1", "rev-1", "data.csv"),
        ("src-1", "rev-1", "file~1.csv"),
    ):
        with pytest.raises(OpenDVError) as exc_83:
            store.commit_changeset(
                ProjectChangeSet(
                    project_id="proj-83-ref",
                    required_lease_epoch=0,
                    artifact_writes=[
                        ArtifactWriteOp(
                            revision_id=rev,
                            kind=ArtifactKind.SOURCE_ATTACHMENT,
                            key=key,
                            wave_id="wave-1",
                            content_sha256=sha,
                            attachment_bytes=payload,
                            attachment_filename=fname,
                            metadata=_meta(),
                        )
                    ],
                )
            )
        assert exc_83.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
        assert exc_83.value.http_status == 422
        assert store.list_artifacts("proj-83-ref").items == []

    for bad_ref in (
        "sources/f.csv",
        "sources/k/r/extra/f.csv",
        "sources/src-1/rev~1/f.csv",
        "sources/src-1/rev-1/file~1.csv",
    ):
        with pytest.raises(OpenDVError) as exc_ref:
            store.open_attachment("proj-83-ref", bad_ref)
        assert exc_ref.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
        assert exc_ref.value.http_status == 422

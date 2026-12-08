"""Tests for `ProjectService` concurrency, lease fencing, DuckDB locks, deletion, and sweeps."""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import RunStreamEvent
from opendv.models.json_hasher import sha256_jcs
from opendv.models.project import ProjectSettingsSnapshot, RevisionMetadata
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    WaveMutation,
)
from opendv.project import ProjectService, SqliteProjectStore, SqliteRuntimeStore
from opendv.project._os.proc_fs import ProcessLiveness, local_host_id
from opendv.project.core.waves import build_input_provenance


def _make_svc(tmp_path: Path) -> tuple[ProjectService, SqliteProjectStore, SqliteRuntimeStore]:
    opendv_home = tmp_path / ".opendv"
    user_state = tmp_path / "user_state"
    host_id = local_host_id(state_dir=user_state)
    proj_store = SqliteProjectStore(opendv_home)
    rt_store = SqliteRuntimeStore(opendv_home, host_id=host_id)
    svc = ProjectService(
        proj_store,
        rt_store,
        user_state_dir=user_state,
        host_id=host_id,
    )
    return svc, proj_store, rt_store


def _ont_op(rev_id: str, concepts: list[str], *, parent_rev_id: str | None = None) -> ArtifactWriteOp:
    payload = {"concepts": concepts}
    return ArtifactWriteOp(
        revision_id=rev_id,
        kind=ArtifactKind.ONTOLOGY,
        key="default",
        wave_id="wave-1",
        parent_rev_id=parent_rev_id,
        content_sha256=sha256_jcs(payload),
        payload=payload,
        metadata=RevisionMetadata(actor="human", reason="test"),
    )


def _audit_op(rev_id: str, key: str) -> ArtifactWriteOp:
    payload = {"event": rev_id}
    return ArtifactWriteOp(
        revision_id=rev_id,
        kind=ArtifactKind.AUDIT_LOG,
        key=key,
        content_sha256=sha256_jcs(payload),
        payload=payload,
        metadata=RevisionMetadata(actor="system", reason="test"),
        deactivate_prior_active=False,
    )


def test_job_lease_fencing_blocks_stale_worker_with_problem_context(tmp_path: Path) -> None:
    svc, _, _ = _make_svc(tmp_path)
    svc.init_project("p1", "finance", ProjectSettingsSnapshot())

    lease = svc.claim_job_lease(
        "p1",
        lease_kind="active_job_lease",
        holder_run_id="run-W1",
        ttl_seconds=60,
        harness_provider="agy",
        step="step6",
    )
    assert lease.lease_epoch == 1

    for bad_epoch, bad_holder in ((0, "run-Z"), (1, "run-Z"), (1, None)):
        with pytest.raises(OpenDVError) as exc_info:
            svc.commit_changeset(
                ProjectChangeSet(
                    project_id="p1",
                    required_lease_epoch=bad_epoch,
                    artifact_writes=[_ont_op("ont-z", ["Z"])],
                ),
                holder_run_id=bad_holder,
            )
        err = exc_info.value
        assert err.error_code == ErrorCode.PROJECT_JOB_ACTIVE
        assert err.context is not None
        assert err.context["lease_key"] == "active_job_lease:p1"
        assert err.context["holder_run_id"] == "run-W1"
        assert err.context["holder_pid"] == os.getpid()
        assert err.context["host_id"] == lease.host_id
        assert "heartbeat_at" in err.context
        assert "expires_at" in err.context
        assert "reason" in err.context

    # Matching holder + matching epoch succeeds
    res = svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=1,
            artifact_writes=[_ont_op("ont-w1", ["Customer"])],
        ),
        holder_run_id="run-W1",
    )
    assert res.lease_fence_epoch == 1
    svc.close()


def test_unleased_disjoint_commits_do_not_bump_epoch_and_cas_collides(tmp_path: Path) -> None:
    svc, _, _ = _make_svc(tmp_path)
    svc.init_project("p1", "finance", ProjectSettingsSnapshot())
    lease = svc.claim_job_lease("p1", lease_kind="active_job_lease", holder_run_id="run-1", ttl_seconds=60)
    svc.release_job_lease("p1", lease_key=lease.lease_key, holder_run_id="run-1")
    assert svc.get_project_view("p1").lease_fence_epoch == 2

    u1 = svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=2,
            bump_lease_epoch=True,
            expected_revisions={"core.ontology:default": None},
            artifact_writes=[_ont_op("ont-1", ["Customer"])],
        )
    )
    assert u1.lease_fence_epoch == 2

    tc_payload = {"dialect": "duckdb"}
    u2 = svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=2,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="tc-1",
                    kind=ArtifactKind.TARGET_CONFIG,
                    key="default",
                    content_sha256=sha256_jcs(tc_payload),
                    payload=tc_payload,
                    metadata=RevisionMetadata(actor="human", reason="cfg"),
                )
            ],
        )
    )
    assert u2.lease_fence_epoch == 2

    with pytest.raises(OpenDVError) as exc_cas:
        svc.commit_changeset(
            ProjectChangeSet(
                project_id="p1",
                required_lease_epoch=2,
                expected_revisions={"core.ontology:default": None},
                artifact_writes=[_ont_op("ont-bad", ["Bad"])],
            )
        )
    assert exc_cas.value.error_code == ErrorCode.REVISION_CONFLICT
    assert svc.get_artifact("p1", kind=ArtifactKind.ONTOLOGY, key="default").revision_id == "ont-1"
    svc.close()


def test_renew_job_lease_fail_closed_cases(tmp_path: Path) -> None:
    svc, proj_store, rt_store = _make_svc(tmp_path)
    svc.init_project("p1", "finance", ProjectSettingsSnapshot())
    lease = svc.claim_job_lease("p1", lease_kind="active_job_lease", holder_run_id="run-1", ttl_seconds=60)

    renewed = svc.renew_job_lease("p1", lease_key=lease.lease_key, holder_run_id="run-1", ttl_seconds=120)
    assert renewed.lease_epoch == 1

    # 1. Missing lease_key
    with pytest.raises(OpenDVError) as exc_missing:
        svc.renew_job_lease("p1", lease_key="active_job_lease:missing", holder_run_id="run-1", ttl_seconds=60)
    assert exc_missing.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
    assert exc_missing.value.context is not None
    assert exc_missing.value.context["reason"] == "lease_missing_or_expired"

    # 2. Mismatched holder_run_id
    with pytest.raises(OpenDVError) as exc_holder:
        svc.renew_job_lease("p1", lease_key=lease.lease_key, holder_run_id="run-other", ttl_seconds=60)
    assert exc_holder.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE

    # 3. Bumped epoch mismatch (stale lease row after out-of-band epoch bump)
    proj_store.bump_lease_fence_epoch("p1")
    with pytest.raises(OpenDVError) as exc_epoch:
        svc.renew_job_lease("p1", lease_key=lease.lease_key, holder_run_id="run-1", ttl_seconds=60)
    assert exc_epoch.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
    assert exc_epoch.value.context is not None
    assert exc_epoch.value.context["reason"] == "lease_missing_or_expired"

    # 4. Expired expires_at
    svc.release_job_lease("p1", lease_key=lease.lease_key, holder_run_id="run-1")
    lease2 = svc.claim_job_lease("p1", lease_kind="active_job_lease", holder_run_id="run-2", ttl_seconds=60)
    expired_iso = (datetime.now(tz=UTC) - timedelta(seconds=10)).isoformat()
    conn = sqlite3.connect(os.fspath(rt_store.db_path))
    conn.execute("UPDATE leases SET expires_at = ? WHERE lease_key = ?", (expired_iso, lease2.lease_key))
    conn.commit()
    conn.close()
    with pytest.raises(OpenDVError) as exc_exp:
        svc.renew_job_lease("p1", lease_key=lease2.lease_key, holder_run_id="run-2", ttl_seconds=60)
    assert exc_exp.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
    assert exc_exp.value.context is not None
    assert exc_exp.value.context["reason"] == "lease_missing_or_expired"
    svc.close()


def test_duckdb_write_and_export_read_isolation_and_no_epoch_bump(tmp_path: Path) -> None:
    svc, _, _ = _make_svc(tmp_path)
    svc.init_project("p1", "finance", ProjectSettingsSnapshot())

    r1 = svc.claim_job_lease(
        "p1", lease_kind="duckdb_export_read", target_id="t1", holder_run_id="reader-1", ttl_seconds=60
    )
    r2 = svc.claim_job_lease(
        "p1", lease_kind="duckdb_export_read", target_id="t1", holder_run_id="reader-2", ttl_seconds=60
    )
    assert r1.lease_key != r2.lease_key
    assert svc.get_project_view("p1").lease_fence_epoch == 0

    with pytest.raises(OpenDVError) as exc_wr:
        svc.claim_job_lease(
            "p1", lease_kind="duckdb_write", target_id="t1", holder_run_id="writer-1", ttl_seconds=60
        )
    assert exc_wr.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE

    for rk, rh in ((r1.lease_key, "reader-1"), (r2.lease_key, "reader-2")):
        with pytest.raises(OpenDVError) as exc_del:
            svc.delete_project("p1")
        assert exc_del.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
        svc.release_job_lease("p1", lease_key=rk, holder_run_id=rh)

    w1 = svc.claim_job_lease(
        "p1", lease_kind="duckdb_write", target_id="t1", holder_run_id="writer-1", ttl_seconds=60
    )
    assert svc.get_project_view("p1").lease_fence_epoch == 0

    with pytest.raises(OpenDVError) as exc_rd:
        svc.claim_job_lease(
            "p1", lease_kind="duckdb_export_read", target_id="t1", holder_run_id="reader-3", ttl_seconds=60
        )
    assert exc_rd.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE

    with pytest.raises(OpenDVError) as exc_rep:
        svc.replace_project("p1", "finance", ProjectSettingsSnapshot())
    assert exc_rep.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE

    svc.release_job_lease("p1", lease_key=w1.lease_key, holder_run_id="writer-1")
    assert svc.get_project_view("p1").lease_fence_epoch == 0
    svc.replace_project("p1", "finance", ProjectSettingsSnapshot())
    assert svc.get_project_view("p1").lease_fence_epoch == 1
    svc.close()


def test_dead_vs_inaccessible_and_cross_host_lease_eviction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc, _, rt_store = _make_svc(tmp_path)
    svc.init_project("p1", "finance", ProjectSettingsSnapshot())
    lease = svc.claim_job_lease("p1", lease_kind="active_job_lease", holder_run_id="run-1", ttl_seconds=60)
    assert lease.lease_epoch == 1

    import os
    import subprocess
    import sys
    from opendv.project._os import proc_fs

    rt_store.release_lease("p1", lease_key=lease.lease_key)
    inacc_pid = 888_888
    rt_store.claim_lease(
        "p1",
        lease_key="active_job_lease:p1",
        lease_kind="active_job_lease",
        target_id=None,
        holder_run_id="run-inacc",
        holder_pid=inacc_pid,
        process_start_ts=123,
        host_id=lease.host_id,
        ttl_seconds=60,
        lease_epoch=1,
    )

    # INACCESSIBLE blocks new claim and unleased commits (mock OS-boundary handle/stat lookup)
    if sys.platform == "win32":
        orig_k32 = proc_fs._KERNEL32

        class _InaccessibleKernel32:
            def OpenProcess(self, access: object, inherit: object, pid: int) -> int:  # noqa: N802
                import ctypes

                if int(pid) == inacc_pid:
                    ctypes.set_last_error(5)  # ERROR_ACCESS_DENIED
                    return 0
                return int(orig_k32.OpenProcess(access, inherit, pid))

            def __getattr__(self, name: str) -> object:
                return getattr(orig_k32, name)

        monkeypatch.setattr(proc_fs, "_KERNEL32", _InaccessibleKernel32())
    else:
        orig_read_text = Path.read_text

        def _eperm_read_text(self: Path, *a: object, **kw: object) -> str:
            if str(self) == f"/proc/{inacc_pid}/stat":
                raise PermissionError("EPERM")
            return orig_read_text(self, *a, **kw)  # type: ignore[arg-type]

        monkeypatch.setattr(Path, "read_text", _eperm_read_text)

    with pytest.raises(OpenDVError) as exc_inacc:
        svc.claim_job_lease("p1", lease_kind="active_job_lease", holder_run_id="run-2", ttl_seconds=60)
    assert exc_inacc.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
    with pytest.raises(OpenDVError):
        svc.commit_changeset(
            ProjectChangeSet(
                project_id="p1",
                required_lease_epoch=1,
                artifact_writes=[_ont_op("ont-inacc", ["X"])],
            )
        )
    monkeypatch.undo()

    # DEAD real exited child PID evicts on unleased commit with epoch bump (zero mocks)
    dead_proc = subprocess.Popen([sys.executable, "-c", "pass"])
    dead_proc.wait(timeout=10)
    rt_store.release_lease("p1", lease_key=lease.lease_key)
    rt_store.claim_lease(
        "p1",
        lease_key="active_job_lease:p1",
        lease_kind="active_job_lease",
        target_id=None,
        holder_run_id="run-dead",
        holder_pid=dead_proc.pid,
        process_start_ts=123,
        host_id=lease.host_id,
        ttl_seconds=60,
        lease_epoch=1,
    )
    res_evict = svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=1,
            artifact_writes=[_ont_op("ont-evict", ["Recovered"])],
        )
    )
    assert res_evict.lease_fence_epoch >= 2
    assert svc.list_leases("p1") == []

    # Cross-host unexpired blocks; cross-host expired evicts with epoch bump
    rt_store.claim_lease(
        "p1",
        lease_key="active_job_lease:p1",
        lease_kind="active_job_lease",
        target_id=None,
        holder_run_id="remote-run",
        holder_pid=999999,
        process_start_ts=123,
        host_id="foreign-host-uuid",
        ttl_seconds=60,
        lease_epoch=2,
    )
    with pytest.raises(OpenDVError) as exc_foreign:
        svc.commit_changeset(
            ProjectChangeSet(
                project_id="p1",
                required_lease_epoch=2,
                artifact_writes=[_ont_op("ont-f", ["F"])],
            )
        )
    assert exc_foreign.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE

    expired_iso = (datetime.now(tz=UTC) - timedelta(seconds=10)).isoformat()
    conn = sqlite3.connect(os.fspath(rt_store.db_path))
    conn.execute("UPDATE leases SET expires_at = ? WHERE lease_key = 'active_job_lease:p1'", (expired_iso,))
    conn.commit()
    conn.close()

    res_foreign_exp = svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=2,
            artifact_writes=[_ont_op("ont-f2", ["F2"], parent_rev_id="ont-evict")],
        )
    )
    assert res_foreign_exp.lease_fence_epoch == 3
    svc.close()


def test_force_release_lease_bumps_epoch_and_writes_audit_log(tmp_path: Path) -> None:
    svc, _, _ = _make_svc(tmp_path)
    svc.init_project("p1", "finance", ProjectSettingsSnapshot())
    lease = svc.claim_job_lease("p1", lease_kind="active_job_lease", holder_run_id="run-stuck", ttl_seconds=60)
    assert lease.lease_epoch == 1

    rel = svc.force_release_lease("p1", lease_key=lease.lease_key, actor="human", reason="stuck worker")
    assert rel.released is True
    assert rel.lease_fence_epoch == 2
    assert rel.audit_revision_id is not None
    assert svc.list_leases("p1") == []

    audit = svc.get_artifact("p1", revision_id=rel.audit_revision_id)
    assert audit.payload is not None
    assert audit.payload["event_type"] == "LEASE_FORCE_RELEASED"
    assert audit.payload["details"]["reason"] == "stuck worker"

    rel_absent = svc.force_release_lease("p1", lease_key=lease.lease_key, actor="human", reason="noop")
    assert rel_absent.released is False
    assert rel_absent.audit_revision_id is None
    assert rel_absent.lease_fence_epoch == 2
    svc.close()


def test_concurrent_threads_leased_and_unleased_serialization(tmp_path: Path) -> None:
    svc, _, _ = _make_svc(tmp_path)
    svc.init_project("p1", "finance", ProjectSettingsSnapshot())

    barrier = threading.Barrier(4)
    claim_results: list[str] = []
    claim_errors: list[ErrorCode] = []
    lock = threading.Lock()

    def _race_claim(idx: int) -> None:
        barrier.wait(timeout=5.0)
        try:
            res = svc.claim_job_lease(
                "p1",
                lease_kind="active_job_lease",
                holder_run_id=f"run-{idx}",
                ttl_seconds=60,
            )
            with lock:
                claim_results.append(res.holder_run_id)
        except OpenDVError as exc:
            with lock:
                claim_errors.append(exc.error_code)

    threads = [threading.Thread(target=_race_claim, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)

    assert len(claim_results) == 1
    assert claim_errors == [ErrorCode.PROJECT_JOB_ACTIVE] * 3

    svc.release_job_lease("p1", lease_key="active_job_lease:p1")
    epoch = svc.get_project_view("p1").lease_fence_epoch

    barrier2 = threading.Barrier(4)
    commit_epochs: list[int] = []
    commit_errors: list[Exception] = []

    def _race_commit(idx: int) -> None:
        barrier2.wait(timeout=5.0)
        try:
            res = svc.commit_changeset(
                ProjectChangeSet(
                    project_id="p1",
                    required_lease_epoch=epoch,
                    artifact_writes=[_audit_op(f"aud-t-{idx}", f"k-{idx}")],
                )
            )
            with lock:
                commit_epochs.append(res.lease_fence_epoch)
        except Exception as exc:  # pragma: no cover
            with lock:
                commit_errors.append(exc)

    threads2 = [threading.Thread(target=_race_commit, args=(i,)) for i in range(4)]
    for t in threads2:
        t.start()
    for t in threads2:
        t.join(timeout=10.0)

    assert commit_errors == []
    assert commit_epochs == [epoch] * 4
    assert svc.verify_project("p1").ok is True
    svc.close()


def test_delete_project_runtime_purge_tombstone_and_corrupt_recovery(tmp_path: Path) -> None:
    svc, proj_store, rt_store = _make_svc(tmp_path)
    svc.init_project("p1", "finance", ProjectSettingsSnapshot())
    svc.init_project("p2", "finance", ProjectSettingsSnapshot())
    svc.init_project("p3", "finance", ProjectSettingsSnapshot())

    # Seed runtime rows and dirs for p1, p2, p3
    for pid in ("p1", "p2", "p3"):
        rdir = rt_store.runtime_project_dir(pid)
        rdir.mkdir(parents=True, exist_ok=True)
        (rdir / "marker.txt").write_text("alive", encoding="utf-8")
        rt_store.append_run_event(
            pid,
            RunStreamEvent(
                seq=1,
                run_id="r1",
                ts=datetime.now(tz=UTC).isoformat(),
                event_type="SESSION_START",
                step="step6",
                payload={"x": 1},
            ),
        )

    # Tombstoned deleting_at rejects claim_job_lease with 404
    conn = sqlite3.connect(os.fspath(proj_store.project_db_path("p1")))
    conn.execute("UPDATE projects SET deleting_at = ? WHERE project_id = 'p1'", (datetime.now(tz=UTC).isoformat(),))
    conn.commit()
    conn.close()
    with pytest.raises(OpenDVError) as exc_tomb:
        svc.claim_job_lease("p1", lease_kind="active_job_lease", holder_run_id="run-1", ttl_seconds=60)
    assert exc_tomb.value.error_code == ErrorCode.RESOURCE_NOT_FOUND

    svc.delete_project("p1")
    assert not (proj_store.projects_root / "p1").exists()
    assert not rt_store.runtime_project_dir("p1").exists()
    assert rt_store.tail_run_events("p1", "r1").events == []

    # Corrupt p2 DB
    proj_store.project_db_path("p2").write_bytes(b"CORRUPT")
    with pytest.raises(OpenDVError):
        svc.delete_project("p2", allow_corrupt=False)
    svc.delete_project("p2", allow_corrupt=True)
    assert not (proj_store.projects_root / "p2").exists()
    assert not rt_store.runtime_project_dir("p2").exists()

    # p3 untouched; p1 re-init succeeds cleanly
    assert svc.get_project_view("p3").project_id == "p3"
    assert (rt_store.runtime_project_dir("p3") / "marker.txt").is_file()
    assert svc.init_project("p1", "finance", ProjectSettingsSnapshot()).project_id == "p1"
    svc.close()


def test_concurrent_delete_vs_init_registry_lock_safety(tmp_path: Path) -> None:
    svc, _, _ = _make_svc(tmp_path)
    svc.init_project("p-race", "finance", ProjectSettingsSnapshot())
    unexpected: list[Exception] = []
    lock = threading.Lock()

    def _initer() -> None:
        for _ in range(5):
            try:
                svc.init_project("p-race", "finance", ProjectSettingsSnapshot())
            except OpenDVError as exc:
                if exc.error_code not in (
                    ErrorCode.PROJECT_ID_CONFLICT,
                    ErrorCode.PROJECT_JOB_ACTIVE,
                ):
                    with lock:
                        unexpected.append(exc)
            except Exception as exc:  # pragma: no cover
                with lock:
                    unexpected.append(exc)

    def _deleter() -> None:
        for _ in range(5):
            try:
                svc.delete_project("p-race")
            except OpenDVError as exc:
                if exc.error_code not in (
                    ErrorCode.RESOURCE_NOT_FOUND,
                    ErrorCode.PROJECT_JOB_ACTIVE,
                ):
                    with lock:
                        unexpected.append(exc)
            except Exception as exc:  # pragma: no cover
                with lock:
                    unexpected.append(exc)

    t1 = threading.Thread(target=_initer)
    t2 = threading.Thread(target=_deleter)
    t1.start()
    t2.start()
    t1.join(timeout=15.0)
    t2.join(timeout=15.0)

    assert unexpected == []
    diag = svc.diagnostics()
    assert diag.degraded_projects == []
    svc.close()


def test_startup_sweep_1h_boundary_and_run_events_pruning(tmp_path: Path) -> None:
    opendv_home = tmp_path / ".opendv"
    user_state = tmp_path / "user_state"
    projects_root = opendv_home / "projects"
    rt_projects = opendv_home / ".runtime" / "projects"
    spill_dir = user_state / "parse_spill"
    for d in (projects_root, rt_projects, spill_dir):
        d.mkdir(parents=True, exist_ok=True)

    now = time.time()
    old_ts = now - 3700.0
    fresh_ts = now - 600.0

    stale_dirs = [
        projects_root / ".trash-old",
        projects_root / ".staging-old",
        projects_root / ".backup-replace-old",
        rt_projects / ".trash-rt-old",
        spill_dir / "old_spill",
    ]
    fresh_dirs = [
        projects_root / ".trash-fresh",
        projects_root / ".staging-fresh",
        projects_root / ".backup-replace-fresh",
        rt_projects / ".trash-rt-fresh",
        spill_dir / "fresh_spill",
    ]
    for p in stale_dirs:
        p.mkdir()
        (p / "f.txt").write_text("x", encoding="utf-8")
        os.utime(p, (old_ts, old_ts))
    for p in fresh_dirs:
        p.mkdir()
        (p / "f.txt").write_text("x", encoding="utf-8")
        os.utime(p, (fresh_ts, fresh_ts))

    host_id = local_host_id(state_dir=user_state)
    rt_store = SqliteRuntimeStore(opendv_home, host_id=host_id)
    svc = ProjectService(
        SqliteProjectStore(opendv_home),
        rt_store,
        user_state_dir=user_state,
        host_id=host_id,
        sweep_on_init=True,
    )
    for p in stale_dirs:
        assert not p.exists()
    for p in fresh_dirs:
        assert p.exists()

    # run_events 10,000-row pruning at seq % 100 == 0 (seq=10_100)
    svc.init_project("p-ev", "finance", ProjectSettingsSnapshot())
    conn = sqlite3.connect(os.fspath(rt_store.db_path))
    rt_store.append_run_event(
        "p-ev",
        RunStreamEvent(
            seq=1,
            run_id="r1",
            ts=datetime.now(tz=UTC).isoformat(),
            event_type="SESSION_START",
            step="step6",
            payload={"seq": 1},
        ),
    )
    now_iso = datetime.now(tz=UTC).isoformat()
    bulk = [
        ("p-ev", "r1", seq, now_iso, "STAGE_UPDATE", "step6", f'{{"seq": {seq}}}')
        for seq in range(2, 10_099)
    ]
    conn.executemany(
        "INSERT INTO run_events (project_id, run_id, seq, ts, event_type, step, payload_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        bulk,
    )
    conn.commit()
    conn.close()

    # Append seq 10,099 (not multiple of 100) -> 10,099 rows, then seq 10,100 -> pruned to 10,000
    rt_store.append_run_event(
        "p-ev",
        RunStreamEvent(
            seq=10_099,
            run_id="r1",
            ts=now_iso,
            event_type="STAGE_UPDATE",
            step="step6",
            payload={"seq": 10_099},
        ),
    )
    rt_store.append_run_event(
        "p-ev",
        RunStreamEvent(
            seq=10_100,
            run_id="r1",
            ts=now_iso,
            event_type="RUN_COMPLETED",
            step="step6",
            payload={"seq": 10_100},
        ),
    )
    conn2 = sqlite3.connect(os.fspath(rt_store.db_path))
    count, min_seq, max_seq = conn2.execute(
        "SELECT COUNT(*), MIN(seq), MAX(seq) FROM run_events WHERE project_id='p-ev' AND run_id='r1'"
    ).fetchone()
    conn2.close()
    assert (count, min_seq, max_seq) == (10_000, 101, 10_100)
    svc.close()


def test_claim_lease_invalid_ttl_does_not_bump_lease_fence_epoch(tmp_path: Path) -> None:
    svc, _, _ = _make_svc(tmp_path)
    svc.init_project("p1", "finance", ProjectSettingsSnapshot())
    lease = svc.claim_job_lease("p1", lease_kind="active_job_lease", holder_run_id="run-1", ttl_seconds=60)
    svc.release_job_lease("p1", lease_key=lease.lease_key, holder_run_id="run-1")

    for bad_ttl in (0, -5):
        epoch_before = svc.get_project_view("p1").lease_fence_epoch
        with pytest.raises(OpenDVError) as exc_info:
            svc.claim_job_lease(
                "p1",
                lease_kind="active_job_lease",
                holder_run_id="run-bad-ttl",
                ttl_seconds=bad_ttl,
            )
        assert exc_info.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT
        assert svc.get_project_view("p1").lease_fence_epoch == epoch_before
        assert svc.list_leases("p1") == []
    svc.close()


def test_seal_wave_rejects_expired_release_lease_and_non_job_lease_bypass(tmp_path: Path) -> None:
    svc, _, rt_store = _make_svc(tmp_path)
    svc.init_project("p1", "finance", ProjectSettingsSnapshot())
    prov = build_input_provenance(svc.get_project_view("p1"), active_artifacts=[], target_wave_id="wave-1")
    ir_payload = {"hubs": ["h_customer"]}
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            wave_mutations=[
                WaveMutation(
                    action="update",
                    wave_id="wave-1",
                    certification_status="CERTIFIED",
                    active_vault_ir_rev_id="ir-1",
                )
            ],
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="ir-1",
                    kind=ArtifactKind.VAULT_IR,
                    key="default",
                    wave_id="wave-1",
                    content_sha256=sha256_jcs(ir_payload),
                    payload=ir_payload,
                    input_provenance=prov,
                    metadata=RevisionMetadata(actor="human", reason="test"),
                )
            ],
        )
    )

    # 1. Expired active_job_lease passed as release_lease_key must fail 409, evict, bump epoch, stay OPEN
    exp_lease = svc.claim_job_lease("p1", lease_kind="active_job_lease", holder_run_id="run-exp", ttl_seconds=60)
    expired_iso = (datetime.now(tz=UTC) - timedelta(seconds=10)).isoformat()
    conn = sqlite3.connect(os.fspath(rt_store.db_path))
    conn.execute("UPDATE leases SET expires_at = ? WHERE lease_key = ?", (expired_iso, exp_lease.lease_key))
    conn.commit()
    conn.close()

    with pytest.raises(OpenDVError) as exc_exp:
        svc.seal_wave("p1", actor="human", release_lease_key=exp_lease.lease_key, holder_run_id="run-exp")
    assert exc_exp.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
    assert exc_exp.value.context is not None
    assert exc_exp.value.context["reason"] == "lease_missing_or_expired"
    assert svc.get_project_view("p1").waves[0].status == "OPEN"
    assert svc.get_project_view("p1").lease_fence_epoch == 2
    assert rt_store.get_lease(exp_lease.lease_key) is None

    # 2. Releasing active_job_lease with holder_run_id=None must fail 409 and preserve lease + OPEN wave
    live_job = svc.claim_job_lease("p1", lease_kind="active_job_lease", holder_run_id="run-other", ttl_seconds=60)
    with pytest.raises(OpenDVError) as exc_no_holder:
        svc.seal_wave("p1", actor="human", release_lease_key=live_job.lease_key, holder_run_id=None)
    assert exc_no_holder.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
    assert exc_no_holder.value.context is not None
    assert exc_no_holder.value.context["reason"] == "holder_mismatch"
    assert svc.get_project_view("p1").waves[0].status == "OPEN"

    # 3. Releasing duckdb_write must NOT bypass another worker's live active_job_lease
    dw_lease = svc.claim_job_lease(
        "p1", lease_kind="duckdb_write", target_id="t1", holder_run_id="run-etl", ttl_seconds=60
    )
    with pytest.raises(OpenDVError) as exc_bypass:
        svc.seal_wave("p1", actor="human", release_lease_key=dw_lease.lease_key, holder_run_id="run-etl")
    assert exc_bypass.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
    assert exc_bypass.value.context is not None
    assert exc_bypass.value.context["reason"] == "lease_active"
    assert exc_bypass.value.context["lease_key"] == live_job.lease_key
    assert svc.get_project_view("p1").waves[0].status == "OPEN"
    assert len(svc.list_leases("p1")) == 2

    # 4. Once active_job_lease expires, releasing live duckdb_write evicts dead job lease + bumps epoch + seals
    conn2 = sqlite3.connect(os.fspath(rt_store.db_path))
    conn2.execute("UPDATE leases SET expires_at = ? WHERE lease_key = ?", (expired_iso, live_job.lease_key))
    conn2.commit()
    conn2.close()

    resp = svc.seal_wave("p1", actor="human", release_lease_key=dw_lease.lease_key, holder_run_id="run-etl")
    assert resp.wave_id == "wave-1"
    assert resp.lease_fence_epoch == 4
    assert svc.get_project_view("p1").waves[0].status == "SEALED"
    assert svc.list_leases("p1") == []
    assert rt_store.get_lease(live_job.lease_key) is None
    svc.close()


def test_force_release_lease_and_delete_on_corrupt_and_missing_db(tmp_path: Path) -> None:
    svc, proj_store, _ = _make_svc(tmp_path)
    svc.init_project("p-corrupt", "finance", ProjectSettingsSnapshot())
    svc.init_project("p-missing", "finance", ProjectSettingsSnapshot())

    lease_c = svc.claim_job_lease(
        "p-corrupt", lease_kind="active_job_lease", holder_run_id="run-corrupt", ttl_seconds=60
    )
    lease_m = svc.claim_job_lease(
        "p-missing", lease_kind="active_job_lease", holder_run_id="run-missing", ttl_seconds=60
    )

    # Corrupt project.sqlite (including sidecars)
    db_c = proj_store.project_db_path("p-corrupt")
    for ext in ("-wal", "-shm"):
        Path(f"{db_c}{ext}").unlink(missing_ok=True)
    db_c.write_bytes(b"NOT_A_VALID_SQLITE_DATABASE")

    with pytest.raises(OpenDVError) as exc_active:
        svc.delete_project("p-corrupt", allow_corrupt=True)
    assert exc_active.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE

    rel = svc.force_release_lease(
        "p-corrupt", lease_key=lease_c.lease_key, actor="human", reason="recover corrupt"
    )
    assert rel.released is True
    assert rel.audit_revision_id is None
    assert rel.lease_fence_epoch == 0
    assert svc.list_leases("p-corrupt") == []

    # Second force_release on corrupt DB with no remaining lease returns released=False
    rel_again = svc.force_release_lease(
        "p-corrupt", lease_key=lease_c.lease_key, actor="human", reason="noop"
    )
    assert rel_again.released is False
    assert rel_again.audit_revision_id is None
    assert rel_again.lease_fence_epoch == 0

    svc.delete_project("p-corrupt", allow_corrupt=True)
    assert not (proj_store.projects_root / "p-corrupt").exists()

    # Missing project.sqlite with orphaned lease also force-releases and deletes cleanly
    db_m = proj_store.project_db_path("p-missing")
    for ext in ("-wal", "-shm"):
        Path(f"{db_m}{ext}").unlink(missing_ok=True)
    db_m.unlink()

    rel_m = svc.force_release_lease(
        "p-missing", lease_key=lease_m.lease_key, actor="human", reason="recover missing db"
    )
    assert rel_m.released is True
    assert rel_m.audit_revision_id is None
    assert rel_m.lease_fence_epoch == 0
    svc.delete_project("p-missing", allow_corrupt=True)
    assert not (proj_store.projects_root / "p-missing").exists()

    # Truly nonexistent project with no lease still fails closed with RESOURCE_NOT_FOUND
    with pytest.raises(OpenDVError) as exc_nf:
        svc.force_release_lease(
            "nonexistent-proj",
            lease_key="active_job_lease:nonexistent-proj",
            actor="human",
            reason="missing",
        )
    assert exc_nf.value.error_code == ErrorCode.RESOURCE_NOT_FOUND
    svc.close()


def test_failed_unleased_commit_does_not_evict_expired_lease_without_epoch_bump(
    tmp_path: Path,
) -> None:
    """GAP-5: failed unleased commit (REVISION_CONFLICT / WAVE_SEALED) never evicts without epoch bump."""
    svc, _, rt_store = _make_svc(tmp_path)
    svc.init_project("p1", "finance", ProjectSettingsSnapshot())

    # Prepare wave-1 certified so we can seal it later for the WAVE_SEALED test
    prov = build_input_provenance(svc.get_project_view("p1"), active_artifacts=[], target_wave_id="wave-1")
    ir_payload = {"hubs": ["h_customer"]}
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            wave_mutations=[
                WaveMutation(
                    action="update",
                    wave_id="wave-1",
                    certification_status="CERTIFIED",
                    active_vault_ir_rev_id="ir-1",
                )
            ],
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="ir-1",
                    kind=ArtifactKind.VAULT_IR,
                    key="default",
                    wave_id="wave-1",
                    content_sha256=sha256_jcs(ir_payload),
                    payload=ir_payload,
                    input_provenance=prov,
                    metadata=RevisionMetadata(actor="human", reason="test"),
                )
            ],
        )
    )

    # Claim active_job_lease (epoch=1) and backdate expires_at to expired
    lease1 = svc.claim_job_lease("p1", lease_kind="active_job_lease", holder_run_id="run-dead-1", ttl_seconds=60)
    assert lease1.lease_epoch == 1
    expired_iso = "2000-01-01T00:00:00+00:00"
    conn = sqlite3.connect(os.fspath(rt_store.db_path))
    conn.execute("UPDATE leases SET expires_at = ? WHERE lease_key = ?", (expired_iso, lease1.lease_key))
    conn.commit()
    conn.close()

    # 1. Failed unleased commit via REVISION_CONFLICT
    with pytest.raises(OpenDVError) as exc_cas:
        svc.commit_changeset(
            ProjectChangeSet(
                project_id="p1",
                required_lease_epoch=1,
                expected_revisions={"core.target_config:missing": "wrong-rev"},
                artifact_writes=[_audit_op("aud-fail-cas", "k-fail-cas")],
            )
        )
    assert exc_cas.value.error_code == ErrorCode.REVISION_CONFLICT
    view_after_cas = svc.get_project_view("p1")
    lease_after_cas = rt_store.get_lease(lease1.lease_key)
    assert not (lease_after_cas is None and view_after_cas.lease_fence_epoch == 1)
    assert lease_after_cas is not None
    assert view_after_cas.lease_fence_epoch == 1

    # 2. Succeeding unleased commit evicts expired lease AND bumps epoch atomically (1 -> 2)
    res_seal = svc.seal_wave("p1", actor="human", expected_provenance=prov)
    assert res_seal.lease_fence_epoch == 2
    assert rt_store.get_lease(lease1.lease_key) is None

    # 3. Claim active_job_lease (epoch=3), expire it, then fail unleased commit via WAVE_SEALED
    lease2 = svc.claim_job_lease("p1", lease_kind="active_job_lease", holder_run_id="run-dead-2", ttl_seconds=60)
    assert lease2.lease_epoch == 3
    conn2 = sqlite3.connect(os.fspath(rt_store.db_path))
    conn2.execute("UPDATE leases SET expires_at = ? WHERE lease_key = ?", (expired_iso, lease2.lease_key))
    conn2.commit()
    conn2.close()

    with pytest.raises(OpenDVError) as exc_sealed:
        svc.commit_changeset(
            ProjectChangeSet(
                project_id="p1",
                required_lease_epoch=3,
                artifact_writes=[_ont_op("ont-sealed", ["Blocked"])],
            )
        )
    assert exc_sealed.value.error_code == ErrorCode.WAVE_SEALED
    view_after_sealed = svc.get_project_view("p1")
    lease_after_sealed = rt_store.get_lease(lease2.lease_key)
    assert not (lease_after_sealed is None and view_after_sealed.lease_fence_epoch == 3)
    assert lease_after_sealed is not None
    assert view_after_sealed.lease_fence_epoch == 3

    # 4. Succeeding unleased audit write evicts expired lease AND bumps epoch (3 -> 4)
    res_ok = svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=3,
            artifact_writes=[_audit_op("aud-recover", "k-recover")],
        )
    )
    assert res_ok.lease_fence_epoch == 4
    assert rt_store.get_lease(lease2.lease_key) is None
    svc.close()

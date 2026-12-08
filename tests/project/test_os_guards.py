"""Cross-OS security guard, ACL, lock, WAL mount, host_id, and tri-state liveness tests."""

from __future__ import annotations

import ctypes
import errno
import os
import stat
import sys
import threading
import time
import types
import uuid
from pathlib import Path
from typing import Any

import pytest

from opendv.models._security_guards import build_stop_roots
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.project._os import acl, locks, proc_fs
from opendv.project._os.acl import (
    atomic_write_bytes,
    atomic_write_text,
    replace_with_retry,
    set_owner_only_permissions,
    verify_owner_only_permissions,
)
from opendv.project._os.locks import locked_file_access
from opendv.project._os.proc_fs import (
    ProcessLiveness,
    check_wal_filesystem_safe,
    current_process_start_ts,
    get_process_start_ts,
    is_process_instance_alive,
    local_host_id,
    parse_linux_proc_stat,
    probe_process_liveness,
)


def test_acl_set_and_verify_native_file_and_dir(tmp_path: Path) -> None:
    target_dir = tmp_path / "secure_dir"
    target_dir.mkdir()
    target_file = target_dir / "secret.txt"
    target_file.write_text("classified", encoding="utf-8")

    set_owner_only_permissions(target_dir)
    set_owner_only_permissions(target_file)

    assert verify_owner_only_permissions(target_dir) is True
    assert verify_owner_only_permissions(target_file) is True
    assert verify_owner_only_permissions(tmp_path / "does_not_exist") is False

    if sys.platform != "win32":
        assert (target_dir.stat().st_mode & 0o777) == 0o700
        assert (target_file.stat().st_mode & 0o777) == 0o600
        os.chmod(target_file, 0o644)
        assert verify_owner_only_permissions(target_file) is False


def test_acl_win32_verify_rejects_inherited_and_foreign_ace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = tmp_path / "f.txt"
    sample.write_text("x", encoding="utf-8")
    monkeypatch.setattr(sys, "platform", "win32")

    class _FakeVal:
        def __init__(self, value: int = 0) -> None:
            self.value = value

    class _FakeAclHdr:
        def __init__(self, ace_count: int) -> None:
            self.AceCount = ace_count

    class _FakeAceHdr:
        def __init__(self, ace_flags: int, ace_type: int) -> None:
            self.AceFlags = ace_flags
            self.AceType = ace_type

    class _FakeAdvapi:
        def GetAce(self, _dacl: Any, _idx: int, p_ace: Any) -> int:  # noqa: N802
            ctypes.cast(p_ace, ctypes.POINTER(ctypes.c_void_p))[0] = 300
            return 1

    class _FakeDword:
        @staticmethod
        def from_address(_addr: int) -> _FakeVal:
            return _FakeVal(0x001F01FF)

    class _FakeWinConsts:
        SE_DACL_PROTECTED = 0x1000
        INHERITED_ACE = 0x10
        ACCESS_ALLOWED_ACE_TYPE = 0
        FILE_ALL_ACCESS = 0x001F01FF
        GENERIC_ALL = 0x10000000
        SYSTEM_SID = "S-1-5-18"
        ADMINS_SID = "S-1-5-32-544"

    monkeypatch.setattr(acl, "_ADVAPI32", _FakeAdvapi(), raising=False)
    monkeypatch.setattr(acl, "_WinAclConsts", _FakeWinConsts, raising=False)
    monkeypatch.setattr(acl, "wintypes", types.SimpleNamespace(DWORD=_FakeDword), raising=False)
    monkeypatch.setattr(
        acl,
        "_WinAclHeader",
        types.SimpleNamespace(from_address=lambda _a: _FakeAclHdr(1)),
        raising=False,
    )

    def _run_case(*, protected: bool, ace_flags: int, sid: str) -> bool:
        monkeypatch.setattr(
            acl,
            "_WinAceHeader",
            types.SimpleNamespace(from_address=lambda _a: _FakeAceHdr(ace_flags, 0)),
            raising=False,
        )
        monkeypatch.setattr(acl, "_sid_ptr_to_text", lambda _p: sid, raising=False)
        monkeypatch.setattr(
            acl,
            "_verify_win32_dacl",
            lambda _t: (
                False
                if not protected
                else acl._check_dacl_aces(ctypes.c_void_p(100), "S-1-5-21-1000")
            ),
            raising=False,
        )
        return verify_owner_only_permissions(sample)

    assert _run_case(protected=True, ace_flags=0, sid="S-1-5-21-1000") is True
    assert _run_case(protected=False, ace_flags=0, sid="S-1-5-21-1000") is False
    assert _run_case(protected=True, ace_flags=0x10, sid="S-1-5-21-1000") is False
    assert _run_case(protected=True, ace_flags=0, sid="S-1-1-0") is False


def test_atomic_write_and_symlink_rejection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stop_roots = build_stop_roots([tmp_path])
    target = tmp_path / "nested" / "config.txt"
    atomic_write_text(target, "hello-v2", owner_only=True, stop_roots=stop_roots)
    assert target.read_text(encoding="utf-8") == "hello-v2"
    assert verify_owner_only_permissions(target) is True

    atomic_write_bytes(target, b"binary-v2", owner_only=True, stop_roots=stop_roots)
    assert target.read_bytes() == b"binary-v2"

    from tests.helpers import create_dir_link

    _ = monkeypatch
    real_linked = tmp_path / "linked_target"
    evil_dir = create_dir_link(tmp_path / "linked", real_linked)
    try:
        with pytest.raises(OpenDVError) as exc_info:
            atomic_write_text(evil_dir / "data.json", "{}", stop_roots=stop_roots)
        assert exc_info.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
        assert list(real_linked.glob("*.tmp")) == []
    finally:
        if evil_dir.exists():
            evil_dir.rmdir()


def test_replace_with_retry_win32_transient_and_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "src.txt"
    dst = tmp_path / "dst.txt"
    src.write_text("new", encoding="utf-8")
    dst.write_text("old", encoding="utf-8")

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(time, "sleep", lambda _s: None)

    calls = 0
    real_replace = os.replace

    class _WinPermissionError(PermissionError):
        def __init__(self, msg: str, winerror: int) -> None:
            super().__init__(msg)
            self.winerror = winerror

    def _flaky_replace(a: Path | str, b: Path | str) -> None:
        nonlocal calls
        calls += 1
        if calls <= 2:
            raise _WinPermissionError("sharing violation", 32 if calls == 1 else 5)
        real_replace(a, b)

    monkeypatch.setattr(os, "replace", _flaky_replace)
    replace_with_retry(src, dst, max_timeout=1.0, initial_delay=0.001, max_delay=0.002)
    assert calls == 3
    assert dst.read_text(encoding="utf-8") == "new"

    src2 = tmp_path / "src2.txt"
    src2.write_text("x", encoding="utf-8")

    def _always_busy(_a: Path | str, _b: Path | str) -> None:
        raise _WinPermissionError("always busy", 32)

    monkeypatch.setattr(os, "replace", _always_busy)
    with pytest.raises(PermissionError):
        replace_with_retry(src2, dst, max_timeout=0.0, initial_delay=0.001, max_delay=0.001)


def test_locked_file_access_reentrancy_exclusion_and_eviction(tmp_path: Path) -> None:
    stop_roots = build_stop_roots([tmp_path])
    lock_file = tmp_path / ".locks" / "proj.lock"
    key = locks._canonical_lock_key(lock_file)

    with locked_file_access(lock_file, stop_roots=stop_roots):
        assert locks._PATH_LOCKS[key].depth == 1
        assert locks._PATH_LOCKS[key].refcount == 1
        with locked_file_access(lock_file, stop_roots=stop_roots):
            assert locks._PATH_LOCKS[key].depth == 2
            assert locks._PATH_LOCKS[key].refcount == 2
        assert locks._PATH_LOCKS[key].depth == 1
        assert locks._PATH_LOCKS[key].refcount == 1
    assert key not in locks._PATH_LOCKS

    old_entry = locks._PathLockEntry()
    old_entry.refcount = 1
    new_entry = locks._PathLockEntry()
    new_entry.refcount = 1
    locks._PATH_LOCKS[key] = new_entry
    locks._release_lock_slot(key, old_entry)
    assert locks._PATH_LOCKS.get(key) is new_entry
    locks._release_lock_slot(key, new_entry)
    assert key not in locks._PATH_LOCKS

    active_count = 0
    max_concurrent = 0
    barrier = threading.Barrier(4)
    errors: list[BaseException] = []

    def _worker() -> None:
        nonlocal active_count, max_concurrent
        try:
            barrier.wait(timeout=5.0)
            with locked_file_access(lock_file, stop_roots=stop_roots):
                active_count += 1
                max_concurrent = max(max_concurrent, active_count)
                time.sleep(0.01)
                active_count -= 1
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=_worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)
    assert errors == []
    assert max_concurrent == 1
    assert key not in locks._PATH_LOCKS


def test_locked_file_access_timeout_maps_to_409_project_job_active(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stop_roots = build_stop_roots([tmp_path])
    lock_file = tmp_path / ".locks" / "busy.lock"

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    # Simulated win32 must not reach real DACL syscalls on non-Windows hosts.
    monkeypatch.setattr(locks, "verify_owner_only_permissions", lambda _p: True)

    class _WinLockError(OSError):
        def __init__(self, err_no: int, msg: str, winerror: int) -> None:
            super().__init__(err_no, msg)
            self.winerror = winerror

    def _busy_win_lock(_fd: int, _cmd: int, _nbytes: int) -> None:
        raise _WinLockError(errno.EACCES, "lock violation", 33)

    monkeypatch.setattr(
        locks, "msvcrt", types.SimpleNamespace(LK_NBLCK=2, LK_UNLCK=0, locking=_busy_win_lock)
    )
    with (
        pytest.raises(OpenDVError) as exc_win,
        locked_file_access(lock_file, timeout=0.0, stop_roots=stop_roots),
    ):
        pass
    assert exc_win.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
    assert exc_win.value.http_status == 409
    assert exc_win.value.context == {"reason": "lock_timeout"}

    monkeypatch.setattr(sys, "platform", "linux")

    def _busy_flock(_fd: int, _op: int) -> None:
        raise BlockingIOError(errno.EAGAIN, "Resource temporarily unavailable")

    monkeypatch.setattr(
        locks,
        "fcntl",
        types.SimpleNamespace(LOCK_EX=2, LOCK_NB=4, LOCK_UN=8, flock=_busy_flock),
    )
    with (
        pytest.raises(OpenDVError) as exc_posix,
        locked_file_access(lock_file, timeout=0.0, stop_roots=stop_roots),
    ):
        pass
    assert exc_posix.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
    assert exc_posix.value.http_status == 409
    assert exc_posix.value.context == {"reason": "lock_timeout"}


def test_locked_file_access_posix_inode_mismatch_retry_and_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stop_roots = build_stop_roots([tmp_path])
    lock_file = tmp_path / ".locks" / "inode.lock"
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(time, "sleep", lambda _s: None)

    flock_calls = 0

    def _ok_flock(_fd: int, _op: int) -> None:
        nonlocal flock_calls
        flock_calls += 1

    monkeypatch.setattr(
        locks,
        "fcntl",
        types.SimpleNamespace(LOCK_EX=2, LOCK_NB=4, LOCK_UN=8, flock=_ok_flock),
    )

    check_calls = 0

    def _mismatch_then_match(_fd: int, _p: Path) -> bool:
        nonlocal check_calls
        check_calls += 1
        return check_calls >= 2

    monkeypatch.setattr(locks, "_posix_inode_matches", _mismatch_then_match)
    with locked_file_access(lock_file, timeout=1.0, stop_roots=stop_roots):
        assert check_calls == 2
        assert flock_calls >= 2

    monkeypatch.setattr(locks, "_posix_inode_matches", lambda _fd, _p: False)
    with (
        pytest.raises(OpenDVError) as exc_ino,
        locked_file_access(lock_file, timeout=0.0, stop_roots=stop_roots),
    ):
        pass
    assert exc_ino.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
    assert exc_ino.value.context == {"reason": "lock_timeout"}


def test_locked_file_access_rejects_symlink_and_stops_at_macos_tmp_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.helpers import create_dir_link

    _ = monkeypatch
    real_safe = tmp_path / "real_safe_root"
    safe_dir = create_dir_link(tmp_path / "sym_root", real_safe)
    real_evil = tmp_path / "real_evil_lock"
    evil_dir = create_dir_link(real_safe / "evil_lock", real_evil)
    try:
        stop_roots = build_stop_roots([safe_dir])
        with locked_file_access(safe_dir / "ok.lock", stop_roots=stop_roots):
            pass

        with (
            pytest.raises(OpenDVError) as exc_sym,
            locked_file_access(safe_dir / "evil_lock" / "bad.lock", stop_roots=stop_roots),
        ):
            pass
        assert exc_sym.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
    finally:
        if evil_dir.exists():
            evil_dir.rmdir()
        if safe_dir.exists():
            safe_dir.rmdir()


def test_proc_fs_native_and_invalid_pid_ticks() -> None:
    start_ts = current_process_start_ts()
    assert start_ts > 0
    assert get_process_start_ts(os.getpid()) == start_ts
    assert probe_process_liveness(os.getpid()) == (ProcessLiveness.ALIVE, start_ts)
    assert is_process_instance_alive(os.getpid(), start_ts) is True
    assert is_process_instance_alive(os.getpid(), start_ts + 1) is False

    for bad_pid in (0, -1, -999):
        assert probe_process_liveness(bad_pid) == (ProcessLiveness.DEAD, 0)
        assert get_process_start_ts(bad_pid) == 0
        assert is_process_instance_alive(bad_pid, start_ts) is False
    assert probe_process_liveness(os.getpid(), 0) == (ProcessLiveness.DEAD, 0)
    assert probe_process_liveness(os.getpid(), -5) == (ProcessLiveness.DEAD, 0)


def test_proc_fs_linux_proc_stat_and_liveness(monkeypatch: pytest.MonkeyPatch) -> None:
    stat_line = (
        "1234 (my (weird) proc) S 1 1234 1234 0 -1 4194304 "
        "10 0 0 0 0 0 0 0 20 0 1 0 987654 100 10"
    )
    assert parse_linux_proc_stat(stat_line) == ("S", 987654)
    assert parse_linux_proc_stat("malformed") is None

    monkeypatch.setattr(sys, "platform", "linux")

    def _fake_read_factory(content: str | BaseException) -> Any:
        def _fake_read(self: Path, **_kwargs: Any) -> str:
            if isinstance(content, BaseException):
                raise content
            return content

        return _fake_read

    monkeypatch.setattr(Path, "read_text", _fake_read_factory(stat_line))
    assert probe_process_liveness(1234) == (ProcessLiveness.ALIVE, 987654)
    assert probe_process_liveness(1234, 987654) == (ProcessLiveness.ALIVE, 987654)
    assert probe_process_liveness(1234, 999999) == (ProcessLiveness.DEAD, 0)

    zombie_line = "1234 (proc) Z 1 1234 1234 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 987654 100 10"
    monkeypatch.setattr(Path, "read_text", _fake_read_factory(zombie_line))
    assert probe_process_liveness(1234) == (ProcessLiveness.DEAD, 0)

    zero_ticks = "1234 (proc) S 1 1234 1234 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 0 100 10"
    monkeypatch.setattr(Path, "read_text", _fake_read_factory(zero_ticks))
    assert probe_process_liveness(1234) == (ProcessLiveness.DEAD, 0)

    monkeypatch.setattr(Path, "read_text", _fake_read_factory(FileNotFoundError()))
    assert probe_process_liveness(1234) == (ProcessLiveness.DEAD, 0)

    monkeypatch.setattr(Path, "read_text", _fake_read_factory(PermissionError()))
    assert probe_process_liveness(1234) == (ProcessLiveness.INACCESSIBLE, 0)


def test_proc_fs_win32_liveness_tri_state(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")

    monkeypatch.setattr(proc_fs, "_win32_open_and_query", lambda _pid: (0, 5, 0))
    assert probe_process_liveness(555) == (ProcessLiveness.INACCESSIBLE, 0)
    assert get_process_start_ts(555) == 0

    monkeypatch.setattr(proc_fs, "_win32_open_and_query", lambda _pid: (0, 87, 0))
    assert probe_process_liveness(555) == (ProcessLiveness.DEAD, 0)

    monkeypatch.setattr(proc_fs, "_win32_open_and_query", lambda _pid: (1, 0, 0))
    assert probe_process_liveness(555) == (ProcessLiveness.DEAD, 0)

    monkeypatch.setattr(proc_fs, "_win32_open_and_query", lambda _pid: (2, 0, 0))
    assert probe_process_liveness(555) == (ProcessLiveness.DEAD, 0)

    ts64 = (0x01DB << 32) | 0x12345678
    monkeypatch.setattr(proc_fs, "_win32_open_and_query", lambda _pid: (2, 0, ts64))
    assert probe_process_liveness(555) == (ProcessLiveness.ALIVE, ts64)
    assert probe_process_liveness(555, ts64) == (ProcessLiveness.ALIVE, ts64)
    assert probe_process_liveness(555, ts64 + 1) == (ProcessLiveness.DEAD, 0)


def test_proc_fs_darwin_liveness_tri_state(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")

    def _mock_darwin_ok(*, tvsec: int, tvusec: int, status: int = 2) -> Any:
        def _call(_pid: int, info: proc_fs._DarwinProcBsdInfo) -> tuple[int, int]:
            info.pbi_status = status
            info.pbi_start_tvsec = tvsec
            info.pbi_start_tvusec = tvusec
            return 136, 0

        return _call

    monkeypatch.setattr(proc_fs, "_darwin_proc_pidinfo", _mock_darwin_ok(tvsec=1700, tvusec=42))
    expected = 1700 * 1_000_000 + 42
    assert probe_process_liveness(777) == (ProcessLiveness.ALIVE, expected)
    assert probe_process_liveness(777, expected) == (ProcessLiveness.ALIVE, expected)
    assert probe_process_liveness(777, expected + 1) == (ProcessLiveness.DEAD, 0)

    monkeypatch.setattr(
        proc_fs, "_darwin_proc_pidinfo", _mock_darwin_ok(tvsec=1700, tvusec=42, status=5)
    )
    assert probe_process_liveness(777) == (ProcessLiveness.DEAD, 0)

    monkeypatch.setattr(proc_fs, "_darwin_proc_pidinfo", _mock_darwin_ok(tvsec=0, tvusec=0))
    assert probe_process_liveness(777) == (ProcessLiveness.DEAD, 0)

    monkeypatch.setattr(proc_fs, "_darwin_proc_pidinfo", lambda _pid, _i: (0, errno.ESRCH))
    assert probe_process_liveness(777) == (ProcessLiveness.DEAD, 0)

    monkeypatch.setattr(proc_fs, "_darwin_proc_pidinfo", lambda _pid, _i: (0, errno.EPERM))

    def _kill_perm(_pid: int, _sig: int) -> None:
        raise PermissionError("Operation not permitted")

    monkeypatch.setattr(os, "kill", _kill_perm)
    assert probe_process_liveness(777) == (ProcessLiveness.INACCESSIBLE, 0)

    def _kill_gone(_pid: int, _sig: int) -> None:
        raise ProcessLookupError("No such process")

    monkeypatch.setattr(os, "kill", _kill_gone)
    assert probe_process_liveness(777) == (ProcessLiveness.DEAD, 0)


def test_local_host_id_persistence_and_permissions(tmp_path: Path) -> None:
    state_dir = tmp_path / "user_state"
    hid1 = local_host_id(state_dir=state_dir)
    assert uuid.UUID(hid1).version == 4
    host_file = state_dir / "host_id"
    assert host_file.is_file()
    assert verify_owner_only_permissions(host_file) is True

    proc_fs._HOST_ID_CACHE.clear()
    hid2 = local_host_id(state_dir=state_dir)
    assert hid2 == hid1
    assert (host_file.stat().st_mode & 0o077) == 0 or sys.platform == "win32"


def test_check_wal_filesystem_safe_linux_and_win32(tmp_path: Path) -> None:
    mounts = (
        "/dev/sda1 / ext4 rw,relatime 0 0\n"
        "server:/export /mnt/nfs_share nfs4 rw 0 0\n"
        "C:\\\\ /mnt/c 9p rw,dirsync,aname=drvfs 0 0\n"
        "tmpfs /run/user tmpfs rw 0 0\n"
    )
    assert check_wal_filesystem_safe("/var/lib/opendv", mounts_text=mounts, platform_name="linux")
    assert check_wal_filesystem_safe("/run/user/opendv", mounts_text=mounts, platform_name="linux")

    with pytest.raises(OpenDVError) as exc_nfs:
        check_wal_filesystem_safe("/mnt/nfs_share/ws", mounts_text=mounts, platform_name="linux")
    assert exc_nfs.value.error_code == ErrorCode.UNSAFE_WAL_FILESYSTEM

    with pytest.raises(OpenDVError) as exc_wsl:
        check_wal_filesystem_safe("/mnt/c/ws", mounts_text=mounts, platform_name="linux")
    assert exc_wsl.value.error_code == ErrorCode.UNSAFE_WAL_FILESYSTEM

    with pytest.raises(OpenDVError) as exc_unc:
        check_wal_filesystem_safe("\\\\fileserver\\share\\proj", platform_name="win32")
    assert exc_unc.value.error_code == ErrorCode.UNSAFE_WAL_FILESYSTEM

    with pytest.raises(OpenDVError) as exc_remote:
        check_wal_filesystem_safe(
            "Z:\\workspace", drive_type_fn=lambda _r: 4, platform_name="win32"
        )
    assert exc_remote.value.error_code == ErrorCode.UNSAFE_WAL_FILESYSTEM

    with pytest.raises(OpenDVError) as exc_cdrom:
        check_wal_filesystem_safe(
            "D:\\workspace", drive_type_fn=lambda _r: 5, platform_name="win32"
        )
    assert exc_cdrom.value.error_code == ErrorCode.UNSAFE_WAL_FILESYSTEM

    assert check_wal_filesystem_safe(
        "C:\\workspace", drive_type_fn=lambda _r: 3, platform_name="win32"
    )
    assert check_wal_filesystem_safe(tmp_path).name == tmp_path.name
    assert check_wal_filesystem_safe(tmp_path, platform_name="darwin").exists()
    assert stat.S_ISDIR(tmp_path.stat().st_mode)


def test_locked_file_access_cross_thread_timeout_reentrancy_and_deadline_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stop_roots = build_stop_roots([tmp_path])
    lock_file = tmp_path / ".locks" / "contend.lock"
    key = locks._canonical_lock_key(lock_file)

    acquired = threading.Event()
    release = threading.Event()
    holder_errors: list[BaseException] = []

    def _holder() -> None:
        try:
            with locked_file_access(lock_file, timeout=5.0, stop_roots=stop_roots):
                # Same-thread reentrancy with timeout=0.0 must still succeed immediately.
                with locked_file_access(lock_file, timeout=0.0, stop_roots=stop_roots):
                    assert locks._PATH_LOCKS[key].depth == 2
                acquired.set()
                release.wait(timeout=5.0)
        except BaseException as exc:  # pragma: no cover
            holder_errors.append(exc)
            acquired.set()

    holder = threading.Thread(target=_holder)
    holder.start()
    try:
        assert acquired.wait(timeout=5.0)
        t0 = time.monotonic()
        with (
            pytest.raises(OpenDVError) as exc_info,
            locked_file_access(lock_file, timeout=0.08, stop_roots=stop_roots),
        ):
            pass
        elapsed = time.monotonic() - t0
        assert elapsed < 0.5
        assert exc_info.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
        assert exc_info.value.http_status == 409
        assert exc_info.value.context == {"lock_path": str(lock_file)}
        assert locks._PATH_LOCKS[key].refcount == 1
    finally:
        release.set()
        holder.join(timeout=5.0)

    assert holder_errors == []
    assert key not in locks._PATH_LOCKS

    # Verify total wait budget across rlock + _acquire_os_lock_fd uses a single deadline.
    seen_deadlines: list[float] = []
    orig_acquire_os = locks._acquire_os_lock_fd

    def _spy_acquire_os(lp: Path, deadline: float, sr: Any) -> int:
        seen_deadlines.append(deadline - time.monotonic())
        return orig_acquire_os(lp, deadline, sr)

    monkeypatch.setattr(locks, "_acquire_os_lock_fd", _spy_acquire_os)
    acquired2 = threading.Event()

    def _brief_holder() -> None:
        with locked_file_access(lock_file, timeout=5.0, stop_roots=stop_roots):
            acquired2.set()
            time.sleep(0.12)

    t_brief = threading.Thread(target=_brief_holder)
    t_brief.start()
    assert acquired2.wait(timeout=5.0)
    with locked_file_access(lock_file, timeout=0.4, stop_roots=stop_roots):
        pass
    t_brief.join(timeout=5.0)
    assert len(seen_deadlines) == 2
    assert seen_deadlines[1] <= 0.32
    assert key not in locks._PATH_LOCKS

"""In-process reentrant and cross-process OS file locking for `opendv.project`."""

from __future__ import annotations

import errno
import os
import random
import sys
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from opendv.models._security_guards import (
    reject_symlinks_on_path_and_ancestors,
    safe_open_no_follow,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.project._os.acl import set_owner_only_permissions, verify_owner_only_permissions

fcntl: Any = None
msvcrt: Any = None
if sys.platform == "win32":
    import msvcrt as _msvcrt

    msvcrt = _msvcrt
else:
    import fcntl as _fcntl

    fcntl = _fcntl


class _PathLockEntry:
    __slots__ = ("depth", "refcount", "rlock")

    def __init__(self) -> None:
        self.rlock = threading.RLock()
        self.depth = 0
        self.refcount = 0


_PATH_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, _PathLockEntry] = {}


def _strip_extended_win_prefix(path_str: str) -> str:
    if sys.platform != "win32":
        return path_str
    if path_str.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path_str[8:]
    if path_str.startswith("\\\\?\\"):
        return path_str[4:]
    return path_str


def _canonical_lock_key(lock_path: Path) -> str:
    resolved_parent = _strip_extended_win_prefix(os.path.realpath(os.fspath(lock_path.parent)))
    full_path = os.path.join(os.path.abspath(resolved_parent), lock_path.name)
    return os.path.normcase(full_path)


def _acquire_lock_slot(key: str) -> _PathLockEntry:
    with _PATH_LOCKS_GUARD:
        entry = _PATH_LOCKS.get(key)
        if entry is None:
            entry = _PathLockEntry()
            _PATH_LOCKS[key] = entry
        entry.refcount += 1
        return entry


def _release_lock_slot(key: str, entry: _PathLockEntry) -> None:
    with _PATH_LOCKS_GUARD:
        entry.refcount -= 1
        if _PATH_LOCKS.get(key) is entry and entry.refcount == 0:
            del _PATH_LOCKS[key]


def _is_retryable_lock_error(exc: OSError) -> bool:
    ewouldblock = getattr(errno, "EWOULDBLOCK", errno.EAGAIN)
    if exc.errno in (errno.EACCES, errno.EAGAIN, ewouldblock, errno.EDEADLK, errno.EINTR):
        return True
    return sys.platform == "win32" and getattr(exc, "winerror", None) in (33, 32, 5)


def _lock_timeout_error(
    lock_path: Path, detail: str, cause: Exception | None = None
) -> OpenDVError:
    err = OpenDVError(
        f"Timed out acquiring lock '{lock_path.name}': {detail}",
        error_code=ErrorCode.PROJECT_JOB_ACTIVE,
        context={"reason": "lock_timeout"},
    )
    if cause is not None:
        err.__cause__ = cause
    return err


def _posix_inode_matches(fd: int, lock_path: Path) -> bool:
    try:
        fd_stat = os.fstat(fd)
        path_stat = os.stat(lock_path)
    except OSError:
        return False
    return (fd_stat.st_dev, fd_stat.st_ino) == (path_stat.st_dev, path_stat.st_ino)


def _acquire_os_lock_fd(
    lock_path: Path,
    deadline: float,
    stop_roots: Sequence[Path],
) -> int:
    delay = 0.005
    open_flags = os.O_CREAT | os.O_RDWR
    while True:
        try:
            fd = safe_open_no_follow(lock_path, open_flags, 0o600, stop_roots=stop_roots)
        except OSError as exc:
            win_busy = sys.platform == "win32" and getattr(exc, "winerror", None) in (5, 32)
            if win_busy:
                if time.monotonic() < deadline:
                    time.sleep(delay + random.uniform(0.001, 0.005))
                    delay = min(delay * 1.5, 0.05)
                    continue
                raise _lock_timeout_error(lock_path, str(exc), exc) from exc
            raise OpenDVError(
                f"Failed to open lock file '{lock_path.name}': {exc}",
                error_code=ErrorCode.INTERNAL_SERVER_ERROR,
            ) from exc

        try:
            if sys.platform == "win32":
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                return fd

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if _posix_inode_matches(fd, lock_path):
                return fd
            with suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
            if time.monotonic() < deadline:
                time.sleep(delay + random.uniform(0.001, 0.005))
                delay = min(delay * 1.5, 0.05)
                continue
            raise _lock_timeout_error(lock_path, "lock inode replaced concurrently")
        except OSError as exc:
            with suppress(OSError):
                os.close(fd)
            if _is_retryable_lock_error(exc):
                if time.monotonic() < deadline:
                    time.sleep(delay + random.uniform(0.001, 0.005))
                    delay = min(delay * 1.5, 0.05)
                    continue
                raise _lock_timeout_error(lock_path, str(exc), exc) from exc
            raise OpenDVError(
                f"Failed to lock '{lock_path.name}': {exc}",
                error_code=ErrorCode.INTERNAL_SERVER_ERROR,
            ) from exc


def _release_os_lock_fd(fd: int | None) -> None:
    if fd is None:
        return
    with suppress(OSError):
        if sys.platform == "win32":
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_UN)
    with suppress(OSError):
        os.close(fd)


@contextmanager
def _reentrant_depth_guard(entry: _PathLockEntry) -> Iterator[None]:
    entry.depth += 1
    try:
        yield
    finally:
        entry.depth -= 1


@contextmanager
def locked_file_access(
    lock_path: Path,
    *,
    owner_only: bool = True,
    timeout: float = 15.0,
    stop_roots: Sequence[Path] = (),
) -> Iterator[None]:
    """Acquire an in-process reentrant lock and cross-process OS file mutex on lock_path."""
    reject_symlinks_on_path_and_ancestors(lock_path, stop_roots=stop_roots)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    reject_symlinks_on_path_and_ancestors(lock_path, stop_roots=stop_roots)
    key = _canonical_lock_key(lock_path)
    deadline = time.monotonic() + max(0.0, timeout)
    entry = _acquire_lock_slot(key)
    try:
        remaining = max(0.0, deadline - time.monotonic())
        if not entry.rlock.acquire(timeout=remaining):
            raise OpenDVError(
                f"Timed out acquiring in-process lock '{lock_path.name}' after {timeout:.2f}s.",
                error_code=ErrorCode.PROJECT_JOB_ACTIVE,
                context={"lock_path": str(lock_path)},
            )
        try:
            if entry.depth > 0:
                with _reentrant_depth_guard(entry):
                    yield
                return
            if owner_only and not verify_owner_only_permissions(lock_path.parent):
                set_owner_only_permissions(lock_path.parent)
            fd = _acquire_os_lock_fd(lock_path, deadline, stop_roots)
            try:
                if owner_only and not verify_owner_only_permissions(lock_path):
                    set_owner_only_permissions(lock_path)
                entry.depth = 1
                yield
            finally:
                entry.depth = max(0, entry.depth - 1)
                _release_os_lock_fd(fd)
        finally:
            entry.rlock.release()
    finally:
        _release_lock_slot(key, entry)


__all__ = ["locked_file_access"]

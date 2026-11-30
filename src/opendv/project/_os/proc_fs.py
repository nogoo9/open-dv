"""Cross-OS WAL filesystem safety, persistent host_id, and tri-state OS liveness probes."""

from __future__ import annotations

import ctypes
import errno
import ntpath
import os
import posixpath
import re
import sys
import tempfile
import uuid
from collections.abc import Callable, Mapping
from enum import StrEnum
from pathlib import Path
from typing import Any, Final

from opendv.models._security_guards import build_stop_roots
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.project._os.acl import atomic_write_text, verify_owner_only_permissions
from opendv.project._os.locks import locked_file_access

_UNSAFE_WAL_FS_TYPES: Final[frozenset[str]] = frozenset(
    ["nfs", "nfs4", "cifs", "smb", "smb2", "smb3", "smbfs", "9p", "fuse.sshfs", "fuse.rclone"]
)
_WSL_MOUNT_RE: Final[re.Pattern[str]] = re.compile(r"^/mnt/[a-z](/|$)")
_DRIVE_REMOTE: Final[int] = 4
_DRIVE_CDROM: Final[int] = 5
_PROCESS_QUERY_LIMITED_INFORMATION: Final[int] = 0x1000
_STILL_ACTIVE: Final[int] = 259
_ERROR_ACCESS_DENIED: Final[int] = 5
_PROC_PIDTBSDINFO: Final[int] = 3
_DARWIN_SZOMB: Final[int] = 5
_OCTAL_ESCAPE_MAP: Final[dict[str, str]] = {
    "\\040": " ",
    "\\011": "\t",
    "\\012": "\n",
    "\\134": "\\",
}
_OCTAL_ESCAPE_RE: Final[re.Pattern[str]] = re.compile(r"\\(?:040|011|012|134)")
_HOST_ID_CACHE: dict[str, str] = {}

if sys.platform == "win32":
    from ctypes import wintypes

    def _bind_kernel32() -> Any:
        dll = ctypes.WinDLL("kernel32", use_last_error=True)
        specs = (
            ("GetDriveTypeW", [wintypes.LPCWSTR], wintypes.UINT),
            ("OpenProcess", [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE),
            (
                "GetExitCodeProcess",
                [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)],
                wintypes.BOOL,
            ),
            (
                "GetProcessTimes",
                [
                    wintypes.HANDLE,
                    ctypes.POINTER(wintypes.FILETIME),
                    ctypes.POINTER(wintypes.FILETIME),
                    ctypes.POINTER(wintypes.FILETIME),
                    ctypes.POINTER(wintypes.FILETIME),
                ],
                wintypes.BOOL,
            ),
            ("CloseHandle", [wintypes.HANDLE], wintypes.BOOL),
        )
        for name, argtypes, restype in specs:
            fn = getattr(dll, name)
            fn.argtypes = argtypes
            fn.restype = restype
        return dll

    _KERNEL32: Any = _bind_kernel32()
else:
    _KERNEL32 = None


class ProcessLiveness(StrEnum):
    """Tri-state process liveness classification for stale-lease reclamation."""

    ALIVE = "ALIVE"
    DEAD = "DEAD"
    INACCESSIBLE = "INACCESSIBLE"


class _DarwinProcBsdInfo(ctypes.Structure):
    _fields_ = [
        ("pbi_flags", ctypes.c_uint32),
        ("pbi_status", ctypes.c_uint32),
        ("pbi_xstatus", ctypes.c_uint32),
        ("pbi_pid", ctypes.c_uint32),
        ("pbi_ppid", ctypes.c_uint32),
        ("pbi_uid", ctypes.c_uint32),
        ("pbi_gid", ctypes.c_uint32),
        ("pbi_ruid", ctypes.c_uint32),
        ("pbi_rgid", ctypes.c_uint32),
        ("pbi_svuid", ctypes.c_uint32),
        ("pbi_svgid", ctypes.c_uint32),
        ("rfu_1", ctypes.c_uint32),
        ("pbi_comm", ctypes.c_char * 16),
        ("pbi_name", ctypes.c_char * 32),
        ("pbi_nfiles", ctypes.c_uint32),
        ("pbi_pgid", ctypes.c_uint32),
        ("pbi_pjobc", ctypes.c_uint32),
        ("e_tdev", ctypes.c_uint32),
        ("e_tpgid", ctypes.c_uint32),
        ("pbi_nice", ctypes.c_int32),
        ("pbi_start_tvsec", ctypes.c_uint64),
        ("pbi_start_tvusec", ctypes.c_uint64),
    ]


_DARWIN_LIBSYSTEM: Any = None


def _get_darwin_libsystem() -> Any:
    global _DARWIN_LIBSYSTEM
    if _DARWIN_LIBSYSTEM is None:
        lib = ctypes.CDLL("libSystem.B.dylib", use_errno=True)
        lib.proc_pidinfo.argtypes = [
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint64,
            ctypes.c_void_p,
            ctypes.c_int,
        ]
        lib.proc_pidinfo.restype = ctypes.c_int
        _DARWIN_LIBSYSTEM = lib
    return _DARWIN_LIBSYSTEM


def _wal_unsafe_error(detail: str) -> OpenDVError:
    return OpenDVError(detail, error_code=ErrorCode.UNSAFE_WAL_FILESYSTEM)


def _is_unc_path(raw: str) -> bool:
    if raw.replace("/", "\\").upper().startswith("\\\\?\\UNC\\"):
        return True
    return raw.startswith(("\\\\", "//")) and not raw.startswith("\\\\?\\")


def _resolve_nearest_existing_realpath(path: Path) -> str:
    cur = path
    missing_parts: list[str] = []
    while not cur.exists():
        if cur.parent == cur:
            break
        missing_parts.append(cur.name)
        cur = cur.parent
    resolved_base = os.path.realpath(os.fspath(cur))
    return (
        os.path.join(resolved_base, *reversed(missing_parts))
        if missing_parts
        else resolved_base
    )


def _default_win32_drive_type(root: str) -> int:
    if sys.platform == "win32" and _KERNEL32 is not None:
        return int(_KERNEL32.GetDriveTypeW(root))
    return 3


def _check_win32_wal(
    raw_path: str,
    *,
    native_os: bool,
    drive_type_fn: Callable[[str], int] | None,
) -> Path:
    if _is_unc_path(raw_path):
        raise _wal_unsafe_error(f"UNC path '{raw_path}' is unsafe for SQLite WAL.")
    resolved = (
        _resolve_nearest_existing_realpath(Path(raw_path))
        if native_os
        else ntpath.normpath(raw_path.replace("/", "\\"))
    )
    if _is_unc_path(resolved):
        raise _wal_unsafe_error(f"Resolved UNC path '{resolved}' is unsafe for SQLite WAL.")
    trimmed = resolved[4:] if resolved.startswith("\\\\?\\") else resolved
    drive, _ = ntpath.splitdrive(trimmed)
    if drive:
        root = f"{drive}\\"
        dtype = (drive_type_fn or _default_win32_drive_type)(root)
        if dtype in (_DRIVE_REMOTE, _DRIVE_CDROM):
            raise _wal_unsafe_error(
                f"Drive '{root}' (type={dtype}) is remote/optical and unsafe for SQLite WAL."
            )
    return Path(resolved)


def _read_mounts_text(mounts_text: str | None) -> str | None:
    if mounts_text is not None:
        return mounts_text
    mounts_file = Path("/proc/mounts")
    if not mounts_file.is_file():
        return None
    try:
        return mounts_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _match_mount_fstype(norm_path: str, text: str) -> tuple[str, str]:
    best_mount = ""
    best_fs = ""
    for line in text.splitlines():
        cols = line.strip().split()
        if not cols or cols[0].startswith("#") or len(cols) < 3:
            continue
        mp = _OCTAL_ESCAPE_RE.sub(lambda m: _OCTAL_ESCAPE_MAP[m.group(0)], cols[1])
        mp_clean = mp.rstrip("/") or "/"
        is_match = (
            norm_path == mp_clean
            or mp_clean == "/"
            or norm_path.startswith(f"{mp_clean}/")
        )
        if is_match and len(mp_clean) >= len(best_mount):
            best_mount = mp_clean
            best_fs = cols[2].lower()
    return best_mount, best_fs


def _check_linux_wal(
    raw_path: str,
    *,
    native_os: bool,
    mounts_text: str | None,
) -> Path:
    norm_path = (
        _resolve_nearest_existing_realpath(Path(raw_path))
        if native_os
        else posixpath.normpath(raw_path.replace("\\", "/"))
    )
    text = _read_mounts_text(mounts_text)
    if text is None:
        return Path(norm_path)
    best_mount, best_fs = _match_mount_fstype(norm_path, text)
    if best_fs in _UNSAFE_WAL_FS_TYPES:
        raise _wal_unsafe_error(
            f"Path '{norm_path}' resides on '{best_fs}' mount '{best_mount}', "
            "unsafe for SQLite WAL."
        )
    if _WSL_MOUNT_RE.match(norm_path) and best_fs in {"drvfs", "9p"}:
        raise _wal_unsafe_error(
            f"WSL2 Windows mount '{norm_path}' ({best_fs}) is unsafe for SQLite WAL."
        )
    return Path(norm_path)


def check_wal_filesystem_safe(
    path: Path | str,
    *,
    mounts_text: str | None = None,
    drive_type_fn: Callable[[str], int] | None = None,
    platform_name: str | None = None,
) -> Path:
    """Validate that path sits on a local filesystem safe for SQLite WAL locking."""
    raw_path = os.fspath(path)
    plat = (sys.platform if platform_name is None else platform_name).lower()
    native_os = plat == sys.platform
    if plat.startswith("win") or plat == "nt":
        return _check_win32_wal(raw_path, native_os=native_os, drive_type_fn=drive_type_fn)
    if plat.startswith("linux"):
        return _check_linux_wal(raw_path, native_os=native_os, mounts_text=mounts_text)
    return Path(_resolve_nearest_existing_realpath(Path(raw_path)))


def parse_linux_proc_stat(stat_text: str) -> tuple[str, int] | None:
    """Parse `(state, start_ticks)` from `/proc/<pid>/stat` tolerating spaces/parens in comm."""
    _, sep, tail = stat_text.rpartition(")")
    if not sep:
        return None
    fields = tail.split()
    if len(fields) <= 19:
        return None
    try:
        return fields[0], int(fields[19])
    except ValueError:
        return None


def _probe_linux_liveness(pid: int) -> tuple[ProcessLiveness, int]:
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except (FileNotFoundError, ProcessLookupError):
        return ProcessLiveness.DEAD, 0
    except PermissionError:
        return ProcessLiveness.INACCESSIBLE, 0
    except OSError:
        return ProcessLiveness.DEAD, 0
    parsed = parse_linux_proc_stat(raw)
    if parsed is None or parsed[0] in ("Z", "X") or parsed[1] <= 0:
        return ProcessLiveness.DEAD, 0
    return ProcessLiveness.ALIVE, parsed[1]


def _win32_open_and_query(pid: int) -> tuple[int, int, int]:
    if sys.platform != "win32":
        return 0, 0, 0
    from ctypes import wintypes

    handle = _KERNEL32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return 0, int(ctypes.get_last_error()), 0
    try:
        exit_code = wintypes.DWORD(0)
        if not _KERNEL32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return 0, int(ctypes.get_last_error()), 0
        if exit_code.value != _STILL_ACTIVE:
            return 1, 0, 0
        creation = wintypes.FILETIME()
        exit_ft = wintypes.FILETIME()
        kernel_ft = wintypes.FILETIME()
        user_ft = wintypes.FILETIME()
        if not _KERNEL32.GetProcessTimes(
            handle,
            ctypes.byref(creation),
            ctypes.byref(exit_ft),
            ctypes.byref(kernel_ft),
            ctypes.byref(user_ft),
        ):
            return 0, int(ctypes.get_last_error()), 0
        start_ts = int((creation.dwHighDateTime << 32) | creation.dwLowDateTime)
        return 2, 0, start_ts
    finally:
        _KERNEL32.CloseHandle(handle)


def _probe_win32_liveness(pid: int) -> tuple[ProcessLiveness, int]:
    status_flag, last_err, start_ts = _win32_open_and_query(pid)
    if status_flag == 0:
        if last_err == _ERROR_ACCESS_DENIED:
            return ProcessLiveness.INACCESSIBLE, 0
        return ProcessLiveness.DEAD, 0
    if status_flag == 1 or start_ts <= 0:
        return ProcessLiveness.DEAD, 0
    return ProcessLiveness.ALIVE, start_ts


def _darwin_proc_pidinfo(pid: int, info: _DarwinProcBsdInfo) -> tuple[int, int]:
    lib = _get_darwin_libsystem()
    ctypes.set_errno(0)
    rc = int(
        lib.proc_pidinfo(
            pid,
            _PROC_PIDTBSDINFO,
            0,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
    )
    return rc, int(ctypes.get_errno())


def _probe_darwin_liveness(pid: int) -> tuple[ProcessLiveness, int]:
    info = _DarwinProcBsdInfo()
    rc, err_no = _darwin_proc_pidinfo(pid, info)
    if rc > 0:
        if info.pbi_status == _DARWIN_SZOMB:
            return ProcessLiveness.DEAD, 0
        start_us = int(info.pbi_start_tvsec) * 1_000_000 + int(info.pbi_start_tvusec)
        return (ProcessLiveness.ALIVE, start_us) if start_us > 0 else (ProcessLiveness.DEAD, 0)
    if err_no == errno.ESRCH:
        return ProcessLiveness.DEAD, 0
    if err_no in (errno.EPERM, errno.EACCES):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return ProcessLiveness.DEAD, 0
        except PermissionError:
            return ProcessLiveness.INACCESSIBLE, 0
        except OSError:
            return ProcessLiveness.DEAD, 0
        return ProcessLiveness.INACCESSIBLE, 0
    return ProcessLiveness.DEAD, 0


def probe_process_liveness(
    pid: int,
    expected_start_ts: int | None = None,
) -> tuple[ProcessLiveness, int]:
    """Return `(ProcessLiveness, start_ts)` for pid, rejecting <= 0 PIDs and mismatched starts."""
    if pid <= 0 or (expected_start_ts is not None and expected_start_ts <= 0):
        return ProcessLiveness.DEAD, 0

    if sys.platform.startswith("linux"):
        state, start_ts = _probe_linux_liveness(pid)
    elif sys.platform == "win32":
        state, start_ts = _probe_win32_liveness(pid)
    elif sys.platform == "darwin":
        state, start_ts = _probe_darwin_liveness(pid)
    else:
        return ProcessLiveness.DEAD, 0

    if state != ProcessLiveness.ALIVE:
        return state, 0
    if start_ts <= 0 or (expected_start_ts is not None and start_ts != expected_start_ts):
        return ProcessLiveness.DEAD, 0
    return ProcessLiveness.ALIVE, start_ts


def get_process_start_ts(pid: int) -> int:
    """Return scalar start timestamp > 0 if pid is ALIVE, else 0."""
    state, start_ts = probe_process_liveness(pid)
    return start_ts if state == ProcessLiveness.ALIVE else 0


def is_process_instance_alive(pid: int, expected_start_ts: int) -> bool:
    """Return True iff pid is ALIVE and matches expected_start_ts."""
    state, _ = probe_process_liveness(pid, expected_start_ts)
    return state == ProcessLiveness.ALIVE


def current_process_start_ts() -> int:
    """Return the current process's monotonic start timestamp, failing closed if unavailable."""
    start_ts = get_process_start_ts(os.getpid())
    if start_ts <= 0:
        raise OpenDVError(
            "Unable to resolve current process start timestamp.",
            error_code=ErrorCode.INTERNAL_SERVER_ERROR,
        )
    return start_ts


def _default_user_state_dir(env: Mapping[str, str]) -> Path:
    candidates: tuple[tuple[str, tuple[str, ...]], ...] = (
        (
            ("LOCALAPPDATA", ("opendv",)),
            ("USERPROFILE", ("AppData", "Local", "opendv")),
            ("HOME", ("AppData", "Local", "opendv")),
        )
        if os.name == "nt"
        else (
            ("XDG_STATE_HOME", ("opendv",)),
            ("HOME", (".local", "state", "opendv")),
        )
    )
    for var_name, suffix in candidates:
        base = env.get(var_name, "").strip()
        if base:
            return Path(base).joinpath(*suffix)
    return Path(tempfile.gettempdir()) / "opendv-state"


def default_user_state_dir(env: Mapping[str, str] | None = None) -> Path:
    """Return the default OS user-state directory for Open-DV."""
    return _default_user_state_dir(os.environ if env is None else env)


def local_host_id(state_dir: Path | str | None = None) -> str:
    """Return persistent owner-only UUIDv4 host_id stored under <OS_USER_STATE>/opendv/host_id."""
    resolved_dir = (
        Path(state_dir) if state_dir is not None else _default_user_state_dir(os.environ)
    )
    host_file = resolved_dir / "host_id"
    cache_key = os.path.normcase(os.path.abspath(os.fspath(host_file)))
    cached = _HOST_ID_CACHE.get(cache_key)
    if cached is not None and host_file.is_file():
        return cached

    stop_roots = build_stop_roots([resolved_dir])
    lock_path = resolved_dir / ".host_id.lock"
    with locked_file_access(lock_path, owner_only=True, stop_roots=stop_roots):
        if host_file.is_file():
            raw = host_file.read_text(encoding="utf-8").strip()
            try:
                parsed = str(uuid.UUID(raw))
                if not verify_owner_only_permissions(host_file):
                    atomic_write_text(
                        host_file, parsed + "\n", owner_only=True, stop_roots=stop_roots
                    )
                _HOST_ID_CACHE[cache_key] = parsed
                return parsed
            except ValueError:
                pass
        generated = str(uuid.uuid4())
        atomic_write_text(host_file, generated + "\n", owner_only=True, stop_roots=stop_roots)
        _HOST_ID_CACHE[cache_key] = generated
        return generated


__all__ = [
    "ProcessLiveness",
    "check_wal_filesystem_safe",
    "current_process_start_ts",
    "default_user_state_dir",
    "get_process_start_ts",
    "is_process_instance_alive",
    "local_host_id",
    "parse_linux_proc_stat",
    "probe_process_liveness",
]

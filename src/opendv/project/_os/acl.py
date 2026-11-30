"""Owner-only ACL enforcement (Win32 DACL / POSIX 0o600/0o700) and atomic file writes."""

from __future__ import annotations

import ctypes
import functools
import os
import random
import sys
import tempfile
import time
from collections.abc import Sequence
from contextlib import ExitStack
from pathlib import Path
from typing import Any, Final

from opendv.models._security_guards import (
    build_stop_roots,
    reject_symlinks_on_path_and_ancestors,
    safe_open_no_follow,
)
from opendv.models.errors import ErrorCode, OpenDVError

if sys.platform == "win32":
    from ctypes import wintypes

    class _WinAclConsts:
        SE_FILE_OBJECT: Final[int] = 1
        DACL_SEC_INFO: Final[int] = 0x00000004
        PROTECTED_DACL_SEC_INFO: Final[int] = 0x80000000
        SE_DACL_PROTECTED: Final[int] = 0x1000
        ACL_REVISION: Final[int] = 2
        ACCESS_ALLOWED_ACE_TYPE: Final[int] = 0
        INHERITED_ACE: Final[int] = 0x10
        OBJECT_INHERIT_ACE: Final[int] = 0x01
        CONTAINER_INHERIT_ACE: Final[int] = 0x02
        FILE_ALL_ACCESS: Final[int] = 0x001F01FF
        GENERIC_ALL: Final[int] = 0x10000000
        TOKEN_QUERY: Final[int] = 0x0008
        TOKEN_USER_CLASS: Final[int] = 1
        SYSTEM_SID: Final[str] = "S-1-5-18"
        ADMINS_SID: Final[str] = "S-1-5-32-544"

    class _WinAclHeader(ctypes.Structure):
        _fields_ = [
            ("AclRevision", wintypes.BYTE),
            ("Sbz1", wintypes.BYTE),
            ("AclSize", wintypes.WORD),
            ("AceCount", wintypes.WORD),
            ("Sbz2", wintypes.WORD),
        ]

    class _WinAceHeader(ctypes.Structure):
        _fields_ = [
            ("AceType", wintypes.BYTE),
            ("AceFlags", wintypes.BYTE),
            ("AceSize", wintypes.WORD),
        ]

    def _bind_specs(dll: Any, specs: tuple[tuple[str, list[Any], Any], ...]) -> Any:
        for fn_name, argtypes, restype in specs:
            fn = getattr(dll, fn_name)
            fn.argtypes = argtypes
            fn.restype = restype
        return dll

    _PTR = ctypes.c_void_p
    _P_PTR = ctypes.POINTER(ctypes.c_void_p)
    _P_DWORD = ctypes.POINTER(wintypes.DWORD)
    _P_HANDLE = ctypes.POINTER(wintypes.HANDLE)
    _P_WORD = ctypes.POINTER(wintypes.WORD)
    _D = wintypes.DWORD
    _B = wintypes.BOOL
    _I = ctypes.c_int

    _KERNEL32 = _bind_specs(
        ctypes.WinDLL("kernel32", use_last_error=True),
        (
            ("GetCurrentProcess", [], wintypes.HANDLE),
            ("CloseHandle", [wintypes.HANDLE], _B),
            ("LocalFree", [wintypes.HLOCAL], wintypes.HLOCAL),
        ),
    )
    _ADVAPI32 = _bind_specs(
        ctypes.WinDLL("advapi32", use_last_error=True),
        (
            ("OpenProcessToken", [wintypes.HANDLE, _D, _P_HANDLE], _B),
            ("GetTokenInformation", [wintypes.HANDLE, _I, _PTR, _D, _P_DWORD], _B),
            ("ConvertSidToStringSidW", [_PTR, _P_PTR], _B),
            ("ConvertStringSidToSidW", [wintypes.LPCWSTR, _P_PTR], _B),
            ("GetLengthSid", [_PTR], _D),
            ("InitializeAcl", [_PTR, _D, _D], _B),
            ("AddAccessAllowedAceEx", [_PTR, _D, _D, _D, _PTR], _B),
            ("SetNamedSecurityInfoW", [wintypes.LPWSTR, _I, _D, _PTR, _PTR, _PTR, _PTR], _D),
            (
                "GetNamedSecurityInfoW",
                [wintypes.LPCWSTR, _I, _D, _P_PTR, _P_PTR, _P_PTR, _P_PTR, _P_PTR],
                _D,
            ),
            ("GetSecurityDescriptorControl", [_PTR, _P_WORD, _P_DWORD], _B),
            ("GetAce", [_PTR, _D, _P_PTR], _B),
        ),
    )


def _raise_acl_error(message: str, cause: Exception | None = None) -> OpenDVError:
    err = OpenDVError(message, error_code=ErrorCode.INTERNAL_SERVER_ERROR)
    if cause is not None:
        err.__cause__ = cause
    return err


if sys.platform == "win32":

    def _sid_ptr_to_text(psid: ctypes.c_void_p | int) -> str | None:
        out_ptr = ctypes.c_void_p()
        if not _ADVAPI32.ConvertSidToStringSidW(psid, ctypes.byref(out_ptr)):
            return None
        try:
            return ctypes.wstring_at(out_ptr.value) if out_ptr.value else None
        finally:
            if out_ptr.value:
                _KERNEL32.LocalFree(out_ptr)

    @functools.lru_cache(maxsize=1)
    def _current_process_sid() -> str:
        token = wintypes.HANDLE()
        if not _ADVAPI32.OpenProcessToken(
            _KERNEL32.GetCurrentProcess(), _WinAclConsts.TOKEN_QUERY, ctypes.byref(token)
        ):
            return ""
        with ExitStack() as stack:
            stack.callback(_KERNEL32.CloseHandle, token)
            size = wintypes.DWORD(0)
            _ADVAPI32.GetTokenInformation(
                token, _WinAclConsts.TOKEN_USER_CLASS, None, 0, ctypes.byref(size)
            )
            if size.value == 0:
                return ""
            buf = ctypes.create_string_buffer(size.value)
            ok = _ADVAPI32.GetTokenInformation(
                token, _WinAclConsts.TOKEN_USER_CLASS, buf, size.value, ctypes.byref(size)
            )
            if not ok:
                return ""
            sid_ptr = ctypes.cast(buf, _P_PTR)[0]
            return (_sid_ptr_to_text(sid_ptr) or "") if sid_ptr else ""

    def _free_local_ptr(ptr: ctypes.c_void_p) -> None:
        if ptr.value:
            _KERNEL32.LocalFree(ptr)

    def _resolve_win32_sids(target: Path, stack: ExitStack) -> tuple[list[ctypes.c_void_p], int]:
        owner_sid = _current_process_sid()
        if not owner_sid:
            raise _raise_acl_error(f"Cannot resolve current user SID for '{target.name}'.")
        psids: list[ctypes.c_void_p] = []
        sid_bytes = 0
        for sid_text in (owner_sid, _WinAclConsts.SYSTEM_SID, _WinAclConsts.ADMINS_SID):
            psid = ctypes.c_void_p()
            if not _ADVAPI32.ConvertStringSidToSidW(sid_text, ctypes.byref(psid)):
                raise _raise_acl_error(
                    f"ConvertStringSidToSidW failed for '{sid_text}' "
                    f"(winerror={ctypes.get_last_error()})."
                )
            stack.callback(_free_local_ptr, psid)
            psids.append(psid)
            sid_bytes += int(_ADVAPI32.GetLengthSid(psid))
        return psids, sid_bytes

    def _build_protected_dacl(target: Path, psids: list[ctypes.c_void_p], sid_bytes: int) -> Any:
        acl_size = ((8 + len(psids) * 16 + sid_bytes + 31) // 4) * 4
        acl_buf = ctypes.create_string_buffer(acl_size)
        if not _ADVAPI32.InitializeAcl(acl_buf, acl_size, _WinAclConsts.ACL_REVISION):
            raise _raise_acl_error(
                f"InitializeAcl failed on '{target.name}' (winerror={ctypes.get_last_error()})."
            )
        flags = (
            (_WinAclConsts.OBJECT_INHERIT_ACE | _WinAclConsts.CONTAINER_INHERIT_ACE)
            if target.is_dir()
            else 0
        )
        for psid in psids:
            if not _ADVAPI32.AddAccessAllowedAceEx(
                acl_buf,
                _WinAclConsts.ACL_REVISION,
                flags,
                _WinAclConsts.FILE_ALL_ACCESS,
                psid,
            ):
                raise _raise_acl_error(
                    f"AddAccessAllowedAceEx failed on '{target.name}' "
                    f"(winerror={ctypes.get_last_error()})."
                )
        return acl_buf

    def _check_dacl_aces(p_dacl: ctypes.c_void_p, owner_upper: str) -> bool:
        allowed = {owner_upper, _WinAclConsts.SYSTEM_SID, _WinAclConsts.ADMINS_SID}
        acl_hdr = _WinAclHeader.from_address(int(p_dacl.value or 0))
        owner_full = False
        for idx in range(acl_hdr.AceCount):
            p_ace = ctypes.c_void_p()
            if not _ADVAPI32.GetAce(p_dacl, idx, ctypes.byref(p_ace)) or not p_ace.value:
                return False
            ace_hdr = _WinAceHeader.from_address(p_ace.value)
            if (ace_hdr.AceFlags & _WinAclConsts.INHERITED_ACE) or (
                ace_hdr.AceType != _WinAclConsts.ACCESS_ALLOWED_ACE_TYPE
            ):
                return False
            mask = wintypes.DWORD.from_address(p_ace.value + 4).value
            sid_text = _sid_ptr_to_text(ctypes.c_void_p(p_ace.value + 8))
            if not sid_text:
                return False
            sid_up = sid_text.upper()
            if sid_up not in allowed:
                return False
            has_full = (mask & _WinAclConsts.FILE_ALL_ACCESS) == _WinAclConsts.FILE_ALL_ACCESS
            if sid_up == owner_upper and (has_full or (mask & _WinAclConsts.GENERIC_ALL) != 0):
                owner_full = True
        return owner_full

    def _get_named_dacl(target: Path) -> tuple[ctypes.c_void_p, ctypes.c_void_p] | None:
        dacl_p, sd_p = ctypes.c_void_p(), ctypes.c_void_p()
        rc = _ADVAPI32.GetNamedSecurityInfoW(
            str(target), _WinAclConsts.SE_FILE_OBJECT, _WinAclConsts.DACL_SEC_INFO,
            None, None, ctypes.byref(dacl_p), None, ctypes.byref(sd_p),
        )
        return (dacl_p, sd_p) if rc == 0 and sd_p.value else None

    def _verify_win32_dacl(target: Path) -> bool:
        owner_sid = _current_process_sid()
        if not owner_sid:
            return False
        sec_ptrs = _get_named_dacl(target)
        if sec_ptrs is None:
            return False
        p_dacl, p_sd = sec_ptrs
        with ExitStack() as stack:
            stack.callback(_KERNEL32.LocalFree, p_sd)
            if not p_dacl.value:
                return False
            ctrl = wintypes.WORD(0)
            rev = wintypes.DWORD(0)
            if not _ADVAPI32.GetSecurityDescriptorControl(
                p_sd, ctypes.byref(ctrl), ctypes.byref(rev)
            ):
                return False
            if (ctrl.value & _WinAclConsts.SE_DACL_PROTECTED) == 0:
                return False
            return _check_dacl_aces(p_dacl, owner_sid.upper())


def _retry_sleep(delay: float, max_delay: float) -> float:
    time.sleep(delay + random.uniform(0.005, 0.020))
    return min(delay * 2.0, max_delay)


def replace_with_retry(
    src: Path,
    dst: Path,
    max_timeout: float = 5.0,
    initial_delay: float = 0.010,
    max_delay: float = 0.250,
) -> None:
    """Atomically replace dst with src, retrying transient Windows sharing violations."""
    deadline = time.monotonic() + max_timeout
    delay = initial_delay
    while True:
        try:
            os.replace(src, dst)
            return
        except OSError as exc:
            is_win_busy = sys.platform == "win32" and getattr(exc, "winerror", None) in (32, 5)
            if not is_win_busy or time.monotonic() >= deadline:
                raise
            delay = _retry_sleep(delay, max_delay)


def set_owner_only_permissions(path: Path | str) -> None:
    """Apply strict owner-only ACLs (Win32 protected DACL or POSIX 0o600/0o700)."""
    target = Path(path)
    if not target.exists():
        return
    if sys.platform == "win32":
        with ExitStack() as stack:
            psids, sid_bytes = _resolve_win32_sids(target, stack)
            acl_buf = _build_protected_dacl(target, psids, sid_bytes)
            sec_flags = (
                _WinAclConsts.DACL_SEC_INFO | _WinAclConsts.PROTECTED_DACL_SEC_INFO
            )
            rc = _ADVAPI32.SetNamedSecurityInfoW(
                str(target),
                _WinAclConsts.SE_FILE_OBJECT,
                sec_flags,
                None,
                None,
                ctypes.cast(acl_buf, ctypes.c_void_p),
                None,
            )
            if rc != 0:
                msg = f"SetNamedSecurityInfoW failed on '{target.name}' (rc={rc})."
                raise _raise_acl_error(msg)
        return

    posix_mode = 0o700 if target.is_dir() else 0o600
    try:
        os.chmod(target, posix_mode)
    except OSError as exc:
        raise _raise_acl_error(
            f"Failed to set mode {oct(posix_mode)} on '{target.name}': {exc}",
            exc,
        ) from exc


def verify_owner_only_permissions(path: Path | str) -> bool:
    """Return True iff target exists and grants access strictly to owner (plus SYSTEM/Admins)."""
    target = Path(path)
    if not target.exists():
        return False
    if sys.platform == "win32":
        return _verify_win32_dacl(target)
    try:
        return (target.stat().st_mode & 0o077) == 0
    except OSError:
        return False


def _ensure_owner_acl(target: Path, owner_only: bool) -> None:
    if owner_only and not verify_owner_only_permissions(target):
        set_owner_only_permissions(target)


def _write_temp_and_swap(target: Path, data: bytes, *, owner_only: bool) -> None:
    tmp_path: Path | None = None
    swapped = False
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if owner_only:
            set_owner_only_permissions(tmp_path)
        replace_with_retry(tmp_path, target)
        swapped = True
    except OSError as exc:
        raise _raise_acl_error(f"Failed to write file '{target.name}': {exc}", exc) from exc
    finally:
        if not swapped and tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def atomic_write_bytes(
    path: Path,
    data: bytes,
    *,
    owner_only: bool = True,
    stop_roots: Sequence[Path] = (),
) -> None:
    """Atomically write bytes after verifying no symlinks/reparse points exist on path."""
    reject_symlinks_on_path_and_ancestors(path, stop_roots=stop_roots)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise _raise_acl_error(f"Failed to prepare directory '{path.parent}': {exc}", exc) from exc
    reject_symlinks_on_path_and_ancestors(path, stop_roots=stop_roots)
    _ensure_owner_acl(path.parent, owner_only)
    _write_temp_and_swap(path, data, owner_only=owner_only)


def atomic_write_text(
    path: Path,
    content: str,
    *,
    owner_only: bool = True,
    stop_roots: Sequence[Path] = (),
) -> None:
    """Atomically write UTF-8 text to path with optional owner-only permissions."""
    atomic_write_bytes(
        path,
        content.encode("utf-8"),
        owner_only=owner_only,
        stop_roots=stop_roots,
    )


def open_staged_file_no_follow(staged: Path) -> int:
    """Open a staged attachment path with O_RDONLY|O_NOFOLLOW and mapped OpenDVError."""
    try:
        return safe_open_no_follow(
            staged,
            os.O_RDONLY,
            stop_roots=build_stop_roots([staged.parent]),
        )
    except OpenDVError:
        raise
    except FileNotFoundError as exc:
        raise OpenDVError(
            f"Staged attachment file not found: {staged}",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        ) from exc
    except PermissionError as exc:
        if staged.is_dir():
            raise OpenDVError(
                f"Staged attachment path is a directory, not a regular file: {staged}",
                error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
            ) from exc
        raise OpenDVError(
            f"Permission denied opening staged attachment '{staged}': {exc}",
            error_code=ErrorCode.INTERNAL_SERVER_ERROR,
        ) from exc
    except OSError as exc:
        raise OpenDVError(
            f"Failed to open staged attachment '{staged}': {exc}",
            error_code=ErrorCode.INTERNAL_SERVER_ERROR,
        ) from exc


__all__ = [
    "atomic_write_bytes",
    "atomic_write_text",
    "open_staged_file_no_follow",
    "replace_with_retry",
    "set_owner_only_permissions",
    "verify_owner_only_permissions",
]

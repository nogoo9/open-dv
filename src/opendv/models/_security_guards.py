"""Internal Layer-1 stdlib path, symlink, O_NOFOLLOW, and ZIP streaming security guards.

Intentionally excluded from `opendv.models.__init__` to respect the D16 token budget.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import unicodedata
import zipfile
import zlib
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath
from typing import Final

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.project import WINDOWS_RESERVED_NAMES

WIN_REPARSE_ATTR: Final[int] = 0x0400
MAX_ARCHIVE_ENTRIES: Final[int] = 500
MAX_ARCHIVE_UNCOMPRESSED_BYTES: Final[int] = 250 * 1024 * 1024
MAX_ARCHIVE_COMPRESSION_RATIO: Final[float] = 100.0
ARCHIVE_RATIO_MIN_ENTRY_BYTES: Final[int] = 1024 * 1024
ARCHIVE_STREAM_CHUNK_BYTES: Final[int] = 64 * 1024

_DRIVE_PREFIX_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z]:")
_SHORT_8_3_RE: Final[re.Pattern[str]] = re.compile(r"~\d+(?:\.|$)")
_WIN_ILLEGAL_CHARS_RE: Final[re.Pattern[str]] = re.compile(r'[<>:"|?*]')
_SPECIAL_UNIX_MODES: Final[tuple[int, ...]] = (
    stat.S_IFLNK,
    stat.S_IFCHR,
    stat.S_IFBLK,
    stat.S_IFIFO,
    stat.S_IFSOCK,
)


def _sec_error(
    msg: str,
    error_code: ErrorCode = ErrorCode.ARCHIVE_SECURITY_VIOLATION,
) -> OpenDVError:
    return OpenDVError(msg, error_code=error_code)


def _upper_win_drive(path_str: str) -> str:
    if os.name == "nt" and len(path_str) >= 2 and path_str[1] == ":":
        return path_str[0].upper() + path_str[1:]
    return path_str


def _is_reparse_or_symlink(path: Path) -> bool:
    if path.is_symlink():
        return True
    try:
        st = path.lstat()
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    win_attrs = getattr(st, "st_file_attributes", 0)
    return bool(win_attrs & WIN_REPARSE_ATTR)


def build_stop_roots(roots: Sequence[Path | str]) -> tuple[Path, ...]:
    """Build deduplicated stop_roots covering both abspath and realpath forms."""
    seen: set[str] = set()
    result: list[Path] = []
    for root in roots:
        for candidate in (os.path.abspath(str(root)), os.path.realpath(root)):
            norm = os.path.normcase(_upper_win_drive(candidate))
            if norm not in seen:
                seen.add(norm)
                result.append(Path(candidate))
    return tuple(result)


def reject_symlinks_on_path_and_ancestors(
    target: Path,
    *,
    stop_roots: Sequence[Path] = (),
    reparse_check: Callable[[Path], bool] | None = None,
) -> None:
    """Reject '..' segments and symlinks/reparse points on target and its ancestors."""
    if ".." in target.parts:
        raise _sec_error(f"Path traversal '..' rejected in {target}")
    checker = reparse_check or _is_reparse_or_symlink
    stop_norms = {os.path.normcase(os.path.abspath(str(r))) for r in stop_roots}
    cur = Path(os.path.abspath(str(target)))
    while True:
        cur_norm = os.path.normcase(str(cur))
        if cur_norm in stop_norms:
            break
        if checker(cur):
            raise _sec_error(f"Symlink or reparse point rejected at {cur}")
        parent = cur.parent
        if parent == cur:
            break
        cur = parent


def validate_containment(base_dir: Path, target: Path) -> Path:
    """Ensure resolved target stays strictly inside resolved base_dir."""
    base_real = os.path.normcase(os.path.realpath(base_dir))
    target_real = os.path.normcase(os.path.realpath(target))
    prefix = base_real if base_real.endswith(os.sep) else base_real + os.sep
    if target_real != base_real and not target_real.startswith(prefix):
        raise _sec_error(f"Path '{target}' escapes containment root '{base_dir}'")
    return Path(target_real)


def safe_open_no_follow(
    path: Path,
    flags: int,
    mode: int = 0o600,
    *,
    stop_roots: Sequence[Path] = (),
    reparse_check: Callable[[Path], bool] | None = None,
) -> int:
    """Open a regular file with O_NOFOLLOW/O_BINARY after checking containment and ancestors."""
    if ".." in path.parts:
        raise _sec_error(f"Path traversal '..' rejected in {path}")
    checker = reparse_check or _is_reparse_or_symlink
    path_str = os.path.normpath(_upper_win_drive(os.path.abspath(str(path))))
    exact_stop_root = False
    if stop_roots:
        norm_path = os.path.normcase(path_str)
        matched_root: str | None = None
        matched_prefix: str | None = None
        for root in stop_roots:
            root_str = os.path.normpath(_upper_win_drive(os.path.abspath(str(root))))
            norm_root = os.path.normcase(root_str)
            if norm_path == norm_root:
                matched_root = root_str
                exact_stop_root = True
                break
            prefix = norm_root if norm_root.endswith(os.sep) else norm_root + os.sep
            if norm_path.startswith(prefix) and matched_root is None:
                matched_root = root_str
                matched_prefix = root_str if root_str.endswith(os.sep) else root_str + os.sep
        if matched_root is None:
            raise _sec_error(f"Path '{path}' escapes allowed containment roots")
        if exact_stop_root:
            path_str = matched_root
        else:
            if matched_prefix is None:
                raise _sec_error(f"Path '{path}' escapes allowed containment roots")
            path_str = matched_prefix + path_str[len(matched_prefix) :]
            if not path_str.startswith(matched_prefix):
                raise _sec_error(f"Path '{path}' escapes allowed containment roots")
    safe_path = Path(path_str)
    if not exact_stop_root:
        reject_symlinks_on_path_and_ancestors(
            safe_path.parent,
            stop_roots=stop_roots,
            reparse_check=checker,
        )
    if checker(safe_path):
        raise _sec_error(f"Refusing to open symlink or reparse target: {path}")
    open_flags = flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path_str, open_flags, mode)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise _sec_error(f"Non-regular file rejected: {path}")
    except Exception:
        os.close(fd)
        raise
    return fd


def validate_zip_member_info(
    info: zipfile.ZipInfo,
    *,
    seen_normalized: set[str] | None = None,
    allow_dirs: bool = False,
    reject_encrypted: bool = False,
    forbidden_names: frozenset[str] = frozenset(),
    forbidden_prefixes: tuple[str, ...] = (),
) -> tuple[PurePosixPath, bool]:
    """Validate a single ZipInfo member against traversal, symlink, reparse, and OS hazards."""
    raw_name = info.filename
    raw_orig = getattr(info, "orig_filename", None)
    orig_name = raw_name if raw_orig is None else raw_orig
    if not raw_name:
        raise _sec_error("Empty archive member name rejected.")
    if "\\" in raw_name or "\\" in orig_name:
        raise _sec_error(f"Backslash rejected in archive member '{orig_name}'.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in orig_name) or any(
        ord(ch) < 32 or ord(ch) == 127 for ch in raw_name
    ):
        raise _sec_error(f"Control or NUL character rejected in archive member '{orig_name}'.")
    if orig_name != raw_name:
        raise _sec_error(
            f"Archive member name divergence rejected: '{orig_name}' vs '{raw_name}'."
        )
    if raw_name.startswith(("/", "//")):
        raise _sec_error(f"Absolute or UNC path rejected in archive member '{raw_name}'.")
    if _DRIVE_PREFIX_RE.match(raw_name):
        raise _sec_error(f"Windows drive prefix rejected in archive member '{raw_name}'.")
    if ":" in raw_name:
        raise _sec_error(f"Alternate Data Stream ':' rejected in archive member '{raw_name}'.")
    if reject_encrypted and (info.flag_bits & 0x1):
        raise _sec_error(
            f"Encrypted archive member '{raw_name}' cannot be processed.",
            ErrorCode.VERIFICATION_GATE_FAILED,
        )
    if info.external_attr & WIN_REPARSE_ATTR:
        raise _sec_error(f"NTFS reparse point attribute rejected on '{raw_name}'.")

    unix_mode = (info.external_attr >> 16) & 0xFFFF
    if stat.S_IFMT(unix_mode) in _SPECIAL_UNIX_MODES:
        raise _sec_error(f"Symlink or special device entry rejected in archive: '{raw_name}'.")

    is_dir = info.is_dir() or raw_name.endswith("/")
    if is_dir and not allow_dirs:
        raise _sec_error(f"Directory entry rejected in archive: '{raw_name}'.")
    trimmed = raw_name[:-1] if is_dir and raw_name.endswith("/") else raw_name
    if not trimmed or trimmed.endswith("/"):
        raise _sec_error(f"Malformed archive member path '{raw_name}'.")

    parts = trimmed.split("/")
    for seg in parts:
        if seg in ("", ".", ".."):
            raise _sec_error(f"Unsafe path segment '{seg}' in '{raw_name}'.")
        if seg.endswith((".", " ")):
            raise _sec_error(f"Trailing dot or space rejected in '{raw_name}'.")
        if _SHORT_8_3_RE.search(seg):
            raise _sec_error(f"Windows 8.3 short-name segment rejected in '{raw_name}'.")
        if _WIN_ILLEGAL_CHARS_RE.search(seg):
            raise _sec_error(f"Illegal filename character rejected in '{raw_name}'.")
        lowered = seg.lower()
        stem = lowered.split(".", 1)[0]
        if lowered in WINDOWS_RESERVED_NAMES or stem in WINDOWS_RESERVED_NAMES:
            raise _sec_error(f"Windows reserved device name rejected in '{raw_name}'.")
        if lowered in forbidden_names or (
            forbidden_prefixes and lowered.startswith(forbidden_prefixes)
        ):
            raise _sec_error(f"Forbidden internal state entry rejected: '{raw_name}'.")

    clean_path = PurePosixPath(*parts)
    if seen_normalized is not None:
        norm_key = unicodedata.normalize("NFC", clean_path.as_posix()).casefold()
        if norm_key in seen_normalized:
            raise _sec_error(
                f"NFC/case-folded path collision detected for '{clean_path.as_posix()}'."
            )
        seen_normalized.add(norm_key)
    return clean_path, is_dir


def stream_zip_member_bounded(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    rel_posix: str,
    zip_disk_size: int,
    chunk_size: int = ARCHIVE_STREAM_CHUNK_BYTES,
    max_total_bytes: int = MAX_ARCHIVE_UNCOMPRESSED_BYTES,
    total_so_far: int = 0,
    max_ratio: float = MAX_ARCHIVE_COMPRESSION_RATIO,
    ratio_min_entry_bytes: int = ARCHIVE_RATIO_MIN_ENTRY_BYTES,
    size_exceeded_code: ErrorCode = ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
    ratio_error_code: ErrorCode = ErrorCode.ARCHIVE_SECURITY_VIOLATION,
    corrupt_error_code: ErrorCode = ErrorCode.ARCHIVE_SECURITY_VIOLATION,
    on_chunk: Callable[[bytes], None] | None = None,
) -> tuple[str, int]:
    """Stream one ZipInfo member in bounded chunks, checking size, ratio, and SHA-256."""
    compressed_size = max(min(info.compress_size, max(zip_disk_size, 1)), 1)
    entry_bytes = 0
    hasher = hashlib.sha256()

    try:
        with zf.open(info, "r") as stream:
            while chunk := stream.read(chunk_size):
                entry_bytes += len(chunk)
                if total_so_far + entry_bytes > max_total_bytes:
                    raise _sec_error(
                        f"Archive uncompressed size exceeds {max_total_bytes} byte limit.",
                        size_exceeded_code,
                    )
                if (
                    entry_bytes > ratio_min_entry_bytes
                    and (entry_bytes / compressed_size) > max_ratio
                ):
                    raise _sec_error(
                        f"Archive compression ratio exceeded in '{rel_posix}'.",
                        ratio_error_code,
                    )
                hasher.update(chunk)
                if on_chunk is not None:
                    on_chunk(chunk)
    except (zipfile.BadZipFile, RuntimeError, EOFError, OSError, zlib.error) as exc:
        raise _sec_error(
            f"Corrupt or unreadable archive stream for '{rel_posix}': {exc}",
            corrupt_error_code,
        ) from exc

    return hasher.hexdigest(), entry_bytes


__all__ = [
    "ARCHIVE_RATIO_MIN_ENTRY_BYTES",
    "ARCHIVE_STREAM_CHUNK_BYTES",
    "MAX_ARCHIVE_COMPRESSION_RATIO",
    "MAX_ARCHIVE_ENTRIES",
    "MAX_ARCHIVE_UNCOMPRESSED_BYTES",
    "WIN_REPARSE_ATTR",
    "_is_reparse_or_symlink",
    "_upper_win_drive",
    "build_stop_roots",
    "reject_symlinks_on_path_and_ancestors",
    "safe_open_no_follow",
    "stream_zip_member_bounded",
    "validate_containment",
    "validate_zip_member_info",
]

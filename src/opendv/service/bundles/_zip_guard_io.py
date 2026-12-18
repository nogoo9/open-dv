"""Low-level O_NOFOLLOW archive open, symlink guard, and binary extraction helpers (D16 split)."""

from __future__ import annotations

import errno
import os
import zipfile
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath
from typing import Final

from opendv.models._security_guards import (
    ARCHIVE_STREAM_CHUNK_BYTES,
    build_stop_roots,
    validate_containment,
)
from opendv.models._security_guards import (
    reject_symlinks_on_path_and_ancestors as _sg_reject_symlinks_on_path_and_ancestors,
)
from opendv.models._security_guards import (
    safe_open_no_follow as _sg_safe_open_no_follow,
)
from opendv.models.errors import ErrorCode, OpenDVError

FORBIDDEN_INTERNAL_NAMES: Final[frozenset[str]] = frozenset(
    {
        "secrets.json",
        "project.sqlite",
        "project.sqlite-wal",
        "project.sqlite-shm",
        "runtime.sqlite",
        "runtime.sqlite-wal",
        "runtime.sqlite-shm",
    }
)
FORBIDDEN_INTERNAL_PREFIXES: Final[tuple[str, ...]] = (
    ".lock",
    ".staging",
    ".tmp",
    ".runtime",
    ".trash-",
    ".backup-replace-",
)


def _sec_error(
    msg: str,
    error_code: ErrorCode = ErrorCode.ARCHIVE_SECURITY_VIOLATION,
) -> OpenDVError:
    return OpenDVError(msg, error_code=error_code)


def reject_symlinks_io(
    target: Path,
    *,
    stop_roots: Sequence[Path] = (),
    reparse_check: Callable[[Path], bool] | None = None,
) -> None:
    """Reject '..' segments and symlinks/reparse points on target and its ancestors."""
    _sg_reject_symlinks_on_path_and_ancestors(
        target,
        stop_roots=stop_roots,
        reparse_check=reparse_check,
    )


def safe_open_no_follow_io(
    path: Path,
    flags: int,
    mode: int = 0o600,
    *,
    stop_roots: Sequence[Path] = (),
    reparse_check: Callable[[Path], bool] | None = None,
) -> int:
    """Open a file with O_NOFOLLOW/O_BINARY after checking parent has no symlinks."""
    try:
        return _sg_safe_open_no_follow(
            path,
            flags,
            mode,
            stop_roots=stop_roots,
            reparse_check=reparse_check,
        )
    except OSError as exc:
        if exc.errno == getattr(errno, "ELOOP", -1):
            raise _sec_error(
                f"Symlink or reparse loop (ELOOP) rejected opening '{path}': {exc}"
            ) from exc
        raise


def open_archive_fd(
    zip_path: Path,
    stop_roots: Sequence[Path],
    *,
    reparse_check: Callable[[Path], bool] | None = None,
) -> tuple[int, int]:
    """Safely open `zip_path` via O_NOFOLLOW and return `(fd, file_size)`."""
    try:
        fd = safe_open_no_follow_io(
            zip_path, os.O_RDONLY, stop_roots=stop_roots, reparse_check=reparse_check
        )
    except OpenDVError:
        raise
    except FileNotFoundError as exc:
        raise OpenDVError(
            f"Bundle archive not found: {zip_path}",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        ) from exc
    except OSError as exc:
        raise _sec_error(
            f"Cannot safely open bundle archive '{zip_path.name}': {exc}"
        ) from exc
    try:
        zip_disk_size = os.fstat(fd).st_size
    except OSError as exc:
        os.close(fd)
        raise _sec_error(
            f"Cannot stat bundle archive '{zip_path.name}': {exc}"
        ) from exc
    return fd, zip_disk_size


def extract_from_zipfile(
    zf: zipfile.ZipFile,
    binary_entries: Sequence[str],
    staging_root: Path,
    extract_stops: tuple[Path, ...],
    *,
    chunk_size: int = ARCHIVE_STREAM_CHUNK_BYTES,
    reparse_check: Callable[[Path], bool] | None = None,
) -> list[Path]:
    """Extract verified binary archive members into `staging_root` with O_NOFOLLOW + O_EXCL."""
    extracted: list[Path] = []
    for rel_posix in binary_entries:
        dest = staging_root / Path(*PurePosixPath(rel_posix).parts)
        reject_symlinks_io(dest.parent, stop_roots=extract_stops, reparse_check=reparse_check)
        dest.parent.mkdir(parents=True, exist_ok=True)
        validate_containment(staging_root, dest)
        fd = safe_open_no_follow_io(
            dest,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
            stop_roots=extract_stops,
            reparse_check=reparse_check,
        )
        try:
            try:
                out_raw = os.fdopen(fd, "wb")
            except Exception:
                os.close(fd)
                raise
            with out_raw as out_f, zf.open(rel_posix, "r") as in_f:
                while chunk := in_f.read(chunk_size):
                    out_f.write(chunk)
                out_f.flush()
        except Exception:
            dest.unlink(missing_ok=True)
            raise
        extracted.append(dest)
    return extracted


def safe_extract_binary_entries_io(
    zip_path: Path | None,
    binary_entries: Sequence[str],
    staging_root: Path,
    *,
    stop_roots: Sequence[Path] = (),
    zf: zipfile.ZipFile | None = None,
    chunk_size: int = ARCHIVE_STREAM_CHUNK_BYTES,
    reparse_check: Callable[[Path], bool] | None = None,
) -> list[Path]:
    """Safely extract already-verified binary entries into staging_root via O_NOFOLLOW."""
    if not binary_entries:
        return []
    norm_stops = build_stop_roots(stop_roots) if stop_roots else ()
    reject_symlinks_io(staging_root, stop_roots=norm_stops, reparse_check=reparse_check)
    extract_stops = build_stop_roots([staging_root, *norm_stops])
    if zf is not None:
        return extract_from_zipfile(
            zf,
            binary_entries,
            staging_root,
            extract_stops,
            chunk_size=chunk_size,
            reparse_check=reparse_check,
        )
    if zip_path is None:
        raise _sec_error("Either zip_path or an open zf handle is required for extraction.")
    fd, _ = open_archive_fd(zip_path, norm_stops, reparse_check=reparse_check)
    try:
        stream = os.fdopen(fd, "rb")
    except Exception:
        os.close(fd)
        raise
    with stream:
        try:
            opened_zf = zipfile.ZipFile(stream, "r")
        except (zipfile.BadZipFile, OSError) as exc:
            raise _sec_error(
                f"Invalid .opendv.zip archive '{zip_path.name}': {exc}"
            ) from exc
        with opened_zf:
            return extract_from_zipfile(
                opened_zf,
                binary_entries,
                staging_root,
                extract_stops,
                chunk_size=chunk_size,
                reparse_check=reparse_check,
            )


__all__ = [
    "FORBIDDEN_INTERNAL_NAMES",
    "FORBIDDEN_INTERNAL_PREFIXES",
    "extract_from_zipfile",
    "open_archive_fd",
    "reject_symlinks_io",
    "safe_extract_binary_entries_io",
    "safe_open_no_follow_io",
]

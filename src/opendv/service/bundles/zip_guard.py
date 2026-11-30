"""Zero-trust archive security guards for portable .opendv.zip bundles."""

from __future__ import annotations

import errno
import json
import os
import re
import zipfile
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Final

from pydantic import ValidationError

from opendv.models._security_guards import (
    ARCHIVE_RATIO_MIN_ENTRY_BYTES,
    ARCHIVE_STREAM_CHUNK_BYTES,
    MAX_ARCHIVE_COMPRESSION_RATIO,
    MAX_ARCHIVE_ENTRIES,
    MAX_ARCHIVE_UNCOMPRESSED_BYTES,
    build_stop_roots,
    stream_zip_member_bounded,
    validate_containment,
    validate_zip_member_info,
)
from opendv.models._security_guards import (
    WIN_REPARSE_ATTR as _SG_WIN_REPARSE_ATTR,
)
from opendv.models._security_guards import (
    _is_reparse_or_symlink as _sg_is_reparse_or_symlink,
)
from opendv.models._security_guards import (
    reject_symlinks_on_path_and_ancestors as _sg_reject_symlinks_on_path_and_ancestors,
)
from opendv.models._security_guards import (
    safe_open_no_follow as _sg_safe_open_no_follow,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.json_hasher import CanonicalizationError, loads_jcs
from opendv.models.project import BundleManifest, TargetManifest

MAX_BUNDLE_UNCOMPRESSED_BYTES: Final[int] = MAX_ARCHIVE_UNCOMPRESSED_BYTES
MAX_BUNDLE_ENTRIES: Final[int] = MAX_ARCHIVE_ENTRIES
MAX_COMPRESSION_RATIO: Final[float] = MAX_ARCHIVE_COMPRESSION_RATIO
RATIO_CHECK_THRESHOLD_BYTES: Final[int] = ARCHIVE_RATIO_MIN_ENTRY_BYTES
CHUNK_SIZE: Final[int] = ARCHIVE_STREAM_CHUNK_BYTES
WIN_REPARSE_ATTR: Final[int] = _SG_WIN_REPARSE_ATTR

MAX_MANIFEST_BYTES: Final[int] = 4 * 1024 * 1024
MAX_TOTAL_JSON_BYTES: Final[int] = 32 * 1024 * 1024
MAX_JSON_OBJECT_BYTES: Final[int] = 16 * 1024 * 1024
MAX_JSON_NESTING_DEPTH: Final[int] = 64
TARGET_MANIFEST_ENTRY: Final[str] = "targets/duckdb_local/target_manifest.json"
_UNSET: Final[object] = object()

_JSON_LEX_RE: Final[re.Pattern[str]] = re.compile(r'\\.|["{}\[\]]', re.DOTALL)
_FORBIDDEN_INTERNAL_NAMES: Final[frozenset[str]] = frozenset(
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
_FORBIDDEN_INTERNAL_PREFIXES: Final[tuple[str, ...]] = (
    ".lock",
    ".staging",
    ".tmp",
    ".runtime",
    ".trash-",
    ".backup-replace-",
)


@dataclass(frozen=True, slots=True)
class VerifiedBundle:
    """In-memory verified contents of an .opendv.zip archive before any disk extraction."""

    manifest: BundleManifest
    json_entries: dict[str, bytes]
    binary_entries: tuple[str, ...]
    total_uncompressed_bytes: int


def _sec_error(
    msg: str,
    error_code: ErrorCode = ErrorCode.ARCHIVE_SECURITY_VIOLATION,
) -> OpenDVError:
    return OpenDVError(msg, error_code=error_code)


# Preserve monkeypatch compatibility on zip_guard._is_reparse_or_symlink
_is_reparse_or_symlink = _sg_is_reparse_or_symlink


def _effective_reparse_check() -> Callable[[Path], bool] | None:
    return (
        None
        if _is_reparse_or_symlink is _sg_is_reparse_or_symlink
        else _is_reparse_or_symlink
    )


def reject_symlinks_on_path_and_ancestors(
    target: Path,
    *,
    stop_roots: Sequence[Path] = (),
) -> None:
    """Reject '..' segments and symlinks/reparse points on target and its ancestors."""
    _sg_reject_symlinks_on_path_and_ancestors(
        target,
        stop_roots=stop_roots,
        reparse_check=_effective_reparse_check(),
    )


def safe_open_no_follow(
    path: Path,
    flags: int,
    mode: int = 0o600,
    *,
    stop_roots: Sequence[Path] = (),
) -> int:
    """Open a file with O_NOFOLLOW/O_BINARY after checking parent has no symlinks."""
    try:
        return _sg_safe_open_no_follow(
            path,
            flags,
            mode,
            stop_roots=stop_roots,
            reparse_check=_effective_reparse_check(),
        )
    except OSError as exc:
        if exc.errno == getattr(errno, "ELOOP", -1):
            raise _sec_error(
                f"Symlink or reparse loop (ELOOP) rejected opening '{path}': {exc}"
            ) from exc
        raise


def validate_archive_member(
    info: zipfile.ZipInfo,
    seen_normalized: set[str] | None = None,
) -> PurePosixPath:
    """Validate a single ZipInfo member against traversal, symlink, reparse, ADS, and OS hazards."""
    clean_path, _ = validate_zip_member_info(
        info,
        seen_normalized=seen_normalized,
        allow_dirs=False,
        reject_encrypted=False,
        forbidden_names=_FORBIDDEN_INTERNAL_NAMES,
        forbidden_prefixes=_FORBIDDEN_INTERNAL_PREFIXES,
    )
    return clean_path


def _is_binary_member(rel_posix: str) -> bool:
    lowered = rel_posix.lower()
    if lowered == TARGET_MANIFEST_ENTRY:
        return False
    return lowered.startswith(("sources/", "targets/"))


def _is_json_member(rel_posix: str) -> bool:
    return not _is_binary_member(rel_posix) and rel_posix.lower().endswith(
        (".json", ".jsonl")
    )


def check_json_nesting_depth(
    text: str,
    *,
    max_depth: int = MAX_JSON_NESTING_DEPTH,
    label: str = "json",
) -> None:
    """Verify structural JSON bracket/brace nesting depth <= max_depth before json.loads."""
    depth = 0
    in_string = False
    for match in _JSON_LEX_RE.finditer(text):
        tok = match.group(0)
        if in_string:
            if tok == '"':
                in_string = False
        elif tok == '"':
            in_string = True
        elif tok in ("{", "["):
            depth += 1
            if depth > max_depth:
                raise _sec_error(
                    f"JSON nesting depth exceeds {max_depth} limit in '{label}'."
                )
        elif tok in ("}", "]"):
            depth = max(0, depth - 1)
        elif tok.startswith("\\"):
            raise _sec_error(f"Invalid escape outside JSON string in '{label}'.")


def parse_json_bounded(
    raw: bytes,
    *,
    max_bytes: int = MAX_JSON_OBJECT_BYTES,
    max_depth: int = MAX_JSON_NESTING_DEPTH,
    label: str = "json",
) -> Any:
    """Decode and parse UTF-8 JSON bytes enforcing byte-size and nesting-depth caps."""
    if len(raw) > max_bytes:
        raise _sec_error(
            f"JSON entry '{label}' exceeds {max_bytes} byte limit.",
            ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
        )
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _sec_error(f"Invalid UTF-8 in bundle entry '{label}': {exc}") from exc
    check_json_nesting_depth(text, max_depth=max_depth, label=label)
    try:
        return loads_jcs(text)
    except (
        json.JSONDecodeError,
        RecursionError,
        CanonicalizationError,
        OverflowError,
        ValueError,
    ) as exc:
        raise _sec_error(f"Invalid JSON in bundle entry '{label}': {exc}") from exc


def parse_jsonl_bounded(
    raw: bytes,
    *,
    max_line_bytes: int = MAX_JSON_OBJECT_BYTES,
    max_depth: int = MAX_JSON_NESTING_DEPTH,
    label: str = "jsonl",
) -> list[dict[str, Any]]:
    """Decode and parse UTF-8 JSONL bytes enforcing per-line byte-size and depth caps."""
    if not raw:
        return []
    rows: list[dict[str, Any]] = []
    for line_bytes in raw.splitlines():
        stripped_bytes = line_bytes.strip()
        if not stripped_bytes:
            continue
        obj = parse_json_bounded(
            stripped_bytes,
            max_bytes=max_line_bytes,
            max_depth=max_depth,
            label=label,
        )
        if not isinstance(obj, dict):
            raise _sec_error(
                f"Invalid JSONL line in '{label}': expected JSON object."
            )
        rows.append(obj)
    return rows


def _open_archive_fd(zip_path: Path, stop_roots: Sequence[Path]) -> tuple[int, int]:
    try:
        fd = safe_open_no_follow(zip_path, os.O_RDONLY, stop_roots=stop_roots)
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


def _stream_bundle_member(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    rel_posix: str,
    zip_disk_size: int,
    max_total_bytes: int,
    total_so_far: int,
    on_chunk: Callable[[bytes], None] | None,
) -> tuple[str, int]:
    return stream_zip_member_bounded(
        zf,
        info,
        rel_posix=rel_posix,
        zip_disk_size=zip_disk_size,
        chunk_size=CHUNK_SIZE,
        max_total_bytes=max_total_bytes,
        total_so_far=total_so_far,
        max_ratio=MAX_COMPRESSION_RATIO,
        ratio_min_entry_bytes=RATIO_CHECK_THRESHOLD_BYTES,
        size_exceeded_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
        ratio_error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        corrupt_error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        on_chunk=on_chunk,
    )


def _verify_open_zipfile(zf: zipfile.ZipFile, *, zip_disk_size: int) -> VerifiedBundle:
    try:
        infos = zf.infolist()
    except (zipfile.BadZipFile, OSError) as exc:
        raise _sec_error(f"Invalid .opendv.zip central directory: {exc}") from exc
    if len(infos) > MAX_BUNDLE_ENTRIES:
        raise _sec_error(
            f"Archive entry count {len(infos)} exceeds limit of {MAX_BUNDLE_ENTRIES}."
        )

    seen_normalized: set[str] = set()
    clean_infos: list[tuple[str, zipfile.ZipInfo]] = []
    manifest_info: zipfile.ZipInfo | None = None
    for info in infos:
        rel_posix = validate_archive_member(info, seen_normalized).as_posix()
        if rel_posix == "manifest.json":
            manifest_info = info
        clean_infos.append((rel_posix, info))

    if manifest_info is None:
        raise _sec_error("Archive is missing required manifest.json.")

    manifest_buf = bytearray()
    _, manifest_bytes = _stream_bundle_member(
        zf,
        manifest_info,
        rel_posix="manifest.json",
        zip_disk_size=zip_disk_size,
        max_total_bytes=MAX_MANIFEST_BYTES,
        total_so_far=0,
        on_chunk=manifest_buf.extend,
    )
    manifest_raw = bytes(manifest_buf)
    manifest_obj = parse_json_bounded(
        manifest_raw,
        max_bytes=MAX_MANIFEST_BYTES,
        label="manifest.json",
    )
    try:
        manifest = BundleManifest.model_validate(manifest_obj)
    except ValidationError as exc:
        raise _sec_error(f"Invalid bundle manifest.json: {exc}") from exc

    expected_names = set(manifest.entries)
    actual_names = {rel for rel, _ in clean_infos if rel != "manifest.json"}
    if expected_names != actual_names:
        raise _sec_error(
            "Bundle manifest entry list does not match archive contents.",
            ErrorCode.BUNDLE_HASH_MISMATCH,
        )

    total_uncompressed = manifest_bytes
    total_json_bytes = manifest_bytes
    actual_digests: dict[str, tuple[str, int]] = {}
    json_entries: dict[str, bytes] = {"manifest.json": manifest_raw}
    binary_entries: list[str] = []
    parsed_target_manifest: Any = _UNSET

    for rel_posix, info in clean_infos:
        if rel_posix == "manifest.json":
            continue
        is_binary = _is_binary_member(rel_posix)
        is_json = _is_json_member(rel_posix)
        is_jsonl = rel_posix.lower().endswith(".jsonl")
        buf = bytearray()
        entry_so_far = 0

        def _on_json_chunk(
            chunk: bytes,
            *,
            _buf: bytearray = buf,
            _rel: str = rel_posix,
            _is_jsonl: bool = is_jsonl,
        ) -> None:
            nonlocal total_json_bytes, entry_so_far
            entry_so_far += len(chunk)
            total_json_bytes += len(chunk)
            if total_json_bytes > MAX_TOTAL_JSON_BYTES:
                raise _sec_error(
                    f"Total decoded JSON exceeds {MAX_TOTAL_JSON_BYTES} byte limit.",
                    ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
                )
            if not _is_jsonl and entry_so_far > MAX_JSON_OBJECT_BYTES:
                raise _sec_error(
                    f"JSON entry '{_rel}' exceeds {MAX_JSON_OBJECT_BYTES} byte limit.",
                    ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
                )
            _buf.extend(chunk)

        digest, entry_bytes = _stream_bundle_member(
            zf,
            info,
            rel_posix=rel_posix,
            zip_disk_size=zip_disk_size,
            max_total_bytes=MAX_BUNDLE_UNCOMPRESSED_BYTES,
            total_so_far=total_uncompressed,
            on_chunk=_on_json_chunk if is_json else None,
        )
        total_uncompressed += entry_bytes
        actual_digests[rel_posix] = (digest, entry_bytes)

        expected_digest = manifest.entries[rel_posix]
        if (
            digest != expected_digest.sha256
            or entry_bytes != expected_digest.uncompressed_bytes
        ):
            raise _sec_error(
                f"SHA-256 or size mismatch for archive entry '{rel_posix}'.",
                ErrorCode.BUNDLE_HASH_MISMATCH,
            )

        if is_json:
            raw_entry = bytes(buf)
            if is_jsonl:
                parse_jsonl_bounded(raw_entry, label=rel_posix)
            else:
                parsed_obj = parse_json_bounded(raw_entry, label=rel_posix)
                if rel_posix.lower() == TARGET_MANIFEST_ENTRY:
                    parsed_target_manifest = parsed_obj
            json_entries[rel_posix] = raw_entry
        elif is_binary:
            binary_entries.append(rel_posix)

    if parsed_target_manifest is not _UNSET:
        try:
            TargetManifest.model_validate(parsed_target_manifest)
        except ValidationError as exc:
            raise _sec_error(f"Invalid {TARGET_MANIFEST_ENTRY}: {exc}") from exc

    return VerifiedBundle(
        manifest=manifest,
        json_entries=json_entries,
        binary_entries=tuple(binary_entries),
        total_uncompressed_bytes=total_uncompressed,
    )


@contextmanager
def open_verified_archive(
    zip_path: Path,
    *,
    stop_roots: Sequence[Path] = (),
) -> Iterator[tuple[VerifiedBundle, zipfile.ZipFile]]:
    """Verify an .opendv.zip via a single O_NOFOLLOW handle and yield (VerifiedBundle, ZipFile)."""
    norm_stops = build_stop_roots(stop_roots) if stop_roots else ()
    fd, zip_disk_size = _open_archive_fd(zip_path, norm_stops)
    try:
        stream = os.fdopen(fd, "rb")
    except Exception:
        os.close(fd)
        raise

    with stream:
        try:
            zf = zipfile.ZipFile(stream, "r")
        except (zipfile.BadZipFile, OSError) as exc:
            raise _sec_error(
                f"Invalid .opendv.zip archive '{zip_path.name}': {exc}"
            ) from exc
        with zf:
            verified = _verify_open_zipfile(zf, zip_disk_size=zip_disk_size)
            yield verified, zf


def inspect_and_verify_archive(
    zip_path: Path,
    *,
    stop_roots: Sequence[Path] = (),
) -> VerifiedBundle:
    """Verify all ZipInfo headers, limits, ratios, and manifest SHA-256 strictly in memory."""
    with open_verified_archive(zip_path, stop_roots=stop_roots) as (verified, _zf):
        return verified


def _extract_from_zipfile(
    zf: zipfile.ZipFile,
    binary_entries: Sequence[str],
    staging_root: Path,
    extract_stops: tuple[Path, ...],
) -> list[Path]:
    extracted: list[Path] = []
    for rel_posix in binary_entries:
        dest = staging_root / Path(*PurePosixPath(rel_posix).parts)
        reject_symlinks_on_path_and_ancestors(dest.parent, stop_roots=extract_stops)
        dest.parent.mkdir(parents=True, exist_ok=True)
        validate_containment(staging_root, dest)
        fd = safe_open_no_follow(
            dest,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
            stop_roots=extract_stops,
        )
        try:
            try:
                out_raw = os.fdopen(fd, "wb")
            except Exception:
                os.close(fd)
                raise
            with out_raw as out_f, zf.open(rel_posix, "r") as in_f:
                while chunk := in_f.read(CHUNK_SIZE):
                    out_f.write(chunk)
                out_f.flush()
        except Exception:
            dest.unlink(missing_ok=True)
            raise
        extracted.append(dest)
    return extracted


def safe_extract_binary_entries(
    zip_path: Path | None,
    binary_entries: Sequence[str],
    staging_root: Path,
    *,
    stop_roots: Sequence[Path] = (),
    zf: zipfile.ZipFile | None = None,
) -> list[Path]:
    """Safely extract already-verified binary entries into staging_root via O_NOFOLLOW."""
    if not binary_entries:
        return []
    norm_stops = build_stop_roots(stop_roots) if stop_roots else ()
    reject_symlinks_on_path_and_ancestors(staging_root, stop_roots=norm_stops)
    extract_stops = build_stop_roots([staging_root, *norm_stops])
    if zf is not None:
        return _extract_from_zipfile(zf, binary_entries, staging_root, extract_stops)
    if zip_path is None:
        raise _sec_error("Either zip_path or an open zf handle is required for extraction.")
    fd, _ = _open_archive_fd(zip_path, norm_stops)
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
            return _extract_from_zipfile(opened_zf, binary_entries, staging_root, extract_stops)


__all__ = [
    "CHUNK_SIZE",
    "MAX_BUNDLE_ENTRIES",
    "MAX_BUNDLE_UNCOMPRESSED_BYTES",
    "MAX_COMPRESSION_RATIO",
    "MAX_JSON_NESTING_DEPTH",
    "MAX_JSON_OBJECT_BYTES",
    "MAX_MANIFEST_BYTES",
    "MAX_TOTAL_JSON_BYTES",
    "RATIO_CHECK_THRESHOLD_BYTES",
    "TARGET_MANIFEST_ENTRY",
    "WIN_REPARSE_ATTR",
    "VerifiedBundle",
    "build_stop_roots",
    "check_json_nesting_depth",
    "inspect_and_verify_archive",
    "open_verified_archive",
    "parse_json_bounded",
    "parse_jsonl_bounded",
    "reject_symlinks_on_path_and_ancestors",
    "safe_extract_binary_entries",
    "safe_open_no_follow",
    "validate_archive_member",
    "validate_containment",
]

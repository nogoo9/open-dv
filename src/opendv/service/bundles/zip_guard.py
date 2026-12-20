"""Zero-trust archive security guards for portable .opendv.zip bundles."""

from __future__ import annotations

import os
import zipfile
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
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
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.project import BundleManifest, TargetManifest
from opendv.service.bundles._streaming_json_array import (
    is_decomposable_artifact_group_member,
    stream_json_array_member,
)
from opendv.service.bundles._streaming_jsonl import (
    MAX_BLOB_SHARDS,
    MAX_JSON_NESTING_DEPTH,
    MAX_JSONL_LINE_BYTES,
    MAX_STREAMED_BUNDLE_UNCOMPRESSED_BYTES,
    MAX_STREAMED_JSONL_BYTES,
    check_json_nesting_depth,
    is_blob_shard_member,
    is_under_blobs_dir,
)
from opendv.service.bundles._streaming_jsonl import (
    parse_json_bounded as _sj_parse_json_bounded,
)
from opendv.service.bundles._streaming_jsonl import (
    parse_jsonl_bounded as _sj_parse_jsonl_bounded,
)
from opendv.service.bundles._streaming_jsonl_verify import (
    peek_bundle_manifest_project_id,
    verify_blob_shard_member,
    verify_non_blob_jsonl_member,
)
from opendv.service.bundles._zip_guard_io import (
    FORBIDDEN_INTERNAL_NAMES as _FORBIDDEN_INTERNAL_NAMES,
)
from opendv.service.bundles._zip_guard_io import (
    FORBIDDEN_INTERNAL_PREFIXES as _FORBIDDEN_INTERNAL_PREFIXES,
)
from opendv.service.bundles._zip_guard_io import (
    open_archive_fd,
    reject_symlinks_io,
    safe_extract_binary_entries_io,
    safe_open_no_follow_io,
)

MAX_BUNDLE_UNCOMPRESSED_BYTES: Final[int] = MAX_ARCHIVE_UNCOMPRESSED_BYTES
MAX_BUNDLE_ENTRIES: Final[int] = MAX_ARCHIVE_ENTRIES
MAX_COMPRESSION_RATIO: Final[float] = MAX_ARCHIVE_COMPRESSION_RATIO
RATIO_CHECK_THRESHOLD_BYTES: Final[int] = ARCHIVE_RATIO_MIN_ENTRY_BYTES
CHUNK_SIZE: Final[int] = ARCHIVE_STREAM_CHUNK_BYTES
WIN_REPARSE_ATTR: Final[int] = _SG_WIN_REPARSE_ATTR

MAX_MANIFEST_BYTES: Final[int] = 4 * 1024 * 1024
MAX_TOTAL_JSON_BYTES: Final[int] = 32 * 1024 * 1024
MAX_JSON_OBJECT_BYTES: Final[int] = 16 * 1024 * 1024
TARGET_MANIFEST_ENTRY: Final[str] = "targets/duckdb_local/target_manifest.json"
_UNSET: Final[object] = object()


@dataclass(frozen=True, slots=True)
class VerifiedBundle:
    """Compact Pass-1 verification metadata for an `.opendv.zip` (zero buffered blob payloads)."""

    manifest: BundleManifest
    json_entry_names: tuple[str, ...]
    binary_entries: tuple[str, ...]
    total_uncompressed_bytes: int
    blob_entry_names: tuple[str, ...] = ()
    verified_blob_kinds: dict[str, str] = field(default_factory=dict)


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
    reject_symlinks_io(target, stop_roots=stop_roots, reparse_check=_effective_reparse_check())


def safe_open_no_follow(
    path: Path,
    flags: int,
    mode: int = 0o600,
    *,
    stop_roots: Sequence[Path] = (),
) -> int:
    """Open a file with O_NOFOLLOW/O_BINARY after checking parent has no symlinks."""
    return safe_open_no_follow_io(
        path, flags, mode, stop_roots=stop_roots, reparse_check=_effective_reparse_check()
    )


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


def parse_json_bounded(
    raw: bytes,
    *,
    max_bytes: int = MAX_JSON_OBJECT_BYTES,
    max_depth: int = MAX_JSON_NESTING_DEPTH,
    label: str = "json",
) -> Any:
    """Decode and parse UTF-8 JSON bytes enforcing byte-size and nesting-depth caps."""
    return _sj_parse_json_bounded(raw, max_bytes=max_bytes, max_depth=max_depth, label=label)


def parse_jsonl_bounded(
    raw: bytes,
    *,
    max_line_bytes: int = MAX_JSON_OBJECT_BYTES,
    max_depth: int = MAX_JSON_NESTING_DEPTH,
    label: str = "jsonl",
) -> list[dict[str, Any]]:
    """Decode and parse UTF-8 JSONL bytes enforcing per-line byte-size and depth caps."""
    return _sj_parse_jsonl_bounded(
        raw, max_line_bytes=max_line_bytes, max_depth=max_depth, label=label
    )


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


def _verify_json_bytes_member(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    rel_posix: str,
    zip_disk_size: int,
    non_blob_bytes: int,
    total_json_bytes: int,
) -> tuple[str, int, Any]:
    buf = bytearray()
    entry_so_far = 0

    def _on_chunk(chunk: bytes) -> None:
        nonlocal entry_so_far
        entry_so_far += len(chunk)
        if total_json_bytes + entry_so_far > MAX_TOTAL_JSON_BYTES:
            raise _sec_error(
                f"Total decoded JSON exceeds {MAX_TOTAL_JSON_BYTES} byte limit.",
                ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
            )
        if entry_so_far > MAX_JSON_OBJECT_BYTES:
            raise _sec_error(
                f"JSON entry '{rel_posix}' exceeds {MAX_JSON_OBJECT_BYTES} byte limit.",
                ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
            )
        buf.extend(chunk)

    digest, entry_bytes = _stream_bundle_member(
        zf, info, rel_posix=rel_posix, zip_disk_size=zip_disk_size,
        max_total_bytes=MAX_BUNDLE_UNCOMPRESSED_BYTES,
        total_so_far=non_blob_bytes, on_chunk=_on_chunk,
    )
    return digest, entry_bytes, parse_json_bounded(bytes(buf), label=rel_posix)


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
    non_blob_bytes = manifest_bytes
    total_json_bytes = manifest_bytes
    streamed_jsonl_bytes = 0
    blob_shard_count = 0
    json_entry_names: list[str] = ["manifest.json"]
    blob_entry_names: list[str] = []
    verified_blob_kinds: dict[str, str] = {}
    binary_entries: list[str] = []
    parsed_target_manifest: Any = _UNSET

    for rel_posix, info in clean_infos:
        if rel_posix == "manifest.json":
            continue
        if is_under_blobs_dir(rel_posix):
            if not is_blob_shard_member(rel_posix):
                raise _sec_error(f"Non-JSONL entry forbidden under '{rel_posix}'.")
            blob_shard_count += 1
            if blob_shard_count > MAX_BLOB_SHARDS:
                raise _sec_error(
                    f"Blob shard count exceeds limit of {MAX_BLOB_SHARDS}.",
                    ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
                )
            digest, entry_bytes = verify_blob_shard_member(
                zf, info, rel_posix=rel_posix, zip_disk_size=zip_disk_size,
                total_so_far=total_uncompressed, streamed_jsonl_so_far=streamed_jsonl_bytes,
                verified_blob_kinds=verified_blob_kinds,
                max_bundle_bytes=MAX_STREAMED_BUNDLE_UNCOMPRESSED_BYTES,
                max_streamed_jsonl_bytes=MAX_STREAMED_JSONL_BYTES,
                max_line_bytes=MAX_JSONL_LINE_BYTES, max_depth=MAX_JSON_NESTING_DEPTH,
                max_ratio=MAX_COMPRESSION_RATIO,
                ratio_min_entry_bytes=RATIO_CHECK_THRESHOLD_BYTES, chunk_size=CHUNK_SIZE,
            )
            streamed_jsonl_bytes += entry_bytes
            total_uncompressed += entry_bytes
            blob_entry_names.append(rel_posix)
        else:
            is_binary = _is_binary_member(rel_posix)
            is_json = _is_json_member(rel_posix)
            if is_json and rel_posix.lower().endswith(".jsonl"):
                digest, entry_bytes = verify_non_blob_jsonl_member(
                    zf, info, rel_posix=rel_posix, zip_disk_size=zip_disk_size,
                    total_so_far=non_blob_bytes, total_json_so_far=total_json_bytes,
                    max_bundle_bytes=MAX_BUNDLE_UNCOMPRESSED_BYTES,
                    max_total_json_bytes=MAX_TOTAL_JSON_BYTES,
                    max_line_bytes=MAX_JSON_OBJECT_BYTES, max_depth=MAX_JSON_NESTING_DEPTH,
                    max_ratio=MAX_COMPRESSION_RATIO,
                    ratio_min_entry_bytes=RATIO_CHECK_THRESHOLD_BYTES, chunk_size=CHUNK_SIZE,
                )
                total_json_bytes += entry_bytes
                non_blob_bytes += entry_bytes
                json_entry_names.append(rel_posix)
            elif is_json and is_decomposable_artifact_group_member(rel_posix):
                def _validate_elem(raw: bytes, lbl: str = rel_posix) -> None:
                    parse_json_bounded(
                        raw, max_bytes=MAX_JSON_OBJECT_BYTES, max_depth=MAX_JSON_NESTING_DEPTH,
                        label=lbl,
                    )

                digest, entry_bytes = stream_json_array_member(
                    zf, info, rel_posix=rel_posix, zip_disk_size=zip_disk_size,
                    total_so_far=total_uncompressed, streamed_so_far=streamed_jsonl_bytes,
                    max_bundle_bytes=MAX_STREAMED_BUNDLE_UNCOMPRESSED_BYTES,
                    max_streamed_bytes=MAX_STREAMED_JSONL_BYTES,
                    max_element_bytes=MAX_JSON_OBJECT_BYTES, max_depth=MAX_JSON_NESTING_DEPTH,
                    max_ratio=MAX_COMPRESSION_RATIO,
                    ratio_min_entry_bytes=RATIO_CHECK_THRESHOLD_BYTES, chunk_size=CHUNK_SIZE,
                    on_element=_validate_elem,
                )
                streamed_jsonl_bytes += entry_bytes
                json_entry_names.append(rel_posix)
            elif is_json:
                digest, entry_bytes, parsed_obj = _verify_json_bytes_member(
                    zf, info, rel_posix=rel_posix, zip_disk_size=zip_disk_size,
                    non_blob_bytes=non_blob_bytes, total_json_bytes=total_json_bytes,
                )
                total_json_bytes += entry_bytes
                non_blob_bytes += entry_bytes
                if rel_posix.lower() == TARGET_MANIFEST_ENTRY:
                    parsed_target_manifest = parsed_obj
                json_entry_names.append(rel_posix)
            else:
                digest, entry_bytes = _stream_bundle_member(
                    zf, info, rel_posix=rel_posix, zip_disk_size=zip_disk_size,
                    max_total_bytes=MAX_BUNDLE_UNCOMPRESSED_BYTES,
                    total_so_far=non_blob_bytes, on_chunk=None,
                )
                non_blob_bytes += entry_bytes
                if is_binary:
                    binary_entries.append(rel_posix)
            total_uncompressed += entry_bytes
            if total_uncompressed > MAX_STREAMED_BUNDLE_UNCOMPRESSED_BYTES:
                raise _sec_error(
                    f"Archive size exceeds {MAX_STREAMED_BUNDLE_UNCOMPRESSED_BYTES} byte limit.",
                    ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
                )

        expected_digest = manifest.entries[rel_posix]
        if (
            digest != expected_digest.sha256
            or entry_bytes != expected_digest.uncompressed_bytes
        ):
            raise _sec_error(
                f"SHA-256 or size mismatch for archive entry '{rel_posix}'.",
                ErrorCode.BUNDLE_HASH_MISMATCH,
            )

    if parsed_target_manifest is not _UNSET:
        try:
            TargetManifest.model_validate(parsed_target_manifest)
        except ValidationError as exc:
            raise _sec_error(f"Invalid {TARGET_MANIFEST_ENTRY}: {exc}") from exc

    return VerifiedBundle(
        manifest=manifest,
        json_entry_names=tuple(json_entry_names),
        blob_entry_names=tuple(blob_entry_names),
        verified_blob_kinds=verified_blob_kinds,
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
    fd, zip_disk_size = open_archive_fd(
        zip_path, norm_stops, reparse_check=_effective_reparse_check()
    )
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


def peek_bundle_project_id(zip_path: Path, *, stop_roots: Sequence[Path] = ()) -> str:
    """Safely open an `.opendv.zip` via O_NOFOLLOW and return `manifest.json`'s `project_id`."""
    return peek_bundle_manifest_project_id(
        zip_path,
        max_manifest_bytes=MAX_MANIFEST_BYTES,
        stop_roots=stop_roots,
        forbidden_names=_FORBIDDEN_INTERNAL_NAMES,
        forbidden_prefixes=_FORBIDDEN_INTERNAL_PREFIXES,
    )


def inspect_and_verify_archive(
    zip_path: Path,
    *,
    stop_roots: Sequence[Path] = (),
) -> VerifiedBundle:
    """Verify all ZipInfo headers, limits, ratios, and manifest SHA-256 strictly in memory."""
    with open_verified_archive(zip_path, stop_roots=stop_roots) as (verified, _zf):
        return verified


def safe_extract_binary_entries(
    zip_path: Path | None,
    binary_entries: Sequence[str],
    staging_root: Path,
    *,
    stop_roots: Sequence[Path] = (),
    zf: zipfile.ZipFile | None = None,
) -> list[Path]:
    """Safely extract already-verified binary entries into staging_root via O_NOFOLLOW."""
    return safe_extract_binary_entries_io(
        zip_path,
        binary_entries,
        staging_root,
        stop_roots=stop_roots,
        zf=zf,
        chunk_size=CHUNK_SIZE,
        reparse_check=_effective_reparse_check(),
    )


__all__ = [
    "CHUNK_SIZE",
    "MAX_BLOB_SHARDS",
    "MAX_BUNDLE_ENTRIES",
    "MAX_BUNDLE_UNCOMPRESSED_BYTES",
    "MAX_COMPRESSION_RATIO",
    "MAX_JSONL_LINE_BYTES",
    "MAX_JSON_NESTING_DEPTH",
    "MAX_JSON_OBJECT_BYTES",
    "MAX_MANIFEST_BYTES",
    "MAX_STREAMED_BUNDLE_UNCOMPRESSED_BYTES",
    "MAX_STREAMED_JSONL_BYTES",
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
    "peek_bundle_project_id",
    "reject_symlinks_on_path_and_ancestors",
    "safe_extract_binary_entries",
    "safe_open_no_follow",
    "validate_archive_member",
    "validate_containment",
]

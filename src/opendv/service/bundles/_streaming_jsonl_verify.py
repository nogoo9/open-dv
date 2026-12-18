"""Pass-1 and Pass-2 streaming JSONL blob verification helpers (D16 split)."""

from __future__ import annotations

import hashlib
import os
import re
import sys
import zipfile
from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any, Final, get_args

from opendv.models._security_guards import (
    ARCHIVE_RATIO_MIN_ENTRY_BYTES,
    ARCHIVE_STREAM_CHUNK_BYTES,
    MAX_ARCHIVE_COMPRESSION_RATIO,
    MAX_ARCHIVE_ENTRIES,
    build_stop_roots,
    safe_open_no_follow,
    stream_zip_member_bounded,
    validate_zip_member_info,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.json_hasher import CanonicalizationError, dumps_jcs_bytes
from opendv.models.merkle import MerkleEntityKind
from opendv.service.bundles._streaming_jsonl import (
    MAX_JSON_NESTING_DEPTH,
    MAX_JSONL_LINE_BYTES,
    MAX_STREAMED_BUNDLE_UNCOMPRESSED_BYTES,
    MAX_STREAMED_JSONL_BYTES,
    drain_chunk_jsonl_lines,
    flush_pending_jsonl_line,
    parse_json_bounded,
    stream_jsonl_member_lines,
)

CANONICAL_MERKLE_ENTITY_KINDS: Final[frozenset[str]] = frozenset(get_args(MerkleEntityKind))
_BLOB_RECORD_KEYS: Final[frozenset[str]] = frozenset(
    {"entity_sha256", "entity_kind", "entity_key", "jcs_json"}
)
_HEX64_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")


def _sec_error(
    msg: str, error_code: ErrorCode = ErrorCode.ARCHIVE_SECURITY_VIOLATION
) -> OpenDVError:
    return OpenDVError(msg, error_code=error_code)


def _iter_stream_lines(
    stream: Any,
    *,
    rel_posix: str,
    max_line_bytes: int,
    chunk_size: int = ARCHIVE_STREAM_CHUNK_BYTES,
) -> Iterator[bytes]:
    pending = bytearray()
    while chunk := stream.read(chunk_size):
        yield from drain_chunk_jsonl_lines(
            chunk, pending, rel_posix=rel_posix, max_line_bytes=max_line_bytes
        )
    tail = flush_pending_jsonl_line(pending, rel_posix=rel_posix, max_line_bytes=max_line_bytes)
    if tail is not None:
        yield tail


def parse_and_verify_blob_line(
    line_bytes: bytes,
    rel_posix: str,
    *,
    max_line_bytes: int = MAX_JSONL_LINE_BYTES,
    max_depth: int = MAX_JSON_NESTING_DEPTH,
) -> tuple[str, str, str, dict[str, Any], bytes]:
    """Parse one blob JSONL record, validate schema/kind, and verify `sha256_jcs(jcs_json)`."""
    obj = parse_json_bounded(
        line_bytes, max_bytes=max_line_bytes, max_depth=max_depth, label=rel_posix
    )
    if not isinstance(obj, dict) or set(obj.keys()) != _BLOB_RECORD_KEYS:
        raise _sec_error(f"Invalid blob JSONL record keys in '{rel_posix}'.")
    sha, ekind, ekey, jcs_json = (
        obj["entity_sha256"],
        obj["entity_kind"],
        obj["entity_key"],
        obj["jcs_json"],
    )
    if not isinstance(sha, str) or not _HEX64_RE.match(sha):
        raise _sec_error(f"Invalid entity_sha256 in '{rel_posix}'.")
    if not isinstance(ekind, str) or ekind not in CANONICAL_MERKLE_ENTITY_KINDS:
        raise _sec_error(f"Invalid or forbidden entity_kind {ekind!r} in '{rel_posix}'.")
    if not isinstance(ekey, str) or not ekey:
        raise _sec_error(f"Invalid empty entity_key in '{rel_posix}'.")
    if not isinstance(jcs_json, dict):
        raise _sec_error(f"Blob jcs_json must be an object in '{rel_posix}'.")
    try:
        jcs_bytes = dumps_jcs_bytes(jcs_json)
    except CanonicalizationError as exc:
        raise _sec_error(f"Non-canonical blob jcs_json in '{rel_posix}': {exc}") from exc
    actual_sha = hashlib.sha256(jcs_bytes).hexdigest()
    if actual_sha != sha:
        raise _sec_error(
            f"Merkle blob SHA-256 mismatch in '{rel_posix}': expected {sha}, got {actual_sha}.",
            ErrorCode.BUNDLE_HASH_MISMATCH,
        )
    return sha, sys.intern(ekind), ekey, jcs_json, jcs_bytes


def verify_blob_shard_member(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    rel_posix: str,
    zip_disk_size: int,
    total_so_far: int,
    streamed_jsonl_so_far: int,
    verified_blob_kinds: dict[str, str],
    max_bundle_bytes: int = MAX_STREAMED_BUNDLE_UNCOMPRESSED_BYTES,
    max_streamed_jsonl_bytes: int = MAX_STREAMED_JSONL_BYTES,
    max_line_bytes: int = MAX_JSONL_LINE_BYTES,
    max_depth: int = MAX_JSON_NESTING_DEPTH,
    max_ratio: float = MAX_ARCHIVE_COMPRESSION_RATIO,
    ratio_min_entry_bytes: int = ARCHIVE_RATIO_MIN_ENTRY_BYTES,
    chunk_size: int = ARCHIVE_STREAM_CHUNK_BYTES,
) -> tuple[str, int]:
    """Pass-1 bounded verifier for a single `artifacts/blobs/*.jsonl` shard."""
    seen_line_bytes = 0

    def _on_line(line_bytes: bytes) -> None:
        nonlocal seen_line_bytes
        seen_line_bytes += len(line_bytes) + 1
        if streamed_jsonl_so_far + seen_line_bytes > max_streamed_jsonl_bytes:
            raise _sec_error(
                f"Streamed JSONL size exceeds {max_streamed_jsonl_bytes} byte limit.",
                ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
            )
        sha, ekind, _ekey, _obj, _raw = parse_and_verify_blob_line(
            line_bytes, rel_posix, max_line_bytes=max_line_bytes, max_depth=max_depth
        )
        prev_kind = verified_blob_kinds.get(sha)
        if prev_kind is not None and prev_kind != ekind:
            raise _sec_error(f"Conflicting entity_kind for blob '{sha}' in '{rel_posix}'.")
        verified_blob_kinds[sha] = ekind

    digest, entry_bytes = stream_jsonl_member_lines(
        zf,
        info,
        rel_posix=rel_posix,
        zip_disk_size=zip_disk_size,
        max_line_bytes=max_line_bytes,
        max_total_bytes=max_bundle_bytes,
        total_so_far=total_so_far,
        max_ratio=max_ratio,
        ratio_min_entry_bytes=ratio_min_entry_bytes,
        chunk_size=chunk_size,
        on_line=_on_line,
    )
    if streamed_jsonl_so_far + entry_bytes > max_streamed_jsonl_bytes:
        raise _sec_error(
            f"Streamed JSONL size exceeds {max_streamed_jsonl_bytes} byte limit.",
            ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
        )
    return digest, entry_bytes


def verify_non_blob_jsonl_member(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    rel_posix: str,
    zip_disk_size: int,
    total_so_far: int,
    total_json_so_far: int,
    max_bundle_bytes: int,
    max_total_json_bytes: int,
    max_line_bytes: int,
    max_depth: int = MAX_JSON_NESTING_DEPTH,
    max_ratio: float = MAX_ARCHIVE_COMPRESSION_RATIO,
    ratio_min_entry_bytes: int = ARCHIVE_RATIO_MIN_ENTRY_BYTES,
    chunk_size: int = ARCHIVE_STREAM_CHUNK_BYTES,
) -> tuple[str, int]:
    """Pass-1 streaming verifier for non-blob `.jsonl` entries without full-file RAM buffering."""
    seen_bytes = 0

    def _on_line(line_bytes: bytes) -> None:
        nonlocal seen_bytes
        seen_bytes += len(line_bytes) + 1
        if total_json_so_far + seen_bytes > max_total_json_bytes:
            raise _sec_error(
                f"Total decoded JSON exceeds {max_total_json_bytes} byte limit.",
                ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
            )
        obj = parse_json_bounded(
            line_bytes, max_bytes=max_line_bytes, max_depth=max_depth, label=rel_posix
        )
        if not isinstance(obj, dict):
            raise _sec_error(f"Invalid JSONL line in '{rel_posix}': expected JSON object.")

    digest, entry_bytes = stream_jsonl_member_lines(
        zf,
        info,
        rel_posix=rel_posix,
        zip_disk_size=zip_disk_size,
        max_line_bytes=max_line_bytes,
        max_total_bytes=max_bundle_bytes,
        total_so_far=total_so_far,
        max_ratio=max_ratio,
        ratio_min_entry_bytes=ratio_min_entry_bytes,
        chunk_size=chunk_size,
        on_line=_on_line,
    )
    if total_json_so_far + entry_bytes > max_total_json_bytes:
        raise _sec_error(
            f"Total decoded JSON exceeds {max_total_json_bytes} byte limit.",
            ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
        )
    return digest, entry_bytes


def iter_verified_blob_rows(
    zf: zipfile.ZipFile,
    blob_entry_names: Iterable[str],
    verified_blob_kinds: Mapping[str, str],
    *,
    max_line_bytes: int = MAX_JSONL_LINE_BYTES,
    max_depth: int = MAX_JSON_NESTING_DEPTH,
    chunk_size: int = ARCHIVE_STREAM_CHUNK_BYTES,
    on_leaf: Callable[[str, str, str, dict[str, Any]], None] | None = None,
) -> Iterator[tuple[str, str, str, bytes]]:
    """Pass-2 lazy stream yielding verified `(sha, kind, key, jcs_bytes)` rows from `.jsonl`."""
    seen_blob_keys: set[tuple[str, str]] = set()
    for rel_posix in blob_entry_names:
        try:
            with zf.open(rel_posix, "r") as stream:
                for line_bytes in _iter_stream_lines(
                    stream,
                    rel_posix=rel_posix,
                    max_line_bytes=max_line_bytes,
                    chunk_size=chunk_size,
                ):
                    sha, ekind, ekey, jcs_json, jcs_bytes = parse_and_verify_blob_line(
                        line_bytes,
                        rel_posix,
                        max_line_bytes=max_line_bytes,
                        max_depth=max_depth,
                    )
                    if verified_blob_kinds.get(sha) != ekind:
                        raise _sec_error(
                            f"Pass-2 blob mismatch for '{sha}' in '{rel_posix}'.",
                            ErrorCode.BUNDLE_HASH_MISMATCH,
                        )
                    blob_key = (sha, ekind)
                    if blob_key in seen_blob_keys:
                        continue
                    seen_blob_keys.add(blob_key)
                    if on_leaf is not None:
                        on_leaf(sha, ekind, ekey, jcs_json)
                    yield sha, ekind, ekey, jcs_bytes
        except (zipfile.BadZipFile, RuntimeError, EOFError, OSError) as exc:
            raise _sec_error(f"Unreadable blob shard '{rel_posix}': {exc}") from exc


def peek_bundle_manifest_project_id(
    zip_path: Path,
    *,
    max_manifest_bytes: int,
    stop_roots: Iterable[Path] = (),
    forbidden_names: frozenset[str] = frozenset(),
    forbidden_prefixes: tuple[str, ...] = (),
) -> str:
    """Safely open an `.opendv.zip` via O_NOFOLLOW and return `manifest.json`'s `project_id`."""
    norm_stops = build_stop_roots(tuple(stop_roots)) if stop_roots else ()
    try:
        fd = safe_open_no_follow(zip_path, os.O_RDONLY, stop_roots=norm_stops)
    except FileNotFoundError as exc:
        raise OpenDVError(
            f"Bundle not found: {zip_path}", error_code=ErrorCode.RESOURCE_NOT_FOUND
        ) from exc
    except OSError as exc:
        raise _sec_error(f"Cannot open bundle '{zip_path.name}': {exc}") from exc
    buf = bytearray()
    try:
        stream = os.fdopen(fd, "rb")
    except Exception:
        os.close(fd)
        raise
    try:
        with stream, zipfile.ZipFile(stream, "r") as zf:
            infos = zf.infolist()
            if len(infos) > MAX_ARCHIVE_ENTRIES:
                raise _sec_error("Archive entry limit exceeded.")
            seen: set[str] = set()
            m_info: zipfile.ZipInfo | None = None
            for info in infos:
                rel_posix, _ = validate_zip_member_info(
                    info,
                    seen_normalized=seen,
                    allow_dirs=False,
                    reject_encrypted=False,
                    forbidden_names=forbidden_names,
                    forbidden_prefixes=forbidden_prefixes,
                )
                if rel_posix.as_posix() == "manifest.json":
                    m_info = info
            if m_info is None:
                raise _sec_error("Archive missing manifest.json.")
            stream_zip_member_bounded(
                zf,
                m_info,
                rel_posix="manifest.json",
                zip_disk_size=os.fstat(stream.fileno()).st_size,
                chunk_size=ARCHIVE_STREAM_CHUNK_BYTES,
                max_total_bytes=max_manifest_bytes,
                max_ratio=MAX_ARCHIVE_COMPRESSION_RATIO,
                ratio_min_entry_bytes=ARCHIVE_RATIO_MIN_ENTRY_BYTES,
                size_exceeded_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
                ratio_error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
                corrupt_error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
                on_chunk=buf.extend,
            )
    except (zipfile.BadZipFile, OSError) as exc:
        raise _sec_error(f"Invalid .opendv.zip: {exc}") from exc
    obj = parse_json_bounded(
        bytes(buf),
        max_bytes=max_manifest_bytes,
        max_depth=MAX_JSON_NESTING_DEPTH,
        label="manifest.json",
    )
    bundle_pid = obj.get("project_id") if isinstance(obj, dict) else None
    if not isinstance(bundle_pid, str) or not bundle_pid:
        raise _sec_error("Invalid manifest.json project_id.")
    return bundle_pid


__all__ = [
    "CANONICAL_MERKLE_ENTITY_KINDS",
    "iter_verified_blob_rows",
    "parse_and_verify_blob_line",
    "peek_bundle_manifest_project_id",
    "verify_blob_shard_member",
    "verify_non_blob_jsonl_member",
]

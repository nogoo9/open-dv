"""O(1)-RAM streaming JSONL codec and two-pass Merkle blob verifier for `.opendv.zip` bundles."""

from __future__ import annotations

import hashlib
import json
import re
import zipfile
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import suppress
from typing import Any, Final, get_args

from opendv.models._security_guards import (
    ARCHIVE_RATIO_MIN_ENTRY_BYTES,
    ARCHIVE_STREAM_CHUNK_BYTES,
    MAX_ARCHIVE_COMPRESSION_RATIO,
    stream_zip_member_bounded,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.json_hasher import CanonicalizationError, dumps_jcs_bytes, loads_jcs, sha256_jcs
from opendv.models.merkle import (
    DECOMPOSABLE_ARTIFACT_KINDS,
    KIND_ALLOWED_LEAF_KINDS,
    MerkleEntityKind,
)
from opendv.models.project import BundleEntryDigest
from opendv.models.project_spi import ArtifactKind

MAX_BLOB_SHARDS: Final[int] = 64
MAX_JSONL_LINE_BYTES: Final[int] = 4 * 1024 * 1024
MAX_STREAMED_JSONL_BYTES: Final[int] = 1024 * 1024 * 1024
MAX_STREAMED_BUNDLE_UNCOMPRESSED_BYTES: Final[int] = 1024 * 1024 * 1024
MAX_JSON_NESTING_DEPTH: Final[int] = 64
BLOB_ARCHIVE_PREFIX: Final[str] = "artifacts/blobs/"
BLOB_SHARD_TARGET_BYTES: Final[int] = 16 * 1024 * 1024
LOGICAL_SHA_KEY: Final[str] = "logical_content_sha256"
MANIFEST_SHA_KEY: Final[str] = "manifest_sha256"

INTERNAL_RUNTIME_BLOB_KINDS: Final[frozenset[str]] = frozenset(
    {"runtime_draft_ir", "runtime_certified_ir"}
)
CANONICAL_MERKLE_ENTITY_KINDS: Final[frozenset[str]] = frozenset(get_args(MerkleEntityKind))

_HEX64_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_JSON_LEX_RE: Final[re.Pattern[str]] = re.compile(r'\\.|["{}\[\]]', re.DOTALL)


def _sec_error(
    msg: str,
    error_code: ErrorCode = ErrorCode.ARCHIVE_SECURITY_VIOLATION,
) -> OpenDVError:
    return OpenDVError(msg, error_code=error_code)


def is_merkle_manifest_dict(obj: Any) -> bool:
    """Return True if `obj` carries the `merkle_v1` manifest envelope marker."""
    return isinstance(obj, Mapping) and obj.get("envelope_version") == "merkle_v1"


def compute_manifest_self_sha256(
    kind: ArtifactKind,
    header: Mapping[str, Any],
    sorted_leaves: Mapping[Any, Mapping[str, str]],
) -> str:
    """Compute canonical JCS SHA-256 over a Merkle manifest excluding `manifest_sha256`."""
    hdr_no_self = {k: v for k, v in header.items() if k != MANIFEST_SHA_KEY}
    return sha256_jcs(
        {
            "envelope_version": "merkle_v1",
            "artifact_kind": str(kind),
            "header": hdr_no_self,
            "sorted_leaves": sorted_leaves,
        }
    )


def is_under_blobs_dir(rel_posix: str) -> bool:
    """Return True when `rel_posix` resides under `artifacts/blobs/` (case-insensitive)."""
    return rel_posix.lower().startswith(BLOB_ARCHIVE_PREFIX)


def is_blob_shard_member(rel_posix: str) -> bool:
    """Return True when `rel_posix` is a `.jsonl` Merkle blob shard under `artifacts/blobs/`."""
    lowered = rel_posix.lower()
    return lowered.startswith(BLOB_ARCHIVE_PREFIX) and lowered.endswith(".jsonl")


def check_json_nesting_depth(
    text: str,
    *,
    max_depth: int = MAX_JSON_NESTING_DEPTH,
    label: str = "json",
) -> None:
    """Verify structural JSON bracket/brace nesting depth <= `max_depth` before `json.loads`."""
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
                raise _sec_error(f"JSON nesting depth exceeds {max_depth} limit in '{label}'.")
        elif tok in ("}", "]"):
            depth = max(0, depth - 1)
        elif tok.startswith("\\"):
            raise _sec_error(f"Invalid escape outside JSON string in '{label}'.")


def parse_json_bounded(
    raw: bytes,
    *,
    max_bytes: int,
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
    max_line_bytes: int,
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
            raise _sec_error(f"Invalid JSONL line in '{label}': expected JSON object.")
        rows.append(obj)
    return rows


def _encode_blob_jsonl_line(sha: str, ekind: str, ekey: str, jcs_bytes: bytes) -> bytes:
    if ekind not in CANONICAL_MERKLE_ENTITY_KINDS:
        raise _sec_error(f"Non-canonical Merkle entity_kind '{ekind}' rejected on export.")
    if not isinstance(ekey, str) or not ekey:
        raise _sec_error(f"Invalid empty entity_key for blob '{sha}'.")
    if hashlib.sha256(jcs_bytes).hexdigest() != sha:
        raise _sec_error(
            f"Merkle blob SHA-256 mismatch during export for '{sha}'.",
            ErrorCode.BUNDLE_HASH_MISMATCH,
        )
    if not (jcs_bytes.startswith(b"{") and jcs_bytes.endswith(b"}")):
        raise _sec_error(f"Merkle blob '{sha}' is not a canonical JSON object.")
    # Keys follow RFC 8785 alphabetical order: entity_key < entity_kind < entity_sha256 < jcs_json.
    line = (
        b'{"entity_key":'
        + dumps_jcs_bytes(ekey)
        + b',"entity_kind":'
        + dumps_jcs_bytes(ekind)
        + b',"entity_sha256":'
        + dumps_jcs_bytes(sha)
        + b',"jcs_json":'
        + jcs_bytes
        + b"}\n"
    )
    if len(line) > MAX_JSONL_LINE_BYTES:
        raise _sec_error(
            f"Blob JSONL line '{ekind}:{ekey}' exceeds {MAX_JSONL_LINE_BYTES} byte limit.",
            ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
        )
    return line


def stream_entity_blobs_to_zip(
    zf: zipfile.ZipFile,
    blob_rows: Iterable[tuple[str, str, str, bytes]],
    *,
    seen_norm: set[str],
    manifest_entries: dict[str, BundleEntryDigest],
    total_uncompressed: int,
    max_uncompressed_bytes: int,
    max_entries_remaining: int,
    validate_member_fn: Callable[[zipfile.ZipInfo, set[str]], Any],
    chunk_size: int = ARCHIVE_STREAM_CHUNK_BYTES,
) -> int:
    """Stream deduplicated `entity_blobs` in 64 KiB buffers into `<= 64` `.jsonl` archive shards."""
    shard_cap = min(MAX_BLOB_SHARDS, max(0, max_entries_remaining))
    shards_written = 0
    streamed_jsonl_bytes = 0
    kind_part_idx: dict[str, int] = {}

    cur_kind: str | None = None
    cur_name: str | None = None
    cur_handle: Any = None
    cur_hasher: Any = None
    cur_bytes = 0
    write_buf = bytearray()

    def _flush_buf() -> None:
        if write_buf and cur_handle is not None:
            cur_handle.write(write_buf)
            write_buf.clear()

    def _close_shard() -> None:
        nonlocal cur_handle, cur_hasher, cur_name, cur_bytes, cur_kind
        if cur_handle is None or cur_name is None or cur_hasher is None:
            return
        _flush_buf()
        cur_handle.close()
        manifest_entries[cur_name] = BundleEntryDigest(
            sha256=cur_hasher.hexdigest(),
            uncompressed_bytes=cur_bytes,
        )
        cur_handle = None
        cur_hasher = None
        cur_name = None
        cur_kind = None
        cur_bytes = 0

    def _open_shard(kind_label: str) -> None:
        nonlocal cur_handle, cur_hasher, cur_name, cur_bytes, cur_kind, shards_written
        if shards_written >= shard_cap:
            raise _sec_error(
                f"Export blob shard count exceeds limit of {MAX_BLOB_SHARDS} (or archive max).",
                ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
            )
        part_idx = kind_part_idx.get(kind_label, 0)
        kind_part_idx[kind_label] = part_idx + 1
        rel_name = f"{BLOB_ARCHIVE_PREFIX}{kind_label}_part_{part_idx:03d}.jsonl"
        info = zipfile.ZipInfo(rel_name)
        info.compress_type = zipfile.ZIP_DEFLATED
        validate_member_fn(info, seen_norm)
        cur_handle = zf.open(info, "w")
        cur_hasher = hashlib.sha256()
        cur_name = rel_name
        cur_kind = kind_label
        cur_bytes = 0
        shards_written += 1

    try:
        for sha, ekind, ekey, jcs_bytes in blob_rows:
            if ekind in INTERNAL_RUNTIME_BLOB_KINDS:
                continue
            line = _encode_blob_jsonl_line(sha, ekind, ekey, jcs_bytes)
            line_len = len(line)
            streamed_jsonl_bytes += line_len
            total_uncompressed += line_len
            if streamed_jsonl_bytes > MAX_STREAMED_JSONL_BYTES:
                raise _sec_error(
                    f"Streamed JSONL size exceeds {MAX_STREAMED_JSONL_BYTES} byte limit.",
                    ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
                )
            if total_uncompressed > max_uncompressed_bytes:
                raise _sec_error(
                    f"Export uncompressed size exceeds {max_uncompressed_bytes} byte limit.",
                    ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
                )

            need_rotate = (
                cur_handle is None
                or (
                    shards_written < shard_cap
                    and (
                        ekind != cur_kind
                        or (cur_bytes > 0 and cur_bytes + line_len > BLOB_SHARD_TARGET_BYTES)
                    )
                )
            )
            if need_rotate:
                _close_shard()
                target_label = (
                    ekind if shards_written < shard_cap - 1 else "overflow"
                )
                _open_shard(target_label)

            assert cur_hasher is not None
            cur_hasher.update(line)
            cur_bytes += line_len
            write_buf.extend(line)
            if len(write_buf) >= chunk_size:
                _flush_buf()
        _close_shard()
    except Exception:
        if cur_handle is not None:
            with suppress(OSError, ValueError):
                cur_handle.close()
        raise
    return total_uncompressed


def _validated_jsonl_line(raw_line: bytes, *, rel_posix: str, max_line_bytes: int) -> bytes | None:
    stripped = raw_line.strip()
    if not stripped:
        return None
    if len(stripped) > max_line_bytes:
        raise _sec_error(
            f"JSONL line in '{rel_posix}' exceeds {max_line_bytes} byte limit.",
            ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
        )
    return stripped


def drain_chunk_jsonl_lines(
    chunk: bytes,
    pending: bytearray,
    *,
    rel_posix: str,
    max_line_bytes: int,
) -> Iterator[bytes]:
    """Yield complete bounded JSONL lines from a byte chunk, buffering any incomplete tail."""
    start = 0
    while True:
        nl = chunk.find(b"\n", start)
        if nl == -1:
            tail = chunk[start:]
            if len(pending) + len(tail) > max_line_bytes + 2:
                raise _sec_error(
                    f"JSONL line in '{rel_posix}' exceeds {max_line_bytes} byte limit.",
                    ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
                )
            pending.extend(tail)
            return
        if pending:
            pending.extend(chunk[start:nl])
            raw_line = bytes(pending)
            pending.clear()
        else:
            raw_line = chunk[start:nl]
        line = _validated_jsonl_line(raw_line, rel_posix=rel_posix, max_line_bytes=max_line_bytes)
        if line is not None:
            yield line
        start = nl + 1


def flush_pending_jsonl_line(
    pending: bytearray, *, rel_posix: str, max_line_bytes: int
) -> bytes | None:
    """Flush and validate any trailing non-empty line remaining in `pending`."""
    if not pending:
        return None
    raw_line = bytes(pending)
    pending.clear()
    return _validated_jsonl_line(raw_line, rel_posix=rel_posix, max_line_bytes=max_line_bytes)


def stream_jsonl_member_lines(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    rel_posix: str,
    zip_disk_size: int,
    max_line_bytes: int,
    max_total_bytes: int,
    total_so_far: int = 0,
    max_ratio: float = MAX_ARCHIVE_COMPRESSION_RATIO,
    ratio_min_entry_bytes: int = ARCHIVE_RATIO_MIN_ENTRY_BYTES,
    chunk_size: int = ARCHIVE_STREAM_CHUNK_BYTES,
    on_line: Callable[[bytes], None],
) -> tuple[str, int]:
    """Stream one `.jsonl` ZipInfo member line-by-line within bounded memory."""
    pending = bytearray()

    def _on_chunk(chunk: bytes) -> None:
        for line in drain_chunk_jsonl_lines(
            chunk, pending, rel_posix=rel_posix, max_line_bytes=max_line_bytes
        ):
            on_line(line)

    digest, entry_bytes = stream_zip_member_bounded(
        zf,
        info,
        rel_posix=rel_posix,
        zip_disk_size=zip_disk_size,
        chunk_size=chunk_size,
        max_total_bytes=max_total_bytes,
        total_so_far=total_so_far,
        max_ratio=max_ratio,
        ratio_min_entry_bytes=ratio_min_entry_bytes,
        size_exceeded_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
        ratio_error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        corrupt_error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        on_chunk=_on_chunk,
    )
    tail = flush_pending_jsonl_line(pending, rel_posix=rel_posix, max_line_bytes=max_line_bytes)
    if tail is not None:
        on_line(tail)
    return digest, entry_bytes


def read_non_blob_json_entries(
    zf: zipfile.ZipFile,
    json_entry_names: Iterable[str],
    *,
    max_entry_bytes: int,
    max_total_bytes: int,
    chunk_size: int = ARCHIVE_STREAM_CHUNK_BYTES,
    skip_names: frozenset[str] = frozenset(),
) -> dict[str, bytes]:
    """Read bounded non-blob `.json` / `.jsonl` metadata entries for Pass-2 validation."""
    entries: dict[str, bytes] = {}
    total = 0
    for rel_posix in json_entry_names:
        if is_blob_shard_member(rel_posix) or rel_posix in skip_names:
            continue
        is_jsonl = rel_posix.lower().endswith(".jsonl")
        buf = bytearray()
        entry_len = 0
        try:
            with zf.open(rel_posix, "r") as stream:
                while chunk := stream.read(chunk_size):
                    entry_len += len(chunk)
                    total += len(chunk)
                    if not is_jsonl and entry_len > max_entry_bytes:
                        raise _sec_error(
                            f"JSON entry '{rel_posix}' exceeds {max_entry_bytes} byte limit.",
                            ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
                        )
                    if total > max_total_bytes:
                        raise _sec_error(
                            f"Total decoded JSON exceeds {max_total_bytes} byte limit.",
                            ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
                        )
                    buf.extend(chunk)
        except (zipfile.BadZipFile, RuntimeError, EOFError, OSError) as exc:
            raise _sec_error(f"Unreadable archive entry '{rel_posix}': {exc}") from exc
        entries[rel_posix] = bytes(buf)
    return entries


__all__ = [
    "BLOB_ARCHIVE_PREFIX",
    "BLOB_SHARD_TARGET_BYTES",
    "CANONICAL_MERKLE_ENTITY_KINDS",
    "DECOMPOSABLE_ARTIFACT_KINDS",
    "INTERNAL_RUNTIME_BLOB_KINDS",
    "KIND_ALLOWED_LEAF_KINDS",
    "LOGICAL_SHA_KEY",
    "MANIFEST_SHA_KEY",
    "MAX_BLOB_SHARDS",
    "MAX_JSONL_LINE_BYTES",
    "MAX_JSON_NESTING_DEPTH",
    "MAX_STREAMED_BUNDLE_UNCOMPRESSED_BYTES",
    "MAX_STREAMED_JSONL_BYTES",
    "check_json_nesting_depth",
    "compute_manifest_self_sha256",
    "is_blob_shard_member",
    "is_merkle_manifest_dict",
    "is_under_blobs_dir",
    "parse_json_bounded",
    "parse_jsonl_bounded",
    "read_non_blob_json_entries",
    "stream_entity_blobs_to_zip",
    "stream_jsonl_member_lines",
]

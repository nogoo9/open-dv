"""O(1)-RAM streaming parser for decomposable artifact JSON arrays in `.opendv.zip` bundles."""

from __future__ import annotations

import re
import zipfile
from collections.abc import Callable, Iterator
from typing import Final

from opendv.models._security_guards import (
    ARCHIVE_RATIO_MIN_ENTRY_BYTES,
    ARCHIVE_STREAM_CHUNK_BYTES,
    MAX_ARCHIVE_COMPRESSION_RATIO,
    stream_zip_member_bounded,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.service.bundles._streaming_jsonl import (
    MAX_JSON_NESTING_DEPTH,
    MAX_STREAMED_BUNDLE_UNCOMPRESSED_BYTES,
    MAX_STREAMED_JSONL_BYTES,
)

DECOMPOSABLE_ARTIFACT_GROUP_FILES: Final[frozenset[str]] = frozenset(
    {
        "artifacts/vault_ir.json",
        "artifacts/source_profiles.json",
        "artifacts/ontology.json",
        "artifacts/catalog_descriptions.json",
        "artifacts/evolution_locks.json",
    }
)

_OUTSIDE_STR_RE: Final[re.Pattern[bytes]] = re.compile(rb'["{}\[\],\\]')
_WS_BYTES: Final[frozenset[int]] = frozenset(b" \t\r\n")


def _sec_err(msg: str, code: ErrorCode = ErrorCode.ARCHIVE_SECURITY_VIOLATION) -> OpenDVError:
    return OpenDVError(msg, error_code=code)


def is_decomposable_artifact_group_member(rel_posix: str) -> bool:
    """Return True when `rel_posix` is one of the 5 decomposable artifact JSON group files."""
    return rel_posix.lower() in DECOMPOSABLE_ARTIFACT_GROUP_FILES


class _JsonArrayStreamParser:
    """Chunk-incremental top-level JSON array (or single object) element splitter."""

    __slots__ = (
        "_buf",
        "_depth",
        "_escape",
        "_in_str",
        "_label",
        "_max_depth",
        "_max_elem_bytes",
        "_state",
    )

    def __init__(self, *, label: str, max_element_bytes: int, max_depth: int) -> None:
        self._label = label
        self._max_elem_bytes = max_element_bytes
        self._max_depth = max_depth
        self._buf = bytearray()
        self._state = "init"
        self._depth = 0
        self._in_str = False
        self._escape = False

    def _append(self, chunk: bytes, start: int, end: int) -> None:
        if end <= start:
            return
        if len(self._buf) + (end - start) > self._max_elem_bytes:
            raise _sec_err(
                f"JSON element in '{self._label}' exceeds {self._max_elem_bytes} byte limit.",
                ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
            )
        self._buf.extend(chunk[start:end])

    def _flush(self) -> bytes:
        raw = bytes(self._buf).strip()
        self._buf.clear()
        if not raw:
            raise _sec_err(f"Empty JSON element in '{self._label}'.")
        return raw

    def feed(self, chunk: bytes) -> Iterator[bytes]:
        """Consume one byte chunk and yield completed top-level element byte slices."""
        n = len(chunk)
        i = 0
        while i < n:
            if self._in_str:
                seg_start = i
                if self._escape:
                    self._escape = False
                    i += 1
                    if i >= n:
                        self._append(chunk, seg_start, n)
                        return
                while i < n:
                    q_idx = chunk.find(b'"', i)
                    b_idx = chunk.find(b"\\", i)
                    if q_idx == -1 and b_idx == -1:
                        self._append(chunk, seg_start, n)
                        return
                    if b_idx != -1 and (q_idx == -1 or b_idx < q_idx):
                        if b_idx + 1 < n:
                            i = b_idx + 2
                            continue
                        self._escape = True
                        self._append(chunk, seg_start, n)
                        return
                    self._in_str = False
                    self._append(chunk, seg_start, q_idx + 1)
                    i = q_idx + 1
                    break
                continue

            if self._state in ("init", "arr_start", "arr_after_val", "arr_expect_val", "done"):
                while i < n and chunk[i] in _WS_BYTES:
                    i += 1
                if i >= n:
                    return
                ch = chunk[i]
                if self._state == "done":
                    raise _sec_err(f"Trailing bytes after JSON root in '{self._label}'.")
                if self._state == "init":
                    if ch == ord("["):
                        self._state = "arr_start"
                        self._depth = 1
                        i += 1
                        continue
                    if ch == ord("{"):
                        self._state = "obj_val"
                        self._depth = 1
                        self._append(chunk, i, i + 1)
                        i += 1
                        continue
                    raise _sec_err(
                        f"Invalid JSON root in '{self._label}': expected array or object."
                    )
                if self._state == "arr_start":
                    if ch == ord("]"):
                        self._state = "done"
                        self._depth = 0
                        i += 1
                        continue
                    if ch == ord(","):
                        raise _sec_err(f"Invalid leading comma in '{self._label}'.")
                    self._state = "arr_val"
                    continue
                if self._state == "arr_after_val":
                    if ch == ord(","):
                        self._state = "arr_expect_val"
                        i += 1
                        continue
                    if ch == ord("]"):
                        self._state = "done"
                        self._depth = 0
                        i += 1
                        continue
                    raise _sec_err(f"Expected ',' or ']' in '{self._label}'.")
                if self._state == "arr_expect_val":
                    if ch in (ord(","), ord("]")):
                        raise _sec_err(f"Unexpected token in array '{self._label}'.")
                    self._state = "arr_val"
                    continue

            # Inside "arr_val" or "obj_val" outside string
            seg_start = i
            match = _OUTSIDE_STR_RE.search(chunk, i)
            if match is None:
                self._append(chunk, seg_start, n)
                return
            pos = match.start()
            tok = chunk[pos]
            if tok == ord("\\"):
                raise _sec_err(f"Invalid escape outside JSON string in '{self._label}'.")
            if tok == ord('"'):
                self._append(chunk, seg_start, pos + 1)
                self._in_str = True
                i = pos + 1
                continue
            if tok in (ord("{"), ord("[")):
                self._depth += 1
                if self._depth > self._max_depth:
                    raise _sec_err(
                        f"JSON nesting depth exceeds {self._max_depth} limit in '{self._label}'."
                    )
                self._append(chunk, seg_start, pos + 1)
                i = pos + 1
                continue
            if tok == ord(","):
                if self._state == "arr_val" and self._depth == 1:
                    self._append(chunk, seg_start, pos)
                    yield self._flush()
                    self._state = "arr_expect_val"
                else:
                    self._append(chunk, seg_start, pos + 1)
                i = pos + 1
                continue
            # tok is '}' or ']'
            if self._state == "obj_val":
                self._depth -= 1
                self._append(chunk, seg_start, pos + 1)
                i = pos + 1
                if self._depth == 0:
                    yield self._flush()
                    self._state = "done"
                continue
            if self._depth == 1:
                if tok != ord("]"):
                    raise _sec_err(f"Unexpected '}}' inside JSON array '{self._label}'.")
                self._append(chunk, seg_start, pos)
                yield self._flush()
                self._depth = 0
                self._state = "done"
                i = pos + 1
                continue
            self._depth -= 1
            self._append(chunk, seg_start, pos + 1)
            i = pos + 1
            if self._depth == 1:
                yield self._flush()
                self._state = "arr_after_val"

    def finish(self) -> None:
        """Assert the stream reached a complete top-level closing delimiter."""
        if self._in_str or self._state != "done":
            raise _sec_err(f"Truncated or malformed JSON in '{self._label}'.")


def stream_json_array_member(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    rel_posix: str,
    zip_disk_size: int,
    total_so_far: int,
    streamed_so_far: int,
    max_bundle_bytes: int = MAX_STREAMED_BUNDLE_UNCOMPRESSED_BYTES,
    max_streamed_bytes: int = MAX_STREAMED_JSONL_BYTES,
    max_element_bytes: int,
    max_depth: int = MAX_JSON_NESTING_DEPTH,
    max_ratio: float = MAX_ARCHIVE_COMPRESSION_RATIO,
    ratio_min_entry_bytes: int = ARCHIVE_RATIO_MIN_ENTRY_BYTES,
    chunk_size: int = ARCHIVE_STREAM_CHUNK_BYTES,
    on_element: Callable[[bytes], None],
) -> tuple[str, int]:
    """Stream one decomposable artifact `.json` member element-by-element in O(1) RAM."""
    parser = _JsonArrayStreamParser(
        label=rel_posix, max_element_bytes=max_element_bytes, max_depth=max_depth
    )
    seen_bytes = 0

    def _on_chunk(chunk: bytes) -> None:
        nonlocal seen_bytes
        seen_bytes += len(chunk)
        if streamed_so_far + seen_bytes > max_streamed_bytes:
            raise _sec_err(
                f"Streamed artifact JSON size exceeds {max_streamed_bytes} byte limit.",
                ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
            )
        for elem in parser.feed(chunk):
            on_element(elem)

    digest, entry_bytes = stream_zip_member_bounded(
        zf,
        info,
        rel_posix=rel_posix,
        zip_disk_size=zip_disk_size,
        chunk_size=chunk_size,
        max_total_bytes=max_bundle_bytes,
        total_so_far=total_so_far,
        max_ratio=max_ratio,
        ratio_min_entry_bytes=ratio_min_entry_bytes,
        size_exceeded_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
        ratio_error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        corrupt_error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        on_chunk=_on_chunk,
    )
    parser.finish()
    return digest, entry_bytes


def iter_json_array_elements(
    zf: zipfile.ZipFile,
    rel_posix: str,
    *,
    max_element_bytes: int,
    max_depth: int = MAX_JSON_NESTING_DEPTH,
    chunk_size: int = ARCHIVE_STREAM_CHUNK_BYTES,
) -> Iterator[bytes]:
    """Lazily yield raw JSON element bytes from an already-verified artifact `.json` member."""
    parser = _JsonArrayStreamParser(
        label=rel_posix, max_element_bytes=max_element_bytes, max_depth=max_depth
    )
    try:
        with zf.open(rel_posix, "r") as stream:
            while chunk := stream.read(chunk_size):
                yield from parser.feed(chunk)
    except (zipfile.BadZipFile, RuntimeError, EOFError, OSError) as exc:
        raise _sec_err(f"Unreadable archive entry '{rel_posix}': {exc}") from exc
    parser.finish()


__all__ = [
    "DECOMPOSABLE_ARTIFACT_GROUP_FILES",
    "is_decomposable_artifact_group_member",
    "iter_json_array_elements",
    "stream_json_array_member",
]

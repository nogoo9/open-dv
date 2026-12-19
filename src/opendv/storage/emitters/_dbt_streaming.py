"""Streaming disk writer and lazy file-view helpers for DbtEmitter (`EVAL-FMT-03`).

Strictly Layer 2a: imports only opendv.models, pyyaml, and stdlib.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping, Sequence
from contextlib import ExitStack
from pathlib import Path
from types import TracebackType
from typing import Any, TextIO

import yaml

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.project import WINDOWS_RESERVED_NAMES

_EMPTY_MODEL_SCHEMA_YAML = "version: 2\nmodels: []\n"
_HEADER_MODEL_SCHEMA_YAML = "version: 2\nmodels:\n"


def validate_safe_model_name(name: str) -> str:
    """Reject path traversal, separators, null bytes, and Windows reserved filenames."""
    stem = name.split(".", 1)[0].lower()
    if (
        not name
        or name in (".", "..")
        or "/" in name
        or "\\" in name
        or "\x00" in name
        or name.lower() in WINDOWS_RESERVED_NAMES
        or stem in WINDOWS_RESERVED_NAMES
    ):
        raise OpenDVError(
            f"Unsafe dbt model filename: {name!r}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    return name


class DiskBackedFilesView(Mapping[str, str]):
    """Lazy read-only Mapping[str, str] backed by streamed files in output_dir."""

    __slots__ = ("_key_set", "_keys", "_output_dir")

    def __init__(self, output_dir: Path, keys: Sequence[str]) -> None:
        self._output_dir = output_dir
        self._keys = tuple(keys)
        self._key_set = frozenset(self._keys)

    def __getitem__(self, key: str) -> str:
        if key not in self._key_set:
            raise KeyError(key)
        return (self._output_dir / key).read_text(encoding="utf-8")

    def __iter__(self) -> Iterator[str]:
        return iter(self._keys)

    def __len__(self) -> int:
        return len(self._keys)

    def __contains__(self, key: object) -> bool:
        return key in self._key_set

    def __repr__(self) -> str:
        return f"DiskBackedFilesView(output_dir={self._output_dir!r}, count={len(self._keys)})"


class StreamingSchemaYamlWriter:
    """Incrementally serialize dbt schema.yml entries with O(1) memory on disk."""

    def __init__(
        self,
        sink: DbtOutputSink,
        relpath: str,
        *,
        empty_content: str,
        nonempty_header: str,
        line_prefix: str = "",
    ) -> None:
        self._sink = sink
        self._relpath = relpath
        self._empty_content = empty_content
        self._nonempty_header = nonempty_header
        self._line_prefix = line_prefix
        self._fh: TextIO | None = None
        self._buf: list[str] | None = [] if sink.output_dir is None else None
        self._count = 0
        self._finished = False

    def write_entry(self, entry: dict[str, Any]) -> None:
        """Write one table or model YAML entry immediately to disk or in-memory buffer."""
        if self._count == 0:
            if self._sink.output_dir is not None:
                self._fh = self._sink.open_text_writer(self._relpath)
                self._fh.write(self._nonempty_header)
            else:
                assert self._buf is not None
                self._buf.append(self._nonempty_header)

        chunk = yaml.safe_dump([entry], sort_keys=False)
        if self._line_prefix:
            chunk = "".join(
                (self._line_prefix + ln if ln.strip() else ln)
                for ln in chunk.splitlines(keepends=True)
            )
        if self._fh is not None:
            self._fh.write(chunk)
        else:
            assert self._buf is not None
            self._buf.append(chunk)
        self._count += 1

    def close(self) -> None:
        """Close any open file handle; idempotent for ExitStack cleanup."""
        if self._fh is not None:
            self._fh.close()
            self._fh = None

    def finish(self) -> None:
        """Finalize schema.yml, writing empty fallback if zero entries were streamed."""
        if self._finished:
            return
        self._finished = True
        if self._sink.output_dir is not None:
            if self._fh is not None:
                self.close()
                self._sink.record_relpath(self._relpath)
            else:
                self._sink.write_text(self._relpath, self._empty_content)
            return

        content = (
            self._empty_content
            if self._count == 0
            else "".join(self._buf or ())
        )
        self._sink.write_text(self._relpath, content)
        self._buf = None


class DbtOutputSink:
    """Write dbt artifacts incrementally to output_dir or buffer in memory when None."""

    def __init__(self, output_dir: Path | None) -> None:
        self.output_dir = output_dir
        self._root_str: str | None = os.fspath(output_dir) if output_dir is not None else None
        self._files: dict[str, str] | None = {} if output_dir is None else None
        self._relpaths: dict[str, None] = {}
        self._created_dirs: set[str] = set()
        self._stack = ExitStack()

    def __enter__(self) -> DbtOutputSink:
        self._stack.__enter__()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self._stack.__exit__(exc_type, exc_val, exc_tb)

    def _dest_path(self, relpath: str) -> str:
        assert self._root_str is not None
        dest = os.path.join(self._root_str, relpath)
        parent = os.path.dirname(dest)
        if parent and parent not in self._created_dirs:
            os.makedirs(parent, exist_ok=True)
            self._created_dirs.add(parent)
        return dest

    def record_relpath(self, relpath: str) -> None:
        """Register a written relative path without retaining file contents."""
        self._relpaths[relpath] = None

    def open_text_writer(self, relpath: str) -> TextIO:
        """Open a UTF-8 LF text writer under output_dir and register cleanup."""
        dest = self._dest_path(relpath)
        return self._stack.enter_context(open(dest, "w", encoding="utf-8", newline="\n"))

    def write_text(self, relpath: str, content: str) -> None:
        """Write one artifact directly to disk (streaming) or into the in-memory dict."""
        self._relpaths[relpath] = None
        if self._root_str is not None:
            dest = self._dest_path(relpath)
            with open(dest, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(content)
        else:
            assert self._files is not None
            self._files[relpath] = content

    def write_model_sql(self, zone_dir: str, model_name: str, content: str) -> None:
        """Validate model_name as a safe filename and write models/<zone>/<name>.sql."""
        safe_name = validate_safe_model_name(model_name)
        self.write_text(f"models/{zone_dir}/{safe_name}.sql", content)

    def schema_writer(
        self,
        relpath: str,
        *,
        is_z0_sources: bool = False,
        source_name: str = "bronze",
        source_schema: str | None = None,
    ) -> StreamingSchemaYamlWriter:
        """Create an incremental schema.yml writer registered for cleanup on failure."""
        src_hdr = f"version: 2\nsources:\n- name: {source_name}\n"
        if source_schema is not None:
            parts = source_schema.split(".")
            meta = (
                {"database": parts[0], "schema": parts[1]}
                if len(parts) == 2
                else {"schema": source_schema}
            )
            src_hdr += "".join(
                "  " + ln for ln in yaml.safe_dump(meta, sort_keys=False).splitlines(keepends=True)
            )
        writer = StreamingSchemaYamlWriter(
            self,
            relpath,
            empty_content=f"{src_hdr}  tables: []\n" if is_z0_sources else _EMPTY_MODEL_SCHEMA_YAML,
            nonempty_header=f"{src_hdr}  tables:\n" if is_z0_sources else _HEADER_MODEL_SCHEMA_YAML,
            line_prefix="  " if is_z0_sources else "",
        )
        self._stack.callback(writer.close)
        return writer

    @property
    def relpaths(self) -> list[str]:
        """Return ordered unique generated relative paths."""
        return list(self._relpaths.keys())

    def finalize_files(self) -> Mapping[str, str]:
        """Return in-memory dict or lazy disk-backed Mapping[str, str]."""
        if self.output_dir is not None:
            return DiskBackedFilesView(self.output_dir, self.relpaths)
        assert self._files is not None
        return self._files

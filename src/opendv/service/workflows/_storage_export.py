"""Compiled Step 7 target artifact listing, safe file reading, zip export, and copy helpers."""

from __future__ import annotations

import hashlib
import io
import os
import zipfile
from pathlib import Path, PurePosixPath
from typing import Final

from opendv.models._security_guards import (
    ARCHIVE_STREAM_CHUNK_BYTES,
    build_stop_roots,
    reject_symlinks_on_path_and_ancestors,
    safe_open_no_follow,
    validate_containment,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.wire_dtos_vault import ArtifactFileSpec
from opendv.service.os_platform import atomic_write_bytes
from opendv.service.workflows._storage_helpers import (
    classify_target_artifact_kind,
    validate_target_id,
)

EXCLUDED_EXPORT_SUFFIXES: Final[tuple[str, ...]] = (".duckdb", ".duckdb.wal", ".tmp")
_FIXED_ZIP_TIME: Final[tuple[int, int, int, int, int, int]] = (2026, 1, 1, 0, 0, 0)
_TEXT_EXTENSIONS: Final[frozenset[str]] = frozenset(
    {".sql", ".yml", ".yaml", ".md", ".toml", ".txt", ".py", ".sh", ".csv"}
)


def _media_type_for_relpath(relpath: str) -> str:
    ext = PurePosixPath(relpath).suffix.lower()
    if ext == ".json":
        return "application/json"
    if ext in _TEXT_EXTENSIONS:
        return "text/plain; charset=utf-8"
    return "application/octet-stream"


def _validate_relpath(relpath: str) -> PurePosixPath:
    if not relpath or not isinstance(relpath, str):
        raise OpenDVError(
            "Target artifact path must be non-empty.",
            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        )
    if "\\" in relpath or ":" in relpath or any(ord(c) < 32 or ord(c) == 127 for c in relpath):
        raise OpenDVError(
            f"Unsafe characters rejected in target path '{relpath}'.",
            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        )
    if relpath.startswith("/"):
        raise OpenDVError(
            f"Absolute target path rejected: '{relpath}'.",
            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        )
    segments = relpath.split("/")
    if any(seg in ("", ".", "..") for seg in segments):
        raise OpenDVError(
            f"Invalid traversal or dot segment in target path '{relpath}'.",
            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        )
    return PurePosixPath(*segments)


def _read_regular_bytes(file_path: Path, *, stop_roots: tuple[Path, ...]) -> bytes:
    fd = safe_open_no_follow(file_path, os.O_RDONLY, stop_roots=stop_roots)
    try:
        fh = os.fdopen(fd, "rb")
    except Exception:
        os.close(fd)
        raise
    chunks: list[bytes] = []
    with fh:
        while chunk := fh.read(ARCHIVE_STREAM_CHUNK_BYTES):
            chunks.append(chunk)
    return b"".join(chunks)


def resolve_compiled_target_dir(targets_root: Path, target_id: str) -> Path:
    """Resolve and security-check the compiled target directory under targets_root."""
    tid = validate_target_id(target_id)
    if not targets_root.is_dir():
        raise OpenDVError(
            f"Target '{tid}' has not been compiled yet.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    target_dir = validate_containment(targets_root, targets_root / tid)
    reject_symlinks_on_path_and_ancestors(target_dir, stop_roots=build_stop_roots([targets_root]))
    if not target_dir.is_dir():
        raise OpenDVError(
            f"Target '{tid}' has not been compiled yet.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    return target_dir


def list_compiled_target_files(targets_root: Path, target_id: str) -> list[ArtifactFileSpec]:
    """Recursively list exportable compiled files for a target (excluding live DB files)."""
    tid = validate_target_id(target_id)
    target_dir = resolve_compiled_target_dir(targets_root, tid)
    stops = build_stop_roots([targets_root, target_dir])
    specs: list[ArtifactFileSpec] = []
    candidates = sorted(
        target_dir.rglob("*"),
        key=lambda item: item.relative_to(target_dir).as_posix(),
    )
    for p in candidates:
        rel = p.relative_to(target_dir).as_posix()
        if rel.lower().endswith(EXCLUDED_EXPORT_SUFFIXES):
            continue
        reject_symlinks_on_path_and_ancestors(p, stop_roots=stops)
        validate_containment(target_dir, p)
        if not p.is_file():
            continue
        raw = _read_regular_bytes(p, stop_roots=stops)
        specs.append(
            ArtifactFileSpec(
                relpath=rel,
                kind=classify_target_artifact_kind(tid, rel),
                size_bytes=len(raw),
                sha256=hashlib.sha256(raw).hexdigest(),
            )
        )
    return specs


def read_compiled_target_file(
    targets_root: Path, target_id: str, relpath: str
) -> tuple[bytes, str]:
    """Read a single compiled target file after strict traversal and symlink checks."""
    tid = validate_target_id(target_id)
    posix = _validate_relpath(relpath)
    target_dir = resolve_compiled_target_dir(targets_root, tid)
    stops = build_stop_roots([targets_root, target_dir])
    candidate = validate_containment(target_dir, target_dir.joinpath(*posix.parts))
    reject_symlinks_on_path_and_ancestors(candidate, stop_roots=stops)
    base_norm = os.path.normpath(os.path.normcase(os.path.realpath(target_dir)))
    base_prefix = base_norm if base_norm.endswith(os.sep) else base_norm + os.sep
    fullpath = os.path.normpath(str(candidate))
    if not fullpath.startswith(base_prefix):
        raise OpenDVError(
            f"Compiled artifact '{posix.as_posix()}' escapes target directory '{tid}'.",
            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        )
    safe_candidate = Path(fullpath)
    norm_rel = posix.as_posix()
    if norm_rel.lower().endswith(EXCLUDED_EXPORT_SUFFIXES) or not safe_candidate.is_file():
        raise OpenDVError(
            f"Compiled artifact '{norm_rel}' not found for target '{tid}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    return _read_regular_bytes(safe_candidate, stop_roots=stops), _media_type_for_relpath(norm_rel)


def export_compiled_target_zip(targets_root: Path, target_id: str, output_path: Path) -> Path:
    """Package compiled target files into a deterministic ZIP at output_path."""
    tid = validate_target_id(target_id)
    specs = list_compiled_target_files(targets_root, tid)
    target_dir = resolve_compiled_target_dir(targets_root, tid)
    stops = build_stop_roots([targets_root, target_dir])
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for spec in specs:
            src_path = validate_containment(
                target_dir, target_dir.joinpath(*PurePosixPath(spec.relpath).parts)
            )
            raw = _read_regular_bytes(src_path, stop_roots=stops)
            info = zipfile.ZipInfo(spec.relpath, date_time=_FIXED_ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, raw)
    resolved_out = output_path.resolve()
    resolved_out.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_bytes(resolved_out, buf.getvalue())
    return resolved_out


def copy_compiled_target_to_dir(
    targets_root: Path, target_id: str, output_dir: Path
) -> list[ArtifactFileSpec]:
    """Copy compiled target files into output_dir preserving relative subdirectories."""
    tid = validate_target_id(target_id)
    specs = list_compiled_target_files(targets_root, tid)
    target_dir = resolve_compiled_target_dir(targets_root, tid)
    stops = build_stop_roots([targets_root, target_dir])
    resolved_out = output_dir.resolve()
    resolved_out.mkdir(parents=True, exist_ok=True)
    reject_symlinks_on_path_and_ancestors(resolved_out)
    out_stops = build_stop_roots([resolved_out])
    for spec in specs:
        parts = PurePosixPath(spec.relpath).parts
        src_path = validate_containment(target_dir, target_dir.joinpath(*parts))
        raw = _read_regular_bytes(src_path, stop_roots=stops)
        dest_path = validate_containment(resolved_out, resolved_out.joinpath(*parts))
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        reject_symlinks_on_path_and_ancestors(dest_path.parent, stop_roots=out_stops)
        atomic_write_bytes(dest_path, raw)
    return specs


__all__ = [
    "EXCLUDED_EXPORT_SUFFIXES",
    "copy_compiled_target_to_dir",
    "export_compiled_target_zip",
    "list_compiled_target_files",
    "read_compiled_target_file",
    "resolve_compiled_target_dir",
]

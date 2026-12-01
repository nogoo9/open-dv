"""Shared dependency accessors, workspace containment, and dual JSON/multipart parsers."""

from __future__ import annotations

import contextlib
import os
import re
import tempfile
import uuid
from pathlib import Path
from typing import Literal, cast

from fastapi import Request, UploadFile

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.project import WINDOWS_RESERVED_NAMES
from opendv.models.sources import SourceSummary
from opendv.models.wire_dtos_discovery import ProjectImportPathReq, SourceReattachReq
from opendv.service._mcp_ports import load_source_profiles_for_wave
from opendv.service.app_service import OpenDVService
from opendv.service.bundles.zip_guard import (
    build_stop_roots,
    reject_symlinks_on_path_and_ancestors,
    safe_open_no_follow,
)
from opendv.service.os_platform import (
    anchor_workspace_path,
    atomic_write_bytes,
    validate_workspace_containment,
)

from ._security import (
    MAX_REQUEST_BODY_BYTES,
    is_remote_request,
    parse_env_workspace_roots,
)
from ._tasks import RunTaskManager

_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")


def _upper_win_drive(path_str: str) -> str:
    if os.name == "nt" and len(path_str) >= 2 and path_str[1] == ":":
        return path_str[0].upper() + path_str[1:]
    return path_str


def get_service(request: Request) -> OpenDVService:
    """Retrieve the OpenDVService instance bound to app.state."""
    return cast(OpenDVService, request.app.state.service)


def get_task_manager(request: Request) -> RunTaskManager:
    """Retrieve the RunTaskManager instance bound to app.state."""
    return cast(RunTaskManager, request.app.state.task_manager)


def enforce_api_workspace_path(
    request: Request,
    service: OpenDVService,
    raw_path: str,
) -> str:
    """Enforce OPENDV_WORKSPACE_ROOTS and is_remote_request for local source paths."""
    env_roots = parse_env_workspace_roots()
    remote = is_remote_request(request)
    if remote and env_roots is None:
        raise OpenDVError(
            "Server filesystem paths are forbidden on remote requests.",
            error_code=ErrorCode.LOOPBACK_ORIGIN_FORBIDDEN,
        )
    if env_roots is not None:
        stripped = raw_path.strip()
        if not stripped:
            raise OpenDVError(
                "Source path cannot be empty.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        cand = anchor_workspace_path(raw_path, service.workspace_root)
        resolved = validate_workspace_containment(
            cand,
            allowed_roots=env_roots,
            is_remote_request=False,
        )
        return str(resolved)
    return raw_path


def enforce_grounding_asset_path(
    request: Request,
    service: OpenDVService,
    raw_path: str,
    *,
    default_roots: tuple[Path, ...] | None = None,
) -> tuple[Path, Path]:
    """Validate grounding asset path (UNC/ADS/containment/symlinks) returning (path, root)."""
    if is_remote_request(request):
        raise OpenDVError(
            "Server filesystem asset paths are forbidden on remote requests.",
            error_code=ErrorCode.LOOPBACK_ORIGIN_FORBIDDEN,
        )
    stripped = raw_path.strip()
    if (
        not stripped
        or "\x00" in raw_path
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_path)
        or raw_path.startswith(("\\\\", "//"))
        or stripped.startswith(("\\\\", "//"))
    ):
        raise OpenDVError(
            "Invalid or forbidden grounding asset path.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    has_drive_prefix = bool(_DRIVE_PREFIX_RE.match(stripped))
    if has_drive_prefix and (len(stripped) < 3 or stripped[2] not in ("/", "\\")):
        raise OpenDVError(
            f"Drive-relative path is forbidden in asset path: '{raw_path}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    remainder = stripped[2:] if has_drive_prefix else stripped
    if ":" in remainder:
        raise OpenDVError(
            f"Alternate Data Stream ':' is forbidden in asset path: '{raw_path}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    for seg in remainder.replace("\\", "/").split("/"):
        if not seg:
            continue
        if seg == "..":
            raise OpenDVError(
                f"Path traversal '..' is forbidden in asset path: '{raw_path}'.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        stem = seg.split(".", 1)[0].lower()
        if seg.lower() in WINDOWS_RESERVED_NAMES or stem in WINDOWS_RESERVED_NAMES:
            raise OpenDVError(
                f"Reserved device name forbidden in asset path: '{raw_path}'.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )

    cand = Path(stripped)
    if not cand.is_absolute():
        cand = service.workspace_root / cand
    env_roots = parse_env_workspace_roots()
    if env_roots is not None:
        roots = tuple(env_roots)
    elif default_roots is not None:
        roots = default_roots
    else:
        raw_ws = getattr(service, "raw_workspace_root", service.workspace_root)
        packs_root = service.state_dir / "packs" / "fibo"
        default_list: list[Path] = [raw_ws]
        if os.path.normcase(str(service.workspace_root)) != os.path.normcase(str(raw_ws)):
            default_list.append(service.workspace_root)
        default_list.append(packs_root)
        roots = tuple(default_list)
    cand_real = os.path.realpath(str(cand))
    if cand_real.startswith("\\\\?\\UNC\\") or cand_real.startswith("\\\\"):
        raise OpenDVError(
            f"UNC asset path rejected after resolution: '{raw_path}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )

    matched: tuple[Path, Path] | None = None
    cand_real_norm = os.path.normcase(cand_real)
    for raw_root in roots:
        resolved_root = raw_root.resolve()
        root_norm = os.path.normcase(str(resolved_root))
        try:
            if os.path.commonpath([cand_real_norm, root_norm]) == root_norm:
                matched = (raw_root, resolved_root)
                break
        except ValueError:
            continue
    if matched is None:
        raise OpenDVError(
            f"Grounding asset path '{raw_path}' escapes allowed containment roots.",
            error_code=ErrorCode.LOOPBACK_ORIGIN_FORBIDDEN,
        )
    raw_matched_root, resolved_matched_root = matched

    raw_root_str = os.path.normpath(_upper_win_drive(os.path.abspath(str(raw_matched_root))))
    resolved_root_str = os.path.normpath(
        _upper_win_drive(os.path.realpath(str(resolved_matched_root)))
    )
    raw_prefix = raw_root_str if raw_root_str.endswith(os.sep) else raw_root_str + os.sep
    res_prefix = (
        resolved_root_str if resolved_root_str.endswith(os.sep) else resolved_root_str + os.sep
    )
    cand_abs_str = os.path.normpath(_upper_win_drive(os.path.abspath(str(cand))))
    active_prefix = raw_prefix if cand_abs_str.startswith(raw_prefix) else res_prefix
    if not cand_abs_str.startswith(active_prefix):
        raise OpenDVError(
            f"Grounding asset path '{raw_path}' escapes allowed containment roots.",
            error_code=ErrorCode.LOOPBACK_ORIGIN_FORBIDDEN,
        )
    cand_abs = Path(cand_abs_str)
    raw_root_abs = Path(raw_root_str)
    try:
        reject_symlinks_on_path_and_ancestors(
            cand_abs, stop_roots=[raw_matched_root, resolved_matched_root]
        )
    except OpenDVError as exc:
        if exc.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION:
            raise OpenDVError(exc.message, error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT) from exc
        raise

    if cand_abs_str.startswith(raw_prefix):
        suffix_parts = cand_abs.parts[len(raw_root_abs.parts) :]
        resolved_path = Path(resolved_root_str).joinpath(*suffix_parts)
    else:
        resolved_path = Path(cand_real)
    resolved_str = os.path.normpath(_upper_win_drive(os.path.abspath(str(resolved_path))))
    if not resolved_str.startswith(res_prefix):
        raise OpenDVError(
            f"Grounding asset path '{raw_path}' escapes allowed containment roots.",
            error_code=ErrorCode.LOOPBACK_ORIGIN_FORBIDDEN,
        )
    return Path(resolved_str), Path(resolved_root_str)


def read_grounding_asset_bytes(
    resolved_path: Path,
    resolved_matched_root: Path,
    *,
    max_bytes: int,
    label: str,
) -> bytes:
    """Open verified grounding asset via O_NOFOLLOW and read bounded bytes."""
    safe_root = os.path.normpath(_upper_win_drive(os.path.realpath(str(resolved_matched_root))))
    safe_root_prefix = safe_root if safe_root.endswith(os.sep) else safe_root + os.sep
    safe_target = os.path.normpath(_upper_win_drive(os.path.abspath(str(resolved_path))))
    if not safe_target.startswith(safe_root_prefix):
        raise OpenDVError(
            f"{label} path escapes allowed containment root.",
            error_code=ErrorCode.LOOPBACK_ORIGIN_FORBIDDEN,
        )
    try:
        fd = safe_open_no_follow(
            Path(safe_target), os.O_RDONLY, stop_roots=[Path(safe_root)]
        )
    except FileNotFoundError as exc:
        raise OpenDVError(
            f"{label} file not found: '{resolved_path.name}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        ) from exc
    except OpenDVError as exc:
        if exc.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION:
            raise OpenDVError(exc.message, error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT) from exc
        raise
    with os.fdopen(fd, "rb") as fh:
        raw_bytes = fh.read(max_bytes + 1)
    if len(raw_bytes) > max_bytes:
        raise OpenDVError(
            f"{label} file exceeds maximum size of {max_bytes} bytes.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    return raw_bytes


def enforce_import_containment(
    request: Request,
    service: OpenDVService,
    bundle_path: str,
) -> tuple[Path | str, list[Path] | None, bool]:
    """Resolve import bundle path and allowed_roots under OPENDV_WORKSPACE_ROOTS."""
    env_roots = parse_env_workspace_roots()
    remote = is_remote_request(request)
    cand = service.resolve_bundle_path(bundle_path)
    if env_roots is not None:
        resolved_roots = [Path(os.fspath(r)) for r in env_roots]
        return cand, resolved_roots, False
    return cand, None, remote


async def read_upload_bounded(
    upload: UploadFile,
    *,
    max_bytes: int = MAX_REQUEST_BODY_BYTES,
) -> bytes:
    """Read an UploadFile up to max_bytes, raising 413 ARCHIVE_SIZE_LIMIT_EXCEEDED if exceeded."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise OpenDVError(
                f"Uploaded payload exceeds {max_bytes} byte limit.",
                error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _parse_bool_form(raw: object, *, default: bool = False) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    val = str(raw).strip().lower()
    if val in {"1", "true", "yes", "on"}:
        return True
    if val in {"0", "false", "no", "off", ""}:
        return False
    raise OpenDVError(
        f"Invalid boolean form value '{raw}'.",
        error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
    )


async def handle_project_import(
    request: Request,
    service: OpenDVService,
) -> tuple[
    Path | str,
    Literal["fail", "rename", "replace"],
    bool,
    Path | None,
    list[Path] | None,
    bool,
    bool,
]:
    """Parse JSON ProjectImportPathReq or multipart .opendv.zip upload for /projects/import."""
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type == "application/json":
        raw_body = await request.body()
        req_dto = ProjectImportPathReq.model_validate_json(raw_body)
        bpath, allowed_roots, is_remote = enforce_import_containment(
            request, service, req_dto.bundle_path
        )
        return (
            bpath,
            req_dto.conflict,
            req_dto.trust_workspace,
            None,
            allowed_roots,
            is_remote,
            True,
        )

    if media_type != "multipart/form-data":
        raise OpenDVError(
            "Import requires application/json or multipart/form-data.",
            error_code=ErrorCode.UNSUPPORTED_MEDIA_TYPE,
        )

    form = await request.form()
    upload_obj = form.get("file")
    if upload_obj is None or not hasattr(upload_obj, "read"):
        raise OpenDVError(
            "Multipart import requires a 'file' upload part.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    upload = cast(UploadFile, upload_obj)
    conflict_raw = str(form.get("conflict") or "fail").strip()
    if conflict_raw not in ("fail", "rename", "replace"):
        raise OpenDVError(
            f"Invalid conflict policy '{conflict_raw}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    conflict = cast(Literal["fail", "rename", "replace"], conflict_raw)
    trust_ws = _parse_bool_form(form.get("trust_workspace"), default=False)
    content = await read_upload_bounded(upload)
    tmp_dir = service.opendv_home / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix="opendv_import_", suffix=".opendv.zip", dir=tmp_dir)
    tmp_path = Path(tmp_name)
    try:
        os.close(fd)
        atomic_write_bytes(tmp_path, content)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return tmp_path, conflict, trust_ws, tmp_path, None, False, False


async def handle_source_reattach(
    request: Request,
    service: OpenDVService,
    project_id: str,
    source_id: str,
) -> SourceSummary:
    """Handle dual JSON SourceReattachReq or multipart upload PATCH for /sources/{sid}."""
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    sources = service.list_sources(project_id)
    existing = next((s for s in sources if s.source_id == source_id), None)
    if existing is None:
        raise OpenDVError(
            f"Source '{source_id}' not found in project '{project_id}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )

    if media_type == "application/json":
        req_dto = SourceReattachReq.model_validate_json(await request.body())
        if req_dto.uri_or_filename is not None and existing.kind != "databricks_uc":
            checked = enforce_api_workspace_path(request, service, req_dto.uri_or_filename)
            req_dto = req_dto.model_copy(update={"uri_or_filename": checked})
        return service.reattach_source(project_id, source_id, req_dto)

    if media_type != "multipart/form-data":
        raise OpenDVError(
            "Source reattach requires application/json or multipart/form-data.",
            error_code=ErrorCode.UNSUPPORTED_MEDIA_TYPE,
        )

    form = await request.form()
    raw_wave = form.get("wave_id")
    if raw_wave is not None and not isinstance(raw_wave, str):
        raise OpenDVError(
            "Form field 'wave_id' must be a string.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    wave_id = raw_wave
    upload_obj = form.get("file")
    if upload_obj is None or not hasattr(upload_obj, "read"):
        raise OpenDVError(
            "Multipart source reattach requires a 'file' upload part.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    upload = cast(UploadFile, upload_obj)
    safe_name = Path(upload.filename or "reattached_source").name
    if not safe_name or safe_name in {".", ".."}:
        raise OpenDVError(
            f"Invalid uploaded filename '{upload.filename}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    content = await read_upload_bounded(upload)
    sources_root = service.opendv_home / "projects" / project_id / "sources"
    src_dir = validate_workspace_containment(
        sources_root / source_id,
        allowed_roots=(sources_root,),
    )
    stop_roots = build_stop_roots([service.opendv_home])
    reject_symlinks_on_path_and_ancestors(
        sources_root / source_id,
        stop_roots=stop_roots,
    )
    created_src_dir = not src_dir.exists()
    stage_dir = src_dir / f"_reattach_{uuid.uuid4().hex[:6]}"
    dest: Path | None = None
    try:
        stage_dir.mkdir(parents=True, exist_ok=True)
        dest = validate_workspace_containment(stage_dir / safe_name, allowed_roots=(stage_dir,))
        reject_symlinks_on_path_and_ancestors(dest, stop_roots=stop_roots)
        atomic_write_bytes(dest, content)
        return service.reattach_source(
            project_id,
            source_id,
            SourceReattachReq(uri_or_filename=str(dest), wave_id=wave_id),
        )
    finally:
        if dest is not None and dest.is_file():
            dest.unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            stage_dir.rmdir()
        if created_src_dir:
            with contextlib.suppress(OSError):
                src_dir.rmdir()


def dual_request_body_openapi(
    json_schema_name: str,
    form_properties: dict[str, object],
) -> dict[str, object]:
    """Build OpenAPI requestBody metadata for dual JSON + multipart/form-data routes."""
    return {
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": {"$ref": f"#/components/schemas/{json_schema_name}"}
                },
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "properties": {
                            "file": {"type": "string", "format": "binary"},
                            **form_properties,
                        },
                        "required": ["file"],
                    }
                },
            },
        }
    }


_HTTP_MAX_GROUND_TABLES = 50
_HTTP_MAX_GROUND_COLUMNS = 500


def ensure_project_idle(service: OpenDVService, project_id: str) -> None:
    """Verify the project exists and holds no active job lease (409 otherwise)."""
    proj = service.get_project(project_id)
    if proj.has_active_lease:
        raise OpenDVError(
            f"Project '{project_id}' has an active job lease.",
            error_code=ErrorCode.PROJECT_JOB_ACTIVE,
        )


def enforce_if_match_sha256(if_match: str | None, expected_sha256: str) -> None:
    """Validate optional HTTP If-Match ETag header against expected revision SHA-256."""
    if if_match is None:
        return
    cleaned = if_match.strip()
    if cleaned.startswith(("W/", "w/")):
        cleaned = cleaned[2:].strip()
    cleaned = cleaned.strip('"').strip()
    if not cleaned or cleaned.lower() != expected_sha256.strip().lower():
        raise OpenDVError(
            "If-Match header does not match expected revision SHA-256.",
            error_code=ErrorCode.REVISION_CONFLICT,
        )


def enforce_http_project_ground_bounds(service: OpenDVService, project_id: str) -> None:
    """Enforce HTTP 50-table / 500-column ceiling across attached source profiles."""
    _, profiles = load_source_profiles_for_wave(service.project_service, project_id)
    table_count = 0
    col_count = 0
    for prof in profiles:
        table_count += len(prof.tables)
        col_count += sum(len(t.columns) for t in prof.tables)
    if table_count > _HTTP_MAX_GROUND_TABLES or col_count > _HTTP_MAX_GROUND_COLUMNS:
        raise OpenDVError(
            f"HTTP project grounding bounds exceeded ({table_count} tables, {col_count} columns; "
            f"max {_HTTP_MAX_GROUND_TABLES} tables / {_HTTP_MAX_GROUND_COLUMNS} columns). "
            "Use local CLI `opendv ontology ground --project` for larger catalogs.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )


__all__ = [
    "dual_request_body_openapi",
    "enforce_api_workspace_path",
    "enforce_grounding_asset_path",
    "enforce_http_project_ground_bounds",
    "enforce_if_match_sha256",
    "ensure_project_idle",
    "get_service",
    "get_task_manager",
    "handle_project_import",
    "handle_source_reattach",
    "read_grounding_asset_bytes",
    "read_upload_bounded",
]

"""Cross-OS user state resolution, WAL mount safety, owner-only ACLs, and workspace boundaries."""

from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.project import WINDOWS_RESERVED_NAMES
from opendv.project._os import (
    ProcessLiveness,
    atomic_write_bytes,
    atomic_write_text,
    check_wal_filesystem_safe,
    current_process_start_ts,
    get_process_start_ts,
    is_process_instance_alive,
    local_host_id,
    locked_file_access,
    parse_linux_proc_stat,
    probe_process_liveness,
    replace_with_retry,
    set_owner_only_permissions,
    verify_owner_only_permissions,
)

_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")


def resolve_user_state_dir(
    state_dir: Path | str | None = None,
    *,
    env: Mapping[str, str] | None = None,
    platform_name: str | None = None,
) -> Path:
    """Resolve <OS_USER_STATE>/opendv/ purely from env vars and tempfile fallback."""
    if state_dir is not None:
        return Path(state_dir)

    active_env = os.environ if env is None else env
    os_name = os.name if platform_name is None else platform_name

    if os_name == "nt":
        local_app = active_env.get("LOCALAPPDATA", "").strip()
        if local_app:
            return Path(local_app) / "opendv"
        user_profile = active_env.get("USERPROFILE", "").strip()
        if user_profile:
            return Path(user_profile) / "AppData" / "Local" / "opendv"
        home = active_env.get("HOME", "").strip()
        if home:
            return Path(home) / "AppData" / "Local" / "opendv"
        return Path(tempfile.gettempdir()) / "opendv-state"

    xdg_state = active_env.get("XDG_STATE_HOME", "").strip()
    if xdg_state:
        return Path(xdg_state) / "opendv"
    home = active_env.get("HOME", "").strip()
    if home:
        return Path(home) / ".local" / "state" / "opendv"
    return Path(tempfile.gettempdir()) / "opendv-state"


def resolve_opendv_home(
    workspace_root: Path | str | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Resolve <OPENDV_HOME> from explicit workspace_root, OPENDV_HOME env, or <cwd>/.opendv/."""
    if workspace_root is not None:
        ws = Path(workspace_root)
        return ws if ws.name == ".opendv" else ws / ".opendv"

    active_env = os.environ if env is None else env
    env_home = active_env.get("OPENDV_HOME", "").strip()
    if env_home:
        return Path(env_home)
    return Path.cwd() / ".opendv"


def validate_workspace_path_syntax(workspace_path: Path | str) -> str:
    """Validate path syntax (empty, control chars, UNC, drive-relative, ADS, reserved names)."""
    raw = os.fspath(workspace_path)
    stripped = raw.strip()
    if not stripped:
        raise OpenDVError(
            "Workspace path cannot be empty.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if "\x00" in raw or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise OpenDVError(
            "Workspace path contains forbidden control or null bytes.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if stripped.startswith(("\\\\", "//")):
        raise OpenDVError(
            f"UNC workspace paths are forbidden: '{raw}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )

    has_drive = bool(_DRIVE_PREFIX_RE.match(stripped))
    if has_drive and (len(stripped) < 3 or stripped[2] not in ("/", "\\")):
        raise OpenDVError(
            f"Drive-relative workspace paths are forbidden: '{raw}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )

    remainder = stripped[2:] if has_drive else stripped
    if ":" in remainder:
        raise OpenDVError(
            f"Workspace path contains forbidden NTFS Alternate Data Stream ':': '{raw}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )

    for seg in remainder.replace("\\", "/").split("/"):
        if not seg:
            continue
        stem = seg.split(".")[0].lower()
        if seg.lower() in WINDOWS_RESERVED_NAMES or stem in WINDOWS_RESERVED_NAMES:
            raise OpenDVError(
                f"Workspace path targets forbidden Windows reserved device '{seg}'.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
    return stripped


def anchor_workspace_path(raw_path: str | Path, workspace_root: Path) -> Path | str:
    """Anchor relative path to workspace_root, preserving blank/UNC/drive paths."""
    raw = os.fspath(raw_path)
    stripped = raw.strip()
    if not stripped or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        return raw_path
    if stripped.startswith(("\\\\", "//")) or _DRIVE_PREFIX_RE.match(stripped):
        return stripped
    cand = Path(stripped)
    if cand.is_absolute() or cand.drive or stripped.startswith(("/", "\\")):
        return cand
    return workspace_root / cand


def validate_workspace_containment(
    workspace_path: Path | str,
    allowed_roots: Sequence[Path | str] | None = None,
    *,
    is_remote_request: bool = False,
) -> Path:
    """Validate a local path against traversal, UNC, ADS, reserved names, and allowed roots."""
    if is_remote_request:
        raise OpenDVError(
            "Server filesystem paths are forbidden on remote requests.",
            error_code=ErrorCode.LOOPBACK_ORIGIN_FORBIDDEN,
        )

    raw = os.fspath(workspace_path)
    stripped = validate_workspace_path_syntax(workspace_path)

    try:
        resolved_str = os.path.realpath(stripped)
    except (OSError, ValueError) as exc:
        raise OpenDVError(
            f"Invalid workspace path '{raw}': {exc}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        ) from exc

    if resolved_str.startswith("\\\\?\\UNC\\") or (
        resolved_str.startswith(("\\\\", "//")) and not resolved_str.startswith("\\\\?\\")
    ):
        raise OpenDVError(
            f"Resolved workspace path targets forbidden UNC share: '{resolved_str}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )

    effective_roots: list[Path] = []
    if allowed_roots is not None:
        for r in allowed_roots:
            r_str = os.fspath(r).strip()
            if r_str:
                effective_roots.append(Path(os.path.realpath(r_str)))
    else:
        env_val = os.environ.get("OPENDV_WORKSPACE_ROOTS", "").strip()
        if env_val:
            for item in env_val.split(os.pathsep):
                cleaned = item.strip()
                if cleaned:
                    effective_roots.append(Path(os.path.realpath(cleaned)))
        else:
            effective_roots.append(Path(os.path.realpath(os.getcwd())))

    if not effective_roots:
        raise OpenDVError(
            "No allowed workspace roots configured.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )

    safe_cand = os.path.normpath(resolved_str)
    for root in effective_roots:
        root_norm = os.path.normpath(os.fspath(root))
        if safe_cand == root_norm:
            return Path(root_norm)
        root_prefix = root_norm if root_norm.endswith(os.sep) else root_norm + os.sep
        if safe_cand.startswith(root_prefix):
            return Path(safe_cand)
        if os.name == "nt":
            cand_case = os.path.normpath(os.path.normcase(safe_cand))
            root_case = os.path.normpath(os.path.normcase(root_norm))
            if cand_case == root_case:
                return Path(root_case)
            root_case_prefix = (
                root_case if root_case.endswith(os.sep) else root_case + os.sep
            )
            if cand_case.startswith(root_case_prefix):
                return Path(cand_case)

    raise OpenDVError(
        f"Workspace path '{workspace_path}' escapes configured OPENDV_WORKSPACE_ROOTS boundary.",
        error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
    )


__all__ = [
    "ProcessLiveness",
    "anchor_workspace_path",
    "atomic_write_bytes",
    "atomic_write_text",
    "check_wal_filesystem_safe",
    "current_process_start_ts",
    "get_process_start_ts",
    "is_process_instance_alive",
    "local_host_id",
    "locked_file_access",
    "parse_linux_proc_stat",
    "probe_process_liveness",
    "replace_with_retry",
    "resolve_opendv_home",
    "resolve_user_state_dir",
    "set_owner_only_permissions",
    "validate_workspace_containment",
    "validate_workspace_path_syntax",
    "verify_owner_only_permissions",
]

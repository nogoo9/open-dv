"""Path-containment, atomic JCS IO, Git SHA, and bundle contract helpers for conformance."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from opendv.models._security_guards import (
    _upper_win_drive,
    build_stop_roots,
    reject_symlinks_on_path_and_ancestors,
    safe_open_no_follow,
)
from opendv.models.errors import (
    CONFORMANCE_CONTRACT_VIOLATION,
    MOUNTED_EPOCH_SUPERSEDED,
    ErrorCode,
    OpenDVError,
)
from opendv.models.json_hasher import CanonicalizationError, dumps_jcs_bytes, loads_jcs, sha256_jcs
from opendv.models.project import WINDOWS_RESERVED_NAMES
from opendv.service.os_platform import (
    anchor_workspace_path,
    replace_with_retry,
    validate_workspace_containment,
    validate_workspace_path_syntax,
)
from opendv.service.workflows._conformance_registry_bundle import (
    build_published_contract_from_ir,
    extract_published_contract_from_bundle,
    read_git_commit_sha,
    sign_logical_port,
    verify_published_contract_digest,
)

if TYPE_CHECKING:
    from opendv.models.project_spi import ProjectView
    from opendv.project.core.service import ProjectService

MAX_CONTRACT_FILE_BYTES: Final[int] = 16 * 1024 * 1024
_SAFE_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


def conf_error(detail: str, *, entity_name: str = "", field: str = "") -> OpenDVError:
    """Build a VERIFICATION_GATE_FAILED error tagged with conformance_contract_violation."""
    ctx: dict[str, str | int | bool | None] = {"reason": CONFORMANCE_CONTRACT_VIOLATION}
    if entity_name:
        ctx["entity_name"] = entity_name
    if field:
        ctx["field"] = field
    return OpenDVError(detail, error_code=ErrorCode.VERIFICATION_GATE_FAILED, context=ctx)


def epoch_conflict(detail: str, *, entity_name: str) -> OpenDVError:
    """Build a REVISION_CONFLICT error tagged with mounted_epoch_superseded."""
    return OpenDVError(
        detail,
        error_code=ErrorCode.REVISION_CONFLICT,
        context={"reason": MOUNTED_EPOCH_SUPERSEDED, "entity_name": entity_name},
    )


@contextmanager
def open_writable_wave_context(
    project_service: ProjectService,
    project_id: str,
    wave_id: str | None,
) -> Iterator[tuple[ProjectView, str | None]]:
    """Acquire registry+project locks, resolve target wave, and reject SEALED waves."""
    with project_service.registry_and_project_lock(project_id):
        view = project_service.get_project_view(project_id)
        eff_wave_id = wave_id if wave_id is not None else view.open_wave_id
        if eff_wave_id is not None:
            wv = next((w for w in view.waves if w.wave_id == eff_wave_id), None)
            if wv is not None and wv.status == "SEALED":
                raise OpenDVError(
                    f"Wave '{eff_wave_id}' is SEALED.",
                    error_code=ErrorCode.WAVE_SEALED,
                    context={"wave_id": eff_wave_id},
                )
        yield view, eff_wave_id


def validate_contract_filename_stem(name: str, label: str) -> str:
    """Reject empty, traversal, reserved, or trailing-dot/space contract identifiers."""
    if (
        not name
        or name != name.strip()
        or name.endswith(".")
        or not _SAFE_NAME_RE.fullmatch(name)
        or ".." in name
        or name.lower() in WINDOWS_RESERVED_NAMES
        or name.split(".", 1)[0].lower() in WINDOWS_RESERVED_NAMES
    ):
        raise OpenDVError(
            f"Invalid {label} name '{name}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            context={"field": label},
        )
    return name


def allowed_registry_roots(workspace_root: Path | None = None) -> tuple[Path, ...]:
    """Resolve OPENDV_WORKSPACE_ROOTS entries or fall back to workspace_root / cwd."""
    env_val = os.environ.get("OPENDV_WORKSPACE_ROOTS", "").strip()
    if env_val:
        roots = tuple(Path(item.strip()) for item in env_val.split(os.pathsep) if item.strip())
        if roots:
            return roots
    return (workspace_root,) if workspace_root is not None else (Path.cwd(),)


def resolve_confined_path(
    raw_path: Path | str,
    *,
    workspace_root: Path | None = None,
    is_remote_request: bool = False,
    must_exist: bool = False,
    expect_dir: bool = False,
    label: str = "registry_path",
) -> tuple[Path, tuple[Path, ...]]:
    """Validate path containment, syntax, and symlink safety against OPENDV_WORKSPACE_ROOTS."""
    if is_remote_request:
        raise OpenDVError(
            f"Server filesystem {label} is forbidden on remote requests.",
            error_code=ErrorCode.LOOPBACK_ORIGIN_FORBIDDEN,
            context={"field": label},
        )
    raw = os.fspath(raw_path)
    stripped = validate_workspace_path_syntax(raw)
    if ".." in Path(stripped).parts:
        raise OpenDVError(
            f"Path traversal '..' rejected in {label} '{raw}'.",
            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
            context={"field": label},
        )
    roots = allowed_registry_roots(workspace_root)
    stop_roots = build_stop_roots(roots)
    cand_raw = anchor_workspace_path(stripped, workspace_root) if workspace_root else stripped
    cand = Path(cand_raw)
    if ".." in cand.parts:
        raise OpenDVError(
            f"Path traversal '..' rejected in {label} '{raw}'.",
            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
            context={"field": label},
        )
    cand_abs_str = os.path.normpath(_upper_win_drive(os.path.abspath(str(cand))))
    cand_real_norm = os.path.normcase(os.path.realpath(cand_abs_str))
    matched_pair: tuple[str, str] | None = None
    for raw_root in roots:
        raw_root_str = os.path.normpath(_upper_win_drive(os.path.abspath(str(raw_root))))
        res_root_str = os.path.normpath(_upper_win_drive(os.path.realpath(str(raw_root))))
        root_norm = os.path.normcase(res_root_str)
        try:
            if os.path.commonpath([cand_real_norm, root_norm]) == root_norm:
                matched_pair = (raw_root_str, res_root_str)
                break
        except ValueError:
            continue
    if matched_pair is None:
        raise OpenDVError(
            f"Path '{raw}' escapes allowed containment roots for {label}.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            context={"field": label},
        )
    raw_root_str, res_root_str = matched_pair
    raw_prefix = raw_root_str if raw_root_str.endswith(os.sep) else raw_root_str + os.sep
    res_prefix = res_root_str if res_root_str.endswith(os.sep) else res_root_str + os.sep
    cand_case = os.path.normcase(cand_abs_str)
    raw_root_case = os.path.normcase(raw_root_str)
    res_root_case = os.path.normcase(res_root_str)
    if cand_case in (raw_root_case, res_root_case):
        cand_checked = Path(res_root_str)
        resolved = validate_workspace_containment(
            cand_checked, allowed_roots=roots, is_remote_request=is_remote_request
        )
        resolved_str = os.path.normpath(_upper_win_drive(os.path.realpath(str(resolved))))
        if os.path.normcase(resolved_str) != res_root_case and not resolved_str.startswith(
            res_prefix
        ):
            raise OpenDVError(
                f"Path '{raw}' escapes allowed containment roots for {label}.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                context={"field": label},
            )
    else:
        if cand_case.startswith(os.path.normcase(raw_prefix)):
            active_prefix = raw_prefix
            cand_abs_str = os.path.normpath(raw_prefix + cand_abs_str[len(raw_prefix) :])
        elif cand_case.startswith(os.path.normcase(res_prefix)):
            active_prefix = res_prefix
            cand_abs_str = os.path.normpath(res_prefix + cand_abs_str[len(res_prefix) :])
        else:
            active_prefix = res_prefix
        if not cand_abs_str.startswith(active_prefix):
            raise OpenDVError(
                f"Path '{raw}' escapes allowed containment roots for {label}.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                context={"field": label},
            )
        # Check symlinks before realpath resolution so links escaping roots fail closed.
        reject_symlinks_on_path_and_ancestors(Path(cand_abs_str), stop_roots=stop_roots)
        resolved = validate_workspace_containment(
            Path(cand_abs_str), allowed_roots=roots, is_remote_request=is_remote_request
        )
        resolved_str = os.path.normpath(_upper_win_drive(os.path.realpath(str(resolved))))
        if os.path.normcase(resolved_str).startswith(os.path.normcase(res_prefix)):
            resolved_str = os.path.normpath(res_prefix + resolved_str[len(res_prefix) :])
        if not resolved_str.startswith(res_prefix):
            raise OpenDVError(
                f"Path '{raw}' escapes allowed containment roots for {label}.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                context={"field": label},
            )
        reject_symlinks_on_path_and_ancestors(Path(resolved_str), stop_roots=stop_roots)
    resolved = Path(resolved_str)
    if must_exist:
        if expect_dir and not resolved.is_dir():
            raise OpenDVError(
                f"Directory for {label} not found: '{raw}'.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
                context={"field": label},
            )
        if not expect_dir and not resolved.is_file():
            raise OpenDVError(
                f"File for {label} not found: '{raw}'.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
                context={"field": label},
            )
    return resolved, stop_roots


def compute_contract_sha256(payload: Mapping[str, Any]) -> str:
    """Compute RFC 8785 JCS SHA-256 over a contract mapping excluding contract_sha256."""
    filtered = {k: v for k, v in payload.items() if k != "contract_sha256"}
    return sha256_jcs(filtered)


def compute_registry_merkle_sha256(file_digests: Mapping[str, str]) -> str:
    """Compute dynamic directory Merkle digest from sorted relative contract paths."""
    return sha256_jcs(dict(sorted(file_digests.items())))


def write_canonical_jcs_file(
    target: Path,
    payload: Mapping[str, Any],
    *,
    stop_roots: Sequence[Path],
) -> str:
    """Atomically write exact RFC 8785 JCS bytes (Disk Byte == Digest Preimage) and return SHA."""
    target_str = os.path.normpath(_upper_win_drive(os.path.abspath(str(target))))
    matched_prefix: str | None = None
    for root in stop_roots:
        r_str = os.path.normpath(_upper_win_drive(os.path.abspath(str(root))))
        r_pref = r_str if r_str.endswith(os.sep) else r_str + os.sep
        if os.path.normcase(target_str).startswith(os.path.normcase(r_pref)):
            matched_prefix = r_pref
            target_str = os.path.normpath(r_pref + target_str[len(r_pref) :])
            break
    if matched_prefix is None or not target_str.startswith(matched_prefix):
        raise OpenDVError(
            f"Contract write target '{target}' escapes allowed containment roots.",
            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        )
    safe_target = Path(target_str)
    reject_symlinks_on_path_and_ancestors(safe_target.parent, stop_roots=stop_roots)
    safe_target.parent.mkdir(parents=True, exist_ok=True)
    reject_symlinks_on_path_and_ancestors(safe_target, stop_roots=stop_roots)
    try:
        raw_bytes = dumps_jcs_bytes(dict(payload))
    except CanonicalizationError as exc:
        raise conf_error(f"Contract payload is not JCS-canonicalizable: {exc}") from exc
    digest = hashlib.sha256(raw_bytes).hexdigest()
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=str(safe_target.parent), prefix=".tmp-conf-", suffix=".jcs", delete=False
        ) as tmp:
            tmp_path = tmp.name
            tmp.write(raw_bytes)
            tmp.flush()
            os.fsync(tmp.fileno())
        reject_symlinks_on_path_and_ancestors(safe_target, stop_roots=stop_roots)
        replace_with_retry(Path(tmp_path), safe_target)
        tmp_path = None
    finally:
        if tmp_path is not None:
            with suppress(OSError):
                os.unlink(tmp_path)
    return digest


def read_canonical_jcs_json(
    path: Path,
    *,
    stop_roots: Sequence[Path],
) -> tuple[dict[str, Any], str]:
    """Open file with O_NOFOLLOW, parse JCS JSON, and return (dict, sha256_jcs)."""
    path_str = os.path.normpath(_upper_win_drive(os.path.abspath(str(path))))
    matched_prefix: str | None = None
    for root in stop_roots:
        r_str = os.path.normpath(_upper_win_drive(os.path.abspath(str(root))))
        r_pref = r_str if r_str.endswith(os.sep) else r_str + os.sep
        if os.path.normcase(path_str).startswith(os.path.normcase(r_pref)):
            matched_prefix = r_pref
            path_str = os.path.normpath(r_pref + path_str[len(r_pref) :])
            break
    if matched_prefix is None or not path_str.startswith(matched_prefix):
        raise OpenDVError(
            f"Contract read target '{path}' escapes allowed containment roots.",
            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        )
    safe_path = Path(path_str)
    reject_symlinks_on_path_and_ancestors(safe_path, stop_roots=stop_roots)
    st = safe_path.lstat()
    if st.st_size > MAX_CONTRACT_FILE_BYTES:
        raise OpenDVError(
            f"Conformance contract '{safe_path.name}' exceeds "
            f"{MAX_CONTRACT_FILE_BYTES} byte limit.",
            error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
        )
    fd = safe_open_no_follow(safe_path, os.O_RDONLY, stop_roots=stop_roots)
    with os.fdopen(fd, "rb") as fh:
        raw = fh.read(MAX_CONTRACT_FILE_BYTES + 1)
    if len(raw) > MAX_CONTRACT_FILE_BYTES:
        raise OpenDVError(
            f"Conformance contract '{path.name}' exceeds {MAX_CONTRACT_FILE_BYTES} byte limit.",
            error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
        )
    try:
        parsed = loads_jcs(raw)
    except (CanonicalizationError, ValueError, UnicodeDecodeError) as exc:
        raise conf_error(f"Invalid JCS JSON in '{path.name}': {exc}", field=path.name) from exc
    if not isinstance(parsed, dict):
        raise conf_error(f"Contract '{path.name}' must be a JSON object.", field=path.name)
    try:
        canonical = dumps_jcs_bytes(parsed)
    except CanonicalizationError as exc:
        raise conf_error(
            f"Non-canonical contract JSON in '{path.name}': {exc}", field=path.name
        ) from exc
    if raw != canonical:
        raise conf_error(
            f"Non-canonical JCS bytes in '{path.name}' (Disk Byte != Digest Preimage).",
            field=path.name,
        )
    return parsed, hashlib.sha256(canonical).hexdigest()


__all__ = [
    "MAX_CONTRACT_FILE_BYTES",
    "allowed_registry_roots",
    "build_published_contract_from_ir",
    "compute_contract_sha256",
    "compute_registry_merkle_sha256",
    "conf_error",
    "epoch_conflict",
    "extract_published_contract_from_bundle",
    "open_writable_wave_context",
    "read_canonical_jcs_json",
    "read_git_commit_sha",
    "resolve_confined_path",
    "sign_logical_port",
    "validate_contract_filename_stem",
    "verify_published_contract_digest",
    "write_canonical_jcs_file",
]

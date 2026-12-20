"""Workspace-confined table manifest loading and selection filter helpers."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Final

from opendv.models._security_guards import (
    _upper_win_drive,
    build_stop_roots,
    reject_symlinks_on_path_and_ancestors,
    safe_open_no_follow,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.project import SecretPrecedence
from opendv.models.project_spi import ArtifactKind, ProjectChangeSet, SourceMutation
from opendv.models.sources import SourceKind, SourceProfile
from opendv.models.wire_dtos_discovery import SourceReattachReq
from opendv.project.core._leases import ensure_no_live_leases
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._glossary_store import (
    clear_catalog_descriptions,
    save_catalog_descriptions_unlocked,
)
from opendv.service._remediation import build_remediation
from opendv.service.os_platform import anchor_workspace_path, validate_workspace_containment
from opendv.service.secrets import KeyringSecretStore
from opendv.service.workflows._containment_projection import invalidate_project_containment_cache
from opendv.service.workflows._discovery_wave_ops import active_evolution_locks_for_project
from opendv.service.workflows._source_docs import attach_driver_remediation
from opendv.service.workflows._vault_proving import (
    ProvingSampleBatch,
    RuntimeProvingRowStore,
    delete_proving_sample_cache,
    profile_structured_with_proving,
    sync_proving_sample_cache,
)
from opendv.sources import (
    profile_source,
    validate_databricks_host,
    validate_databricks_options,
)

_MAX_MANIFEST_BYTES: Final[int] = 16 * 1024 * 1024


def _allowed_manifest_roots(workspace_root: Path) -> tuple[Path, ...]:
    env_val = os.environ.get("OPENDV_WORKSPACE_ROOTS", "").strip()
    if env_val:
        roots = tuple(Path(item.strip()) for item in env_val.split(os.pathsep) if item.strip())
        if roots:
            return roots
    return (workspace_root,)


def load_tables_manifest(manifest_path: str, workspace_root: Path) -> list[str]:
    """Load and validate a .txt or .json table manifest strictly within OPENDV_WORKSPACE_ROOTS."""
    raw = manifest_path.strip()
    if not raw:
        raise OpenDVError(
            "tables_manifest_path cannot be empty.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if ".." in Path(raw).parts:
        raise OpenDVError(
            f"Path traversal '..' rejected in tables_manifest_path '{manifest_path}'.",
            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        )
    roots = _allowed_manifest_roots(workspace_root)
    stop_roots = build_stop_roots(roots)
    cand = anchor_workspace_path(raw, workspace_root)
    cand_abs = os.path.normpath(_upper_win_drive(os.path.abspath(cand)))
    cand_real_n = os.path.normcase(os.path.realpath(cand_abs))
    matched_pref: str | None = None
    for root in roots:
        raw_rn = os.path.normpath(_upper_win_drive(os.path.abspath(str(root))))
        res_rn = os.path.normpath(_upper_win_drive(os.path.realpath(str(root))))
        res_rn_norm = os.path.normcase(res_rn)
        try:
            in_root = os.path.commonpath([cand_real_n, res_rn_norm]) == res_rn_norm
        except ValueError:
            continue
        if not in_root:
            continue
        for rn in (raw_rn, res_rn):
            rp = rn if rn.endswith(os.sep) else rn + os.sep
            if os.path.normcase(cand_abs).startswith(os.path.normcase(rp)):
                matched_pref = rp
                cand_abs = os.path.normpath(rp + cand_abs[len(rp) :])
                break
        if matched_pref is not None:
            break
    if matched_pref is None or not cand_abs.startswith(matched_pref):
        raise OpenDVError(
            f"Tables manifest path '{manifest_path}' escapes allowed workspace roots.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    reject_symlinks_on_path_and_ancestors(Path(cand_abs), stop_roots=stop_roots)
    resolved = validate_workspace_containment(cand_abs, allowed_roots=roots)
    reject_symlinks_on_path_and_ancestors(resolved, stop_roots=stop_roots)
    if not resolved.is_file():
        raise OpenDVError(
            f"Tables manifest file '{manifest_path}' not found.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    if resolved.stat().st_size > _MAX_MANIFEST_BYTES:
        raise OpenDVError(
            f"Tables manifest '{resolved.name}' exceeds 16 MiB limit.",
            error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
        )
    fd = safe_open_no_follow(resolved, os.O_RDONLY, stop_roots=build_stop_roots(roots))
    with os.fdopen(fd, "r", encoding="utf-8") as fh:
        content = fh.read()

    suffix = resolved.suffix.lower()
    if suffix == ".json":
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError as exc:
            raise OpenDVError(
                f"Invalid JSON tables manifest '{resolved.name}': {exc}",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            ) from exc
        if not isinstance(parsed, list) or not all(
            isinstance(item, str) and item.strip() for item in parsed
        ):
            raise OpenDVError(
                f"JSON tables manifest '{resolved.name}' must be a list of non-empty strings.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        return list(dict.fromkeys(item.strip() for item in parsed))

    if suffix == ".txt":
        return list(dict.fromkeys(line.strip() for line in content.splitlines() if line.strip()))

    raise OpenDVError(
        f"Unsupported tables manifest format '{resolved.suffix}'; expected .txt or .json.",
        error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
    )


def resolve_effective_selected_tables(
    selected_tables: Sequence[str] | None,
    tables_manifest_path: str | None,
    workspace_root: Path,
) -> list[str] | None:
    """Combine explicit selected_tables with an optional workspace-confined manifest file."""
    manifest_tables = (
        load_tables_manifest(tables_manifest_path, workspace_root)
        if tables_manifest_path is not None
        else None
    )
    if selected_tables is not None and manifest_tables is not None:
        return list(dict.fromkeys([*selected_tables, *manifest_tables]))
    if manifest_tables is not None:
        return manifest_tables
    return list(selected_tables) if selected_tables is not None else None


def persist_source_artifacts(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    source_id: str,
    proving_batch: ProvingSampleBatch | None,
    *,
    proving_row_store: RuntimeProvingRowStore | None = None,
) -> None:
    """Persist proving sample cache, catalog descriptions, and invalidate containment cache."""
    if proving_batch is not None:
        sync_proving_sample_cache(
            runtime_store, proving_batch, proving_row_store=proving_row_store
        )
        if proving_batch.catalog_description_bundle is not None:
            with project_service.project_lock(project_id):
                save_catalog_descriptions_unlocked(
                    project_service,
                    project_id,
                    source_id,
                    proving_batch.catalog_description_bundle,
                )
    invalidate_project_containment_cache(runtime_store, project_id)


def check_databricks_binding(
    uri_or_path: str,
    options: dict[str, str | int | bool],
    secret_refs: list[str],
    secret_store: KeyringSecretStore,
    *,
    project_precedence: SecretPrecedence | None = None,
) -> tuple[str, str]:
    """Validate Databricks connector options, host, and resolve required token secret."""
    if "host" in options and not isinstance(options["host"], str):
        raise OpenDVError(
            "Databricks connector option 'host' must be a string.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    try:
        validate_databricks_options(options, secret_refs, require_secret_ref=True)
    except OpenDVError as exc:
        if exc.error_code == ErrorCode.NEEDS_LOCAL_SECRET_BINDING and exc.remediation is None:
            raise OpenDVError(
                exc.detail,
                error_code=exc.error_code,
                remediation=build_remediation(
                    ErrorCode.NEEDS_LOCAL_SECRET_BINDING, missing_secrets=secret_refs
                ),
            ) from exc
        raise
    raw_opt_host = options.get("host")
    opt_host = raw_opt_host.strip() if isinstance(raw_opt_host, str) else ""
    uri_stripped = uri_or_path.strip()
    eff_host = opt_host or uri_stripped
    validate_databricks_host(eff_host, resolve_dns=True)
    if opt_host and uri_stripped and uri_stripped != opt_host:
        validate_databricks_host(uri_stripped, resolve_dns=True)
    missing: list[str] = []
    tokens: list[str] = []
    for ref in secret_refs:
        val = secret_store.get_secret(ref, project_precedence=project_precedence)
        if val is None:
            missing.append(ref)
        else:
            tokens.append(val)
    if missing:
        raise OpenDVError(
            f"Missing required local secret binding(s): {', '.join(missing)}",
            error_code=ErrorCode.NEEDS_LOCAL_SECRET_BINDING,
            remediation=build_remediation(
                ErrorCode.NEEDS_LOCAL_SECRET_BINDING, missing_secrets=missing
            ),
        )
    return eff_host, tokens[0]


def profile_with_remediation(
    source_id: str,
    kind: SourceKind,
    uri: str,
    *,
    options: dict[str, str | int | bool],
    secret_refs: list[str],
    selected_tables: list[str] | None = None,
    select_patterns: Sequence[str] = (),
    exclude_patterns: Sequence[str] = (),
    profile_timeout_seconds: int = 30,
    access_token: str | None = None,
) -> SourceProfile:
    """Profile structured source and enrich missing-driver errors with remediation."""
    try:
        return profile_source(
            source_id,
            kind,
            uri,
            options=options,
            secret_refs=secret_refs,
            selected_tables=selected_tables,
            select_patterns=select_patterns,
            exclude_patterns=exclude_patterns,
            profile_timeout_seconds=profile_timeout_seconds,
            access_token=access_token,
        )
    except OpenDVError as exc:
        raise attach_driver_remediation(exc) from exc


def resolve_reattach_selected_tables(
    req: SourceReattachReq,
    prior_selected: list[str] | None,
    workspace_root: Path,
) -> list[str] | None:
    """Resolve effective selected_tables on reattach, clearing sticky lists when requested."""
    if req.selected_tables is not None:
        if len(req.selected_tables) == 0 and req.tables_manifest_path is None:
            return None
        return resolve_effective_selected_tables(
            req.selected_tables, req.tables_manifest_path, workspace_root
        )
    if req.tables_manifest_path is not None:
        return resolve_effective_selected_tables(None, req.tables_manifest_path, workspace_root)
    if req.select_patterns:
        return None
    return prior_selected


def profile_reattach_local_or_bytes(
    *,
    secret_store: KeyringSecretStore,
    project_id: str,
    source_id: str,
    kind: SourceKind,
    local_path: Path | None,
    raw_bytes: bytes | None,
    fallback_filename: str,
    proving_limit: int,
    real_row: bool,
    options: dict[str, str | int | bool],
    secret_refs: list[str],
    selected_tables: list[str] | None,
    select_patterns: Sequence[str],
    exclude_patterns: Sequence[str],
    timeout_seconds: int,
    proving_row_store: RuntimeProvingRowStore | None,
    checkpoint_dir: Path | None,
) -> tuple[SourceProfile, ProvingSampleBatch]:
    """Profile a local file path or uploaded raw bytes during source reattach."""
    if local_path is not None:
        return profile_structured_with_proving(
            secret_store,
            project_id,
            source_id,
            kind,
            str(local_path),
            proving_sample_rows=proving_limit,
            real_row_proving=real_row,
            options=options,
            secret_refs=secret_refs,
            selected_tables=selected_tables,
            select_patterns=select_patterns,
            exclude_patterns=exclude_patterns,
            profile_timeout_seconds=timeout_seconds,
            proving_row_store=proving_row_store,
            checkpoint_dir=checkpoint_dir,
        )
    assert raw_bytes is not None
    raw_name = Path(fallback_filename).name
    safe_name = raw_name if raw_name not in ("", ".", "..") else f"{source_id}.{kind}"
    with tempfile.TemporaryDirectory() as tmpdir:
        base_dir = os.path.realpath(tmpdir)
        full_path = os.path.normpath(os.path.join(base_dir, safe_name))
        if not full_path.startswith(base_dir + os.sep):
            raise OpenDVError(
                f"Unsafe source filename '{fallback_filename}'.",
                error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
            )
        with open(full_path, "wb") as fh:
            fh.write(raw_bytes)
        return profile_structured_with_proving(
            secret_store,
            project_id,
            source_id,
            kind,
            full_path,
            proving_sample_rows=proving_limit,
            real_row_proving=real_row,
            options=options,
            secret_refs=secret_refs,
            selected_tables=selected_tables,
            select_patterns=select_patterns,
            exclude_patterns=exclude_patterns,
            profile_timeout_seconds=timeout_seconds,
            proving_row_store=proving_row_store,
            checkpoint_dir=checkpoint_dir,
        )


def detach_source_op(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    source_id: str,
    *,
    pre_lock_guard: Callable[[], None] | None = None,
) -> None:
    """Detach an uncommitted source unless its tables are locked by evolution_locks."""
    with project_service.project_lock(project_id):
        ensure_no_live_leases(runtime_store, project_id)
        if pre_lock_guard is not None:
            pre_lock_guard()
        view = project_service.get_project_view(project_id)
        if not any(s.source_id == source_id for s in view.sources):
            raise OpenDVError(
                f"Source '{source_id}' not found in project '{project_id}'.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        try:
            prof_env = project_service.get_artifact(
                project_id, kind=ArtifactKind.SOURCE_PROFILE, key=source_id, include_payload=True
            )
        except OpenDVError as exc:
            if exc.error_code != ErrorCode.RESOURCE_NOT_FOUND:
                raise
            prof_env = None
        if prof_env is not None and prof_env.payload is not None:
            profile = SourceProfile.model_validate(prof_env.payload)
            locks = active_evolution_locks_for_project(project_service, project_id)
            prefix = f"{source_id}:"
            known_ids = {t.table_id for t in profile.tables}
            locked = any(
                tid.startswith(prefix) or tid in known_ids
                for lk in locks
                for tid in lk.locked_source_columns
            )
            if locked:
                raise OpenDVError(
                    f"Cannot detach source '{source_id}': tables are committed in the Vault.",
                    error_code=ErrorCode.SOURCE_COMMITTED_IN_VAULT,
                )
        project_service.commit_changeset(
            ProjectChangeSet(
                project_id=project_id,
                required_lease_epoch=view.lease_fence_epoch,
                source_mutations=[SourceMutation(action="delete", source_id=source_id)],
            )
        )
    delete_proving_sample_cache(runtime_store, project_id, source_id)
    clear_catalog_descriptions(project_service, project_id, source_id)
    invalidate_project_containment_cache(runtime_store, project_id)


__all__ = [
    "check_databricks_binding",
    "detach_source_op",
    "load_tables_manifest",
    "persist_source_artifacts",
    "profile_reattach_local_or_bytes",
    "profile_with_remediation",
    "resolve_effective_selected_tables",
    "resolve_reattach_selected_tables",
]

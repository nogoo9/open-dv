"""Source path validation, table indexing/preview, and re-exported doc page helpers."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Literal, cast, get_args, overload

from opendv.models.document_ir import (
    DOC_SOURCE_KINDS as DOC_SOURCE_KINDS,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.project import EvolutionLockSpec, SecretPrecedence
from opendv.models.project_spi import ArtifactKind
from opendv.models.sources import (
    ConnectorConfigPayload,
    SourceKind,
    SourceProfile,
    TableIndexEntry,
    TablePreviewPage,
    TableProfile,
)
from opendv.models.wire_dtos_visibility import TableIndexPageResp
from opendv.project.core.service import ProjectService
from opendv.service._mcp_ports import list_all_project_artifacts, load_source_profiles_for_wave
from opendv.service._remediation import build_remediation
from opendv.service.os_platform import anchor_workspace_path, validate_workspace_containment
from opendv.service.secrets import KeyringSecretStore
from opendv.service.workflows._discovery_wave_ops import active_evolution_locks_for_project
from opendv.service.workflows._source_doc_pages import (
    approve_scan_pages as approve_scan_pages,
)
from opendv.service.workflows._source_doc_pages import (
    get_document_map as get_document_map,
)
from opendv.service.workflows._source_doc_pages import (
    get_document_pages as get_document_pages,
)
from opendv.service.workflows._source_doc_pages import (
    list_document_maps as list_document_maps,
)
from opendv.service.workflows._source_doc_pages import (
    load_doc_pages_and_ocr_receipts as load_doc_pages_and_ocr_receipts,
)
from opendv.service.workflows._source_doc_pages import (
    load_doc_pages_for_record as load_doc_pages_for_record,
)
from opendv.service.workflows._source_doc_pages import (
    resolve_doc_source_with_digest as resolve_doc_source_with_digest,
)
from opendv.service.workflows._source_doc_pages import (
    resolve_readable_source_path as resolve_readable_source_path,
)
from opendv.service.workflows._visibility_freshness import build_page_meta, validate_page_bounds
from opendv.sources import (
    build_table_index_entries,
    cluster_tables,
    profile_source,
    validate_databricks_host,
    validate_databricks_options,
)
from opendv.sources import (
    preview_table as run_table_preview,
)

VALID_SOURCE_KINDS: frozenset[str] = frozenset(get_args(SourceKind))


def as_doc_format(kind: str) -> Literal["pdf", "markdown", "docx", "domain_note"]:
    if kind == "pdf":
        return "pdf"
    if kind == "markdown":
        return "markdown"
    if kind == "docx":
        return "docx"
    if kind == "domain_note":
        return "domain_note"
    raise OpenDVError(
        f"Unsupported document kind '{kind}'.",
        error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
    )


def as_source_kind(kind: str) -> SourceKind:
    if kind in VALID_SOURCE_KINDS:
        return cast(SourceKind, kind)
    raise OpenDVError(
        f"Unsupported source kind '{kind}'.",
        error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
    )


def resolve_local_source_path(
    uri_or_path: str,
    workspace_root: Path,
    extra_roots: tuple[Path, ...] = (),
) -> Path:
    raw = uri_or_path.strip()
    if not raw:
        raise OpenDVError(
            "Source path cannot be empty.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    cand = anchor_workspace_path(uri_or_path, workspace_root)
    env_val = os.environ.get("OPENDV_WORKSPACE_ROOTS", "").strip()
    if env_val:
        env_roots = tuple(Path(item.strip()) for item in env_val.split(os.pathsep) if item.strip())
        roots = (*env_roots, *extra_roots)
    else:
        roots = (workspace_root, *extra_roots)
    return validate_workspace_containment(cand, allowed_roots=roots)


def active_evolution_locks(
    project_service: ProjectService,
    project_id: str,
) -> list[EvolutionLockSpec]:
    return active_evolution_locks_for_project(project_service, project_id)


def locked_columns_for_source(
    locks: list[EvolutionLockSpec],
    source_id: str,
    tables: list[TableProfile],
) -> dict[str, list[str]]:
    locked: dict[str, list[str]] = {}
    prefix = f"{source_id}:"
    known_ids = {t.table_id for t in tables}
    for lock in locks:
        for table_id, cols in lock.locked_source_columns.items():
            if table_id.startswith(prefix) or table_id in known_ids:
                existing = set(locked.get(table_id, []))
                existing.update(cols)
                locked[table_id] = sorted(existing)
    return locked


def _list_tables_index_paginated(
    project_service: ProjectService,
    project_id: str,
    *,
    q: str | None,
    source_id: str | None,
    limit: int | None,
    offset: int | None,
) -> TableIndexPageResp:
    eff_limit, eff_offset = validate_page_bounds(
        50 if limit is None else limit, 0 if offset is None else offset
    )
    prof_envs = list_all_project_artifacts(
        project_service,
        project_id,
        kind=ArtifactKind.SOURCE_PROFILE,
        is_active_only=True,
        include_payload=True,
    )
    locks = active_evolution_locks(project_service, project_id)
    locked_cols: dict[str, set[str]] = {}
    locked_wave: dict[str, int] = {}
    for lk in locks:
        for tid, cols in lk.locked_source_columns.items():
            locked_cols.setdefault(tid, set()).update(cols)
            if lk.wave_number > locked_wave.get(tid, 0):
                locked_wave[tid] = lk.wave_number

    q_clean = (q or "").strip().lower()
    raw_matches: list[dict[str, object]] = []
    source_counts: dict[str, int] = {}
    badge_counts: dict[str, int] = {}
    for env in prof_envs:
        payload = env.payload if isinstance(env.payload, dict) else None
        if payload is None:
            continue
        sid = str(payload.get("source_id") or env.key)
        for tbl in payload.get("tables") or ():
            if not isinstance(tbl, dict):
                continue
            tid = str(tbl.get("table_id") or "")
            tname = str(tbl.get("table_name") or tid)
            cid = str(tbl.get("cluster_id") or "cluster-0")
            cols = tbl.get("columns") or []
            col_names = {str(c.get("col_name") or "") for c in cols if isinstance(c, dict)}
            if tid in locked_cols:
                badge = "UNCHANGED" if col_names == locked_cols[tid] else "UPDATED"
            else:
                badge = "NEW"
            source_counts[sid] = source_counts.get(sid, 0) + 1
            badge_counts[badge] = badge_counts.get(badge, 0) + 1
            if source_id and sid != source_id:
                continue
            if (
                q_clean
                and q_clean not in tid.lower()
                and q_clean not in tname.lower()
                and q_clean not in cid.lower()
            ):
                continue
            tw = locked_wave.get(tid)
            pii_cnt = sum(1 for c in cols if isinstance(c, dict) and (c.get("pii_tags") or []))
            pks = [
                str(c.get("col_name") or "") for c in cols if isinstance(c, dict) and c.get("is_pk")
            ]
            fks = [
                str(c.get("fk_target_table") or "")
                for c in cols
                if isinstance(c, dict) and c.get("fk_target_table")
            ]
            raw_matches.append(
                {
                    "table_id": tid,
                    "source_id": sid,
                    "table_name": tname,
                    "cluster_id": cid,
                    "col_count": len(cols),
                    "pii_col_count": pii_cnt,
                    "pk_cols": pks,
                    "fk_refs": sorted(set(fks)),
                    "badge": badge,
                    "modeled_version": f"v{tw}" if tw is not None else None,
                }
            )
    page_meta, sliced_dicts = build_page_meta(
        raw_matches,
        limit=eff_limit,
        offset=eff_offset,
        facets={"source_id": source_counts, "badge": badge_counts},
    )
    return TableIndexPageResp(
        page=page_meta,
        items=[TableIndexEntry.model_validate(d) for d in sliced_dicts],
    )


@overload
def list_tables_index(
    project_service: ProjectService,
    project_id: str,
    *,
    wave_id: str | None = None,
) -> list[TableIndexEntry]: ...


@overload
def list_tables_index(
    project_service: ProjectService,
    project_id: str,
    *,
    wave_id: str | None = None,
    q: str | None = None,
    source_id: str | None = None,
    limit: int | None = None,
    offset: int | None = None,
) -> list[TableIndexEntry] | TableIndexPageResp: ...


def list_tables_index(
    project_service: ProjectService,
    project_id: str,
    *,
    wave_id: str | None = None,
    q: str | None = None,
    source_id: str | None = None,
    limit: int | None = None,
    offset: int | None = None,
) -> list[TableIndexEntry] | TableIndexPageResp:
    """Return MinHash-clustered table index entries or paginated Stage-1 projection."""
    if q is not None or source_id is not None or limit is not None or offset is not None:
        return _list_tables_index_paginated(
            project_service,
            project_id,
            q=q,
            source_id=source_id,
            limit=limit,
            offset=offset,
        )
    view, profiles = load_source_profiles_for_wave(project_service, project_id, wave_id=wave_id)
    all_tables: list[tuple[str, TableProfile]] = []
    for prof in profiles:
        for tbl in prof.tables:
            all_tables.append((prof.source_id, tbl))
    if not all_tables:
        return []
    if len(view.sources) == 1 and all(tbl.cluster_id for _sid, tbl in all_tables):
        cluster_map = {tbl.table_id: tbl.cluster_id or "cluster-0" for _sid, tbl in all_tables}
    else:
        cluster_map = cluster_tables([t for _sid, t in all_tables]).table_to_cluster
    locks = active_evolution_locks(project_service, project_id)
    locked_cols: dict[str, set[str]] = {}
    locked_wave_by_tbl: dict[str, int] = {}
    for lk in locks:
        for tid, cols in lk.locked_source_columns.items():
            locked_cols.setdefault(tid, set()).update(cols)
            if lk.wave_number > locked_wave_by_tbl.get(tid, 0):
                locked_wave_by_tbl[tid] = lk.wave_number
    badge_map: dict[str, Literal["NEW", "UPDATED", "UNCHANGED"]] = {}
    for _sid, tbl in all_tables:
        if tbl.table_id in locked_cols:
            cur_cols = {c.col_name for c in tbl.columns}
            badge_map[tbl.table_id] = (
                "UNCHANGED" if cur_cols == locked_cols[tbl.table_id] else "UPDATED"
            )
        else:
            badge_map[tbl.table_id] = "NEW"
    out: list[TableIndexEntry] = []
    for sid, tbl in all_tables:
        tbl_wave = locked_wave_by_tbl.get(tbl.table_id)
        modeled_ver = f"v{tbl_wave}" if tbl_wave is not None else None
        out.extend(
            build_table_index_entries(
                [tbl],
                sid,
                badge_map=badge_map,
                modeled_version=modeled_ver,
                precomputed_clusters=cluster_map,
            )
        )
    return out


def attach_driver_remediation(exc: OpenDVError) -> OpenDVError:
    """Attach DRIVER_MISSING remediation when absent without mutating other errors."""
    if exc.error_code == ErrorCode.DRIVER_MISSING and exc.remediation is None:
        return OpenDVError(
            exc.detail,
            error_code=exc.error_code,
            diagnostics=exc.diagnostics,
            defect_report=exc.defect_report,
            run_id=exc.run_id,
            remediation=build_remediation(ErrorCode.DRIVER_MISSING),
        )
    return exc


def _cached_table_preview(
    source_id: str,
    target_tbl: TableProfile,
    *,
    offset: int,
    limit: int,
) -> TablePreviewPage:
    cached_count = max((len(c.sample_values) for c in target_tbl.columns), default=0)
    cached_rows: list[list[str | None]] = [
        [c.sample_values[i] if i < len(c.sample_values) else None for c in target_tbl.columns]
        for i in range(cached_count)
    ]
    return TablePreviewPage(
        table_id=target_tbl.table_id,
        source_id=source_id,
        columns=[c.col_name for c in target_tbl.columns],
        rows=cached_rows[offset : offset + limit],
        total_rows=target_tbl.row_count_est,
    )


def preview_source_table(
    project_service: ProjectService,
    secret_store: KeyringSecretStore,
    workspace_root: Path,
    project_id: str,
    source_id: str,
    table_id: str,
    *,
    offset: int = 0,
    limit: int = 50,
    wave_id: str | None = None,
) -> TablePreviewPage:
    """Return masked table preview, with offline metadata-only fallback if binary absent."""
    if offset < 0 or limit < 1:
        raise OpenDVError(
            f"Invalid pagination parameters offset={offset}, limit={limit}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    view, profiles = load_source_profiles_for_wave(project_service, project_id, wave_id=wave_id)
    src = next((s for s in view.sources if s.source_id == source_id), None)
    profile = next((p for p in profiles if p.source_id == source_id), None)
    if src is None or profile is None:
        raise OpenDVError(
            f"Source '{source_id}' not found in project '{project_id}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    target_tbl = next(
        (t for t in profile.tables if t.table_id == table_id or t.table_name == table_id),
        None,
    )
    if target_tbl is None:
        raise OpenDVError(
            f"Table '{table_id}' not found in source '{source_id}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    kind = as_source_kind(src.kind)
    cfg = src.connector_config or ConnectorConfigPayload(adapter_id=kind, display_name=kind.upper())
    access_token: str | None = None
    if src.status == "NEEDS_LOCAL_SECRET_BINDING" or (kind == "databricks_uc" and cfg.secret_refs):
        proj_prec = view.settings_snapshot.secret_precedence
        missing: list[str] = []
        resolved_tokens: list[str] = []
        for ref in cfg.secret_refs:
            val = secret_store.get_secret(ref, project_precedence=proj_prec)
            if val is None:
                missing.append(ref)
            else:
                resolved_tokens.append(val)
        if missing:
            raise OpenDVError(
                f"Missing secret binding(s) for source '{source_id}': {', '.join(missing)}",
                error_code=ErrorCode.NEEDS_LOCAL_SECRET_BINDING,
                remediation=build_remediation(
                    ErrorCode.NEEDS_LOCAL_SECRET_BINDING,
                    missing_secrets=missing,
                ),
            )
        if resolved_tokens:
            access_token = resolved_tokens[0]
    if kind == "databricks_uc":
        try:
            return run_table_preview(
                source_id,
                kind,
                cfg.uri_or_path,
                target_tbl.table_name,
                options=cfg.options,
                secret_refs=cfg.secret_refs,
                offset=offset,
                limit=limit,
                profile_timeout_seconds=cfg.profile_timeout_seconds,
                access_token=access_token,
            )
        except OpenDVError as exc:
            raise attach_driver_remediation(exc) from exc
    if src.status == "METADATA_ONLY_BINARY_ABSENT":
        return _cached_table_preview(source_id, target_tbl, offset=offset, limit=limit)
    disk_path, raw_bytes, _sha = resolve_doc_source_with_digest(
        project_service,
        workspace_root,
        project_id,
        src,
        wave_id=wave_id,
    )
    if disk_path is not None:
        return run_table_preview(
            source_id,
            kind,
            str(disk_path),
            target_tbl.table_name,
            options=cfg.options,
            secret_refs=cfg.secret_refs,
            offset=offset,
            limit=limit,
            profile_timeout_seconds=cfg.profile_timeout_seconds,
        )
    if raw_bytes is not None:
        raw_name = Path(src.uri_or_filename).name
        safe_name = raw_name if raw_name not in ("", ".", "..") else f"{source_id}.{kind}"
        with tempfile.TemporaryDirectory() as tmpdir:
            base_dir = os.path.realpath(tmpdir)
            full_path = os.path.normpath(os.path.join(base_dir, safe_name))
            msg = f"Unsafe preview filename '{src.uri_or_filename}'."
            if not full_path.startswith(base_dir + os.sep):
                raise OpenDVError(msg, error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION)
            with open(full_path, "wb") as preview_fh:
                preview_fh.write(raw_bytes)
            return run_table_preview(
                source_id,
                kind,
                full_path,
                target_tbl.table_name,
                options=cfg.options,
                secret_refs=cfg.secret_refs,
                offset=offset,
                limit=limit,
                profile_timeout_seconds=cfg.profile_timeout_seconds,
            )
    return _cached_table_preview(source_id, target_tbl, offset=offset, limit=limit)


def preview_table_by_id(
    project_service: ProjectService,
    secret_store: KeyringSecretStore,
    workspace_root: Path,
    project_id: str,
    table_id: str,
    *,
    offset: int = 0,
    limit: int = 50,
    source_id: str | None = None,
    wave_id: str | None = None,
) -> TablePreviewPage:
    """Resolve source_id (when omitted) for table_id and return masked TablePreviewPage."""
    if offset < 0 or limit < 1:
        raise OpenDVError(
            f"Invalid pagination parameters offset={offset}, limit={limit}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    resolved_source_id = source_id
    if resolved_source_id is None:
        _, profiles = load_source_profiles_for_wave(project_service, project_id, wave_id=wave_id)
        name_match: str | None = None
        for profile in profiles:
            for tbl in profile.tables:
                if tbl.table_id == table_id:
                    resolved_source_id = profile.source_id
                    break
                if name_match is None and tbl.table_name == table_id:
                    name_match = profile.source_id
            if resolved_source_id is not None:
                break
        if resolved_source_id is None:
            resolved_source_id = name_match
    if resolved_source_id is None:
        raise OpenDVError(
            f"Table '{table_id}' not found in project '{project_id}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    return preview_source_table(
        project_service,
        secret_store,
        workspace_root,
        project_id,
        resolved_source_id,
        table_id,
        offset=offset,
        limit=limit,
        wave_id=wave_id,
    )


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
                    ErrorCode.NEEDS_LOCAL_SECRET_BINDING,
                    missing_secrets=secret_refs,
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
                ErrorCode.NEEDS_LOCAL_SECRET_BINDING,
                missing_secrets=missing,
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
            profile_timeout_seconds=profile_timeout_seconds,
            access_token=access_token,
        )
    except OpenDVError as exc:
        raise attach_driver_remediation(exc) from exc

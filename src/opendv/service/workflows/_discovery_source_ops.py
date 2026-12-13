"""Atomic source mutation commit and reattach operations over ProjectService."""

from __future__ import annotations

import hashlib
import os
import tempfile
import uuid
from collections.abc import Callable
from pathlib import Path

from opendv.models.document_ir import SourceBlob
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.project import RevisionMetadata
from opendv.models.project_spi import (
    ArtifactEnvelope,
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    ProjectView,
    SourceMutation,
)
from opendv.models.sources import (
    ConnectorConfigPayload,
    DocumentMap,
    SourceKind,
    SourceProfile,
    SourceStatus,
    SourceSummary,
    TableIndexEntry,
)
from opendv.models.wire_dtos_discovery import SourceReattachReq
from opendv.project.core._leases import ensure_no_live_leases
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service.parsing_svc import ParsingService
from opendv.service.secrets import KeyringSecretStore
from opendv.service.workflows._discovery_wave_ops import (
    active_evolution_locks_for_project,
    filter_superseded_pins,
    make_json_write_op,
    resolve_governed_write_wave,
)
from opendv.service.workflows._source_docs import (
    DOC_SOURCE_KINDS,
    as_source_kind,
    locked_columns_for_source,
    resolve_doc_source_with_digest,
    resolve_local_source_path,
)
from opendv.service.workflows._source_docs import (
    check_databricks_binding as _check_databricks_binding,
)
from opendv.service.workflows._vault_proving import (
    ProvingSampleBatch,
    profile_structured_with_proving,
    sync_proving_sample_cache,
)
from opendv.sources import build_table_index_entries

MAX_UPLOAD_BYTES: int = 250 * 1024 * 1024


def validate_uploaded_source_payload(filename: str, content: bytes) -> str:
    """Validate uploaded source size <= 250 MB and return safe leaf filename."""
    if len(content) > MAX_UPLOAD_BYTES:
        raise OpenDVError(
            f"Uploaded source '{filename}' exceeds 250 MB limit ({len(content)} bytes).",
            error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
        )
    safe_name = Path(filename).name
    if not safe_name or safe_name in {".", ".."}:
        raise OpenDVError(
            f"Invalid uploaded filename '{filename}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    return safe_name


def get_active_artifact_or_none(
    project_service: ProjectService,
    project_id: str,
    kind: ArtifactKind,
    key: str,
) -> ArtifactEnvelope | None:
    """Fetch active artifact envelope for (kind, key) or return None on 404."""
    try:
        return project_service.get_artifact(project_id, kind=kind, key=key, include_payload=True)
    except OpenDVError as exc:
        if exc.error_code == ErrorCode.RESOURCE_NOT_FOUND:
            return None
        raise


def require_source_summary(view: ProjectView, source_id: str) -> SourceSummary:
    """Return SourceSummary for source_id or raise 404 RESOURCE_NOT_FOUND."""
    src = next((s for s in view.sources if s.source_id == source_id), None)
    if src is None:
        raise OpenDVError(
            f"Source '{source_id}' not found in project '{view.project_id}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    return src


def _resolve_reattach_paths(
    local_path: Path,
    source_id: str,
    *,
    req_uri_or_filename: str | None,
    extra_root: Path,
    current_uploaded_relpath: str | None,
) -> tuple[str, str | None, str | None]:
    if req_uri_or_filename is not None and (
        local_path.parent.name.startswith("_reattach_")
        and local_path.resolve().is_relative_to(extra_root.resolve())
    ):
        att_rev_id = f"satt-{source_id}-{uuid.uuid4().hex[:8]}"
        return local_path.name, f"sources/{source_id}/{att_rev_id}/{local_path.name}", att_rev_id
    uploaded_relpath = current_uploaded_relpath
    if req_uri_or_filename is not None:
        uploaded_relpath = None
    return str(local_path), uploaded_relpath, None


def _build_local_attachment_op(
    *,
    source_id: str,
    local_path: Path,
    binary_sha256: str,
    wave_id: str,
    parent_rev_id: str | None,
    reason: str,
    revision_id: str | None = None,
) -> ArtifactWriteOp | None:
    if local_path.stat().st_size > MAX_UPLOAD_BYTES:
        return None
    return ArtifactWriteOp(
        revision_id=revision_id or f"satt-{source_id}-{uuid.uuid4().hex[:8]}",
        kind=ArtifactKind.SOURCE_ATTACHMENT,
        key=source_id,
        wave_id=wave_id,
        parent_rev_id=parent_rev_id,
        content_sha256=binary_sha256,
        staged_attachment_path=str(local_path),
        attachment_filename=local_path.name,
        metadata=RevisionMetadata(actor="human", reason=reason),
    )


def commit_source_mutation(
    project_service: ProjectService,
    *,
    project_id: str,
    source_id: str,
    kind: SourceKind,
    uri_or_filename: str,
    binary_sha256: str | None,
    cfg: ConnectorConfigPayload,
    status: SourceStatus,
    profile: SourceProfile,
    doc_map: DocumentMap | None,
    tables_index: list[TableIndexEntry],
    approved_scan_pages: list[int],
    req_wave_id: str | None,
    reason: str,
    prior_prof_rev: str | None = None,
    prior_dmap_rev: str | None = None,
    prior_att_rev: str | None = None,
    local_path: Path | None = None,
    upload_bytes: tuple[str, str, bytes] | None = None,
    att_rev_id: str | None = None,
    expected_revisions: dict[str, str | None] | None = None,
    runtime_store: RuntimeCoordinationStore | None = None,
    pre_commit_guard: Callable[[], None] | None = None,
) -> SourceSummary:
    """Commit atomic source upsert, profile/doc_map/attachment writes, and optional Wave N+1."""
    with project_service.project_lock(project_id):
        if runtime_store is not None:
            ensure_no_live_leases(runtime_store, project_id)
        if pre_commit_guard is not None:
            pre_commit_guard()
        view = project_service.get_project_view(project_id)
        target_wave_id, wave_muts, pins = resolve_governed_write_wave(
            project_service, view, requested_wave_id=req_wave_id, allow_auto_open=True
        )
        meta = RevisionMetadata(actor="human", reason=reason)
        writes: list[ArtifactWriteOp] = [
            make_json_write_op(
                revision_id=f"sprof-{source_id}-{uuid.uuid4().hex[:8]}",
                kind=ArtifactKind.SOURCE_PROFILE,
                key=source_id,
                wave_id=target_wave_id,
                parent_rev_id=prior_prof_rev,
                payload=profile,
                metadata=meta,
            )
        ]
        if doc_map is not None:
            stored_dm = doc_map.model_copy(update={"approved_scan_pages": []})
            writes.append(
                make_json_write_op(
                    revision_id=f"dmap-{source_id}-{uuid.uuid4().hex[:8]}",
                    kind=ArtifactKind.DOCUMENT_MAP,
                    key=source_id,
                    wave_id=target_wave_id,
                    parent_rev_id=prior_dmap_rev,
                    payload=stored_dm,
                    metadata=meta,
                )
            )
        if upload_bytes is not None:
            att_rev_id, att_name, content = upload_bytes
            assert binary_sha256 is not None
            writes.append(
                ArtifactWriteOp(
                    revision_id=att_rev_id,
                    kind=ArtifactKind.SOURCE_ATTACHMENT,
                    key=source_id,
                    wave_id=target_wave_id,
                    parent_rev_id=prior_att_rev,
                    content_sha256=binary_sha256,
                    attachment_bytes=content,
                    attachment_filename=att_name,
                    metadata=meta,
                )
            )
        elif local_path is not None and binary_sha256 is not None:
            att_op = _build_local_attachment_op(
                source_id=source_id,
                local_path=local_path,
                binary_sha256=binary_sha256,
                wave_id=target_wave_id,
                parent_rev_id=prior_att_rev,
                reason=reason,
                revision_id=att_rev_id,
            )
            if att_op is not None:
                writes.append(att_op)

        page_count = doc_map.page_count if doc_map is not None else 0
        table_count = max(profile.table_count, len(tables_index))
        project_service.commit_changeset(
            ProjectChangeSet(
                project_id=project_id,
                required_lease_epoch=view.lease_fence_epoch,
                expected_revisions=dict(expected_revisions or {}),
                wave_mutations=wave_muts,
                pin_revisions=filter_superseded_pins(pins, writes),
                source_mutations=[
                    SourceMutation(
                        action="upsert",
                        source_id=source_id,
                        kind=str(kind),
                        uri_or_filename=uri_or_filename,
                        binary_sha256=binary_sha256,
                        connector_config=cfg.model_dump(mode="json"),
                        status=status,
                        table_count=table_count,
                        page_count=page_count,
                        tables_index=[t.model_dump(mode="json") for t in tables_index],
                        approved_scan_pages=list(approved_scan_pages),
                    )
                ],
                artifact_writes=writes,
            )
        )
        updated = project_service.get_project_view(project_id)
        return next(s for s in updated.sources if s.source_id == source_id)


def reattach_source_op(
    *,
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    secret_store: KeyringSecretStore,
    parsing_service: ParsingService,
    workspace_root: Path,
    opendv_home: Path,
    project_id: str,
    source_id: str,
    req: SourceReattachReq,
    wave_id: str | None = None,
    pre_commit_guard: Callable[[], None] | None = None,
) -> SourceSummary:
    """Reattach/update a source, enforcing evolution_locks column compatibility."""
    req_wave_id = wave_id if wave_id is not None else getattr(req, "wave_id", None)
    view = project_service.get_project_view(project_id)
    resolve_governed_write_wave(
        project_service, view, requested_wave_id=req_wave_id, allow_auto_open=True
    )
    src = require_source_summary(view, source_id)
    kind = as_source_kind(src.kind)
    cfg = src.connector_config or ConnectorConfigPayload(adapter_id=kind, display_name=kind.upper())
    prof_env = get_active_artifact_or_none(
        project_service, project_id, ArtifactKind.SOURCE_PROFILE, source_id
    )
    prior_profile = (
        SourceProfile.model_validate(prof_env.payload)
        if prof_env is not None and prof_env.payload is not None
        else SourceProfile(source_id=source_id, schema_fingerprint="", table_count=0, tables=[])
    )
    dmap_env = get_active_artifact_or_none(
        project_service, project_id, ArtifactKind.DOCUMENT_MAP, source_id
    )
    att_env = get_active_artifact_or_none(
        project_service, project_id, ArtifactKind.SOURCE_ATTACHMENT, source_id
    )

    proving_limit = view.settings_snapshot.proving_sample_rows
    real_row = view.settings_snapshot.real_row_proving
    new_uri = req.uri_or_filename if req.uri_or_filename is not None else cfg.uri_or_path
    new_uploaded_relpath: str | None = cfg.uploaded_relpath
    new_opts = dict(req.options) if req.options is not None else dict(cfg.options)
    new_refs = req.secret_refs if req.secret_refs is not None else list(cfg.secret_refs)
    new_tables = req.selected_tables if req.selected_tables is not None else cfg.selected_tables
    binary_sha256: str | None = att_env.content_sha256 if att_env is not None else None
    doc_map: DocumentMap | None = (
        DocumentMap.model_validate(dmap_env.payload)
        if dmap_env is not None and dmap_env.payload is not None
        else None
    )
    tables_index: list[TableIndexEntry] = []
    proving_batch: ProvingSampleBatch | None = None
    local_path: Path | None = None
    raw_bytes: bytes | None = None
    staged_att_rev_id: str | None = None
    extra_root = opendv_home / "tmp"

    if kind == "databricks_uc":
        if req.uri_or_filename is not None:
            new_uploaded_relpath = None
            if req.options is None and "host" in new_opts:
                stripped_uri = new_uri.strip()
                if stripped_uri:
                    new_opts["host"] = stripped_uri
                else:
                    new_opts.pop("host", None)
        eff_host, access_token = _check_databricks_binding(
            new_uri,
            new_opts,
            new_refs,
            secret_store,
            project_precedence=view.settings_snapshot.secret_precedence,
        )
        new_uri = eff_host
        new_profile, proving_batch = profile_structured_with_proving(
            secret_store,
            project_id,
            source_id,
            kind,
            new_uri,
            proving_sample_rows=proving_limit,
            real_row_proving=real_row,
            options=new_opts,
            secret_refs=new_refs,
            selected_tables=new_tables,
            profile_timeout_seconds=cfg.profile_timeout_seconds,
            access_token=access_token,
        )
        tables_index = build_table_index_entries(
            new_profile.tables,
            source_id,
            containment_overlaps=new_profile.pk_containment_overlaps,
        )
    elif kind in DOC_SOURCE_KINDS:
        if req.uri_or_filename is None and cfg.uploaded_relpath:
            _, raw_bytes, att_sha = resolve_doc_source_with_digest(
                project_service, workspace_root, project_id, src
            )
            if raw_bytes is None:
                raise OpenDVError(
                    f"Document source '{source_id}' binary is absent.",
                    error_code=ErrorCode.SOURCE_BINARY_ABSENT,
                )
            binary_sha256 = att_sha or hashlib.sha256(raw_bytes).hexdigest()
            with SourceBlob.from_bytes(raw_bytes, filename_hint=src.uri_or_filename) as blob:
                doc_map, _ = parsing_service.build_document_map(
                    blob,
                    doc_id=source_id,
                    filename=Path(src.uri_or_filename).name,
                    approved_scan_pages=list(src.approved_scan_pages),
                )
        else:
            local_path = resolve_local_source_path(new_uri, workspace_root, (extra_root,))
            if not local_path.is_file():
                raise OpenDVError(
                    f"Document source '{new_uri}' does not exist.",
                    error_code=ErrorCode.SOURCE_BINARY_ABSENT,
                )
            blob = SourceBlob.from_path(local_path)
            binary_sha256 = blob.binary_sha256
            doc_map, _ = parsing_service.build_document_map(
                blob,
                doc_id=source_id,
                filename=local_path.name,
                approved_scan_pages=list(src.approved_scan_pages),
            )
            new_uri, new_uploaded_relpath, staged_att_rev_id = _resolve_reattach_paths(
                local_path,
                source_id,
                req_uri_or_filename=req.uri_or_filename,
                extra_root=extra_root,
                current_uploaded_relpath=new_uploaded_relpath,
            )
        new_profile = prior_profile
    else:
        if req.uri_or_filename is None and cfg.uploaded_relpath:
            local_path, raw_bytes, att_sha = resolve_doc_source_with_digest(
                project_service, workspace_root, project_id, src
            )
            if local_path is None and raw_bytes is None:
                raise OpenDVError(
                    f"Source file '{new_uri}' does not exist.",
                    error_code=ErrorCode.SOURCE_BINARY_ABSENT,
                )
            binary_sha256 = att_sha
        else:
            local_path = resolve_local_source_path(new_uri, workspace_root, (extra_root,))
            if not local_path.is_file():
                raise OpenDVError(
                    f"Source file '{new_uri}' does not exist.",
                    error_code=ErrorCode.SOURCE_BINARY_ABSENT,
                )
            binary_sha256 = SourceBlob.from_path(local_path).binary_sha256
            new_uri, new_uploaded_relpath, staged_att_rev_id = _resolve_reattach_paths(
                local_path,
                source_id,
                req_uri_or_filename=req.uri_or_filename,
                extra_root=extra_root,
                current_uploaded_relpath=new_uploaded_relpath,
            )

        if local_path is not None:
            new_profile, proving_batch = profile_structured_with_proving(
                secret_store,
                project_id,
                source_id,
                kind,
                str(local_path),
                proving_sample_rows=proving_limit,
                real_row_proving=real_row,
                options=new_opts,
                secret_refs=new_refs,
                selected_tables=new_tables,
                profile_timeout_seconds=cfg.profile_timeout_seconds,
            )
        else:
            assert raw_bytes is not None
            raw_name = Path(src.uri_or_filename).name
            safe_name = (
                raw_name if raw_name not in ("", ".", "..") else f"{source_id}.{kind}"
            )
            with tempfile.TemporaryDirectory() as tmpdir:
                base_dir = os.path.realpath(tmpdir)
                full_path = os.path.normpath(os.path.join(base_dir, safe_name))
                if not full_path.startswith(base_dir + os.sep):
                    raise OpenDVError(
                        f"Unsafe source filename '{src.uri_or_filename}'.",
                        error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
                    )
                with open(full_path, "wb") as fh:
                    fh.write(raw_bytes)
                new_profile, proving_batch = profile_structured_with_proving(
                    secret_store,
                    project_id,
                    source_id,
                    kind,
                    full_path,
                    proving_sample_rows=proving_limit,
                    real_row_proving=real_row,
                    options=new_opts,
                    secret_refs=new_refs,
                    selected_tables=new_tables,
                    profile_timeout_seconds=cfg.profile_timeout_seconds,
                )
        locks = active_evolution_locks_for_project(project_service, project_id)
        locked_cols = locked_columns_for_source(locks, source_id, prior_profile.tables)
        by_table_id = {t.table_id: {c.col_name for c in t.columns} for t in new_profile.tables}
        for table_id, req_cols in locked_cols.items():
            present_cols = by_table_id.get(table_id)
            if present_cols is None:
                raise OpenDVError(
                    f"Reattached source omits committed vault table '{table_id}'.",
                    error_code=ErrorCode.SOURCE_COMMITTED_IN_VAULT,
                )
            missing_cols = [col for col in req_cols if col not in present_cols]
            if missing_cols:
                raise OpenDVError(
                    f"Reattached table '{table_id}' omits locked columns: {missing_cols}",
                    error_code=ErrorCode.SOURCE_COMMITTED_IN_VAULT,
                )
        tables_index = build_table_index_entries(
            new_profile.tables,
            source_id,
            containment_overlaps=new_profile.pk_containment_overlaps,
        )

    updated_cfg = ConnectorConfigPayload(
        adapter_id=cfg.adapter_id,
        display_name=cfg.display_name,
        uri_or_path=new_uri,
        options=new_opts,
        secret_refs=new_refs,
        uploaded_relpath=new_uploaded_relpath,
        selected_tables=new_tables,
        profile_timeout_seconds=cfg.profile_timeout_seconds,
    )
    expected: dict[str, str | None] = {
        f"{ArtifactKind.SOURCE_PROFILE}:{source_id}": prof_env.revision_id if prof_env else None
    }
    if doc_map is not None:
        expected[f"{ArtifactKind.DOCUMENT_MAP}:{source_id}"] = (
            dmap_env.revision_id if dmap_env else None
        )
    write_local = (
        local_path
        if (
            local_path is not None
            and (
                att_env is None
                or att_env.content_sha256 != binary_sha256
                or req.uri_or_filename is not None
            )
        )
        else None
    )
    if write_local is not None:
        expected[f"{ArtifactKind.SOURCE_ATTACHMENT}:{source_id}"] = (
            att_env.revision_id if att_env else None
        )

    summary = commit_source_mutation(
        project_service,
        project_id=project_id,
        source_id=source_id,
        kind=kind,
        uri_or_filename=new_uri if req.uri_or_filename is not None else src.uri_or_filename,
        binary_sha256=binary_sha256,
        cfg=updated_cfg,
        status="READY_OFFLINE",
        profile=new_profile,
        doc_map=doc_map,
        tables_index=tables_index,
        approved_scan_pages=list(src.approved_scan_pages),
        req_wave_id=req_wave_id,
        reason=f"Reattach source {source_id}",
        prior_prof_rev=prof_env.revision_id if prof_env else None,
        prior_dmap_rev=dmap_env.revision_id if dmap_env else None,
        prior_att_rev=att_env.revision_id if att_env else None,
        local_path=write_local,
        att_rev_id=staged_att_rev_id,
        expected_revisions=expected,
        runtime_store=runtime_store,
        pre_commit_guard=pre_commit_guard,
    )
    if proving_batch is not None:
        sync_proving_sample_cache(runtime_store, proving_batch)
    return summary

"""Step 2-3 source connectors, uploads, profiling, reattach, and detach facade."""

from __future__ import annotations

import hashlib
import tempfile
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, overload

from opendv.models.document_ir import SourceBlob
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.project_spi import ArtifactKind, ProjectChangeSet, SourceMutation
from opendv.models.sources import (
    ConnectorAdapterSpec,
    ConnectorConfigPayload,
    DocumentMap,
    PageTextView,
    SourceKind,
    SourceProfile,
    SourceStatus,
    SourceSummary,
    TableIndexEntry,
    TablePreviewPage,
)
from opendv.models.wire_dtos_discovery import (
    ScanApprovalReq,
    SourceAttachReq,
    SourceInspectReq,
    SourceReattachReq,
)
from opendv.models.wire_dtos_visibility import TableIndexPageResp
from opendv.project.core._leases import ensure_no_live_leases
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._glossary_store import (
    clear_catalog_descriptions,
    save_catalog_descriptions_unlocked,
)
from opendv.service.parsing_svc import ParsingService
from opendv.service.secrets import KeyringSecretStore
from opendv.service.workflows._containment_projection import invalidate_project_containment_cache
from opendv.service.workflows._discovery_source_ops import (
    MAX_UPLOAD_BYTES as MAX_UPLOAD_BYTES,
)
from opendv.service.workflows._discovery_source_ops import (
    commit_source_mutation,
    get_active_artifact_or_none,
    reattach_source_op,
    require_source_summary,
    validate_uploaded_source_payload,
)
from opendv.service.workflows._discovery_wave_ops import (
    active_evolution_locks_for_project,
    resolve_governed_write_wave,
)
from opendv.service.workflows._source_docs import (
    DOC_SOURCE_KINDS,
    approve_scan_pages,
    as_source_kind,
    get_document_map,
    get_document_pages,
    list_document_maps,
    list_tables_index,
    locked_columns_for_source,
    preview_source_table,
    preview_table_by_id,
    resolve_local_source_path,
)
from opendv.service.workflows._source_docs import (
    check_databricks_binding as _check_databricks_binding,
)
from opendv.service.workflows._source_docs import (
    profile_with_remediation as _profile_with_remediation,
)
from opendv.service.workflows._vault_proving import (
    ProvingSampleBatch,
    delete_proving_sample_cache,
    profile_structured_with_proving,
    sync_proving_sample_cache,
)
from opendv.sources import (
    build_table_index_entries,
    get_source_adapter,
    infer_kind_from_filename,
    list_source_adapters,
)

if TYPE_CHECKING:
    from opendv.service.workflows._stage1_queue import Stage1JobManager


def list_adapters() -> list[ConnectorAdapterSpec]:
    """Return the catalog of supported structured source connector adapters."""
    return list_source_adapters()


class DiscoverySourcesHelper:
    """Service-layer source attachment, upload, reattach, detach, and doc/table access."""

    def __init__(
        self,
        project_service: ProjectService,
        runtime_store: RuntimeCoordinationStore,
        secret_store: KeyringSecretStore,
        workspace_root: Path,
        *,
        parsing_service: ParsingService | None = None,
        stage1_queue: Stage1JobManager | None = None,
    ) -> None:
        self._project = project_service
        self._runtime = runtime_store
        self._secrets = secret_store
        self._workspace_root = workspace_root
        self._opendv_home = project_service.opendv_home
        self._parsing = parsing_service or ParsingService(workspace_root=workspace_root)
        self._stage1_queue = stage1_queue

    def _assert_no_active_source_ocr(self, project_id: str, source_id: str) -> None:
        if self._stage1_queue is not None and self._stage1_queue.has_active_ocr_for_source(
            project_id, source_id
        ):
            raise OpenDVError(
                f"Cannot modify source '{source_id}' while local OCR is queued or running for it.",
                error_code=ErrorCode.PROJECT_JOB_ACTIVE,
                context={
                    "reason": "stage1_ocr_active",
                    "project_id": project_id,
                    "source_id": source_id,
                },
            )

    def _sources_extra_root(self, project_id: str) -> Path:
        _ = project_id
        return self._opendv_home / "tmp"

    def _resolve_sidecars(self, project_id: str, sidecar_paths: list[str]) -> list[Path]:
        out: list[Path] = []
        extra_root = self._sources_extra_root(project_id)
        for sp in sidecar_paths:
            resolved = resolve_local_source_path(sp, self._workspace_root, (extra_root,))
            if not resolved.is_file():
                raise OpenDVError(
                    f"Sidecar dictionary file '{sp}' not found.",
                    error_code=ErrorCode.RESOURCE_NOT_FOUND,
                )
            out.append(resolved)
        return out

    def _persist_source_artifacts(
        self,
        project_id: str,
        source_id: str,
        proving_batch: ProvingSampleBatch | None,
    ) -> None:
        if proving_batch is not None:
            sync_proving_sample_cache(self._runtime, proving_batch)
            if proving_batch.catalog_description_bundle is not None:
                with self._project.project_lock(project_id):
                    save_catalog_descriptions_unlocked(
                        self._project,
                        project_id,
                        source_id,
                        proving_batch.catalog_description_bundle,
                    )
        invalidate_project_containment_cache(self._runtime, project_id)

    def inspect_source(self, req: SourceInspectReq) -> SourceProfile:
        """Inspect a candidate source before project attachment."""
        kind = as_source_kind(req.kind)
        if kind in DOC_SOURCE_KINDS:
            raise OpenDVError(
                "Document sources must be attached or uploaded rather than inspected as tables.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        get_source_adapter(kind)
        access_token: str | None = None
        if kind == "databricks_uc":
            uri, access_token = _check_databricks_binding(
                req.uri_or_path, req.options, req.secret_refs, self._secrets
            )
        else:
            resolved = resolve_local_source_path(req.uri_or_path, self._workspace_root)
            uri = str(resolved)
        return _profile_with_remediation(
            f"inspect-{uuid.uuid4().hex[:8]}",
            kind,
            uri,
            options=req.options,
            secret_refs=req.secret_refs,
            access_token=access_token,
        )

    def attach_source(
        self,
        project_id: str,
        req: SourceAttachReq,
        *,
        wave_id: str | None = None,
    ) -> SourceSummary:
        """Attach an existing workspace file or remote connector to a project."""
        ensure_no_live_leases(self._runtime, project_id)
        req_wave_id = wave_id if wave_id is not None else getattr(req, "wave_id", None)
        view = self._project.get_project_view(project_id)
        resolve_governed_write_wave(
            self._project, view, requested_wave_id=req_wave_id, allow_auto_open=True
        )
        proving_limit = view.settings_snapshot.proving_sample_rows
        real_row = view.settings_snapshot.real_row_proving
        kind = as_source_kind(req.kind)
        source_id = f"src-{uuid.uuid4().hex[:10]}"
        status: SourceStatus = "READY_OFFLINE"
        binary_sha256: str | None = None
        doc_map: DocumentMap | None = None
        tables_index: list[TableIndexEntry] = []
        proving_batch: ProvingSampleBatch | None = None
        local_path: Path | None = None
        if kind in DOC_SOURCE_KINDS and req.sidecar_paths:
            raise OpenDVError(
                "sidecar_paths is only supported for structured data sources.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        resolved_sidecars = (
            self._resolve_sidecars(project_id, req.sidecar_paths) if req.sidecar_paths else []
        )

        if kind == "databricks_uc":
            adapter_spec = get_source_adapter(kind)
            uri_str, access_token = _check_databricks_binding(
                req.uri_or_filename,
                req.options,
                req.secret_refs,
                self._secrets,
                project_precedence=view.settings_snapshot.secret_precedence,
            )
            profile, proving_batch = profile_structured_with_proving(
                self._secrets,
                project_id,
                source_id,
                kind,
                uri_str,
                proving_sample_rows=proving_limit,
                real_row_proving=real_row,
                options=req.options,
                secret_refs=req.secret_refs,
                selected_tables=req.selected_tables,
                profile_timeout_seconds=req.profile_timeout_seconds,
                access_token=access_token,
                sidecar_paths=resolved_sidecars,
                include_catalog_comments=req.include_catalog_comments,
            )
            tables_index = build_table_index_entries(
                profile.tables,
                source_id,
                containment_overlaps=profile.pk_containment_overlaps,
            )
        elif kind in DOC_SOURCE_KINDS:
            local_path = resolve_local_source_path(
                req.uri_or_filename,
                self._workspace_root,
                (self._sources_extra_root(project_id),),
            )
            if not local_path.is_file():
                raise OpenDVError(
                    f"Document source '{req.uri_or_filename}' does not exist.",
                    error_code=ErrorCode.SOURCE_BINARY_ABSENT,
                )
            blob = SourceBlob.from_path(local_path)
            binary_sha256 = blob.binary_sha256
            doc_map, _ = self._parsing.build_document_map(
                blob, doc_id=source_id, filename=local_path.name
            )
            profile = SourceProfile(
                source_id=source_id, schema_fingerprint="", table_count=0, tables=[]
            )
            uri_str = str(local_path)
            adapter_spec = ConnectorAdapterSpec(
                adapter_id=kind, display_name=kind.upper(), fields=[]
            )
        else:
            adapter_spec = get_source_adapter(kind)
            local_path = resolve_local_source_path(
                req.uri_or_filename,
                self._workspace_root,
                (self._sources_extra_root(project_id),),
            )
            if not local_path.is_file():
                raise OpenDVError(
                    f"Source file '{req.uri_or_filename}' does not exist.",
                    error_code=ErrorCode.SOURCE_BINARY_ABSENT,
                )
            binary_sha256 = SourceBlob.from_path(local_path).binary_sha256
            uri_str = str(local_path)
            profile, proving_batch = profile_structured_with_proving(
                self._secrets,
                project_id,
                source_id,
                kind,
                uri_str,
                proving_sample_rows=proving_limit,
                real_row_proving=real_row,
                options=req.options,
                secret_refs=req.secret_refs,
                selected_tables=req.selected_tables,
                profile_timeout_seconds=req.profile_timeout_seconds,
                sidecar_paths=resolved_sidecars,
                include_catalog_comments=req.include_catalog_comments,
            )
            tables_index = build_table_index_entries(
                profile.tables,
                source_id,
                containment_overlaps=profile.pk_containment_overlaps,
            )

        cfg = ConnectorConfigPayload(
            adapter_id=adapter_spec.adapter_id,
            display_name=adapter_spec.display_name,
            uri_or_path=uri_str,
            options=dict(req.options),
            secret_refs=list(req.secret_refs),
            uploaded_relpath=None,
            selected_tables=req.selected_tables,
            profile_timeout_seconds=req.profile_timeout_seconds,
        )
        summary = commit_source_mutation(
            self._project,
            project_id=project_id,
            source_id=source_id,
            kind=kind,
            uri_or_filename=uri_str,
            binary_sha256=binary_sha256,
            cfg=cfg,
            status=status,
            profile=profile,
            doc_map=doc_map,
            tables_index=tables_index,
            approved_scan_pages=[],
            req_wave_id=req_wave_id,
            reason=f"Attach source {source_id}",
            local_path=local_path,
            runtime_store=self._runtime,
        )
        self._persist_source_artifacts(project_id, source_id, proving_batch)
        return summary

    def upload_source(
        self,
        project_id: str,
        *,
        filename: str,
        content: bytes,
        kind: str | None = None,
        wave_id: str | None = None,
        include_catalog_comments: bool = True,
    ) -> SourceSummary:
        """Persist an uploaded source binary (<= 250 MB), profile/map it, and register it."""
        ensure_no_live_leases(self._runtime, project_id)
        view = self._project.get_project_view(project_id)
        resolve_governed_write_wave(
            self._project, view, requested_wave_id=wave_id, allow_auto_open=True
        )
        proving_limit = view.settings_snapshot.proving_sample_rows
        real_row = view.settings_snapshot.real_row_proving
        safe_name = validate_uploaded_source_payload(filename, content)
        resolved_kind: SourceKind = (
            as_source_kind(kind)
            if kind is not None
            else as_source_kind(infer_kind_from_filename(safe_name))
        )
        source_id = f"src-{uuid.uuid4().hex[:10]}"
        att_rev_id = f"satt-{source_id}-{uuid.uuid4().hex[:8]}"
        binary_sha256 = hashlib.sha256(content).hexdigest()
        relpath = f"sources/{source_id}/{att_rev_id}/{safe_name}"

        doc_map: DocumentMap | None = None
        tables_index: list[TableIndexEntry] = []
        proving_batch: ProvingSampleBatch | None = None
        if resolved_kind in DOC_SOURCE_KINDS:
            with SourceBlob.from_bytes(content, filename_hint=safe_name) as blob:
                doc_map, _ = self._parsing.build_document_map(
                    blob, doc_id=source_id, filename=safe_name
                )
            profile = SourceProfile(
                source_id=source_id, schema_fingerprint="", table_count=0, tables=[]
            )
            adapter_id = str(resolved_kind)
            display_name = str(resolved_kind).upper()
        else:
            adapter_spec = get_source_adapter(resolved_kind)
            adapter_id = adapter_spec.adapter_id
            display_name = adapter_spec.display_name
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp_file = Path(tmpdir) / safe_name
                tmp_file.write_bytes(content)
                profile, proving_batch = profile_structured_with_proving(
                    self._secrets,
                    project_id,
                    source_id,
                    resolved_kind,
                    str(tmp_file),
                    proving_sample_rows=proving_limit,
                    real_row_proving=real_row,
                    include_catalog_comments=include_catalog_comments,
                )
            tables_index = build_table_index_entries(
                profile.tables,
                source_id,
                containment_overlaps=profile.pk_containment_overlaps,
            )

        cfg = ConnectorConfigPayload(
            adapter_id=adapter_id,
            display_name=display_name,
            uri_or_path=safe_name,
            uploaded_relpath=relpath,
        )
        summary = commit_source_mutation(
            self._project,
            project_id=project_id,
            source_id=source_id,
            kind=resolved_kind,
            uri_or_filename=safe_name,
            binary_sha256=binary_sha256,
            cfg=cfg,
            status="READY_OFFLINE",
            profile=profile,
            doc_map=doc_map,
            tables_index=tables_index,
            approved_scan_pages=[],
            req_wave_id=wave_id,
            reason=f"Upload source {source_id}",
            upload_bytes=(att_rev_id, safe_name, content),
            runtime_store=self._runtime,
        )
        self._persist_source_artifacts(project_id, source_id, proving_batch)
        return summary

    def list_sources(self, project_id: str) -> list[SourceSummary]:
        """List all attached sources for a project."""
        return list(self._project.get_project_view(project_id).sources)

    def reattach_source(
        self,
        project_id: str,
        source_id: str,
        req: SourceReattachReq,
        *,
        wave_id: str | None = None,
    ) -> SourceSummary:
        """Reattach/update a source, enforcing evolution_locks column compatibility."""
        if not source_id.strip():
            raise OpenDVError(
                "source_id must not be blank.", error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT
            )
        ensure_no_live_leases(self._runtime, project_id)
        self._assert_no_active_source_ocr(project_id, source_id)
        summary = reattach_source_op(
            project_service=self._project,
            runtime_store=self._runtime,
            secret_store=self._secrets,
            parsing_service=self._parsing,
            workspace_root=self._workspace_root,
            opendv_home=self._opendv_home,
            project_id=project_id,
            source_id=source_id,
            req=req,
            wave_id=wave_id,
            pre_commit_guard=lambda: self._assert_no_active_source_ocr(project_id, source_id),
        )
        invalidate_project_containment_cache(self._runtime, project_id)
        return summary

    def detach_source(self, project_id: str, source_id: str) -> None:
        """Detach a source unless pinned in a SEALED wave or locked by evolution_locks."""
        if not source_id.strip():
            raise OpenDVError(
                "source_id must not be blank.", error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT
            )
        ensure_no_live_leases(self._runtime, project_id)
        self._assert_no_active_source_ocr(project_id, source_id)
        with self._project.project_lock(project_id):
            ensure_no_live_leases(self._runtime, project_id)
            self._assert_no_active_source_ocr(project_id, source_id)
            view = self._project.get_project_view(project_id)
            require_source_summary(view, source_id)
            prof_env = get_active_artifact_or_none(
                self._project, project_id, ArtifactKind.SOURCE_PROFILE, source_id
            )
            if prof_env is not None and prof_env.payload is not None:
                profile = SourceProfile.model_validate(prof_env.payload)
                locks = active_evolution_locks_for_project(self._project, project_id)
                if locked_columns_for_source(locks, source_id, profile.tables):
                    raise OpenDVError(
                        f"Cannot detach source '{source_id}': tables are committed in the Vault.",
                        error_code=ErrorCode.SOURCE_COMMITTED_IN_VAULT,
                    )
            self._project.commit_changeset(
                ProjectChangeSet(
                    project_id=project_id,
                    required_lease_epoch=view.lease_fence_epoch,
                    source_mutations=[SourceMutation(action="delete", source_id=source_id)],
                )
            )
        delete_proving_sample_cache(self._runtime, project_id, source_id)
        clear_catalog_descriptions(self._project, project_id, source_id)
        invalidate_project_containment_cache(self._runtime, project_id)

    @overload
    def list_tables_index(
        self, project_id: str, *, wave_id: str | None = None
    ) -> list[TableIndexEntry]: ...

    @overload
    def list_tables_index(
        self,
        project_id: str,
        *,
        wave_id: str | None = None,
        q: str | None = None,
        source_id: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[TableIndexEntry] | TableIndexPageResp: ...

    def list_tables_index(
        self,
        project_id: str,
        *,
        wave_id: str | None = None,
        q: str | None = None,
        source_id: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[TableIndexEntry] | TableIndexPageResp:
        return list_tables_index(
            self._project,
            project_id,
            wave_id=wave_id,
            q=q,
            source_id=source_id,
            limit=limit,
            offset=offset,
        )

    def preview_table(
        self,
        project_id: str,
        source_id: str,
        table_id: str,
        *,
        offset: int = 0,
        limit: int = 50,
        wave_id: str | None = None,
    ) -> TablePreviewPage:
        return preview_source_table(
            self._project,
            self._secrets,
            self._workspace_root,
            project_id,
            source_id,
            table_id,
            offset=offset,
            limit=limit,
            wave_id=wave_id,
        )

    def preview_table_by_id(
        self,
        project_id: str,
        table_id: str,
        *,
        offset: int = 0,
        limit: int = 50,
        source_id: str | None = None,
        wave_id: str | None = None,
    ) -> TablePreviewPage:
        return preview_table_by_id(
            self._project,
            self._secrets,
            self._workspace_root,
            project_id,
            table_id,
            offset=offset,
            limit=limit,
            source_id=source_id,
            wave_id=wave_id,
        )

    def list_document_maps(
        self, project_id: str, *, wave_id: str | None = None
    ) -> list[DocumentMap]:
        return list_document_maps(self._project, project_id, wave_id=wave_id)

    def get_document_map(
        self, project_id: str, source_id: str, *, wave_id: str | None = None
    ) -> DocumentMap:
        return get_document_map(self._project, project_id, source_id, wave_id=wave_id)

    def get_document_pages(
        self,
        project_id: str,
        source_id: str,
        *,
        page_start: int = 1,
        page_end: int | None = None,
        wave_id: str | None = None,
        skip_unapproved: bool = False,
    ) -> list[PageTextView]:
        return get_document_pages(
            self._project,
            self._workspace_root,
            project_id,
            source_id,
            page_start=page_start,
            page_end=page_end,
            parsing_service=self._parsing,
            wave_id=wave_id,
            skip_unapproved=skip_unapproved,
        )

    def approve_scan_pages(
        self,
        project_id: str,
        source_id: str,
        req: ScanApprovalReq,
        *,
        wave_id: str | None = None,
    ) -> DocumentMap:
        return approve_scan_pages(
            self._project,
            project_id,
            source_id,
            req,
            wave_id=wave_id,
            runtime_store=self._runtime,
        )

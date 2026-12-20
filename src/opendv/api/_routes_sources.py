"""Group 3 API routes: Sources, uploads, reattach, and Evidence Navigator endpoints."""

from __future__ import annotations

import asyncio
from typing import Annotated

from fastapi import APIRouter, File, Form, Query, Request, Response, UploadFile

from opendv.models.project import ConceptMemorySpec
from opendv.models.sources import (
    ConnectorAdapterSpec,
    DocumentMap,
    PageTextView,
    SourceProfile,
    SourceSummary,
    TableIndexEntry,
    TablePreviewPage,
)
from opendv.models.wire_dtos_discovery import (
    ConceptMemoryUpdate,
    ScanApprovalReq,
    SourceAttachReq,
    SourceInspectReq,
)
from opendv.models.wire_dtos_visibility import TableIndexPageResp

from ._route_helpers import (
    dual_request_body_openapi,
    enforce_api_workspace_path,
    get_service,
    handle_source_reattach,
    read_upload_bounded,
)

router = APIRouter()

_PATCH_SOURCE_OPENAPI = dual_request_body_openapi(
    "SourceReattachReq",
    {"kind": {"type": "string"}, "wave_id": {"type": "string"}},
)


@router.get("/sources/adapters", response_model=list[ConnectorAdapterSpec])
def list_source_adapters(request: Request) -> list[ConnectorAdapterSpec]:
    return get_service(request).list_source_adapters()


@router.post("/sources/inspect", response_model=SourceProfile)
def inspect_source(request: Request, body: SourceInspectReq) -> SourceProfile:
    svc = get_service(request)
    updates: dict[str, object] = {}
    if body.kind != "databricks_uc":
        updates["uri_or_path"] = enforce_api_workspace_path(request, svc, body.uri_or_path)
    if body.tables_manifest_path is not None:
        enforce_api_workspace_path(request, svc, body.tables_manifest_path)
    effective = body.model_copy(update=updates) if updates else body
    return svc.inspect_source(effective)


@router.get("/projects/{project_id}/sources", response_model=list[SourceSummary])
def list_sources(request: Request, project_id: str) -> list[SourceSummary]:
    return get_service(request).list_sources(project_id)


@router.post("/projects/{project_id}/sources", response_model=SourceSummary)
def attach_source(
    request: Request, project_id: str, body: SourceAttachReq
) -> SourceSummary:
    svc = get_service(request)
    updates: dict[str, object] = {}
    if body.kind != "databricks_uc":
        updates["uri_or_filename"] = enforce_api_workspace_path(
            request, svc, body.uri_or_filename
        )
    if body.sidecar_paths:
        updates["sidecar_paths"] = [
            enforce_api_workspace_path(request, svc, sp) for sp in body.sidecar_paths
        ]
    if body.tables_manifest_path is not None:
        enforce_api_workspace_path(request, svc, body.tables_manifest_path)
    effective = body.model_copy(update=updates) if updates else body
    return svc.attach_source(project_id, effective)


@router.post("/projects/{project_id}/sources/upload", response_model=SourceSummary)
async def upload_source(
    request: Request,
    project_id: str,
    file: Annotated[UploadFile, File()],
    kind: Annotated[str | None, Form()] = None,
    wave_id: Annotated[str | None, Form()] = None,
    include_catalog_comments: Annotated[bool, Form()] = True,
) -> SourceSummary:
    content = await read_upload_bounded(file)
    eff_wave_id = wave_id
    if eff_wave_id is None:
        form = await request.form()
        if "wave_id" in form and isinstance(raw_wave := form.get("wave_id"), str):
            eff_wave_id = raw_wave
    svc = get_service(request)
    return await asyncio.to_thread(
        svc.upload_source,
        project_id,
        filename=file.filename or "upload",
        content=content,
        kind=kind,
        wave_id=eff_wave_id,
        include_catalog_comments=include_catalog_comments,
    )


@router.patch(
    "/projects/{project_id}/sources/{sid}",
    response_model=SourceSummary,
    openapi_extra=_PATCH_SOURCE_OPENAPI,
)
async def reattach_source(
    request: Request, project_id: str, sid: str
) -> SourceSummary:
    return await handle_source_reattach(request, get_service(request), project_id, sid)


@router.delete("/projects/{project_id}/sources/{sid}", status_code=204)
def detach_source(request: Request, project_id: str, sid: str) -> Response:
    get_service(request).detach_source(project_id, sid)
    return Response(status_code=204)


@router.get(
    "/projects/{project_id}/evidence/tables/index",
    response_model=list[TableIndexEntry] | TableIndexPageResp,
)
def list_tables_index(
    request: Request,
    project_id: str,
    q: str | None = Query(default=None),
    source_id: str | None = Query(default=None),
    limit: int | None = Query(default=None, ge=1, le=200),
    offset: int | None = Query(default=None, ge=0),
) -> list[TableIndexEntry] | TableIndexPageResp:
    return get_service(request).list_tables_index(
        project_id, q=q, source_id=source_id, limit=limit, offset=offset
    )


@router.get(
    "/projects/{project_id}/evidence/tables/{tid}",
    response_model=TablePreviewPage,
)
def preview_table_by_id(
    request: Request,
    project_id: str,
    tid: str,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=500),
    source_id: str | None = Query(default=None),
) -> TablePreviewPage:
    return get_service(request).preview_table_by_id(
        project_id, tid, offset=offset, limit=limit, source_id=source_id
    )


@router.get(
    "/projects/{project_id}/evidence/documents/map",
    response_model=list[DocumentMap],
)
def list_document_maps(request: Request, project_id: str) -> list[DocumentMap]:
    return get_service(request).list_document_maps(project_id)


@router.get(
    "/projects/{project_id}/evidence/documents/{did}/pages",
    response_model=list[PageTextView],
)
def get_document_pages(
    request: Request,
    project_id: str,
    did: str,
    page_start: int = Query(default=1, ge=1),
    page_end: int | None = Query(default=None, ge=1),
    skip_unapproved: bool = Query(default=False),
) -> list[PageTextView]:
    return get_service(request).get_document_pages(
        project_id,
        did,
        page_start=page_start,
        page_end=page_end,
        skip_unapproved=skip_unapproved,
    )


@router.post(
    "/projects/{project_id}/evidence/documents/{did}/approve-scan",
    response_model=DocumentMap,
)
def approve_scan_pages(
    request: Request, project_id: str, did: str, body: ScanApprovalReq
) -> DocumentMap:
    return get_service(request).approve_scan_pages(project_id, did, body)


@router.get(
    "/projects/{project_id}/evidence/concept-memory",
    response_model=list[ConceptMemorySpec],
)
def get_concept_memory(request: Request, project_id: str) -> list[ConceptMemorySpec]:
    return get_service(request).get_concept_memory(project_id)


@router.post(
    "/projects/{project_id}/evidence/concept-memory",
    response_model=ConceptMemorySpec,
)
def upsert_concept_memory(
    request: Request, project_id: str, body: ConceptMemoryUpdate
) -> ConceptMemorySpec:
    return get_service(request).upsert_concept_memory(project_id, body)


__all__ = ["router"]

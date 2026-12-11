"""Stage 1 async upload/OCR queue, project SSE stream, and harmonized catalog routes."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from typing import Annotated, Literal

from fastapi import APIRouter, File, Form, Header, Query, Request, Response, UploadFile
from fastapi.responses import StreamingResponse

from opendv.models.wire_dtos_ingestion import (
    CatalogPageResp,
    Stage1JobRecord,
    Stage1OcrEnqueueReq,
    Stage1QueueSnapshotResp,
)

from ._route_helpers import get_service, read_upload_bounded
from .sse import SseStreamAdapter

router = APIRouter()


@router.post(
    "/projects/{project_id}/stage1/upload",
    status_code=202,
    response_model=Stage1JobRecord,
)
async def enqueue_stage1_upload(
    request: Request,
    project_id: str,
    file: Annotated[UploadFile, File()],
    kind: Annotated[str | None, Form()] = None,
    wave_id: Annotated[str | None, Form()] = None,
    include_catalog_comments: Annotated[bool, Form()] = True,
) -> Stage1JobRecord:
    """Preflight and enqueue an uploaded source file into the Stage 1 worker queue."""
    content = await read_upload_bounded(file)
    eff_wave_id = wave_id
    if eff_wave_id is None:
        form = await request.form()
        if "wave_id" in form and isinstance(raw_wave := form.get("wave_id"), str):
            eff_wave_id = raw_wave
    svc = get_service(request)
    return await asyncio.to_thread(
        svc.enqueue_stage1_upload,
        project_id,
        filename=file.filename or "upload",
        content=content,
        kind=kind,
        wave_id=eff_wave_id,
        include_catalog_comments=include_catalog_comments,
    )


@router.post(
    "/projects/{project_id}/stage1/ocr",
    status_code=202,
    response_model=Stage1JobRecord,
)
def enqueue_stage1_ocr(
    request: Request,
    project_id: str,
    body: Stage1OcrEnqueueReq,
) -> Stage1JobRecord:
    """Approve scanned pages and enqueue local Tesseract OCR extraction."""
    return get_service(request).enqueue_stage1_ocr(project_id, body)


@router.get(
    "/projects/{project_id}/stage1/jobs",
    response_model=Stage1QueueSnapshotResp,
)
def get_stage1_jobs(request: Request, project_id: str) -> Stage1QueueSnapshotResp:
    """Return active and recent terminal Stage 1 queue jobs for project_id."""
    return get_service(request).get_stage1_jobs(project_id)


@router.get(
    "/projects/{project_id}/stage1/jobs/events",
    responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}},
)
async def stream_stage1_job_events(
    request: Request,
    project_id: str,
    since_seq: int | None = Query(default=None, ge=0),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
) -> StreamingResponse:
    """Stream real-time Stage 1 queue snapshots and job delta events via W3C SSE."""
    cursor: int | None = since_seq
    if last_event_id is not None:
        cursor = SseStreamAdapter.parse_cursor(last_event_id, since_seq or 0)
    svc = get_service(request)
    initial_events, queue, unsubscribe = svc.subscribe_stage1_events(
        project_id, last_event_id=cursor
    )

    async def _event_generator() -> AsyncIterator[str]:
        last_emit_ts = time.monotonic()
        try:
            for ev in initial_events:
                yield (
                    f"id: {ev.seq}\n"
                    f"event: {ev.event_type}\n"
                    f"data: {ev.model_dump_json()}\n\n"
                )
                last_emit_ts = time.monotonic()
            while True:
                if await request.is_disconnected():
                    return
                try:
                    ev = await asyncio.wait_for(queue.get(), timeout=0.25)
                except TimeoutError:
                    now = time.monotonic()
                    if now - last_emit_ts >= 15.0:
                        yield ": keepalive\n\n"
                        last_emit_ts = now
                    continue
                yield (
                    f"id: {ev.seq}\n"
                    f"event: {ev.event_type}\n"
                    f"data: {ev.model_dump_json()}\n\n"
                )
                last_emit_ts = time.monotonic()
        finally:
            unsubscribe()

    return StreamingResponse(
        _event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post(
    "/projects/{project_id}/stage1/jobs/{job_id}/retry",
    status_code=202,
    response_model=Stage1JobRecord,
)
def retry_stage1_job(
    request: Request, project_id: str, job_id: str
) -> Stage1JobRecord:
    """Retry a failed server-owned Stage 1 OCR job."""
    return get_service(request).retry_stage1_job(project_id, job_id)


@router.delete("/projects/{project_id}/stage1/jobs/{job_id}", status_code=204)
def delete_stage1_job(request: Request, project_id: str, job_id: str) -> Response:
    """Cancel an active Stage 1 job or dismiss a terminal job."""
    get_service(request).delete_stage1_job(project_id, job_id)
    return Response(status_code=204)


@router.get(
    "/projects/{project_id}/evidence/catalog",
    response_model=CatalogPageResp,
)
def list_evidence_catalog(
    request: Request,
    project_id: str,
    kind: Literal["all", "table", "document"] = Query(default="all"),
    needs_ocr: bool | None = Query(default=None),
    source_id: str | None = Query(default=None),
    q: str | None = Query(default=None),
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> CatalogPageResp:
    """Return server-paginated harmonized table and document rows for project_id."""
    return get_service(request).list_evidence_catalog(
        project_id,
        kind=kind,
        needs_ocr=needs_ocr,
        source_id=source_id,
        q=q,
        limit=limit,
        offset=offset,
    )


__all__ = ["router"]

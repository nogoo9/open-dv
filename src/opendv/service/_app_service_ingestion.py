"""OpenDVService mixin exposing Stage 1 async upload/OCR queue, SSE, and evidence catalog."""

from __future__ import annotations

import asyncio
import hashlib
import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from opendv.models.document_ir import DOC_SOURCE_KINDS
from opendv.models.wire_dtos_ingestion import (
    CatalogPageResp,
    Stage1JobEvent,
    Stage1JobRecord,
    Stage1OcrEnqueueReq,
    Stage1QueueSnapshotResp,
)
from opendv.project.core._leases import ensure_no_live_leases
from opendv.service.workflows._discovery_source_ops import validate_uploaded_source_payload
from opendv.service.workflows._stage1_catalog import list_evidence_catalog
from opendv.service.workflows._stage1_ocr_worker import (
    enqueue_ocr_for_source,
    enqueue_open_wave_ocr,
)

if TYPE_CHECKING:
    from opendv.project.core.service import ProjectService
    from opendv.project.spi import RuntimeCoordinationStore
    from opendv.service.parsing_svc import ParsingService
    from opendv.service.workflows._stage1_queue import Stage1JobManager
    from opendv.service.workflows.discovery_svc import DiscoveryService


class _AppServiceIngestionMixin:
    """Layer-4 Stage 1 queue, local OCR, and harmonized catalog methods on OpenDVService."""

    project_service: ProjectService
    runtime_store: RuntimeCoordinationStore
    parsing: ParsingService
    discovery: DiscoveryService
    workspace_root: Path
    stage1_queue: Stage1JobManager

    def _on_auto_approve_ocr_enabled(self, project_id: str) -> None:
        enqueue_open_wave_ocr(
            stage1_queue=self.stage1_queue,
            project_service=self.project_service,
            runtime_store=self.runtime_store,
            parsing_service=self.parsing,
            workspace_root=self.workspace_root,
            project_id=project_id,
        )

    def enqueue_stage1_upload(
        self,
        project_id: str,
        *,
        filename: str,
        content: bytes,
        kind: str | None = None,
        wave_id: str | None = None,
        include_catalog_comments: bool = True,
    ) -> Stage1JobRecord:
        """Preflight lease & size, then enqueue async Stage 1 upload ingestion."""
        ensure_no_live_leases(self.runtime_store, project_id)
        safe_name = validate_uploaded_source_payload(filename, content)

        def _work(
            cancel_event: threading.Event,
            progress_cb: Callable[..., None],
        ) -> None:
            if cancel_event.is_set():
                return
            progress_cb(progress_current=0, progress_total=1, progress_phase="profiling")
            summary = self.discovery.upload_source(
                project_id,
                filename=safe_name,
                content=content,
                kind=kind,
                wave_id=wave_id,
                include_catalog_comments=include_catalog_comments,
            )
            progress_cb(
                progress_current=1,
                progress_total=1,
                progress_phase="committing",
                source_id=summary.source_id,
                source_binary_sha256=hashlib.sha256(content).hexdigest(),
            )
            view = self.project_service.get_project_view(project_id)
            if (
                view.open_wave_id is not None
                and view.settings_snapshot.auto_approve_ocr
                and summary.kind in DOC_SOURCE_KINDS
            ):
                enqueue_open_wave_ocr(
                    stage1_queue=self.stage1_queue,
                    project_service=self.project_service,
                    runtime_store=self.runtime_store,
                    parsing_service=self.parsing,
                    workspace_root=self.workspace_root,
                    project_id=project_id,
                    only_source_id=summary.source_id,
                )

        return self.stage1_queue.enqueue(
            project_id,
            "upload_ingest",
            safe_name,
            _work,
            progress_total=1,
        )

    def enqueue_stage1_ocr(
        self,
        project_id: str,
        req: Stage1OcrEnqueueReq,
    ) -> Stage1JobRecord:
        """Atomically approve requested scanned pages and enqueue local Tesseract OCR."""
        return enqueue_ocr_for_source(
            stage1_queue=self.stage1_queue,
            project_service=self.project_service,
            runtime_store=self.runtime_store,
            parsing_service=self.parsing,
            workspace_root=self.workspace_root,
            project_id=project_id,
            req=req,
            allow_auto_open=True,
        )

    def get_stage1_jobs(self, project_id: str) -> Stage1QueueSnapshotResp:
        """Return active and recent terminal Stage 1 jobs for project_id."""
        self.project_service.get_project_view(project_id)
        return self.stage1_queue.get_snapshot(project_id)

    def subscribe_stage1_events(
        self,
        project_id: str,
        *,
        last_event_id: int | None = None,
    ) -> tuple[list[Stage1JobEvent], asyncio.Queue[Stage1JobEvent], Callable[[], None]]:
        """Subscribe to project-scoped Stage 1 SSE events."""
        self.project_service.get_project_view(project_id)
        return self.stage1_queue.subscribe(project_id, last_event_id=last_event_id)

    def retry_stage1_job(self, project_id: str, job_id: str) -> Stage1JobRecord:
        """Retry a failed server-owned ocr_local job from durable project artifacts."""
        self.project_service.get_project_view(project_id)
        ensure_no_live_leases(self.runtime_store, project_id)
        return self.stage1_queue.retry_job(project_id, job_id)

    def delete_stage1_job(self, project_id: str, job_id: str) -> None:
        """Cancel a QUEUED/RUNNING job or dismiss a terminal job."""
        self.project_service.get_project_view(project_id)
        self.stage1_queue.cancel_or_dismiss(project_id, job_id)

    def list_evidence_catalog(
        self,
        project_id: str,
        *,
        kind: str = "all",
        needs_ocr: bool | None = None,
        source_id: str | None = None,
        q: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> CatalogPageResp:
        """Return server-paginated harmonized table and document rows for project_id."""
        return list_evidence_catalog(
            self.project_service,
            self.workspace_root,
            project_id,
            stage1_queue=self.stage1_queue,
            kind=kind,
            needs_ocr=needs_ocr,
            source_id=source_id,
            q=q,
            limit=limit,
            offset=offset,
        )

    async def shutdown_stage1_jobs(self, *, timeout_s: float = 5.0) -> None:
        """Gracefully cancel and drain Stage 1 worker threads during API shutdown."""
        await self.stage1_queue.shutdown(timeout_s=timeout_s)

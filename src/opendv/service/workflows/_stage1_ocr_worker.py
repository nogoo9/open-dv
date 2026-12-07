"""Layer-4 local Tesseract OCR worker and retroactive OPEN-wave approval fan-out."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path

from opendv.models.document_ir import (
    DOC_SOURCE_KINDS,
    ParseOptions,
    SourceBlob,
    compute_canonical_text_sha256,
    normalize_page_text,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import OcrPageReceipt
from opendv.models.json_hasher import sha256_jcs
from opendv.models.project import RevisionMetadata
from opendv.models.project_spi import ArtifactKind, ArtifactWriteOp, ProjectChangeSet
from opendv.models.sources import DocumentMap
from opendv.models.wire_dtos_discovery import ScanApprovalReq
from opendv.models.wire_dtos_ingestion import Stage1JobRecord, Stage1OcrEnqueueReq
from opendv.parsing.redaction import (
    ensure_ocr_driver_available,
    is_ocr_driver_available,
    mask_page_text_with_aba_tokens,
    run_pytesseract_ocr,
)
from opendv.project.core._leases import ensure_no_live_leases
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service.parsing_svc import ParsingService
from opendv.service.workflows._discovery_wave_ops import (
    expected_attachment_sha256,
    load_doc_map_for_source,
    load_matched_ocr_receipts,
    resolve_wave_record,
)
from opendv.service.workflows._ocr_hydration import select_latest_ocr_receipts
from opendv.service.workflows._source_doc_pages import (
    approve_scan_pages,
    resolve_doc_source_with_digest,
)
from opendv.service.workflows._stage1_queue import Stage1JobCancelledError, Stage1JobManager

__all__ = [
    "enqueue_ocr_for_source",
    "enqueue_open_wave_ocr",
    "run_local_ocr_job",
]


def _resolve_target_pages(
    project_service: ProjectService,
    workspace_root: Path,
    project_id: str,
    source_id: str,
    *,
    requested_pages: Sequence[int] | None = None,
    wave_id: str | None = None,
) -> tuple[DocumentMap, str | None, str, Path | None, bytes | None, list[int]]:
    view = project_service.get_project_view(project_id)
    src = next((s for s in view.sources if s.source_id == source_id), None)
    if src is None:
        raise OpenDVError(
            f"Source '{source_id}' not found in project '{project_id}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    if src.kind not in DOC_SOURCE_KINDS:
        raise OpenDVError(
            f"Source '{source_id}' (kind='{src.kind}') does not support local OCR.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if src.status == "METADATA_ONLY_BINARY_ABSENT":
        raise OpenDVError(
            f"Document binary for source '{source_id}' is absent (metadata-only import).",
            error_code=ErrorCode.SOURCE_BINARY_ABSENT,
        )
    dmap, dmap_rev_id = load_doc_map_for_source(project_service, view, src, wave_id=wave_id)
    disk_path, raw_bytes, binary_sha256 = resolve_doc_source_with_digest(
        project_service,
        workspace_root,
        project_id,
        src,
        wave_id=wave_id,
    )
    if (disk_path is None or not disk_path.is_file()) and raw_bytes is None:
        raise OpenDVError(
            f"Document binary for source '{source_id}' cannot be located on disk.",
            error_code=ErrorCode.SOURCE_BINARY_ABSENT,
        )
    eff_sha = binary_sha256 or expected_attachment_sha256(project_service, view, source_id) or ""
    scanned_set = {p.page_number for p in dmap.pages if p.is_scanned_or_low_density}
    if requested_pages is not None:
        for p in requested_pages:
            if p < 1 or p > dmap.page_count:
                raise OpenDVError(
                    f"Page number {p} exceeds bounds (1..{dmap.page_count}) for '{source_id}'.",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                )
        candidate_pages = sorted(set(requested_pages))
    else:
        candidate_pages = sorted(scanned_set)

    matched = load_matched_ocr_receipts(
        project_service,
        project_id,
        source_id=source_id,
        dmap=dmap,
        dmap_rev_id=dmap_rev_id,
        expected_binary_sha256=eff_sha or None,
        wave_id=wave_id,
    )
    completed_pages = set(select_latest_ocr_receipts(matched))
    remaining_pages = [p for p in candidate_pages if p not in completed_pages]
    return dmap, dmap_rev_id, eff_sha, disk_path, raw_bytes, remaining_pages


def run_local_ocr_job(
    *,
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    parsing_service: ParsingService,
    workspace_root: Path,
    project_id: str,
    source_id: str,
    requested_pages: Sequence[int] | None,
    wave_id: str | None,
    cancel_event: threading.Event,
    progress_cb: Callable[..., None],
) -> None:
    """Execute off-loop per-page Tesseract OCR and commit append-only OcrPageReceipts."""
    ensure_ocr_driver_available()
    dmap, dmap_rev_id, binary_sha256, disk_path, raw_bytes, remaining = _resolve_target_pages(
        project_service,
        workspace_root,
        project_id,
        source_id,
        requested_pages=requested_pages,
        wave_id=wave_id,
    )
    if not remaining:
        progress_cb(progress_current=0, progress_total=0, progress_phase="completed")
        return

    progress_cb(
        progress_current=0,
        progress_total=len(remaining),
        progress_phase="rendering",
        source_id=source_id,
        source_binary_sha256=binary_sha256 or None,
    )
    blob_ctx = (
        SourceBlob.from_path(disk_path)
        if disk_path is not None
        else SourceBlob.from_bytes(raw_bytes or b"", filename_hint=dmap.filename)
    )
    with blob_ctx as blob:
        eff_sha = binary_sha256 or blob.binary_sha256
        for idx, page_num in enumerate(remaining, start=1):
            if cancel_event.is_set():
                raise Stage1JobCancelledError()
            progress_cb(progress_phase="rendering")
            png_bytes, _render = parsing_service.render_document_page(
                blob,
                page_num,
                approve_scan=True,
                sink_class="LOCAL_HUMAN_IO",
                redaction="off",
                options=ParseOptions(dpi=150),
            )
            if cancel_event.is_set():
                raise Stage1JobCancelledError()
            progress_cb(progress_phase="ocr")
            boxes, raw_text = run_pytesseract_ocr(png_bytes)
            masked_ocr = (
                mask_page_text_with_aba_tokens(normalize_page_text(raw_text))
                if boxes
                else ""
            )
            receipt_id = f"ocrr-{uuid.uuid4().hex[:12]}"
            receipt = OcrPageReceipt(
                receipt_id=receipt_id,
                doc_id=dmap.doc_id,
                page_number=page_num,
                ocr_text_masked=masked_ocr,
                content_sha256=compute_canonical_text_sha256(masked_ocr),
                ocr_box_count=len(boxes),
                source_binary_sha256=eff_sha,
                document_map_rev_id=dmap_rev_id,
            )
            payload = receipt.model_dump(mode="json")
            if cancel_event.is_set():
                raise Stage1JobCancelledError()
            progress_cb(progress_phase="committing")
            with project_service.project_lock(project_id):
                ensure_no_live_leases(runtime_store, project_id)
                cur_view = project_service.get_project_view(project_id)
                target_wave = resolve_wave_record(cur_view, wave_id or cur_view.open_wave_id)
                if target_wave is not None and target_wave.status == "SEALED":
                    raise OpenDVError(
                        f"Wave '{target_wave.wave_id}' is SEALED; cannot commit OCR receipt.",
                        error_code=ErrorCode.WAVE_SEALED,
                    )
                project_service.commit_changeset(
                    ProjectChangeSet(
                        project_id=project_id,
                        required_lease_epoch=cur_view.lease_fence_epoch,
                        artifact_writes=[
                            ArtifactWriteOp(
                                revision_id=receipt_id,
                                kind=ArtifactKind.OCR_RECEIPT,
                                key=source_id,
                                wave_id=target_wave.wave_id
                                if target_wave is not None
                                else cur_view.open_wave_id,
                                content_sha256=sha256_jcs(payload),
                                payload=payload,
                                metadata=RevisionMetadata(
                                    actor="human",
                                    reason=f"Local OCR page {page_num} for '{source_id}'",
                                ),
                                deactivate_prior_active=False,
                            )
                        ],
                    )
                )
            progress_cb(progress_current=idx, progress_total=len(remaining), progress_phase="ocr")


def enqueue_ocr_for_source(
    *,
    stage1_queue: Stage1JobManager,
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    parsing_service: ParsingService,
    workspace_root: Path,
    project_id: str,
    req: Stage1OcrEnqueueReq,
    allow_auto_open: bool = True,
    audit_details_extra: dict[str, str | int | float | bool | None] | None = None,
) -> Stage1JobRecord:
    """Validate OCR capability & lease, commit scan consent, and enqueue deduplicated ocr_local."""
    ensure_ocr_driver_available()
    ensure_no_live_leases(runtime_store, project_id)
    dmap, _dmap_rev_id, eff_sha, _path, _bytes, remaining = _resolve_target_pages(
        project_service,
        workspace_root,
        project_id,
        req.source_id,
        requested_pages=req.page_numbers,
        wave_id=req.wave_id,
    )
    if not remaining:
        raise OpenDVError(
            f"All target scanned pages for '{req.source_id}' already have persisted OCR receipts.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )

    approved = set(dmap.approved_scan_pages)
    missing_consent = [p for p in remaining if p not in approved]
    if missing_consent:
        approve_scan_pages(
            project_service,
            project_id,
            req.source_id,
            ScanApprovalReq(
                page_numbers=missing_consent,
                rationale=req.rationale,
            ),
            wave_id=req.wave_id,
            runtime_store=runtime_store,
            allow_auto_open=allow_auto_open,
            audit_details_extra=audit_details_extra,
        )

    def _make_work() -> Callable[[threading.Event, Callable[..., None]], None]:
        def _work(
            cancel_event: threading.Event,
            progress_cb: Callable[..., None],
        ) -> None:
            run_local_ocr_job(
                project_service=project_service,
                runtime_store=runtime_store,
                parsing_service=parsing_service,
                workspace_root=workspace_root,
                project_id=project_id,
                source_id=req.source_id,
                requested_pages=req.page_numbers,
                wave_id=req.wave_id,
                cancel_event=cancel_event,
                progress_cb=progress_cb,
            )

        return _work

    dedup_key = (project_id, req.source_id, eff_sha, "ocr_local")
    return stage1_queue.enqueue(
        project_id,
        "ocr_local",
        f"OCR: {dmap.filename}",
        _make_work(),
        source_id=req.source_id,
        source_binary_sha256=eff_sha or None,
        dedup_key=dedup_key,
        progress_total=len(remaining),
        retry_factory=_make_work,
    )


def enqueue_open_wave_ocr(
    *,
    stage1_queue: Stage1JobManager,
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    parsing_service: ParsingService,
    workspace_root: Path,
    project_id: str,
    only_source_id: str | None = None,
) -> list[Stage1JobRecord]:
    """Retroactively approve and enqueue local OCR strictly for OPEN-wave documents."""
    if not is_ocr_driver_available():
        return []
    view = project_service.get_project_view(project_id)
    if view.open_wave_id is None:
        return []

    jobs: list[Stage1JobRecord] = []
    for src in view.sources:
        if only_source_id is not None and src.source_id != only_source_id:
            continue
        if src.kind not in DOC_SOURCE_KINDS or src.status == "METADATA_ONLY_BINARY_ABSENT":
            continue
        try:
            _dmap, _rev, _sha, _p, _b, remaining = _resolve_target_pages(
                project_service,
                workspace_root,
                project_id,
                src.source_id,
                wave_id=view.open_wave_id,
            )
        except OpenDVError as exc:
            if exc.error_code in (ErrorCode.RESOURCE_NOT_FOUND, ErrorCode.SOURCE_BINARY_ABSENT):
                continue
            raise
        if not remaining:
            continue
        rec = enqueue_ocr_for_source(
            stage1_queue=stage1_queue,
            project_service=project_service,
            runtime_store=runtime_store,
            parsing_service=parsing_service,
            workspace_root=workspace_root,
            project_id=project_id,
            req=Stage1OcrEnqueueReq(
                source_id=src.source_id,
                page_numbers=remaining,
                rationale="Auto-approved scanned PDF pages via project auto_approve_ocr setting",
                wave_id=view.open_wave_id,
            ),
            allow_auto_open=False,
            audit_details_extra={
                "auto_approve_ocr": True,
                "wave_id": view.open_wave_id,
            },
        )
        jobs.append(rec)
    return jobs

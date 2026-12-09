"""Document source path/attachment resolution, DocumentMap hydration, and scan consent."""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path
from typing import cast

from opendv.models.document_ir import ParsedDocumentIR, ParseOptions, SourceBlob
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import AuditLogRecord, OcrPageReceipt
from opendv.models.project import RevisionMetadata
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    ProjectView,
    SourceMutation,
    WavePinOp,
)
from opendv.models.sources import DocumentMap, PageTextView, SourceSummary
from opendv.models.wire_dtos_discovery import ScanApprovalReq
from opendv.project.core._leases import ensure_no_live_leases
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._mcp_ports import list_all_project_artifacts
from opendv.service._wave_doc_resolve import (
    resolve_doc_source_bytes_or_path,
    resolve_sealed_wave_pins_by_source,
)
from opendv.service.parsing_svc import ParsingService
from opendv.service.workflows._discovery_wave_ops import (
    expected_attachment_sha256,
    filter_superseded_pins,
    load_doc_map_for_source,
    load_matched_ocr_receipts,
    make_json_write_op,
    resolve_governed_write_wave,
    resolve_wave_record,
)
from opendv.service.workflows._ocr_hydration import (
    overlay_page_text_views,
    select_latest_ocr_receipts,
)


def resolve_doc_source_with_digest(
    project_service: ProjectService,
    workspace_root: Path,
    project_id: str,
    src: SourceSummary,
    *,
    wave_id: str | None = None,
    verify_sha256: bool = True,
) -> tuple[Path | None, bytes | None, str | None]:
    """Resolve local path or pinned attachment bytes while verifying binary_sha256."""
    return resolve_doc_source_bytes_or_path(
        project_service,
        project_id,
        src,
        workspace_root=workspace_root,
        wave_id=wave_id,
        verify_sha256=verify_sha256,
    )


def resolve_readable_source_path(
    project_service: ProjectService,
    workspace_root: Path,
    project_id: str,
    src: SourceSummary,
    *,
    wave_id: str | None = None,
) -> Path | None:
    """Resolve readable local file path for src, verifying binary_sha256 against pinned digest."""
    disk_path, _raw_bytes, _sha = resolve_doc_source_with_digest(
        project_service,
        workspace_root,
        project_id,
        src,
        wave_id=wave_id,
    )
    return disk_path


def load_doc_ir_for_record(
    project_service: ProjectService,
    workspace_root: Path,
    project_id: str,
    source_id: str,
    src: SourceSummary,
    dmap: DocumentMap,
    *,
    parsing_service: ParsingService | None = None,
    wave_id: str | None = None,
) -> ParsedDocumentIR | None:
    """Resolve and parse full ParsedDocumentIR for a stored document if binary exists."""
    if src.status == "METADATA_ONLY_BINARY_ABSENT":
        return None
    disk_path, raw_bytes, _sha = resolve_doc_source_with_digest(
        project_service,
        workspace_root,
        project_id,
        src,
        wave_id=wave_id,
    )
    if disk_path is None and raw_bytes is None:
        raise OpenDVError(
            f"Document binary for source '{source_id}' cannot be located on disk.",
            error_code=ErrorCode.SOURCE_BINARY_ABSENT,
            context={"source_id": source_id},
        )
    allowed_roots = [workspace_root]
    if disk_path is not None:
        allowed_roots.append(disk_path.parent)
    svc = parsing_service or ParsingService(
        workspace_root=workspace_root, allowed_roots=allowed_roots
    )
    blob_ctx = (
        SourceBlob.from_path(disk_path)
        if disk_path is not None
        else SourceBlob.from_bytes(raw_bytes or b"", filename_hint=dmap.filename)
    )
    with blob_ctx as blob:
        return svc.parse_document(
            blob,
            sink_class="LOCAL_HUMAN_IO",
            redaction="off",
        )


def load_doc_pages_for_record(
    project_service: ProjectService,
    workspace_root: Path,
    project_id: str,
    source_id: str,
    src: SourceSummary,
    dmap: DocumentMap,
    *,
    parsing_service: ParsingService | None = None,
    wave_id: str | None = None,
) -> dict[int, str] | None:
    """Resolve and extract 1-based normalized pages for a stored document if binary exists."""
    ir = load_doc_ir_for_record(
        project_service,
        workspace_root,
        project_id,
        source_id,
        src,
        dmap,
        parsing_service=parsing_service,
        wave_id=wave_id,
    )
    return {pg.page_number: pg.canonical_text for pg in ir.pages} if ir is not None else None


def load_doc_ir_and_ocr_receipts(
    project_service: ProjectService,
    workspace_root: Path,
    view: ProjectView,
    src: SourceSummary,
    dmap: DocumentMap,
    dmap_rev_id: str,
    *,
    parsing_service: ParsingService | None = None,
    wave_id: str | None = None,
) -> tuple[dict[int, str] | None, ParsedDocumentIR | None, list[OcrPageReceipt], bool]:
    """Load parsed pages, ParsedDocumentIR (tolerant of absent binary), and OCR receipts."""
    meta_only = src.status == "METADATA_ONLY_BINARY_ABSENT"
    expected_sha = expected_attachment_sha256(
        project_service, view, src.source_id, wave_id=wave_id
    )
    pages: dict[int, str] | None = None
    parsed_ir: ParsedDocumentIR | None = None
    if not meta_only:
        try:
            parsed_ir = load_doc_ir_for_record(
                project_service,
                workspace_root,
                view.project_id,
                src.source_id,
                src,
                dmap,
                parsing_service=parsing_service,
                wave_id=wave_id,
            )
            if parsed_ir is not None:
                pages = {pg.page_number: pg.canonical_text for pg in parsed_ir.pages}
            if expected_sha is None:
                if parsed_ir is not None and parsed_ir.provenance.binary_sha256:
                    expected_sha = parsed_ir.provenance.binary_sha256
                else:
                    disk_path, raw_bytes, resolved_sha = resolve_doc_source_with_digest(
                        project_service,
                        workspace_root,
                        view.project_id,
                        src,
                        wave_id=wave_id,
                        verify_sha256=False,
                    )
                    if resolved_sha is not None:
                        expected_sha = resolved_sha
                    elif disk_path is not None:
                        expected_sha = SourceBlob.from_path(disk_path).binary_sha256
                    elif raw_bytes is not None:
                        expected_sha = hashlib.sha256(raw_bytes).hexdigest()
        except OpenDVError as exc:
            if exc.error_code != ErrorCode.SOURCE_BINARY_ABSENT:
                raise
    ocr_receipts = load_matched_ocr_receipts(
        project_service,
        view.project_id,
        source_id=src.source_id,
        dmap=dmap,
        dmap_rev_id=dmap_rev_id,
        expected_binary_sha256=expected_sha,
        wave_id=wave_id,
    )
    return pages, parsed_ir, ocr_receipts, meta_only


def load_doc_pages_and_ocr_receipts(
    project_service: ProjectService,
    workspace_root: Path,
    view: ProjectView,
    src: SourceSummary,
    dmap: DocumentMap,
    dmap_rev_id: str,
    *,
    parsing_service: ParsingService | None = None,
    wave_id: str | None = None,
) -> tuple[dict[int, str] | None, list[OcrPageReceipt], bool]:
    """Load parsed page texts (tolerant of SOURCE_BINARY_ABSENT) and digest-matched OCR receipts."""
    pages, _ir, ocr_receipts, meta_only = load_doc_ir_and_ocr_receipts(
        project_service,
        workspace_root,
        view,
        src,
        dmap,
        dmap_rev_id,
        parsing_service=parsing_service,
        wave_id=wave_id,
    )
    return pages, ocr_receipts, meta_only


def list_document_maps(
    project_service: ProjectService,
    project_id: str,
    *,
    wave_id: str | None = None,
) -> list[DocumentMap]:
    """List persisted DocumentMap records hydrated with wave-scoped scan consent."""
    view = project_service.get_project_view(project_id)
    wave = resolve_wave_record(view, wave_id)
    if wave is not None and wave.status == "SEALED":
        pins = resolve_sealed_wave_pins_by_source(
            project_service, project_id, wave.wave_id, role="document_map"
        )
        frozen = wave.frozen_source_consent or {}
        maps: list[DocumentMap] = []
        for pin in pins:
            env = project_service.get_artifact(project_id, revision_id=pin.revision_id)
            if env.payload is None:
                continue
            dm = DocumentMap.model_validate(env.payload)
            consent = sorted(frozen.get(pin.source_id or dm.doc_id, []))
            maps.append(dm.model_copy(update={"approved_scan_pages": consent}))
        return maps

    src_by_id = {s.source_id: s for s in view.sources}
    arts = list_all_project_artifacts(
        project_service,
        project_id,
        kind=ArtifactKind.DOCUMENT_MAP,
        is_active_only=True,
        include_payload=True,
    )
    out: list[DocumentMap] = []
    for art in arts:
        if art.payload is None or art.key not in src_by_id:
            continue
        dm = DocumentMap.model_validate(art.payload)
        consent = sorted(set(src_by_id[art.key].approved_scan_pages) | set(dm.approved_scan_pages))
        out.append(dm.model_copy(update={"approved_scan_pages": consent}))
    return out


def get_document_map(
    project_service: ProjectService,
    project_id: str,
    source_id: str,
    *,
    wave_id: str | None = None,
) -> DocumentMap:
    """Return persisted DocumentMap hydrated with scan consent for source_id."""
    view = project_service.get_project_view(project_id)
    src = next((s for s in view.sources if s.source_id == source_id), None)
    if src is None:
        raise OpenDVError(
            f"Source '{source_id}' not found in project '{project_id}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    doc_map, _ = load_doc_map_for_source(project_service, view, src, wave_id=wave_id)
    return doc_map


def get_document_pages(
    project_service: ProjectService,
    workspace_root: Path,
    project_id: str,
    source_id: str,
    *,
    page_start: int = 1,
    page_end: int | None = None,
    parsing_service: ParsingService | None = None,
    wave_id: str | None = None,
    skip_unapproved: bool = False,
) -> list[PageTextView]:
    """Return masked page text views, blocking absent binaries and unapproved scans."""
    view = project_service.get_project_view(project_id)
    src = next((s for s in view.sources if s.source_id == source_id), None)
    if src is None:
        raise OpenDVError(
            f"Source '{source_id}' not found in project '{project_id}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    doc_map, doc_map_rev_id = load_doc_map_for_source(project_service, view, src, wave_id=wave_id)
    if src.status == "METADATA_ONLY_BINARY_ABSENT":
        raise OpenDVError(
            f"Document binary for source '{source_id}' is absent (metadata-only import).",
            error_code=ErrorCode.SOURCE_BINARY_ABSENT,
        )
    disk_path, raw_bytes, binary_sha = resolve_doc_source_with_digest(
        project_service,
        workspace_root,
        project_id,
        src,
        wave_id=wave_id,
    )
    if disk_path is None and raw_bytes is None:
        raise OpenDVError(
            f"Document binary for source '{source_id}' cannot be located on disk.",
            error_code=ErrorCode.SOURCE_BINARY_ABSENT,
        )
    approved = set(doc_map.approved_scan_pages)
    end = min(page_end, doc_map.page_count) if page_end is not None else doc_map.page_count
    if page_start < 1 or end < page_start:
        raise OpenDVError(
            f"Invalid page range [{page_start}, {page_end}] for '{source_id}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    unapproved_in_window = {
        page.page_number
        for page in doc_map.pages
        if page_start <= page.page_number <= end
        and page.is_scanned_or_low_density
        and page.page_number not in approved
    }
    if unapproved_in_window and not skip_unapproved:
        first_unapproved = min(unapproved_in_window)
        raise OpenDVError(
            f"Scanned page {first_unapproved} of '{source_id}' requires Steward consent.",
            error_code=ErrorCode.UNREDACTED_SCAN_BLOCKED,
        )

    matched = load_matched_ocr_receipts(
        project_service,
        project_id,
        source_id=source_id,
        dmap=doc_map,
        dmap_rev_id=doc_map_rev_id,
        expected_binary_sha256=binary_sha
        or expected_attachment_sha256(project_service, view, source_id),
        wave_id=wave_id,
    )
    rcpts_by_page = select_latest_ocr_receipts(matched)

    readable_pages = [
        p
        for p in range(page_start, end + 1)
        if p not in unapproved_in_window
    ]
    if not readable_pages:
        return [
            PageTextView(
                doc_id=source_id,
                page_number=p,
                masked_text="",
                is_scanned=True,
                scan_approved=False,
            )
            for p in range(page_start, end + 1)
        ]

    allowed_roots = [workspace_root]
    if disk_path is not None:
        allowed_roots.append(disk_path.parent)
    svc = parsing_service or ParsingService(
        workspace_root=workspace_root, allowed_roots=allowed_roots
    )
    is_pdf = doc_map.format == "pdf"
    blob_ctx = (
        SourceBlob.from_path(disk_path)
        if disk_path is not None
        else SourceBlob.from_bytes(raw_bytes or b"", filename_hint=doc_map.filename)
    )
    with blob_ctx as blob:
        ir = svc.parse_document(
            blob,
            options=ParseOptions(pages=readable_pages) if is_pdf else None,
            sink_class="MODEL_EGRESS" if is_pdf else "LOCAL_HUMAN_IO",
            redaction="on" if is_pdf else "off",
        )
    proj = svc.export_ir(
        ir,
        target="document_map",
        sink_class="MODEL_EGRESS",
        redaction="on",
        doc_id=source_id,
        filename=doc_map.filename,
        approved_scan_pages=sorted(approved),
    )
    assert isinstance(proj, dict)
    raw_views = cast(list[PageTextView], proj["page_text_views"])
    hydrated_by_page = {
        v.page_number: v
        for v in overlay_page_text_views(raw_views, rcpts_by_page, approved_pages=approved)
    }
    if not unapproved_in_window:
        return (
            [hydrated_by_page[n] for n in sorted(hydrated_by_page)]
            if is_pdf
            else [
                v
                for v in overlay_page_text_views(raw_views, rcpts_by_page, approved_pages=approved)
                if page_start <= v.page_number <= end
            ]
        )

    out_views: list[PageTextView] = []
    for p in range(page_start, end + 1):
        if p in unapproved_in_window:
            out_views.append(
                PageTextView(
                    doc_id=source_id,
                    page_number=p,
                    masked_text="",
                    is_scanned=True,
                    scan_approved=False,
                )
            )
        elif p in hydrated_by_page:
            out_views.append(hydrated_by_page[p])
    return out_views


def approve_scan_pages(
    project_service: ProjectService,
    project_id: str,
    source_id: str,
    req: ScanApprovalReq,
    *,
    wave_id: str | None = None,
    runtime_store: RuntimeCoordinationStore | None = None,
    allow_auto_open: bool = True,
    audit_details_extra: dict[str, str | int | float | bool | None] | None = None,
) -> DocumentMap:
    """Record Steward consent for scanned PDF pages, auto-clearing OPEN wave certification."""
    if not source_id.strip():
        raise OpenDVError(
            "doc_id must not be blank.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if not req.page_numbers:
        raise OpenDVError(
            "page_numbers must contain at least one 1-based page number.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if runtime_store is not None:
        ensure_no_live_leases(runtime_store, project_id)
    req_wave_id = wave_id if wave_id is not None else getattr(req, "wave_id", None)
    with project_service.project_lock(project_id):
        if runtime_store is not None:
            ensure_no_live_leases(runtime_store, project_id)
        view = project_service.get_project_view(project_id)
        src = next((s for s in view.sources if s.source_id == source_id), None)
        if src is None:
            raise OpenDVError(
                f"Source '{source_id}' not found in project '{project_id}'.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        _target_wave_id, wave_muts, pins = resolve_governed_write_wave(
            project_service,
            view,
            requested_wave_id=req_wave_id,
            allow_auto_open=allow_auto_open,
        )
        try:
            dm_env = project_service.get_artifact(
                project_id, kind=ArtifactKind.DOCUMENT_MAP, key=source_id
            )
        except OpenDVError as exc:
            if exc.error_code == ErrorCode.RESOURCE_NOT_FOUND:
                raise OpenDVError(
                    f"Source '{source_id}' does not have a DocumentMap.",
                    error_code=ErrorCode.RESOURCE_NOT_FOUND,
                ) from exc
            raise
        doc_map = DocumentMap.model_validate(dm_env.payload)
        if any(p < 1 or p > doc_map.page_count for p in req.page_numbers):
            raise OpenDVError(
                f"Page numbers {req.page_numbers} exceed bounds (1..{doc_map.page_count}).",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        merged = sorted({int(p) for p in src.approved_scan_pages} | set(req.page_numbers))
        updated_dm = doc_map.model_copy(update={"approved_scan_pages": merged})
        writes: list[ArtifactWriteOp] = []
        expected: dict[str, str | None] = {}
        effective_pins = list(pins)
        if dm_env.wave_id != _target_wave_id:
            new_dm_rev_id = f"dmap-{source_id}-{uuid.uuid4().hex[:8]}"
            writes.append(
                make_json_write_op(
                    revision_id=new_dm_rev_id,
                    kind=ArtifactKind.DOCUMENT_MAP,
                    key=source_id,
                    wave_id=_target_wave_id,
                    parent_rev_id=dm_env.revision_id,
                    payload=updated_dm,
                    metadata=RevisionMetadata(
                        actor="human",
                        reason=req.rationale
                        or f"Approved scan pages {merged} for '{source_id}'.",
                    ),
                )
            )
            expected[f"{ArtifactKind.DOCUMENT_MAP}:{source_id}"] = dm_env.revision_id
            effective_pins = filter_superseded_pins(effective_pins, writes)
            effective_pins.append(
                WavePinOp(
                    wave_id=_target_wave_id,
                    revision_id=new_dm_rev_id,
                    role="document_map",
                    source_id=source_id,
                )
            )
        project_service.commit_changeset(
            ProjectChangeSet(
                project_id=project_id,
                required_lease_epoch=view.lease_fence_epoch,
                expected_revisions=expected,
                wave_mutations=wave_muts,
                pin_revisions=effective_pins,
                source_mutations=[
                    SourceMutation(
                        action="update_consent",
                        source_id=source_id,
                        approved_scan_pages=merged,
                    )
                ],
                artifact_writes=writes,
            ),
            audit_records=[
                AuditLogRecord(
                    event_type="SCAN_APPROVED",
                    actor="human",
                    step="step3",
                    summary=f"Approved scan pages {merged} for '{source_id}'.",
                    details={
                        "doc_id": source_id,
                        "pages": ",".join(str(p) for p in merged),
                        "allow_unredacted_external_ocr": bool(req.allow_unredacted_external_ocr),
                        **(audit_details_extra or {}),
                    },
                )
            ],
        )
        return updated_dm

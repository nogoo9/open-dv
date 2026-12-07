"""Shared Layer-4 read-time OcrPageReceipt hydration across Stage 1 and Stage 2."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from opendv.models.document_ir import (
    DocumentBlock,
    PageSlice,
    PageSpan,
    ParsedDocumentIR,
    compute_canonical_text_sha256,
)
from opendv.models.events import OcrPageReceipt
from opendv.models.sources import DocumentMap, PageTextView
from opendv.models.wire_dtos_ingestion import DocumentOcrStatus, Stage1JobRecord
from opendv.project.core.service import ProjectService
from opendv.service.workflows._discovery_wave_ops import (
    expected_attachment_sha256,
    load_matched_ocr_receipts,
)

__all__ = [
    "compute_document_ocr_summary",
    "hydrate_ir_from_project_receipts",
    "hydrate_parsed_ir_with_ocr",
    "overlay_page_text_views",
    "select_latest_ocr_receipts",
]


def select_latest_ocr_receipts(receipts: Sequence[OcrPageReceipt]) -> dict[int, OcrPageReceipt]:
    """Deduplicate matched OcrPageReceipts by page_number, keeping the latest append entry."""
    latest: dict[int, OcrPageReceipt] = {}
    for rcpt in receipts:
        latest[rcpt.page_number] = rcpt
    return latest


def _synthesize_blocks_for_page(
    page_number: int,
    text: str,
    *,
    starting_order: int,
) -> list[DocumentBlock]:
    """Create paragraph DocumentBlocks and PageSpans from masked OCR text."""
    stripped = text.strip()
    if not stripped:
        return []
    paragraphs = [seg.strip() for seg in text.split("\n\n") if seg.strip()]
    if not paragraphs:
        paragraphs = [stripped]
    blocks: list[DocumentBlock] = []
    cursor = 0
    order = starting_order
    for idx, para in enumerate(paragraphs):
        found_at = text.find(para, cursor)
        char_start = found_at if found_at >= 0 else cursor
        char_end = char_start + len(para)
        cursor = char_end
        blocks.append(
            DocumentBlock(
                block_id=f"ocr-p{page_number}-b{idx + 1}",
                kind="paragraph",
                reading_order=order,
                spans=[
                    PageSpan(
                        page_number=page_number,
                        char_start=char_start,
                        char_end=char_end,
                    )
                ],
                text=para,
            )
        )
        order += 1
    return blocks


def hydrate_parsed_ir_with_ocr(
    ir: ParsedDocumentIR,
    receipts_by_page: Mapping[int, OcrPageReceipt],
) -> ParsedDocumentIR:
    """Overlay matched OcrPageReceipt masked text and synthetic blocks onto ParsedDocumentIR."""
    if not receipts_by_page:
        return ir

    replaced_pages: set[int] = set()
    new_pages: list[PageSlice] = []
    for pg in ir.pages:
        rcpt = receipts_by_page.get(pg.page_number)
        if rcpt is not None and (pg.needs_ocr or not pg.canonical_text.strip()):
            masked = rcpt.ocr_text_masked
            non_ws = len("".join(masked.split()))
            new_pages.append(
                pg.model_copy(
                    update={
                        "canonical_text": masked,
                        "canonical_text_sha256": compute_canonical_text_sha256(masked),
                        "raw_text_length": len(masked),
                        "non_ws_chars": non_ws,
                        "needs_ocr": False,
                        "extracted_via": "ocr_text",
                    }
                )
            )
            replaced_pages.add(pg.page_number)
        else:
            new_pages.append(pg)

    if not replaced_pages:
        return ir

    kept_blocks: list[DocumentBlock] = [
        blk
        for blk in ir.blocks
        if not all(sp.page_number in replaced_pages for sp in blk.spans)
    ]
    next_order = (max((b.reading_order for b in kept_blocks), default=-1)) + 1
    for page_num in sorted(replaced_pages):
        rcpt = receipts_by_page[page_num]
        syn_blocks = _synthesize_blocks_for_page(
            page_num,
            rcpt.ocr_text_masked,
            starting_order=next_order,
        )
        kept_blocks.extend(syn_blocks)
        next_order += len(syn_blocks)

    reordered = [
        blk.model_copy(update={"reading_order": idx})
        for idx, blk in enumerate(kept_blocks)
    ]
    return ir.model_copy(update={"pages": new_pages, "blocks": reordered})


def compute_document_ocr_summary(
    doc_map: DocumentMap,
    *,
    source_status: str,
    receipts_by_page: Mapping[int, OcrPageReceipt],
    active_job: Stage1JobRecord | None = None,
    latest_terminal_job: Stage1JobRecord | None = None,
) -> tuple[int, int, int, int, DocumentOcrStatus]:
    """Return (scanned_count, approved_count, completed_ocr_count, needing_ocr_count, status)."""
    scanned_pages = {p.page_number for p in doc_map.pages if p.is_scanned_or_low_density}
    approved_pages = scanned_pages & set(doc_map.approved_scan_pages)
    completed_pages = scanned_pages & set(receipts_by_page)
    remaining_pages = scanned_pages - completed_pages

    scanned_count = len(scanned_pages)
    approved_count = len(approved_pages)
    ocr_completed_count = len(completed_pages)
    needing_ocr_count = len(remaining_pages)

    if source_status == "METADATA_ONLY_BINARY_ABSENT":
        status: DocumentOcrStatus = "BINARY_ABSENT"
    elif active_job is not None and active_job.status == "RUNNING":
        status = "OCR_RUNNING"
    elif active_job is not None and active_job.status == "QUEUED":
        status = "OCR_QUEUED"
    elif (
        needing_ocr_count > 0
        and latest_terminal_job is not None
        and latest_terminal_job.status == "FAILED"
    ):
        status = "OCR_FAILED"
    elif scanned_count == 0:
        status = "TEXT_READY"
    elif needing_ocr_count == 0:
        status = "OCR_READY"
    else:
        status = "NEEDS_OCR_APPROVAL"

    return scanned_count, approved_count, ocr_completed_count, needing_ocr_count, status


def overlay_page_text_views(
    views: list[PageTextView],
    receipts_by_page: Mapping[int, OcrPageReceipt],
    *,
    approved_pages: set[int],
) -> list[PageTextView]:
    """Overlay persisted OcrPageReceipt masked text onto approved scanned PageTextViews."""
    if not receipts_by_page:
        return views
    out: list[PageTextView] = []
    for view in views:
        rcpt = receipts_by_page.get(view.page_number)
        if rcpt is not None and (view.scan_approved or view.page_number in approved_pages):
            out.append(
                view.model_copy(
                    update={"masked_text": rcpt.ocr_text_masked, "scan_approved": True}
                )
            )
        else:
            out.append(view)
    return out


def hydrate_ir_from_project_receipts(
    project_service: ProjectService,
    project_id: str,
    ir: ParsedDocumentIR,
    *,
    source_id: str,
    dmap: DocumentMap | None = None,
    dmap_rev_id: str | None = None,
    expected_binary_sha256: str | None = None,
    wave_id: str | None = None,
) -> ParsedDocumentIR:
    """Load matched OcrPageReceipts for source_id and overlay onto ParsedDocumentIR."""
    view = project_service.get_project_view(project_id)
    att_sha = expected_binary_sha256 or expected_attachment_sha256(
        project_service, view, source_id
    )
    matched = load_matched_ocr_receipts(
        project_service,
        project_id,
        source_id=source_id,
        dmap=dmap,
        dmap_rev_id=dmap_rev_id,
        expected_binary_sha256=att_sha,
        wave_id=wave_id,
    )
    rcpts_by_page = select_latest_ocr_receipts(matched)
    return hydrate_parsed_ir_with_ocr(ir, rcpts_by_page) if rcpts_by_page else ir

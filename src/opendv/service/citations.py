"""Stateless citation span resolver delegating to unified Layer-2 Gate V4 verifier."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence

from opendv.models.document_ir import ParsedDocumentIR
from opendv.models.events import OcrPageReceipt
from opendv.models.pii_tokenizer import ensure_no_redacted_placeholder
from opendv.models.sources import DocumentMap
from opendv.models.wire_dtos_discovery import CitationResolveReq, CitationSpanResp
from opendv.verifier._citation_verify import verify_and_resolve_citation


def resolve_citation(
    req: CitationResolveReq,
    *,
    parsed_pages: Mapping[int, str] | None = None,
    parsed_ir: ParsedDocumentIR | None = None,
    ocr_receipts: Sequence[OcrPageReceipt] = (),
    metadata_only_binary_absent: bool = False,
    document_map: DocumentMap | None = None,
    stored_page_digests: Mapping[int, str] | None = None,
    approved_scan_pages: Collection[int] | None = None,
) -> CitationSpanResp:
    """Resolve exact character span (occurrence=N) against page text, IR, OCR, or digest."""
    return verify_and_resolve_citation(
        req,
        parsed_pages=parsed_pages,
        parsed_ir=parsed_ir,
        ocr_receipts=ocr_receipts,
        document_map=document_map,
        stored_page_digests=stored_page_digests,
        approved_scan_pages=approved_scan_pages,
        allow_absent_binary=metadata_only_binary_absent,
    )


__all__ = [
    "ensure_no_redacted_placeholder",
    "resolve_citation",
]

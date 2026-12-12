"""Layer-1 StrictModel DTOs for Stage-2 document scan decoding and bounded document browsing."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from pydantic import Field, model_validator

from opendv.models.diagnostics import StrictModel

DocumentReadinessStatus = Literal[
    "READY",
    "PARTIAL_SCAN_UNAPPROVED",
    "BINARY_ABSENT",
    "SCAN_UNAPPROVED",
    "EMPTY_TEXT",
]


class EnrichmentRetrievalMetrics(StrictModel):
    """Telemetry counters emitted during structured-anchored document block retrieval."""

    docs_indexed: int = Field(default=0, ge=0, description="Documents indexed during retrieval.")
    blocks_scanned: int = Field(default=0, ge=0, description="Blocks evaluated.")
    blocks_returned: int = Field(default=0, ge=0, description="Blocks returned.")
    blocks_dropped_pii: int = Field(
        default=0,
        ge=0,
        description="Blocks dropped for PII overlap.",
    )
    pages_skipped_unapproved_scan: int = Field(
        default=0,
        ge=0,
        description="Unapproved scanned pages skipped.",
    )
    blocks_stripped_boilerplate: int = Field(
        default=0,
        ge=0,
        description="Boilerplate blocks stripped.",
    )
    windows_synthesized: int = Field(
        default=0,
        ge=0,
        description="Topical windows synthesized.",
    )
    abbreviations_mined_count: int = Field(
        default=0,
        ge=0,
        description="Abbreviation pairs mined.",
    )
    ocr_pages_hydrated: int = Field(
        default=0,
        ge=0,
        description="Approved OCR pages hydrated.",
    )
    ocr_pages_approved_missing_receipt: int = Field(
        default=0,
        ge=0,
        description="Approved pages missing OCR receipt.",
    )
    blocks_shrunk_pii: int = Field(
        default=0,
        ge=0,
        description="Blocks segmented around PII/attribution spans.",
    )
    control_chars_scrubbed: int = Field(
        default=0,
        ge=0,
        description="Control characters stripped during sanitization.",
    )
    blocks_trimmed_budget: int = Field(
        default=0,
        ge=0,
        description="Blocks omitted after budget trimming.",
    )
    zero_match_clusters: list[str] = Field(
        default_factory=list,
        description="Cluster IDs that matched zero document blocks.",
    )


def aggregate_retrieval_metrics(
    items: Sequence[EnrichmentRetrievalMetrics],
) -> EnrichmentRetrievalMetrics:
    """Merge per-query retrieval metrics using max() on index-wide and sum() on query counters."""
    if not items:
        return EnrichmentRetrievalMetrics()
    return EnrichmentRetrievalMetrics(
        docs_indexed=max(m.docs_indexed for m in items),
        blocks_scanned=sum(m.blocks_scanned for m in items),
        blocks_returned=sum(m.blocks_returned for m in items),
        blocks_dropped_pii=sum(m.blocks_dropped_pii for m in items),
        pages_skipped_unapproved_scan=max(m.pages_skipped_unapproved_scan for m in items),
        blocks_stripped_boilerplate=max(m.blocks_stripped_boilerplate for m in items),
        windows_synthesized=max(m.windows_synthesized for m in items),
        abbreviations_mined_count=max(m.abbreviations_mined_count for m in items),
        ocr_pages_hydrated=max(m.ocr_pages_hydrated for m in items),
        ocr_pages_approved_missing_receipt=max(
            m.ocr_pages_approved_missing_receipt for m in items
        ),
        blocks_shrunk_pii=sum(m.blocks_shrunk_pii for m in items),
        control_chars_scrubbed=sum(m.control_chars_scrubbed for m in items),
        blocks_trimmed_budget=sum(m.blocks_trimmed_budget for m in items),
        zero_match_clusters=sorted({cid for m in items for cid in m.zero_match_clusters}),
    )


class DocumentBrowseSection(StrictModel):
    """PII-safe outline section or topical window returned by browse commands."""

    doc_id: str = Field(min_length=1, description="Canonical document identifier.")
    filename: str = Field(min_length=1, description="Source document filename.")
    section_key: str = Field(min_length=1, description="Stable heading or topical window key.")
    title: str = Field(description="Sanitized section heading or window lead title.")
    heading_path: list[str] = Field(
        default_factory=list,
        description="Sanitized document heading hierarchy.",
    )
    page_start: int = Field(ge=1, description="1-based first page of section.")
    page_end: int = Field(ge=1, description="1-based last page of section.")
    block_count: int = Field(ge=1, description="Number of indexed blocks in section.")
    char_count: int = Field(ge=0, description="Total sanitized character count in section.")
    windowed: bool = Field(
        default=False,
        description="True when synthesized as a heading-less topical window.",
    )


class DocumentBrowseHit(StrictModel):
    """PII-scrubbed document block hit returned by stateless or MCP document browsing."""

    doc_id: str = Field(min_length=1, description="Canonical document identifier.")
    filename: str = Field(min_length=1, description="Source document filename.")
    section_key: str = Field(min_length=1, description="Enclosing section or window key.")
    block_id: str = Field(min_length=1, description="ParsedDocumentIR structural block ID.")
    block_kind: str = Field(min_length=1, description="Structural block kind.")
    heading_path: list[str] = Field(
        default_factory=list,
        description="Sanitized section heading hierarchy.",
    )
    page_number: int = Field(ge=1, description="1-based page number.")
    text_sanitized: str = Field(description="Untrusted-text-sanitized block content.")
    score: float = Field(ge=0.0, allow_inf_nan=False, description="Ranked match score.")
    raw_char_start: int | None = Field(
        default=None,
        ge=0,
        description="Start offset when intact post-sanitization.",
    )
    raw_char_end: int | None = Field(
        default=None,
        ge=0,
        description="Exclusive end offset when intact post-sanitization.",
    )
    page_content_sha256: str = Field(
        min_length=1,
        description="Normalized page text SHA-256.",
    )
    span_modified_by_pii_shrink: bool = Field(
        default=False,
        description="True when PII stripping modified text.",
    )

    @model_validator(mode="after")
    def _validate_raw_char_bounds(self) -> DocumentBrowseHit:
        if (self.raw_char_start is None) != (self.raw_char_end is None):
            raise ValueError("raw_char_start and raw_char_end must both be set or both be None.")
        if (
            self.raw_char_start is not None
            and self.raw_char_end is not None
            and self.raw_char_end < self.raw_char_start
        ):
            raise ValueError("raw_char_end must be >= raw_char_start.")
        return self


class DocumentBrowseResp(StrictModel):
    """Bounded PII-safe response returned by sections/search/read document browsing."""

    action: Literal["sections", "search", "read"] = Field(description="Browse operation executed.")
    doc_ids: list[str] = Field(default_factory=list, description="Document IDs covered by index.")
    readiness_status: DocumentReadinessStatus = Field(
        description="Overall OCR/binary readiness across indexed documents.",
    )
    unapproved_scan_pages: list[int] = Field(
        default_factory=list,
        description="Unapproved scanned page numbers withheld from egress.",
    )
    sections: list[DocumentBrowseSection] = Field(
        default_factory=list,
        description="Paginated document sections/windows for action='sections'.",
    )
    hits: list[DocumentBrowseHit] = Field(
        default_factory=list,
        description="Paginated block hits for action='search' or action='read'.",
    )
    truncated: bool = Field(
        default=False,
        description="True when results were capped or paginated.",
    )
    next_cursor: str | None = Field(
        default=None,
        description="Zero-based next item offset cursor when more items remain.",
    )
    cap_reached: bool = Field(
        default=False,
        description="True when bounded browse call or payload cap prevented results.",
    )
    metrics: EnrichmentRetrievalMetrics = Field(
        default_factory=EnrichmentRetrievalMetrics,
        description="Indexing and privacy scrubbing telemetry counters.",
    )
    diagnostics: list[str] = Field(
        default_factory=list,
        description="Structured warnings or notice strings for caller feedback.",
    )


class DocumentScanTableDecode(StrictModel):
    """Per-table semantic guess decoded during the Stage-2 `document_scan` phase."""

    table_id: str = Field(min_length=1, description="Profiled source table identifier.")
    plain_english_meaning: str = Field(
        min_length=1,
        description="Concise plain-English domain meaning inferred for the table.",
    )
    query_terms: list[str] = Field(
        default_factory=list,
        description="Sanitized search query terms expanded from schema and document scan.",
    )
    cross_cutting_topics: list[str] = Field(
        default_factory=list,
        description="Cross-cutting policy or shared domain topics linked to this table.",
    )
    confidence: float = Field(
        ge=0.0,
        le=1.0,
        allow_inf_nan=False,
        description="Estimated confidence score in [0.0, 1.0].",
    )


class DocumentScanDecodeResp(StrictModel):
    """Flat-list structured LLM output schema for Stage-2 `document_scan` workers."""

    guesses: list[DocumentScanTableDecode] = Field(
        default_factory=list,
        description="Decoded table semantic guesses ordered by residual table list.",
    )


__all__ = [
    "DocumentBrowseHit",
    "DocumentBrowseResp",
    "DocumentBrowseSection",
    "DocumentReadinessStatus",
    "DocumentScanDecodeResp",
    "DocumentScanTableDecode",
    "EnrichmentRetrievalMetrics",
    "aggregate_retrieval_metrics",
]

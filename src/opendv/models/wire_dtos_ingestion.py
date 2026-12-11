"""Wire DTOs for Stage 1 multi-file upload/OCR job queue and harmonized evidence catalog."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, field_validator

from opendv.models.diagnostics import StrictModel
from opendv.models.errors import ProblemDetails
from opendv.models.wire_dtos_visibility import PageMeta

Stage1JobKind = Literal["upload_ingest", "ocr_local"]
Stage1JobStatus = Literal["QUEUED", "RUNNING", "COMPLETED", "FAILED", "CANCELLED"]
Stage1ProgressPhase = Literal[
    "queued",
    "parsing",
    "profiling",
    "rendering",
    "ocr",
    "committing",
    "completed",
    "failed",
    "cancelled",
]
DocumentOcrStatus = Literal[
    "TEXT_READY",
    "NEEDS_OCR_APPROVAL",
    "OCR_QUEUED",
    "OCR_RUNNING",
    "OCR_READY",
    "OCR_FAILED",
    "BINARY_ABSENT",
]
CatalogEntryKind = Literal["table", "document"]


class Stage1JobRecord(StrictModel):
    """Status snapshot for a single Stage 1 upload_ingest or ocr_local background job."""

    job_id: str
    project_id: str
    kind: Stage1JobKind
    status: Stage1JobStatus
    label: str
    source_id: str | None = None
    source_binary_sha256: str | None = None
    attempt: int = Field(default=1, ge=1)
    progress_current: int = Field(default=0, ge=0)
    progress_total: int = Field(default=0, ge=0)
    progress_phase: Stage1ProgressPhase = "queued"
    waiting_for_workspace_slot: bool = False
    retryable: bool = False
    error: ProblemDetails | None = None
    created_at: str
    started_at: str | None = None
    finished_at: str | None = None


class Stage1QueueSnapshotResp(StrictModel):
    """Per-project Stage 1 queue state and active workspace concurrency summary."""

    project_id: str
    max_concurrency: int = Field(ge=1, le=8)
    workspace_active_count: int = Field(default=0, ge=0)
    queued_count: int = Field(default=0, ge=0)
    running_count: int = Field(default=0, ge=0)
    failed_count: int = Field(default=0, ge=0)
    jobs: list[Stage1JobRecord] = Field(default_factory=list)
    latest_seq: int = Field(default=0, ge=0)


class Stage1JobEvent(StrictModel):
    """Single Server-Sent Event frame emitted by GET /stage1/jobs/events."""

    seq: int = Field(ge=0)
    event_type: Literal["snapshot", "job_enqueued", "job_updated", "job_removed"]
    snapshot: Stage1QueueSnapshotResp | None = None
    job: Stage1JobRecord | None = None
    removed_job_id: str | None = None


class Stage1OcrEnqueueReq(StrictModel):
    """Request payload for POST /api/v1/projects/{project_id}/stage1/ocr."""

    source_id: str = Field(min_length=1)
    page_numbers: list[int] | None = None
    rationale: str = Field(min_length=1, max_length=500)
    wave_id: str | None = None

    @field_validator("page_numbers")
    @classmethod
    def _check_page_numbers(cls, v: list[int] | None) -> list[int] | None:
        if v is None:
            return None
        for item in v:
            if isinstance(item, bool) or not isinstance(item, int) or item < 1:
                raise ValueError("page_numbers entries must be integers >= 1")
        return sorted(set(v))

    @field_validator("rationale")
    @classmethod
    def _check_rationale(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("rationale must be non-empty and non-whitespace")
        return cleaned


class CatalogEntry(StrictModel):
    """Unified catalog row representing either a profiled table or an attached document."""

    entry_id: str
    entry_kind: CatalogEntryKind
    source_id: str
    source_name: str
    source_kind: str
    title: str
    locked_in_wave: str | None = None
    cluster_id: str | None = None
    col_count: int | None = None
    pii_col_count: int | None = None
    badge: str | None = None
    page_count: int | None = None
    scanned_page_count: int | None = None
    approved_page_count: int | None = None
    ocr_completed_pages: int | None = None
    pages_needing_ocr: int | None = None
    ocr_status: DocumentOcrStatus | None = None
    active_job_id: str | None = None


class CatalogCounts(StrictModel):
    """Project-wide unfiltered counts for tables, documents, and documents needing OCR."""

    total_tables: int = Field(default=0, ge=0)
    total_docs: int = Field(default=0, ge=0)
    needs_ocr_docs: int = Field(default=0, ge=0)


class CatalogPageResp(StrictModel):
    """Server-paginated harmonized Stage 1 evidence catalog response."""

    items: list[CatalogEntry] = Field(default_factory=list)
    counts: CatalogCounts
    page: PageMeta


__all__ = [
    "CatalogCounts",
    "CatalogEntry",
    "CatalogEntryKind",
    "CatalogPageResp",
    "DocumentOcrStatus",
    "Stage1JobEvent",
    "Stage1JobKind",
    "Stage1JobRecord",
    "Stage1JobStatus",
    "Stage1OcrEnqueueReq",
    "Stage1ProgressPhase",
    "Stage1QueueSnapshotResp",
]

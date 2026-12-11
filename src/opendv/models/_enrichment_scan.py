"""Layer-1 StrictModel DTOs for Stage-2 document/table semantic scan decoding."""

from __future__ import annotations

from pydantic import Field

from opendv.models.diagnostics import StrictModel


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
    "DocumentScanDecodeResp",
    "DocumentScanTableDecode",
]

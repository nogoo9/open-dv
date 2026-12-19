"""Audit log, MCP/OCR receipt, checkpoint, control signal, and SSE event models."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Final, Literal
from uuid import uuid4

from pydantic import Field, model_validator

from opendv.models.diagnostics import ClarificationQuestion, HorizonQuestion, StrictModel
from opendv.models.merkle import DeltaSynthesisPlan

GLOSSARY_AUDIT_EVENT_TYPES: Final[frozenset[str]] = frozenset(
    {
        "GLOSSARY_DRAFT_GENERATED",
        "GLOSSARY_PATCH_PROPOSED",
        "GLOSSARY_PINNED",
        "GLOSSARY_DRAFT_REJECTED",
        "GLOSSARY_IMPORT_CONFIRMED",
    }
)

RunStep = Literal["step4", "step6"]
RunEventType = Literal[
    "SESSION_START",
    "STAGE_UPDATE",
    "ATTEMPT_SNAPSHOT",
    "GATE_CHECK_STREAM",
    "THOUGHT_DELTA",
    "TEXT_DELTA",
    "TOOL_CALL",
    "TOOL_RESULT",
    "HOLD_REQUESTED",
    "HOLD_CHECKPOINTED",
    "RUN_COMPLETED",
    "RUN_FAILED",
]


class AuditLogRecord(StrictModel):
    """Tamper-evident project audit log record stored in events_and_receipts."""

    event_type: str
    actor: Literal["human", "agent", "system"]
    step: str
    summary: str
    details: dict[str, str | int | float | bool | None] = Field(default_factory=dict)


class ExternalMcpReceipt(StrictModel):
    """Persisted invocation receipt from ExternalMcpGateway."""

    receipt_id: str
    server_id: str
    tool_name: str
    doc_id: str | None = None
    page_number: int | None = None
    args_sha256: str
    content_sha256: str
    masked_excerpt: str


class OcrPageReceipt(StrictModel):
    """Persisted OCR text and digest receipt for a scanned PDF page."""

    receipt_id: str
    doc_id: str
    page_number: int = Field(ge=1)
    ocr_text_masked: str
    content_sha256: str
    ocr_box_count: int = Field(ge=0)
    source_binary_sha256: str | None = None
    document_map_rev_id: str | None = None


class GroundingReceipt(StrictModel):
    """Server-minted or imported provenance receipt for ontology grounding bindings."""

    receipt_id: str = Field(
        default_factory=lambda: f"grnd_{uuid4().hex[:16]}",
        min_length=1,
    )
    target_kind: Literal["table_anchor", "column", "document_concept", "document_table"]
    table_id: str | None = None
    source_column: str | None = None
    schema_fingerprint: str | None = None
    doc_id: str | None = None
    doc_sha256: str | None = None
    page_number: int | None = Field(default=None, ge=1)
    standard_uri: str
    reference_pack_id: str
    reference_pack_sha256: str = Field(min_length=1)
    confidence: Decimal = Field(ge=Decimal("0"), le=Decimal("1"))
    mapping_type: Literal["skos:exactMatch", "skos:closeMatch", "skos:relatedMatch"]
    table_anchor_uri: str | None = None
    provenance: Literal["server_verified", "imported_unverified"] = "server_verified"
    knowledge_source_kind: Literal["fibo", "reference_pack", "pinned_glossary"] = "fibo"

    @model_validator(mode="after")
    def _validate_target_fields(self) -> GroundingReceipt:
        if not self.reference_pack_sha256.strip():
            raise ValueError("reference_pack_sha256 must be non-blank")
        if self.target_kind in ("table_anchor", "column"):
            if self.table_id is None or not self.table_id.strip():
                raise ValueError(
                    f"table_id must be non-blank for target_kind == '{self.target_kind}'"
                )
            if self.schema_fingerprint is None or not self.schema_fingerprint.strip():
                raise ValueError(
                    f"schema_fingerprint must be non-blank for target_kind == '{self.target_kind}'"
                )
            if (
                self.doc_id is not None
                or self.doc_sha256 is not None
                or self.page_number is not None
            ):
                raise ValueError(
                    "doc_id, doc_sha256, and page_number must be None for "
                    f"target_kind == '{self.target_kind}'"
                )
            has_col = self.source_column is not None
            non_blank_col = self.source_column is not None and bool(self.source_column.strip())
            if self.target_kind == "column" and not non_blank_col:
                raise ValueError("source_column must be non-blank when target_kind == 'column'")
            if self.target_kind == "table_anchor" and has_col:
                raise ValueError("source_column must be None when target_kind == 'table_anchor'")
        else:
            if self.doc_id is None or not self.doc_id.strip():
                raise ValueError(
                    f"doc_id must be non-blank for target_kind == '{self.target_kind}'"
                )
            if self.doc_sha256 is None or not self.doc_sha256.strip():
                raise ValueError(
                    f"doc_sha256 must be non-blank for target_kind == '{self.target_kind}'"
                )
            if self.page_number is None or self.page_number < 1:
                raise ValueError(
                    f"page_number >= 1 required for target_kind == '{self.target_kind}'"
                )
            if (
                self.table_id is not None
                or self.schema_fingerprint is not None
                or self.source_column is not None
                or self.table_anchor_uri is not None
            ):
                raise ValueError(
                    "table_id, schema_fingerprint, source_column, and table_anchor_uri "
                    f"must be None for target_kind == '{self.target_kind}'"
                )
        return self


class RunCheckpointRecord(StrictModel):
    """Stateless Hold / Draft checkpoint state persisted in events_and_receipts.

    Pinned flat scalar `resume_payload` keys preserved across Step 4 holds:
    `prior_turns_used`, `prior_tokens_used`, `prior_reported_turns`,
    `prior_estimated_turns`, and `doc_browse_calls_used`.
    """

    run_id: str
    step: RunStep
    phase: str
    status: Literal["HOLD_REQUESTED", "HOLD_CHECKPOINTED", "UNCERTIFIED_DRAFT"]
    last_seq: int = Field(ge=0)
    ontology_rev_id: str | None = None
    sources_fingerprint: str
    pending_questions: list[ClarificationQuestion | HorizonQuestion] = Field(default_factory=list)
    budget_turns_used: int = Field(ge=0)
    budget_tokens_used: int = Field(ge=0)
    token_count_source: Literal["reported", "estimated"]
    resume_payload: dict[str, str | int | bool | list[str]] = Field(default_factory=dict)
    pre_steer_fallback_ref: str | None = None
    prior_v8_verdict_json: str | None = None


class ControlSignalRecord(StrictModel):
    """Persisted run control signal (pause, hint, accept-best, raise-budget, horizon, revert)."""

    signal_id: str
    run_id: str
    action: Literal["pause", "hint", "accept-best", "raise-budget", "horizon-review", "revert"]
    hint: str | None = None
    extra_turns: int | None = None
    extra_tokens: int | None = None
    extra_timeout_seconds: int | None = None
    created_at: str


class RunStreamEvent(StrictModel):
    """Single JSONL / SSE frame written to runs/<run_id>.jsonl."""

    seq: int = Field(ge=1)
    run_id: str
    ts: str
    event_type: RunEventType
    step: RunStep
    payload: dict[str, Any]


class DiscoveryProgressPayload(StrictModel):
    """Sanitized progressive Step 4 STAGE_UPDATE payload."""

    phase: Literal[
        "document_scan",
        "phase_a_glossary",
        "steward_glossary_gate",
        "phase_b_grounding",
        "phase_b_reranking",
        "phase_b_doc_enrichment",
        "phase_b_discovery",
        "review_commit",
    ]
    stage: str = Field(max_length=240)
    item_kind: Literal["shard", "table", "document", "batch", "concept"]
    item_label: str = Field(max_length=160)
    completed: int = Field(ge=0)
    total: int = Field(ge=0)
    extracted_terms_count: int = Field(default=0, ge=0)
    staged_concepts_count: int = Field(default=0, ge=0)
    recent_items: list[str] = Field(default_factory=list, max_length=50)
    turns_used: int = Field(default=0, ge=0)
    tokens_used: int = Field(default=0, ge=0)
    refresh_explorer: bool = False
    enrichment_retrieval_metrics: dict[str, int | list[str]] | None = None


class ModelingProgressPayload(StrictModel):
    """Sanitized progressive Step 6 STAGE_UPDATE payload (omits status key intentionally)."""

    phase: Literal[
        "survey",
        "synthesis",
        "l1_codemods",
        "gates",
        "v7_critic",
        "v8_horizon",
        "certify",
    ]
    stage: str = Field(max_length=240)
    stage_id: Literal["S6-01", "S6-02", "S6-03", "S6-04", "S6-05", "S6-06", "S6-07"]
    attempt: int = Field(ge=0)
    max_attempts: int = Field(ge=1)
    item_kind: Literal["shard", "codemod", "gate", "critic", "attempt", "advisory"]
    item_label: str = Field(max_length=160)
    completed: int = Field(ge=0)
    total: int = Field(ge=0)
    energy_e: int | None = None
    v1_v6_fail_count: int | None = None
    v6b_fail_count: int | None = None
    v7_score: int | None = None
    hub_count: int = Field(default=0, ge=0)
    link_count: int = Field(default=0, ge=0)
    sat_count: int = Field(default=0, ge=0)
    recent_items: list[str] = Field(default_factory=list, max_length=50)
    turns_used: int = Field(default=0, ge=0)
    tokens_used: int = Field(default=0, ge=0)
    decision_overflow_dropped: int = Field(default=0, ge=0)
    dropped_decision_ids: list[str] = Field(default_factory=list)
    delta_synthesis_plan: DeltaSynthesisPlan | None = None
    refresh_preview: bool = False


class RunEventLogPage(StrictModel):
    """Paginated slice of historical RunStreamEvent records."""

    events: list[RunStreamEvent]
    next_since_seq: int | None = None


__all__ = [
    "GLOSSARY_AUDIT_EVENT_TYPES",
    "AuditLogRecord",
    "ControlSignalRecord",
    "DiscoveryProgressPayload",
    "ExternalMcpReceipt",
    "GroundingReceipt",
    "ModelingProgressPayload",
    "OcrPageReceipt",
    "RunCheckpointRecord",
    "RunEventLogPage",
    "RunEventType",
    "RunStep",
    "RunStreamEvent",
]

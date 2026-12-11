"""Layer-1 StrictModel DTOs for structured-anchored unstructured enrichment.

Intentionally excluded from `opendv.models.__init__` to preserve the D16 token budget.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from pydantic import Field, model_validator

from opendv.models._enrichment_scan import DocumentScanDecodeResp, DocumentScanTableDecode
from opendv.models.diagnostics import DocumentCitationRef, StrictModel
from opendv.models.ontology_deltas import OntologyDelta
from opendv.models.sources import TableProfile

DocumentReadinessStatus = Literal[
    "READY",
    "PARTIAL_SCAN_UNAPPROVED",
    "BINARY_ABSENT",
    "SCAN_UNAPPROVED",
    "EMPTY_TEXT",
]
StewardControlLevel = Literal["structural", "all", "off"]
EnrichmentRiskTier = Literal["LOW_DESCRIPTIVE", "HIGH_STRUCTURAL"]
TableRoleKind = Literal[
    "entity_table",
    "wide_multi_entity_candidate",
    "lookup_enum_table",
    "junction_link_table",
]
ContradictionCheckKind = Literal[
    "ENUM_DOMAIN_MISMATCH",
    "BK_UNIQUENESS_OR_LOCK",
    "POPULATED_COL_DEPRECATION",
    "KEYLESS_VALUE_OBJECT_SPLIT",
    "PII_DISMISSAL",
]
BlindSpotKind = Literal[
    "wide_table",
    "fk_less_table",
    "competing_bks",
    "coded_column",
    "cryptic_unmapped",
]


class BlindSpotSignal(StrictModel):
    """Detected structural schema blind spot driving targeted document retrieval."""

    kind: BlindSpotKind = Field(description="Structural blind-spot category.")
    table_id: str = Field(min_length=1, description="Table identifier exhibiting the blind spot.")
    col_names: list[str] = Field(
        default_factory=list,
        description="Columns implicated in the structural blind spot.",
    )
    hint_terms: list[str] = Field(
        default_factory=list,
        description="Synthesized search hint terms for this blind spot.",
    )


class CrossClusterTableStub(StrictModel):
    """Compact summary of a table assigned to another cluster for cross-cluster linking."""

    table_id: str = Field(min_length=1, description="External cluster table identifier.")
    table_name: str = Field(min_length=1, description="External cluster physical table name.")
    pk_cols: list[str] = Field(
        default_factory=list,
        description="Primary-key column names on the external table.",
    )
    concept_names: list[str] = Field(
        default_factory=list,
        description="Preliminary concept names linked to the external table.",
    )


class ClusterAnchorInventory(StrictModel):
    """Structured per-cluster inventory used to synthesize document retrieval anchors."""

    cluster_id: str = Field(min_length=1, description="Target table cluster identifier.")
    tables: list[TableProfile] = Field(
        default_factory=list,
        description="Profiled structured tables assigned to this cluster.",
    )
    descriptions_by_table: dict[str, dict[str, str]] = Field(
        default_factory=dict,
        description="Cleaned catalog/sidecar comments keyed by table_id then column_name.",
    )
    preliminary_concepts: list[str] = Field(
        default_factory=list,
        description="Preliminary concept labels and standard hints for this cluster.",
    )
    blind_spots: list[BlindSpotSignal] = Field(
        default_factory=list,
        description="Detected structural blind spots requiring document disambiguation.",
    )
    cross_cluster_stubs: list[CrossClusterTableStub] = Field(
        default_factory=list,
        description="Compact stubs for tables in other clusters to surface hidden links.",
    )
    safe_enum_literals: dict[str, list[str]] = Field(
        default_factory=dict,
        description="Non-PII low-cardinality enum literals keyed by 'table_id.col_name'.",
    )


class RetrievedDocumentBlock(StrictModel):
    """Sanitized structural document block returned for a cluster anchor query."""

    doc_id: str = Field(min_length=1, description="Canonical attached document identifier.")
    filename: str = Field(min_length=1, description="Document filename.")
    page_number: int = Field(ge=1, description="1-based page number.")
    block_id: str = Field(min_length=1, description="ParsedDocumentIR structural block ID.")
    block_kind: str = Field(
        min_length=1,
        description="Structural block kind (heading, table, etc.).",
    )
    heading_path: list[str] = Field(
        default_factory=list,
        description="Enclosing document section heading hierarchy.",
    )
    text_sanitized: str = Field(
        description="Untrusted-text-sanitized block content for prompt egress.",
    )
    matched_anchors: list[str] = Field(
        default_factory=list,
        description="Structured anchor signals that matched this block.",
    )
    score: float = Field(ge=0.0, allow_inf_nan=False, description="Ranked retrieval score.")
    raw_char_start: int | None = Field(
        default=None,
        ge=0,
        description="Optional canonical start character offset on the normalized page.",
    )
    raw_char_end: int | None = Field(
        default=None,
        ge=0,
        description="Optional canonical exclusive end character offset on the normalized page.",
    )
    page_content_sha256: str = Field(
        min_length=1,
        description="SHA-256 digest of the canonical normalized page text.",
    )
    span_modified_by_pii_shrink: bool = Field(
        default=False,
        description="True when PII/attribution prefix stripping modified block text.",
    )
    pool_source: Literal["direct_pool", "cross_cutting_policy", "lexical_fallback"] | None = Field(
        default=None,
        description="Pooling channel that supplied this block.",
    )
    matched_channels: list[str] = Field(
        default_factory=list,
        description="Retrieval channels that contributed to matching this block.",
    )

    @model_validator(mode="after")
    def _validate_raw_char_bounds(self) -> RetrievedDocumentBlock:
        if (self.raw_char_start is None) != (self.raw_char_end is None):
            raise ValueError("raw_char_start and raw_char_end must both be set or both be None.")
        if (
            self.raw_char_start is not None
            and self.raw_char_end is not None
            and self.raw_char_end < self.raw_char_start
        ):
            raise ValueError("raw_char_end must be >= raw_char_start.")
        return self


class EnrichmentRetrievalMetrics(StrictModel):
    """Telemetry counters emitted during structured-anchored document block retrieval."""

    docs_indexed: int = Field(default=0, ge=0, description="Documents indexed during retrieval.")
    blocks_scanned: int = Field(default=0, ge=0, description="Document blocks evaluated.")
    blocks_returned: int = Field(default=0, ge=0, description="Blocks returned after capping.")
    blocks_dropped_pii: int = Field(
        default=0,
        ge=0,
        description="Blocks dropped due to PII/redacted-placeholder overlap.",
    )
    pages_skipped_unapproved_scan: int = Field(
        default=0,
        ge=0,
        description="Scanned pages excluded because they were not in approved_scan_pages.",
    )
    blocks_stripped_boilerplate: int = Field(
        default=0,
        ge=0,
        description="Repeating PDF header/footer/page-number blocks suppressed during indexing.",
    )
    windows_synthesized: int = Field(
        default=0,
        ge=0,
        description="Topical windows synthesized for heading-less document blocks.",
    )
    abbreviations_mined_count: int = Field(
        default=0,
        ge=0,
        description="Unique corpus abbreviation pairs mined during indexing.",
    )
    ocr_pages_hydrated: int = Field(
        default=0,
        ge=0,
        description="Approved OCR pages hydrated onto document blocks.",
    )
    ocr_pages_approved_missing_receipt: int = Field(
        default=0,
        ge=0,
        description="Approved scan pages missing an OCR receipt artifact.",
    )
    blocks_shrunk_pii: int = Field(
        default=0,
        ge=0,
        description="Blocks segmented cleanly around PII/attribution spans without full drop.",
    )
    control_chars_scrubbed: int = Field(
        default=0,
        ge=0,
        description="Benign zero-width or control characters stripped during egress sanitization.",
    )
    blocks_trimmed_budget: int = Field(
        default=0,
        ge=0,
        description="Blocks omitted after priority-tiered packet budget trimming.",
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


class StructuredEnrichmentPacket(StrictModel):
    """Bounded PII-safe document evidence packet anchored to one structured cluster."""

    cluster_id: str = Field(min_length=1, description="Target table cluster identifier.")
    blind_spots: list[BlindSpotSignal] = Field(
        default_factory=list,
        description="Structural blind spots targeted by this enrichment packet.",
    )
    blocks: list[RetrievedDocumentBlock] = Field(
        default_factory=list,
        description="Ranked, sanitized structural document blocks within budget caps.",
    )
    cross_cutting_block_ids: list[str] = Field(
        default_factory=list,
        description="Block IDs hoisted into shared GroundingResponse.cross_cutting_blocks.",
    )
    metrics: EnrichmentRetrievalMetrics = Field(
        default_factory=EnrichmentRetrievalMetrics,
        description="Retrieval and privacy/OCR gating telemetry counters.",
    )


class EnrichmentCitationProposal(StrictModel):
    """Proposed verbatim document citation targeting a block or page for Gate V4 verification."""

    doc_id: str = Field(min_length=1, description="Canonical attached document identifier.")
    page_number: int = Field(ge=1, description="1-based page number.")
    block_id: str | None = Field(
        default=None,
        description="Optional ParsedDocumentIR block_id scoping initial span lookup.",
    )
    verbatim_quote: str = Field(min_length=1, description="Proposed verbatim quote substring.")
    occurrence: int | None = Field(
        default=None,
        ge=1,
        description="Optional 1-based occurrence index resolved deterministically when omitted.",
    )


class EnrichmentProposedOp(StrictModel):
    """Single proposed OntologyDelta paired with Gate V4 citation proposals."""

    op: OntologyDelta = Field(description="Proposed declarative OntologyDelta operation.")
    citation_proposals: list[EnrichmentCitationProposal] = Field(
        default_factory=list,
        description="Document citation proposals supporting this operation.",
    )


class EnrichmentDeltaBatch(StrictModel):
    """Batch of enrichment delta operations submitted for Gate V4 verification and projection."""

    ops: list[EnrichmentProposedOp] = Field(
        default_factory=list,
        description="Ordered list of proposed enrichment operations and citations.",
    )


class RejectedEnrichmentClaim(StrictModel):
    """Structured per-claim diagnostic emitted when an enrichment citation or op fails."""

    op_index: int = Field(ge=0, description="0-based index of the rejected op in the input batch.")
    op_type: str = Field(description="OntologyDelta op_type of the rejected claim.")
    target_pointer: str = Field(description="Canonical target URI/attribute/citation pointer.")
    error_code: str = Field(description="Typed ErrorCode string explaining the rejection.")
    message: str = Field(description="Human-readable rejection explanation.")
    fix_hint: str = Field(description="Actionable per-field remediation hint for the caller.")


class EnrichmentVerificationMetrics(StrictModel):
    """Telemetry counters emitted during Gate V4 citation verification and risk projection."""

    citations_verified: int = Field(default=0, ge=0, description="Citations resolved by Gate V4.")
    citations_rejected_v4: int = Field(
        default=0,
        ge=0,
        description="Citations quarantined for unresolved Gate V4 spans.",
    )
    deltas_low_descriptive: int = Field(
        default=0,
        ge=0,
        description="Verified deltas classified as LOW_DESCRIPTIVE.",
    )
    deltas_high_structural: int = Field(
        default=0,
        ge=0,
        description="Verified deltas classified as HIGH_STRUCTURAL.",
    )
    deltas_lock_downgraded: int = Field(
        default=0,
        ge=0,
        description="Wave N+1 deltas downgraded into Steward advisories on lock collision.",
    )
    deltas_rejected: int = Field(
        default=0,
        ge=0,
        description="Claims rejected during citation or delta verification.",
    )


class TableRoleHint(StrictModel):
    """Deterministic table classification hint guiding DV 2.0 modeling."""

    table_id: str = Field(min_length=1, description="Profiled table identifier.")
    role: TableRoleKind = Field(description="Classified structural table role.")
    reasons: list[str] = Field(
        default_factory=list,
        description="Shape and containment signals backing the role classification.",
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
        description="Canonical start character offset when intact post-sanitization.",
    )
    raw_char_end: int | None = Field(
        default=None,
        ge=0,
        description="Canonical exclusive end character offset when intact post-sanitization.",
    )
    page_content_sha256: str = Field(
        min_length=1,
        description="SHA-256 digest of the canonical normalized page text.",
    )
    span_modified_by_pii_shrink: bool = Field(
        default=False,
        description="True when PII/attribution prefix stripping modified block text.",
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


class ContradictionProvenance(StrictModel):
    """Server-verified schema-vs.-prose contradiction provenance record."""

    op_index: int | None = Field(
        default=None,
        ge=0,
        description="Optional 0-based op index correlating provenance to a batch claim.",
    )
    check_id: ContradictionCheckKind = Field(description="Deterministic contradiction check ID.")
    disposition: Literal["STAGED_HIGH_STRUCTURAL", "REJECTED"] = Field(
        description="Server governance disposition for the contradicted claim.",
    )
    table_id: str = Field(min_length=1, description="Profiled table identifier involved.")
    column_name: str | None = Field(
        default=None,
        description="Profiled column name involved when column-scoped.",
    )
    schema_fact: str = Field(description="Deterministic structured profile or lock fact.")
    prose_claim: str = Field(description="Contradictory claim or excerpt from proposed delta/docs.")
    citation: DocumentCitationRef | None = Field(
        default=None,
        description="Optional verified document citation backing the prose claim.",
    )


class EnrichmentProjectionResult(StrictModel):
    """Mode-1 / pre-staging verification and risk-tiered projection outcome."""

    auto_staged_deltas: list[OntologyDelta] = Field(
        default_factory=list,
        description="Verified deltas eligible for bulk approval under current steward control.",
    )
    steward_review_deltas: list[OntologyDelta] = Field(
        default_factory=list,
        description="Verified deltas requiring explicit per-item Steward sign-off.",
    )
    blocked_review_deltas: list[OntologyDelta] = Field(
        default_factory=list,
        description="Flagged structural/anti-pattern deltas withheld under steward_control='off'.",
    )
    contradictions: list[ContradictionProvenance] = Field(
        default_factory=list,
        description="Detected schema-vs.-prose contradiction provenance records.",
    )
    lock_advisories: list[str] = Field(
        default_factory=list,
        description="Wave N+1 EvolutionLockSpec collision advisories or crosswalk hints.",
    )
    rejected_claims: list[RejectedEnrichmentClaim] = Field(
        default_factory=list,
        description="Per-claim Gate V4 or delta validation diagnostics.",
    )
    metrics: EnrichmentVerificationMetrics = Field(
        default_factory=EnrichmentVerificationMetrics,
        description="Citation verification, risk classification, and lock downgrade counters.",
    )


__all__ = [
    "BlindSpotKind",
    "BlindSpotSignal",
    "ClusterAnchorInventory",
    "ContradictionCheckKind",
    "ContradictionProvenance",
    "CrossClusterTableStub",
    "DocumentBrowseHit",
    "DocumentBrowseResp",
    "DocumentBrowseSection",
    "DocumentReadinessStatus",
    "DocumentScanDecodeResp",
    "DocumentScanTableDecode",
    "EnrichmentCitationProposal",
    "EnrichmentDeltaBatch",
    "EnrichmentProjectionResult",
    "EnrichmentProposedOp",
    "EnrichmentRetrievalMetrics",
    "EnrichmentRiskTier",
    "EnrichmentVerificationMetrics",
    "RejectedEnrichmentClaim",
    "RetrievedDocumentBlock",
    "StewardControlLevel",
    "StructuredEnrichmentPacket",
    "TableRoleHint",
    "TableRoleKind",
    "aggregate_retrieval_metrics",
]

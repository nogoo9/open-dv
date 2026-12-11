"""Layer-1 Pydantic v2 wire DTOs for Workspace Visibility, Provenance & Sample Proof."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from opendv.models.diagnostics import (
    DocumentCitationRef,
    ExternalMcpEvidenceRef,
    HorizonCriticVerdict,
    StrictModel,
)
from opendv.models.enrichment import ContradictionProvenance, EnrichmentRiskTier
from opendv.models.grounding_ext import GlossaryPatchOp
from opendv.models.ontology import ColumnExclusionSpec, ExternalMapping
from opendv.models.ontology_deltas import OntologyDelta
from opendv.models.project import DbtSqlDialect, ReviewFlagKind, TentativeMatchSpec
from opendv.models.sources import TableIndexEntry
from opendv.models.vault_ir import PortableLogicalType, format_portable_logical_type

OntologyGroundingSource = Literal["fibo", "glossary", "inferred", "mixed"]
SourceOriginKind = Literal["structured", "unstructured", "mixed"]
UiConfidenceTier = Literal["HIGH_CONFIDENCE", "NEEDS_REVIEW", "CUSTOM_CONCEPT", "QUARANTINED"]
VaultZoneId = Literal["Z0", "Z1", "Z2", "Z3", "Z4"]
DvEntityRole = Literal[
    "bronze",
    "ref",
    "staging",
    "hub",
    "link",
    "t_link",
    "sal",
    "sat",
    "sat_ext",
    "sat_ai",
    "mas",
    "esat",
    "sat_pii",
    "pit",
    "bridge",
    "mart_view",
]
MatchConfidence = Literal["exact_column", "table_level_inferred"]
ScorecardGateId = Literal["V1", "V2", "V3", "V4", "V5", "V6", "V6b"]
ScorecardStatus = Literal[
    "PASS",
    "FAIL",
    "WAIVED",
    "ADVISORY",
    "SKIPPED",
    "DISABLED_BY_USER",
    "NOT_APPLICABLE",
]
FragilityCategory = Literal[
    "HUB_KEY_TIER",
    "SINGLE_ACTIVE_SAT",
    "CARDINALITY_LOCK",
    "LINK_ARITY",
    "NUMERIC_PRECISION",
    "BITEMPORAL_GAP",
    "DEMOTED_NATURAL_KEY",
    "CLOSED_ENUM",
]
EvoRuleId = Literal[
    "EVO-01",
    "EVO-02",
    "EVO-03",
    "EVO-04",
    "EVO-05",
    "EVO-06",
    "EVO-07",
    "EVO-08",
]
SampleRowAnnotation = Literal[
    "NORMAL",
    "ZERO_KEY_UNKNOWN",
    "ZERO_KEY_MISSING",
    "GHOST_RECORD",
]


class FreshnessEnvelope(StrictModel):
    """Canonical staleness and provenance metadata derived from build_input_provenance()."""

    project_id: str
    wave_id: str
    wave_status: Literal["OPEN", "SEALED"]
    ontology_rev_id: str | None = None
    vault_ir_rev_id: str | None = None
    vault_ir_sha256: str | None = None
    sources_fingerprint: str
    unmodeled_source_ids: list[str] = Field(default_factory=list)
    last_certified_at: str | None = None
    is_stale: bool
    stale_reasons: list[str] = Field(default_factory=list)
    elapsed_ms: int = Field(default=0, ge=0)


class PageMeta(StrictModel):
    """Pagination cursor metadata and facet bucket counts."""

    total: int = Field(ge=0)
    limit: int = Field(default=50, ge=1, le=200)
    offset: int = Field(default=0, ge=0)
    has_more: bool
    facets: dict[str, dict[str, int]] = Field(default_factory=dict)


class TableIndexPageResp(StrictModel):
    """Paginated source table index projection returned for Stage 1 catalogs."""

    page: PageMeta
    items: list[TableIndexEntry]


class OntologyGlossaryResp(StrictModel):
    """Project glossary state for Stage 2 Draft Glossary & Holds view."""

    freshness: FreshnessEnvelope
    status: Literal["ACTIVE", "DRAFT_PENDING", "EMPTY"]
    provenance: Literal["local_steward_pinned", "imported_unverified", "none"]
    active_yaml: str | None = None
    active_sha256: str | None = None
    draft_yaml: str | None = None
    draft_sha256: str | None = None
    draft_kind: Literal["draft", "patch"] | None = None
    draft_approval_status: Literal["PENDING_STEWARD_APPROVAL", "APPROVED", "REJECTED"] | None = None
    patch_operations: list[GlossaryPatchOp] = Field(default_factory=list)
    draft_merged_preview_yaml: str | None = None


ColumnAccountabilityState = Literal[
    "MAPPED",
    "CONFIRMED_EXCLUSION",
    "STAGED_UNACCEPTED",
    "NEEDS_CONFIRMATION",
    "SUGGESTED_EXCLUSION",
    "UNMAPPED",
]


class ColumnAccountabilityEntry(StrictModel):
    """Per-column Stage 2 mapping and exclusion accountability status."""

    source_id: str
    table_id: str
    col_name: str
    state: ColumnAccountabilityState
    sql_type: str = "VARCHAR"
    logical_type: PortableLogicalType = "UTF8_STRING"
    nullable: bool = True
    is_pii: bool = False
    mapped_concept_uris: list[str] = Field(default_factory=list)
    mapped_relationship_uris: list[str] = Field(default_factory=list)
    mapped_enum_uris: list[str] = Field(default_factory=list)
    suggested_category: Literal["technical_surrogate", "system_audit_metadata"] | None = None
    suggested_rationale: str | None = None
    exclusion: ColumnExclusionSpec | None = None
    staged_candidate_ids: list[str] = Field(default_factory=list)
    tentative_candidate_id: str | None = None
    tentative_concept_uri: str | None = None
    tentative_ops: list[dict[str, Any]] = Field(default_factory=list)
    tentative_match: TentativeMatchSpec | None = None


class ColumnAccountabilityResp(StrictModel):
    """Stage 2 source-column accountability summary and commit gate status."""

    freshness: FreshnessEnvelope
    commit_allowed: bool
    total_columns: int = Field(ge=0)
    mapped_count: int = Field(ge=0)
    confirmed_exclusion_count: int = Field(ge=0)
    staged_unaccepted_count: int = Field(default=0, ge=0)
    needs_confirmation_count: int = Field(default=0, ge=0)
    suggested_exclusion_count: int = Field(ge=0)
    unmapped_count: int = Field(ge=0)
    entries: list[ColumnAccountabilityEntry] = Field(default_factory=list)


class OntologyAccountabilityPreviewReq(StrictModel):
    """Read-only draft preview payload for POST /ontology/accountability."""

    base_revision_id: str | None = None
    operations: list[OntologyDelta] | None = None
    yaml_text: str | None = None
    confirmed_exclusions: list[ColumnExclusionSpec] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_at_most_one_draft(self) -> OntologyAccountabilityPreviewReq:
        if self.operations is not None and self.yaml_text is not None:
            raise ValueError("Provide at most one of yaml_text or operations")
        return self


class ConceptAttrSpec(StrictModel):
    """Flattened attribute specification on an ontology concept detail response."""

    name: str
    logical_type: str
    sql_type_hint: str | None = None
    nullable: bool = True
    is_business_key: bool = False
    is_pii: bool = False
    description: str | None = None
    synonyms: list[str] = Field(default_factory=list)
    source_citations: list[DocumentCitationRef] = Field(default_factory=list)
    origin: Literal["committed", "staged"] = "committed"

    @field_validator("logical_type", mode="before")
    @classmethod
    def _normalize_logical_type(cls, value: Any) -> str:
        return format_portable_logical_type(value)

    def apply_patch(self, patch: Mapping[str, Any]) -> ConceptAttrSpec:
        """Return a patched ConceptAttrSpec re-validated through StrictModel rules."""
        return type(self).model_validate(self.model_dump() | dict(patch))


class ConceptRelSpec(StrictModel):
    """Directed relationship link attached to an ontology concept."""

    relationship_uri: str
    relationship_name: str
    source_concept_uri: str
    target_concept_uri: str
    cardinality: str
    target_link: str
    direction: Literal["outgoing", "incoming"]
    source_citations: list[DocumentCitationRef] = Field(default_factory=list)


class TableBindingSpec(StrictModel):
    """Structured table-column binding projected onto an ontology concept."""

    source_id: str
    table_id: str
    col_name: str
    attribute_name: str | None = None
    match_confidence: MatchConfidence = "exact_column"


class TentativeConceptItem(StrictModel):
    """Single tentative ambiguous (r8) column candidate paired with its ops and match metadata."""

    candidate_id: str
    ops: list[dict[str, Any]] = Field(default_factory=list)
    match: TentativeMatchSpec


class OntologyConceptSummary(StrictModel):
    """Lightweight summary row for committed or staged ontology concepts."""

    concept_uri: str
    concept_name: str
    cluster: str
    layer: Literal["committed", "staged"]
    grounding_source: OntologyGroundingSource
    source_origin: SourceOriginKind
    confidence_tier: UiConfidenceTier | None = None
    key_tier: str
    bkcc: str | None = None
    attr_count: int = Field(ge=0)
    rel_count: int = Field(ge=0)
    binding_count: int = Field(ge=0)
    is_locked: bool
    has_staged_updates: bool = False
    candidate_ids: list[str] = Field(default_factory=list)
    item_kind: Literal["concept", "enumeration"] = "concept"
    code_count: int = Field(default=0, ge=0)
    review_flags: list[ReviewFlagKind] = Field(default_factory=list)
    pending_confirmation_count: int = Field(default=0, ge=0)
    risk_tier: EnrichmentRiskTier | None = None


class OntologyConceptsPageResp(StrictModel):
    """Paginated concept catalog or Extracted Evidence staged inbox."""

    freshness: FreshnessEnvelope
    page: PageMeta
    items: list[OntologyConceptSummary]


class OntologyConceptDetailResp(StrictModel):
    """Entity-scoped concept detail with bindings, citations, neighbors, and read-only YAML."""

    freshness: FreshnessEnvelope
    summary: OntologyConceptSummary
    description: str
    synonyms: list[str] = Field(default_factory=list)
    attributes: list[ConceptAttrSpec] = Field(default_factory=list)
    relationships: list[ConceptRelSpec] = Field(default_factory=list)
    table_bindings: list[TableBindingSpec] = Field(default_factory=list)
    document_citations: list[DocumentCitationRef] = Field(default_factory=list)
    neighbor_uris: list[str] = Field(default_factory=list)
    scoped_yaml: str
    has_staged_updates: bool = False
    candidate_ids: list[str] = Field(default_factory=list)
    staged_ops: list[dict[str, Any]] = Field(default_factory=list)
    grounding_path: Literal["PATH_A1", "PATH_A2", "PATH_B1", "PATH_B2"] | None = None
    bm25_score: float | None = None
    external_mappings: list[ExternalMapping] = Field(default_factory=list)
    mcp_evidence: list[ExternalMcpEvidenceRef] = Field(default_factory=list)
    item_kind: Literal["concept", "enumeration"] = "concept"
    code_count: int = Field(default=0, ge=0)
    review_flags: list[ReviewFlagKind] = Field(default_factory=list)
    tentative_items: list[TentativeConceptItem] = Field(default_factory=list)
    contradictions: list[ContradictionProvenance] = Field(default_factory=list)


class EntityColumnSpec(StrictModel):
    """Column specification inside a Data Vault entity detail view."""

    col_name: str
    sql_type: str
    role: str
    nullable: bool = True
    is_pii: bool = False
    source_cols: list[str] = Field(default_factory=list)


class VaultEntitySummary(StrictModel):
    """Summary row for a Z0-Z4 Data Vault entity."""

    entity_name: str
    zone: VaultZoneId
    dv_role: DvEntityRole
    parent_or_hub: str | None = None
    col_count: int = Field(ge=0)
    is_pii: bool
    is_planned_concept: bool = False
    wave_tag: str | None = None
    plain_summary: str


class VaultEntitiesPageResp(StrictModel):
    """Paginated Data Vault entity catalog response."""

    freshness: FreshnessEnvelope
    page: PageMeta
    items: list[VaultEntitySummary]


class VaultEntityDetailResp(StrictModel):
    """Entity-scoped Vault detail including plain-English rationale, DDL, DML, and IR."""

    freshness: FreshnessEnvelope
    summary: VaultEntitySummary
    why_plain_english: str
    query_hint_sql: str
    columns: list[EntityColumnSpec]
    neighbor_entities: list[str]
    dialect: DbtSqlDialect
    scoped_ddl: str
    scoped_dml: str
    scoped_ir_json: dict[str, Any]


class LineageNodeSpec(StrictModel):
    """Node in the <=60-node 3-hop Source -> Concept -> DV Entity lineage graph."""

    node_id: str
    label: str
    layer: Literal["source", "concept", "Z0", "Z1", "Z2", "Z3", "Z4"]
    dv_role: str | None = None
    is_focus: bool = False


class LineageEdgeSpec(StrictModel):
    """Directed lineage edge carrying column vs table-inferred match confidence."""

    edge_id: str
    source_node_id: str
    target_node_id: str
    match_confidence: MatchConfidence


class LineageRowSpec(StrictModel):
    """Tabular column-level traceability row for Stage 3 Lineage & WCAG fallback."""

    source_id: str
    table_id: str
    source_col: str
    concept_uri: str | None = None
    concept_name: str | None = None
    dv_entity: str | None = None
    dv_zone: VaultZoneId | None = None
    dv_col: str | None = None
    match_confidence: MatchConfidence


class VaultLineageResp(StrictModel):
    """Bounded 3-hop lineage slice and triage gap counters."""

    freshness: FreshnessEnvelope
    page: PageMeta
    focus_entity: str | None = None
    nodes: list[LineageNodeSpec]
    edges: list[LineageEdgeSpec]
    rows: list[LineageRowSpec]
    unmapped_count: int = Field(ge=0)
    omitted_count: int = Field(ge=0)
    unmapped_columns: list[str] = Field(default_factory=list)
    omitted_columns: list[str] = Field(default_factory=list)
    planned_concepts: list[str] = Field(default_factory=list)


class ScorecardCheckRow(StrictModel):
    """Single deterministic verification rule row in Gate V1-V6b Scorecard."""

    gate: ScorecardGateId
    rule_id: str
    title: str
    severity: Literal["BLOCKER", "WARNING", "INFO"]
    status: ScorecardStatus
    source_layer: Literal["project_sqlite", "runtime_sqlite"]
    waivable: bool
    waiver_id: str | None = None
    entity_refs: list[str] = Field(default_factory=list)
    plain_reason: str
    conflicting_decision_ids: list[str] = Field(default_factory=list)


class VaultScorecardResp(StrictModel):
    """Rule Scorecard combining live symbolic V1-V5/V6b checks with runtime V6 results."""

    freshness: FreshnessEnvelope
    page: PageMeta
    checks: list[ScorecardCheckRow]
    summary_counts: dict[str, int]


class ConstraintFragilityItem(StrictModel):
    """Tier-A deterministic schema evolution fragility item."""

    item_id: str
    category: FragilityCategory
    entity_name: str
    constraint_anchor: str
    limit_summary: str
    breaking_business_shape: str
    impact: str
    recommended_fix: str


class EvoGuaranteeItem(StrictModel):
    """Documented EVO-01..08 safe non-breaking absorption guarantee."""

    evo_id: EvoRuleId
    title: str
    mechanism: str
    applies_to_entities: list[str] = Field(default_factory=list)


class VaultFragilityResp(StrictModel):
    """Constraint Fragility & Future-Proofing lens with opt-in Tier-B V8 status."""

    freshness: FreshnessEnvelope
    page: PageMeta
    items: list[ConstraintFragilityItem]
    safe_absorptions: list[EvoGuaranteeItem]
    tier_b_v8_status: Literal["AVAILABLE", "NOT_RUN", "EXPIRED_RUNTIME", "LOCKED_SEALED"]
    v8_run_id: str | None = None
    v8_verdict: HorizonCriticVerdict | None = None


class SampleProofReq(StrictModel):
    """Request payload for Stage 3 :memory: DuckDB Sample-Row Proof trace."""

    wave_id: str | None = None
    scope_type: Literal["entity", "cluster"] = "entity"
    focus_entity: str | None = None
    cluster: str | None = None
    max_rows_per_table: int = Field(default=15, ge=1, le=15)
    max_tables: int = Field(default=20, ge=1, le=20)
    sample_data_mode: Literal["synthetic", "real_masked"] = "real_masked"

    @model_validator(mode="after")
    def _validate_scope_fields(self) -> SampleProofReq:
        if self.scope_type == "cluster" and not (self.cluster or "").strip():
            raise ValueError("cluster must be non-empty when scope_type is 'cluster'.")
        return self


class SampleProofTableTrace(StrictModel):
    """Single table sample execution trace with PII mask & special-row annotations."""

    entity_name: str
    zone: VaultZoneId
    columns: list[str]
    rows: list[dict[str, Any]]
    masked_cols: list[str] = Field(default_factory=list)
    row_annotations: dict[int, SampleRowAnnotation] = Field(default_factory=dict)


class SampleRowLineageLink(StrictModel):
    """Cross-zone sample row lineage link keyed by hash key or business key."""

    source_entity: str
    source_row_idx: int = Field(ge=0)
    target_entity: str
    target_row_indices: list[int]
    via_key: str


class SampleProofResp(StrictModel):
    """Response payload from bounded :memory: DuckDB Sample-Row Proof runner."""

    freshness: FreshnessEnvelope
    cache_status: Literal["HIT", "COMPUTED", "STALE_CACHE_MISS"]
    data_badge: Literal["REAL_SAMPLE", "SYNTHETIC_EDGE"]
    badge_label: str
    trace_id: str
    included_tables: list[str]
    truncated_neighbors: list[str]
    tables: list[SampleProofTableTrace]
    row_links: list[SampleRowLineageLink]
    elapsed_ms: int = Field(ge=0)


__all__ = [
    "ColumnAccountabilityEntry",
    "ColumnAccountabilityResp",
    "ColumnAccountabilityState",
    "ConceptAttrSpec",
    "ConceptRelSpec",
    "ConstraintFragilityItem",
    "DvEntityRole",
    "EntityColumnSpec",
    "EvoGuaranteeItem",
    "EvoRuleId",
    "FragilityCategory",
    "FreshnessEnvelope",
    "LineageEdgeSpec",
    "LineageNodeSpec",
    "LineageRowSpec",
    "MatchConfidence",
    "OntologyAccountabilityPreviewReq",
    "OntologyConceptDetailResp",
    "OntologyConceptSummary",
    "OntologyConceptsPageResp",
    "OntologyGlossaryResp",
    "OntologyGroundingSource",
    "PageMeta",
    "SampleProofReq",
    "SampleProofResp",
    "SampleProofTableTrace",
    "SampleRowAnnotation",
    "SampleRowLineageLink",
    "ScorecardCheckRow",
    "ScorecardGateId",
    "ScorecardStatus",
    "SourceOriginKind",
    "TableBindingSpec",
    "TableIndexPageResp",
    "TentativeConceptItem",
    "UiConfidenceTier",
    "VaultEntitiesPageResp",
    "VaultEntityDetailResp",
    "VaultEntitySummary",
    "VaultFragilityResp",
    "VaultLineageResp",
    "VaultScorecardResp",
    "VaultZoneId",
]

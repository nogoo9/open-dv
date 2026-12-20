"""Wire DTOs for Step 6 Vault Synthesis, Horizon Critic, Guided UX, and Step 7 Storage."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, field_validator

from opendv.models.conformance import (
    EnterpriseCrosswalkContractSpec,
    MountEmissionMode,
)
from opendv.models.diagnostics import (
    AntiPatternJustification,
    BucketAOperator,
    BucketAOperatorCall,
    ClarificationQuestion,
    HorizonCriticVerdict,
    HorizonOptionSpec,
    HorizonQuestion,
    StrictModel,
    VerifierDiagnostic,
)
from opendv.models.enrichment import DocumentScanTableDecode
from opendv.models.events import ModelingProgressPayload
from opendv.models.grounding_ext import CatalogDescriptionBundle
from opendv.models.grounding_packets import ContainmentDiagnostics
from opendv.models.merkle import DeltaSynthesisPlan
from opendv.models.modeling_preferences import (
    ModelingPreferences,
    NextActionEnum,
    PkContainmentOverlap,
)
from opendv.models.policy import CegarPolicy
from opendv.models.project import DbtSqlDialect, TargetManifest
from opendv.models.sources import DocumentMap, SourceProfile
from opendv.models.vault_ir import DraftVaultIR
from opendv.models.wire_dtos_visibility import (
    FreshnessEnvelope,
    LineageEdgeSpec,
    LineageNodeSpec,
    PageMeta,
    VaultEntitySummary,
    VaultZoneId,
)


class VaultBuildReq(StrictModel):
    """Request payload for POST /api/v1/projects/{id}/runs."""

    policy: CegarPolicy | None = None
    cdc_volatility_by_table: dict[str, dict[str, float]] | None = None
    fk_turnover_by_table: dict[str, dict[str, float]] | None = None
    real_row_proving: bool | None = None
    business_context_hints: str | None = Field(default=None, max_length=12_000)
    wave_id: str | None = None
    seal: bool = False
    full_rebuild: bool = False
    explain_scope: bool = False
    interrupts_mode: Literal["auto", "advisory_only"] = "auto"


class MountedEpochDiff(StrictModel):
    """Epoch and port compatibility diff for one mounted upstream entity contract."""

    upstream_project_id: str
    entity_name: str
    mount_role: MountEmissionMode
    mounted_epoch: int = Field(ge=0)
    mounted_wave_number: int = Field(ge=1)
    available_epoch: int | None = Field(default=None, ge=0)
    available_wave_number: int | None = Field(default=None, ge=1)
    advisory: str | None = None
    is_breaking: bool = False
    breaking_reasons: list[str] = Field(default_factory=list)
    added_ports: list[str] = Field(default_factory=list)
    removed_ports: list[str] = Field(default_factory=list)
    changed_ports: list[str] = Field(default_factory=list)


class ExplainScopeResp(StrictModel):
    """Dry-run impact scope breakdown returned by explain_run_scope / --explain-scope."""

    dirty_tables: list[str] = Field(default_factory=list)
    clean_tables: list[str] = Field(default_factory=list)
    invalidated_z3: list[str] = Field(default_factory=list)
    estimated_shards: int = Field(default=0, ge=0)
    estimated_tokens: int = Field(default=0, ge=0)
    impacted_clusters: list[str] = Field(default_factory=list)
    dirty_entities: list[str] = Field(default_factory=list)
    carried_forward_entities: list[str] = Field(default_factory=list)
    skip_stage3a: bool = False
    has_zone3_consumer: bool = False
    full_rebuild: bool = False
    mounted_epoch_diffs: list[MountedEpochDiff] = Field(default_factory=list)


class WaiverSubmitReq(StrictModel):
    """Steward V6b waiver submission payload."""

    waiver_id: str
    rule_id: str
    entity_name: str
    rationale: str
    wave_id: str | None = None
    linked_decision_ids: list[str] = Field(default_factory=list)

    @field_validator("rationale")
    @classmethod
    def _validate_rationale_len(cls, v: str) -> str:
        if len(v.strip()) < 20:
            raise ValueError("Waiver rationale must be at least 20 non-whitespace characters")
        return v


class VaultVerifyResp(StrictModel):
    """Response for POST /api/v1/projects/{id}/vault/verify."""

    passed: bool
    diagnostics: list[VerifierDiagnostic]


class HorizonActionReq(StrictModel):
    """Request payload for POST /api/v1/projects/{id}/runs/{rid}/horizon."""

    action: Literal["accept", "steer", "revert"]
    answers: dict[str, str] = Field(default_factory=dict)
    notes: str = ""
    added_fields: list[str] = Field(default_factory=list)
    wave_id: str | None = None
    entity_names: list[str] = Field(default_factory=list)
    brk_code: str | None = None


class SemanticCriticSubscores(StrictModel):
    """Multi-axis M-MAD rubric subscores (0..100) bounding Gate V7 headline scores."""

    entity_grain_fidelity: int = Field(ge=0, le=100)
    relationship_role_semantics: int = Field(ge=0, le=100)
    temporal_bitemporal_rigor: int = Field(ge=0, le=100)
    privacy_governance_isolation: int = Field(ge=0, le=100)
    analytical_survivorship_readiness: int = Field(ge=0, le=100)


class SemanticCriticVerdict(StrictModel):
    """V7 Semantic Critic scoring verdict."""

    score: int = Field(ge=0, le=100)
    findings: list[str] = Field(default_factory=list)
    accepted_waiver_ids: list[str] = Field(default_factory=list)
    interrupt_questions: list[ClarificationQuestion] = Field(default_factory=list, max_length=3)
    subscores: SemanticCriticSubscores | None = None
    rejected_waivers: dict[str, str] = Field(default_factory=dict)
    audited_cluster_count: int = Field(default=1, ge=1)
    entity_coverage_ratio: float = Field(default=1.0, ge=0.0, le=1.0)
    cross_provider_paired: bool = False


class AttemptSnapshotSpec(StrictModel):
    """Per-attempt CEGAR snapshot persisted in events_and_receipts."""

    attempt: int = Field(ge=0)
    ir_sha256: str | None = None
    energy_e: int | None = None
    v7_score: int | None = None
    diagnostics: list[VerifierDiagnostic] = Field(default_factory=list)
    draft_ir: DraftVaultIR | None = None
    entity_counts: dict[str, int] = Field(default_factory=dict)
    summary_json: dict[str, Any] = Field(default_factory=dict)
    horizon_verdict: HorizonCriticVerdict | None = None


def draft_ir_snapshot_meta(draft_ir: DraftVaultIR) -> tuple[dict[str, int], dict[str, Any]]:
    """Compute compact entity_counts and summary_json metadata for a DraftVaultIR."""
    counts = {
        "staging_specs": len(draft_ir.staging_specs),
        "hubs": len(draft_ir.hubs),
        "links": len(draft_ir.links),
        "satellites": len(draft_ir.satellites),
        "pits": len(draft_ir.pits),
        "bridges": len(draft_ir.bridges),
        "business_rule_sats": len(draft_ir.business_rule_sats),
        "mounted_contracts": len(draft_ir.mounted_contracts),
        "column_triage": len(draft_ir.column_triage),
    }
    summary: dict[str, Any] = {
        "project_id": draft_ir.project_id,
        "ontology_version": draft_ir.ontology_version,
        "wave_number": draft_ir.wave_number,
        "entity_counts": counts,
    }
    return counts, summary


class GuidedEntityCardSpec(StrictModel):
    """Plain-English business entity card for Step 6 Guided view."""

    entity_id: str
    title: str
    badge_label: str
    summary: str
    change_impact: Literal[
        "FLEXIBLE",
        "LOCK_IN",
        "PRIVACY_ISOLATED",
        "COMPANION_TABLE",
        "BUSINESS_READY",
    ]


class GuidedTableExplainerSpec(StrictModel):
    """Plain-English table existence and flexibility explainer."""

    business_purpose: str
    history_protection: str
    flexible_here: str
    lock_in_contrast: str


class GuidedWaiverTargetSpec(StrictModel):
    """Target binding for a plain-English V6b waiver card."""

    waiver_id: str
    rule_id: str
    entity_name: str


class GuidedDecisionCard(StrictModel):
    """Plain-English Steward decision card across Step 4, Step 6 Hold, V6b, and Horizon."""

    card_id: str
    source_step: Literal["step4", "step6_hold", "step6_v6b", "step6_horizon"]
    title: str
    plain_summary: str
    why_it_matters: str
    lock_in_option_label: str
    flexible_option_label: str
    recommended_option_id: str
    options: list[HorizonOptionSpec]
    sample_evidence: list[str] = Field(default_factory=list)
    source_agent: Literal[
        "step4",
        "survey",
        "ship-vault",
        "dv-semantic-critic",
        "horizon",
        "v6b",
        "verifier",
    ] | None = None
    conflicting_decision_ids: list[str] = Field(default_factory=list)
    is_non_waivable_conflict: bool = False
    technical_details: dict[str, str | int | list[str]] = Field(default_factory=dict)


class GuidedReadinessBrief(StrictModel):
    """Plain-English wave readiness summary."""

    wave_number: int = Field(ge=1)
    certification_label: Literal["UNCERTIFIED", "CERTIFIED_FAST", "CERTIFIED"]
    confidence_summary: str
    plain_highlights: list[str] = Field(default_factory=list)
    watchlist: list[str] = Field(default_factory=list)
    blocked_reasons: list[str] = Field(default_factory=list)


class DocumentScanPoolManifest(StrictModel):
    """Persisted Stage-2 `document_scan_pool` manifest stored at seq=0 in runtime.sqlite."""

    schema_version: Literal[1] = 1
    cache_key: str
    table_guesses: list[DocumentScanTableDecode] = Field(default_factory=list)
    doc_section_digests: list[str] = Field(default_factory=list)
    cluster_pools: dict[str, list[str]] = Field(default_factory=dict)
    global_policy_section_keys: list[str] = Field(default_factory=list)
    gating_counts: dict[str, int] = Field(default_factory=dict)
    llm_calls_used: int = Field(default=0, ge=0)
    turns_used: int = Field(default=0, ge=0)
    tokens_used: int = Field(default=0, ge=0)
    fallback_triggered: bool = False


class DocumentScanPoolSummary(StrictModel):
    """Read-only projection of DocumentScanPoolManifest surfaced on GuidedRunView."""

    decoded_guesses: list[DocumentScanTableDecode] = Field(default_factory=list)
    table_doc_groups: dict[str, list[str]] = Field(default_factory=dict)
    global_policy_sections: list[str] = Field(default_factory=list)
    gating_counts: dict[str, int] = Field(default_factory=dict)


class GuidedRunView(StrictModel):
    """Complete plain-English Step 6 Guided Workbench projection."""

    headline: str
    milestone_index: int = Field(ge=0)
    steps_summary: list[str]
    decision_cards: list[GuidedDecisionCard]
    readiness_brief: GuidedReadinessBrief
    ontology_rev_id: str | None = None
    policy: CegarPolicy = "balanced"
    step4_run_id: str | None = None
    document_scan_summary: DocumentScanPoolSummary | None = None
    entities: list[GuidedEntityCardSpec] = Field(default_factory=list)
    explainers: dict[str, GuidedTableExplainerSpec] = Field(default_factory=dict)
    v6b_waiver_targets: dict[str, GuidedWaiverTargetSpec] = Field(default_factory=dict)
    technical_drawer: dict[str, str | int | list[str]] = Field(default_factory=dict)


class StorageCompileReq(StrictModel):
    """Request payload for POST /api/v1/projects/{id}/storage/compile."""

    target_id: str
    dbt_sql_dialect: DbtSqlDialect = "duckdb"
    verify_runtime: bool = False
    wave_id: str | None = None
    full_rebuild: bool = False
    include_estate_tests: bool = False
    execute_estate_tests: bool = False
    crosswalk_contracts: list[EnterpriseCrosswalkContractSpec] = Field(default_factory=list)
    core_schema_override: str | None = None
    high_water_mark: str = "1970-01-01T00:00:00Z"
    prefix_len: int = Field(default=8, ge=1, le=64)


class StorageTargetReq(StrictModel):
    """Request payload for migrate and regenerate endpoints."""

    target_id: str
    wave_id: str | None = None
    seal: bool = False
    interrupts_mode: Literal["auto", "advisory_only"] = "auto"
    full_rebuild: bool = False
    include_estate_tests: bool = False
    execute_estate_tests: bool = False
    crosswalk_contracts: list[EnterpriseCrosswalkContractSpec] = Field(default_factory=list)
    core_schema_override: str | None = None
    high_water_mark: str = "1970-01-01T00:00:00Z"
    prefix_len: int = Field(default=8, ge=1, le=64)


class ArtifactFileSpec(StrictModel):
    """Single generated DDL/DML/manifest/metadata/Parquet/dbt artifact descriptor."""

    relpath: str
    kind: Literal["ddl", "dml", "manifest", "metadata", "parquet", "dbt"]
    size_bytes: int = Field(ge=0)
    sha256: str


class TargetBundleResp(StrictModel):
    """Response payload for Step 7 compilation of a single target."""

    target_id: str
    manifest: TargetManifest
    artifacts: list[ArtifactFileSpec]


class MigrationApplyResp(StrictModel):
    """Response payload for storage migrate and regenerate."""

    target_id: str
    wave_number: int = Field(ge=1)
    rows_loaded: int = Field(ge=0)
    verified: bool


class SqlQueryReq(StrictModel):
    """Read-only SQL query payload for Step 7 DuckDB runner."""

    sql: str = Field(min_length=1)
    limit: int = Field(default=1000, ge=1, le=10000)


class SqlQueryResult(StrictModel):
    """Tabular result returned by sandboxed read-only DuckDB query runner."""

    columns: list[str]
    rows: list[list[str | int | float | bool | None]]
    row_count: int = Field(ge=0)


class ProfileBundle(StrictModel):
    """Stateless Step 2/3 profile and prioritized clarification survey bundle."""

    profiles: list[SourceProfile] = Field(default_factory=list)
    document_maps: list[DocumentMap] = Field(default_factory=list)
    pk_containment_overlaps: list[PkContainmentOverlap] = Field(default_factory=list)
    source_rows_by_table: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    table_sample_flags: dict[str, bool] = Field(default_factory=dict)
    questions: list[ClarificationQuestion] = Field(default_factory=list)
    total_candidates: int = Field(default=0, ge=0)
    returned_count: int = Field(default=0, ge=0)
    offset: int = Field(default=0, ge=0)
    remaining_count: int = Field(default=0, ge=0)
    by_priority: dict[str, int] = Field(default_factory=dict)
    catalog_metadata: dict[str, CatalogDescriptionBundle] = Field(default_factory=dict)
    containment_diagnostics: ContainmentDiagnostics | None = None


class ModelSpecResp(StrictModel):
    """Annotated schema, constraint, guide, preference, and skill spec from `opendv model spec`."""

    part: Literal["all", "schema", "guide", "preferences", "skill"] = "all"
    schemas: dict[str, Any] = Field(default_factory=dict)
    examples: dict[str, Any] = Field(default_factory=dict)
    constraints: dict[str, Any] = Field(default_factory=dict)
    guide_markdown: str | None = None
    guide_sha256: str | None = None
    preferences: ModelingPreferences | None = None
    preferences_schema: dict[str, Any] = Field(default_factory=dict)
    skill_name: str | None = None
    skill_markdown: str | None = None
    skill_sha256: str | None = None
    skill_references: list[str] = Field(default_factory=list)
    topic: str | None = None
    topic_markdown: str | None = None


class VaultStatusResp(StrictModel):
    """Project vault governance, run, open-hold, and waiver status summary."""

    project_id: str
    open_wave_id: str | None = None
    latest_sealed_wave_id: str | None = None
    active_vault_ir_rev_id: str | None = None
    certification_status: Literal["CERTIFIED_FAST", "CERTIFIED"] | None = None
    run_id: str | None = None
    status: str | None = None
    next_action: NextActionEnum | None = None
    open_holds: list[ClarificationQuestion | HorizonQuestion] = Field(default_factory=list)
    waived_rules: list[AntiPatternJustification] = Field(default_factory=list)
    freshness: FreshnessEnvelope | None = None


class DraftPreviewRecord(StrictModel):
    """Volatile run-scoped post-L1 draft snapshot stored in run_draft_previews."""

    run_id: str
    wave_number: int = Field(ge=1)
    attempt: int = Field(ge=0)
    max_attempts: int = Field(ge=1)
    energy_e: int | None = None
    v1_v6_fail_count: int = Field(default=0, ge=0)
    v6b_fail_count: int = Field(default=0, ge=0)
    v7_score: int | None = None
    certified_ir: dict[str, Any] | None = None
    ir_sha256: str | None = None
    updated_at: str


class VaultPreviewLineage(StrictModel):
    """Bounded <=60-node lineage slice for an uncertified live draft preview."""

    nodes: list[LineageNodeSpec]
    edges: list[LineageEdgeSpec]
    focus_entity: str | None = None
    truncated: bool = False
    total_nodes: int = Field(default=0, ge=0)


class VaultRunPreviewResp(StrictModel):
    """Read-only live draft preview projection returned by GET /runs/{rid}/preview."""

    is_preview: Literal[True] = True
    run_id: str
    attempt: int = Field(ge=0)
    max_attempts: int = Field(ge=1)
    energy_e: int | None = None
    v1_v6_fail_count: int = Field(default=0, ge=0)
    v6b_fail_count: int = Field(default=0, ge=0)
    v7_score: int | None = None
    zone_counts: dict[VaultZoneId, int]
    entities: list[VaultEntitySummary]
    page: PageMeta
    lineage: VaultPreviewLineage


__all__ = [
    "ArtifactFileSpec",
    "AttemptSnapshotSpec",
    "BucketAOperator",
    "BucketAOperatorCall",
    "DeltaSynthesisPlan",
    "DocumentScanPoolManifest",
    "DocumentScanPoolSummary",
    "DraftPreviewRecord",
    "ExplainScopeResp",
    "GuidedDecisionCard",
    "GuidedEntityCardSpec",
    "GuidedReadinessBrief",
    "GuidedRunView",
    "GuidedTableExplainerSpec",
    "GuidedWaiverTargetSpec",
    "HorizonActionReq",
    "HorizonCriticVerdict",
    "HorizonOptionSpec",
    "HorizonQuestion",
    "MigrationApplyResp",
    "ModelSpecResp",
    "ModelingProgressPayload",
    "MountedEpochDiff",
    "ProfileBundle",
    "SemanticCriticSubscores",
    "SemanticCriticVerdict",
    "SqlQueryReq",
    "SqlQueryResult",
    "StorageCompileReq",
    "StorageTargetReq",
    "TargetBundleResp",
    "VaultBuildReq",
    "VaultPreviewLineage",
    "VaultRunPreviewResp",
    "VaultStatusResp",
    "VaultVerifyResp",
    "WaiverSubmitReq",
    "draft_ir_snapshot_meta",
]

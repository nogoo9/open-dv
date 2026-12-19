"""Shared Layer-1 leaf models for diagnostics, citations, questions, and prover reports."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    """Base Pydantic v2 model forbidding unexpected extra fields."""

    model_config = ConfigDict(extra="forbid")


KeyTierEnum = Literal[
    "TIER_1_GLOBAL_STANDARD",
    "TIER_2_ENTERPRISE_SOR",
    "TIER_3_LOCAL_SCOPED",
]

GateId = Literal["ONT", "V1", "V2", "V3", "V4", "V5", "V6", "V6b", "V7", "V8"]
DiagnosticSeverity = Literal["BLOCKER", "ERROR", "WARN", "ADVISORY"]
BlastRadiusTier = Literal[
    "IRREVERSIBLE_REKEY",
    "NEW_STRUCTURE_REQUIRED",
    "DOWNSTREAM_QUERY_DEBT",
    "ADDITIVE_MITIGABLE",
]
ConstraintSeverity = Literal["BLOCKER", "HIGH", "MEDIUM", "LOW", "INFO"]
RealDataCheckStatus = Literal[
    "PASS_FULL",
    "PASS_SAMPLE_BOUNDED",
    "FAIL",
    "SKIPPED_PARTIAL_SAMPLE",
    "DISABLED_BY_USER",
]
CqProofStatus = Literal[
    "PASSED",
    "FAILED",
    "CARRIED_FORWARD_CLEAN",
    "DEFERRED_TO_ESTATE_SQL_PACK",
]


class RealDataRuleResult(StrictModel):
    """Result of a single Gate V6 real-data invariant check."""

    status: RealDataCheckStatus
    detail: str
    table_row_counts: dict[str, int] = Field(default_factory=dict)
    consequence: str | None = None
    verified_edges: list[str] = Field(default_factory=list)
    skipped_edges: list[str] = Field(default_factory=list)


class DocumentCitationRef(StrictModel):
    """Exact page and character-span citation into an unstructured source."""

    doc_id: str
    page_number: int = Field(ge=1)
    verbatim_quote: str
    occurrence: int = Field(default=1, ge=1)
    char_start: int | None = None
    char_end: int | None = None
    content_sha256: str | None = None


class ExternalMcpEvidenceRef(StrictModel):
    """Tamper-evident receipt reference for an external MCP tool invocation."""

    receipt_id: str
    server_id: str
    tool_name: str
    content_sha256: str
    masked_excerpt: str


class HorizonOptionSpec(StrictModel):
    """Selectable option for a Horizon Critic architectural choice."""

    option_id: str
    label: str
    description: str
    implications: str
    operator_hint: str | None = None


class ClarificationQuestion(StrictModel):
    """Steward hold clarification question emitted during discovery or synthesis."""

    question_id: str
    concept_name: str
    title: str
    prompt: str
    sample_rows: list[str]
    impact_if_locked: str
    recommended_answer: str | None = None
    options: list[HorizonOptionSpec] = Field(default_factory=list)
    source_agent: Literal["survey", "ship-vault", "dv-semantic-critic"] = "ship-vault"
    risk_category: str | None = None
    reversibility: Literal["HIGH_LOCK_IN", "REVERSIBLE"] = "HIGH_LOCK_IN"
    rationale: str | None = None
    scope_entities: list[str] = Field(default_factory=list)
    scope_tables: list[str] = Field(default_factory=list)
    scope_concepts: list[str] = Field(default_factory=list)


class HorizonQuestion(StrictModel):
    """Bucket-B Horizon architectural steering question (`BRK-01..08`)."""

    question_id: str
    brk_code: str
    title: str
    prompt: str
    options: list[HorizonOptionSpec]
    impact_summary: str
    entity_names: list[str] = Field(default_factory=list)


class PromotedConstraintFinding(StrictModel):
    """Anchor-verified V8 Horizon finding promoted into Stage-3 constraints."""

    finding_id: str
    title: str
    entity_name: str | None = None
    attribute_name: str | None = None
    concept_uri: str | None = None
    relationship_uri: str | None = None
    blast_radius: BlastRadiusTier
    severity: ConstraintSeverity
    brk_code: str
    anchor_kind: Literal[
        "finding_id",
        "citation",
        "ontology_concept",
        "ontology_relationship",
        "ontology_enum",
    ]
    citation_doc_id: str | None = None
    citation_page: int | None = None
    citation_quote: str | None = None
    rationale: str


BucketAOperator = Literal[
    "SET_BKCC",
    "WIDEN_TYPE_TO_DECIMAL",
    "SPLIT_HIGH_FREQ_OR_PII_SAT",
    "PROMOTE_COLUMN_TO_HUB",
    "PROMOTE_HUB_BK_TO_IMMUTABLE",
    "INJECT_MAS_CDK",
]


class BucketAOperatorCall(StrictModel):
    """Deterministic structural steer operator applied before L1."""

    operator: BucketAOperator
    target_hub: str | None = None
    sat_name: str | None = None
    table_id: str | None = None
    source_column: str | None = None
    params: dict[str, str] = Field(default_factory=dict)


class HorizonCriticVerdict(StrictModel):
    """V8 Horizon Critic architectural resilience verdict."""

    score: int = Field(ge=0, le=100)
    classification: Literal["REASONABLY_STABLE", "NEEDS_STEER", "HUMAN_REVIEW_REQUIRED"]
    absorbed_natively: list[str] = Field(default_factory=list)
    bucket_a_ops: list[BucketAOperatorCall] = Field(default_factory=list)
    bucket_b_questions: list[HorizonQuestion] = Field(default_factory=list)
    bucket_c_watchlist: list[str] = Field(default_factory=list)
    promoted_constraints: list[PromotedConstraintFinding] = Field(default_factory=list)
    promoted_rejected_count: int = Field(default=0, ge=0)
    evaluated_ir_sha256: str | None = None
    entity_coverage_ratio: float = Field(
        default=1.0,
        ge=0.0,
        le=1.0,
        description="Weighted ratio of audited fragility stars over total fragility stars.",
    )
    compaction_applied: bool = False


class VerifierDiagnostic(StrictModel):
    """Structured diagnostic emitted by ontology or DV verification gates."""

    gate: GateId
    rule_id: str
    severity: DiagnosticSeverity
    entity_name: str
    concept_uri: str | None = None
    waivable: bool = False
    suggested_waiver_id: str | None = None
    message: str
    counterexample_rows: list[dict[str, str | int | float | None]] = Field(default_factory=list)
    conflicting_decision_ids: list[str] = Field(default_factory=list)


class EmitterDefectReport(StrictModel):
    """Defect report attached to EMITTER_VERIFICATION_FAILED errors in Step 7."""

    target_id: str
    stage: str
    rule_id: str
    message: str
    sql_or_artifact_snippet: str


class AntiPatternJustification(StrictModel):
    """Audited Steward or V7-accepted justification for a waivable V6b rule."""

    waiver_id: str
    rule_id: str
    entity_name: str
    rationale: str
    actor: Literal["human", "agent"]
    reviewed_by_v7: bool = False
    linked_decision_ids: list[str] = Field(default_factory=list)


class IRProverReport(StrictModel):
    """Runtime verification result returned by IRRuntimeProver (Gate V6)."""

    dyn_results: dict[str, bool]
    ast_violations: list[VerifierDiagnostic]
    empirical_smells: list[VerifierDiagnostic]
    counterexamples: list[dict[str, str | int | float | None]]
    schema_proof_results: dict[str, bool] = Field(default_factory=dict)
    real_data_proof_results: dict[str, RealDataRuleResult] = Field(default_factory=dict)
    cq_proof_results: dict[str, bool] = Field(default_factory=dict)
    cq_proof_statuses: dict[str, CqProofStatus] = Field(default_factory=dict)
    metamorphic_results: dict[str, bool] = Field(default_factory=dict)


__all__ = [
    "AntiPatternJustification",
    "BlastRadiusTier",
    "BucketAOperator",
    "BucketAOperatorCall",
    "ClarificationQuestion",
    "ConstraintSeverity",
    "CqProofStatus",
    "DiagnosticSeverity",
    "DocumentCitationRef",
    "EmitterDefectReport",
    "ExternalMcpEvidenceRef",
    "GateId",
    "HorizonCriticVerdict",
    "HorizonOptionSpec",
    "HorizonQuestion",
    "IRProverReport",
    "KeyTierEnum",
    "PromotedConstraintFinding",
    "RealDataCheckStatus",
    "RealDataRuleResult",
    "StrictModel",
    "VerifierDiagnostic",
]

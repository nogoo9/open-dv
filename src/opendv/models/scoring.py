"""Layer-1 Pydantic v2 contracts for Vault Model Quality Scoring and Patch Simulation."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import Field

from opendv.models.constraints import GovernanceStatus, V8HorizonSummary
from opendv.models.diagnostics import BucketAOperatorCall, ConstraintSeverity, StrictModel
from opendv.models.vault_signals import DvEntityRole, InputCoverage
from opendv.models.wire_dtos_visibility import FreshnessEnvelope, PageMeta

PillarId = Literal[
    "structural_purity",
    "evolution",
    "auditability",
    "volatility_privacy",
    "temporal_query",
    "verification",
]
PillarStatus = Literal["SCORED", "PARTIAL", "NOT_EVALUATED", "NOT_APPLICABLE"]
ScoreGrade = Literal[
    "A",
    "B",
    "C",
    "D",
    "F",
    "PROVISIONAL_B",
    "PROVISIONAL_C",
    "PROVISIONAL_D",
    "PROVISIONAL_F",
    "INCOMPLETE",
]
PatchSimulationReportStatus = Literal[
    "READY",
    "UNSIMULATABLE_NO_DRAFT_IR",
    "UNSIMULATABLE_STALE_DRAFT",
    "TIMED_OUT",
]
PatchCandidateStatus = Literal[
    "APPLIED_VERIFIED",
    "REJECTED_INVALID_PARAMS",
    "REJECTED_NOOP",
    "ESCALATED_BUCKET_B",
    "REJECTED_SYMBOLIC_REGRESSION",
    "SKIPPED_TIMEOUT",
]


class DeductionItem(StrictModel):
    """Single deduplicated penalty deduction inside a scoring pillar."""

    deduction_id: str
    pillar: PillarId
    entity_name: str
    defect_family: str
    source_engine: Literal["constraints", "verifier"]
    rule_id: str
    severity: ConstraintSeverity
    raw_points: float = Field(ge=0.0, allow_inf_nan=False)
    points_deducted: float = Field(ge=0.0, allow_inf_nan=False)
    governance_status: GovernanceStatus = "ACTIVE"
    assumption_scope_tag: Literal["entity_scoped", "legacy_brk_scope"] | None = None
    summary: str
    related_rule_ids: list[str] = Field(default_factory=list)


class PillarScore(StrictModel):
    """Scored or status-gated quality pillar rollup."""

    pillar: PillarId
    weight: float = Field(gt=0.0, le=1.0, allow_inf_nan=False)
    status: PillarStatus
    applicable_entities: int = Field(ge=0)
    score: float | None = Field(default=None, ge=0.0, le=100.0, allow_inf_nan=False)
    raw_score_before_waivers: float | None = Field(
        default=None, ge=0.0, le=100.0, allow_inf_nan=False
    )
    deduction_count: int = Field(ge=0)
    deductions: list[DeductionItem] = Field(default_factory=list)


class EntityScore(StrictModel):
    """Weighted quality score summary for a single Data Vault entity."""

    entity_name: str
    entity_role: DvEntityRole
    score: float = Field(ge=0.0, le=100.0, allow_inf_nan=False)
    raw_score_before_waivers: float | None = Field(
        default=None, ge=0.0, le=100.0, allow_inf_nan=False
    )
    pillar_scores: dict[PillarId, Annotated[float, Field(ge=0.0, le=100.0, allow_inf_nan=False)]]
    active_deduction_count: int = Field(ge=0)
    highest_severity: ConstraintSeverity | None = None


class RemediationCluster(StrictModel):
    """Grouped remediation opportunity ranked by recoverable score points."""

    cluster_id: str
    defect_family: str
    root_target: str
    affected_entities: list[str]
    recoverable_points: float = Field(ge=0.0, allow_inf_nan=False)
    recommended_action: str


class VaultScoreReport(StrictModel):
    """Full 6-pillar deterministic Vault quality evaluation report."""

    schema_version: Literal[1] = 1
    ir_sha256: str
    overall_score: float = Field(ge=0.0, le=100.0, allow_inf_nan=False)
    raw_score_before_waivers: float | None = Field(
        default=None, ge=0.0, le=100.0, allow_inf_nan=False
    )
    grade: ScoreGrade
    caps_applied: list[str] = Field(default_factory=list)
    waived_count: int = Field(ge=0)
    accepted_count: int = Field(ge=0)
    legacy_brk_scope_count: int = Field(ge=0)
    input_coverage: InputCoverage
    pillars: list[PillarScore]
    entity_scores: list[EntityScore]
    deductions: list[DeductionItem]
    remediation_clusters: list[RemediationCluster]
    v8_horizon_summary: V8HorizonSummary


class ScoreSpecResp(StrictModel):
    """Static specification of scoring pillars, severity weights, coverage weights, and grades."""

    schema_version: Literal[1] = 1
    pillars: list[dict[str, Any]]
    severity_weights: dict[
        ConstraintSeverity, Annotated[float, Field(ge=0.0, allow_inf_nan=False)]
    ]
    coverage_weights: dict[
        str, Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]
    ]
    blocker_cap: float = Field(default=74.0, ge=0.0, le=100.0, allow_inf_nan=False)
    grade_thresholds: dict[
        str, Annotated[float, Field(ge=0.0, le=100.0, allow_inf_nan=False)]
    ]


class VaultScoreResp(StrictModel):
    """Cross-surface envelope for Vault quality score (managed REST or stateless CLI)."""

    freshness: FreshnessEnvelope | None = None
    page: PageMeta | None = None
    report: VaultScoreReport
    entity_items: list[EntityScore]


class PatchCandidateInput(StrictModel):
    """Bounded Bucket-A patch candidate input for deterministic simulation."""

    patch_id: str
    title: str = ""
    ops: list[BucketAOperatorCall] = Field(min_length=1, max_length=10)


class PatchCandidateResult(StrictModel):
    """Deterministic simulation result for one Bucket-A patch candidate."""

    patch_id: str
    status: PatchCandidateStatus
    reason: str | None = None
    score_before: float | None = Field(default=None, ge=0.0, le=100.0, allow_inf_nan=False)
    score_after: float | None = Field(default=None, ge=0.0, le=100.0, allow_inf_nan=False)
    score_delta: float | None = Field(default=None, allow_inf_nan=False)
    resolved_rule_ids: list[str] = Field(default_factory=list)
    introduced_rule_ids: list[str] = Field(default_factory=list)


class PatchSimulationReport(StrictModel):
    """Aggregate report from pure deterministic Bucket-A patch simulation."""

    status: PatchSimulationReportStatus
    baseline_ir_sha256: str | None = None
    baseline_score: float | None = Field(default=None, ge=0.0, le=100.0, allow_inf_nan=False)
    reason: str | None = None
    results: list[PatchCandidateResult] = Field(default_factory=list)


class LlmTelemetryMeta(StrictModel):
    """Execution telemetry metadata for opt-in LLM narrative generation."""

    provider: str
    model_id: str
    tokens_used: int = Field(ge=0)
    elapsed_ms: int = Field(ge=0)


class PreSealBriefReq(StrictModel):
    """Request payload for opt-in Pre-Seal Executive Brief generation."""

    wave_id: str | None = None
    force_refresh: bool = False


class PreSealBriefResp(StrictModel):
    """Response payload for opt-in Pre-Seal Executive Brief generation."""

    project_id: str | None = None
    wave_id: str
    cache_key: str
    cache_status: Literal["hit", "miss", "bypass"]
    executive_summary: str
    top_risks_explained: list[str]
    tradeoff_notes: list[str]
    recommended_actions: list[str]
    telemetry: LlmTelemetryMeta
    generated_at: str


__all__ = [
    "DeductionItem",
    "EntityScore",
    "InputCoverage",
    "LlmTelemetryMeta",
    "PatchCandidateInput",
    "PatchCandidateResult",
    "PatchCandidateStatus",
    "PatchSimulationReport",
    "PatchSimulationReportStatus",
    "PillarId",
    "PillarScore",
    "PillarStatus",
    "PreSealBriefReq",
    "PreSealBriefResp",
    "RemediationCluster",
    "ScoreGrade",
    "ScoreSpecResp",
    "VaultScoreReport",
    "VaultScoreResp",
]

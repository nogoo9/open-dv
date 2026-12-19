"""Extracted request/run-state wire DTOs for System, Project, Sources, and Run control."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, field_validator

from opendv.models.diagnostics import (
    ClarificationQuestion,
    HorizonQuestion,
    StrictModel,
)
from opendv.models.enrichment import StewardControlLevel
from opendv.models.ontology import GraphAOntology
from opendv.models.policy import CegarPolicy, ModelTier
from opendv.models.project import (
    DiscoveryMode,
    DomainMode,
    validate_domain_namespace,
    validate_project_id,
)


class HealthResp(StrictModel):
    """Response for GET /api/v1/health."""

    status: Literal["ok"] = "ok"
    version: str


class SecretWriteReq(StrictModel):
    """Write-only payload for POST /api/v1/secrets."""

    key: str = Field(min_length=1)
    value: str = Field(min_length=1)


class SecretSummary(StrictModel):
    """Masked metadata summary for a stored secret key."""

    key: str
    present: bool
    backend: Literal["keyring", "user_state_file", "env", "unset"]


class AgentPackSummary(StrictModel):
    """Summary metadata for a builtin or trusted workspace SKILL.md agent pack."""

    agent_id: str
    name: str
    role: str
    stage: Literal["step4", "step6"]
    source: Literal["builtin", "workspace_override"]
    sha256: str


class AgentPackDetail(StrictModel):
    """Full agent pack inspection payload."""

    summary: AgentPackSummary
    markdown_body: str
    model_tier: ModelTier
    trusted: bool


class WorkspaceSeedSummary(StrictModel):
    """Discovered domain seed ontology under the active workspace."""

    seed_id: str
    domain_namespace: str
    relpath: str
    concept_count: int = Field(ge=0)


class StarterPackSummary(StrictModel):
    """Built-in starter pack metadata."""

    pack_id: str
    domain_namespace: str
    title: str
    hub_count: int = Field(ge=0)


class StarterPackPreview(StrictModel):
    """Full GraphAOntology preview for a built-in starter pack."""

    pack_id: str
    ontology: GraphAOntology


class ProjectInitReq(StrictModel):
    """Request payload for POST /api/v1/projects."""

    project_id: str
    domain_namespace: str
    starter_pack_id: str | None = None
    workspace_seed_id: str | None = None
    baseline_content: str | None = None
    baseline_format: Literal["yaml", "json"] = "yaml"
    domain_mode: DomainMode = "fibo"

    @field_validator("project_id")
    @classmethod
    def _check_pid(cls, v: str) -> str:
        return validate_project_id(v)

    @field_validator("domain_namespace")
    @classmethod
    def _check_ns(cls, v: str) -> str:
        return validate_domain_namespace(v)


class ProjectImportPathReq(StrictModel):
    """JSON body for path-based POST /api/v1/projects/import."""

    bundle_path: str = Field(min_length=1)
    conflict: Literal["fail", "rename", "replace"] = "fail"
    trust_workspace: bool = False


class SourceInspectReq(StrictModel):
    """Request payload for POST /api/v1/sources/inspect."""

    kind: str
    uri_or_path: str
    options: dict[str, str | int | bool] = Field(default_factory=dict)
    secret_refs: list[str] = Field(default_factory=list)
    select_patterns: list[str] = Field(default_factory=list)
    exclude_patterns: list[str] = Field(default_factory=list)
    tables_manifest_path: str | None = None


class SourceAttachReq(StrictModel):
    """Request payload for POST /api/v1/projects/{id}/sources."""

    kind: str
    uri_or_filename: str
    options: dict[str, str | int | bool] = Field(default_factory=dict)
    secret_refs: list[str] = Field(default_factory=list)
    selected_tables: list[str] | None = None
    select_patterns: list[str] = Field(default_factory=list)
    exclude_patterns: list[str] = Field(default_factory=list)
    tables_manifest_path: str | None = None
    profile_timeout_seconds: int = Field(default=30, ge=1)
    wave_id: str | None = None
    sidecar_paths: list[str] = Field(default_factory=list)
    include_catalog_comments: bool = True


class SourceReattachReq(StrictModel):
    """Request payload for JSON PATCH /api/v1/projects/{id}/sources/{sid}."""

    uri_or_filename: str | None = None
    options: dict[str, str | int | bool] | None = None
    secret_refs: list[str] | None = None
    selected_tables: list[str] | None = None
    select_patterns: list[str] = Field(default_factory=list)
    exclude_patterns: list[str] = Field(default_factory=list)
    tables_manifest_path: str | None = None
    wave_id: str | None = None


class ScanApprovalReq(StrictModel):
    """Steward consent payload for scanned document pages."""

    page_numbers: list[int] = Field(min_length=1)
    rationale: str = Field(min_length=1)
    allow_unredacted_external_ocr: bool = False


class ConceptMemoryUpdate(StrictModel):
    """Update term pin/mute state in ConceptMemory."""

    term: str = Field(min_length=1)
    state: Literal["PINNED", "MUTED", "UNSET"]
    concept_uri: str | None = None
    observed_nonconformity_score: float | None = Field(
        default=None, ge=0.0, le=1.0, allow_inf_nan=False
    )
    predicted_probability_at_label: float | None = Field(
        default=None, ge=0.0, le=1.0, allow_inf_nan=False
    )
    calibration_domain_key: str | None = None


class OntologyConstructReq(StrictModel):
    """Request payload for POST /api/v1/projects/{id}/ontology/construct."""

    discovery_mode: DiscoveryMode | None = None
    hint: str | None = None
    wave_id: str | None = None
    steward_control: StewardControlLevel = "structural"


class RunControlReq(StrictModel):
    """Run control signal payload for Step 4 and Step 6."""

    action: Literal["pause", "hint", "accept-best", "raise-budget", "horizon-review"]
    hint: str | None = None
    extra_turns: int | None = Field(default=None, ge=1, le=50_000)
    extra_tokens: int | None = Field(default=None, ge=1)
    extra_timeout_seconds: int | None = Field(default=None, ge=1, le=86_400)


class HoldAnswersReq(StrictModel):
    """Steward answers resuming a HOLD_CHECKPOINTED run."""

    answers: dict[str, str] = Field(default_factory=dict)


RunStatus = Literal[
    "QUEUED",
    "RUNNING",
    "HOLD_REQUESTED",
    "HOLD_CHECKPOINTED",
    "UNCERTIFIED_DRAFT",
    "COMPLETED",
    "FAILED",
]


class RunStateResp(StrictModel):
    """Unified Step 4 & Step 6 async run state payload."""

    run_id: str
    project_id: str | None = Field(default=None, min_length=1)
    step: Literal["step4", "step6"]
    status: RunStatus
    policy: CegarPolicy | None = None
    phase: str
    attempt: int = Field(ge=0)
    budget_turns_used: int = Field(ge=0)
    budget_tokens_used: int = Field(ge=0)
    elapsed_seconds: int = Field(default=0, ge=0)
    effective_max_turns: int | None = None
    effective_max_tokens: int | None = None
    effective_timeout_seconds: int | None = None
    pending_questions: list[ClarificationQuestion | HorizonQuestion] = Field(default_factory=list)
    last_seq: int = Field(default=0, ge=0)


class HoldAck(StrictModel):
    """Coordinator MCP acknowledgement when raising a Steward Hold."""

    run_id: str
    checkpoint_seq: int = Field(ge=0)
    status: Literal["HOLD_CHECKPOINTED"] = "HOLD_CHECKPOINTED"
    pending_question_ids: list[str]


__all__ = [
    "AgentPackDetail",
    "AgentPackSummary",
    "ConceptMemoryUpdate",
    "HealthResp",
    "HoldAck",
    "HoldAnswersReq",
    "OntologyConstructReq",
    "ProjectImportPathReq",
    "ProjectInitReq",
    "RunControlReq",
    "RunStateResp",
    "RunStatus",
    "ScanApprovalReq",
    "SecretSummary",
    "SecretWriteReq",
    "SourceAttachReq",
    "SourceInspectReq",
    "SourceReattachReq",
    "StarterPackPreview",
    "StarterPackSummary",
    "WorkspaceSeedSummary",
]

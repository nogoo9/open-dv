"""Layer-1 durable ProjectModelingDecision DTOs and API/CLI request-response schemas.

Intentionally excluded from `opendv.models.__init__` and split from `models/project.py`
to keep every Layer-1 module under the D16 5,000-token ceiling.
"""

from __future__ import annotations

from typing import Final, Literal

from pydantic import Field, model_validator

from opendv.models.diagnostics import StrictModel

MAX_PROJECT_DECISIONS_TOKENS: Final[int] = 1_500

ModelingDecisionStatus = Literal["ACTIVE", "REVOKED", "SUPERSEDED"]
ModelingDecisionOrigin = Literal[
    "synthesis_interrupt",
    "v7_critic_interrupt",
    "survey_clarification",
    "manual_steward",
]


class ProjectModelingDecision(StrictModel):
    """Durable, wave-governed Steward modeling decision persisted in `core.modeling_decision`."""

    decision_id: str
    status: ModelingDecisionStatus
    origin: ModelingDecisionOrigin
    risk_category: str | None = None
    question_id: str | None = None
    dedup_key: str
    title: str
    selected_option_id: str | None = None
    selected_option_label: str | None = None
    custom_direction: str | None = None
    rationale: str | None = None
    scope_entities: list[str] = Field(default_factory=list)
    scope_tables: list[str] = Field(default_factory=list)
    scope_concepts: list[str] = Field(default_factory=list)
    linked_waiver_ids: list[str] = Field(default_factory=list)
    superseded_by: str | None = None
    created_run_id: str | None = None
    created_wave_id: str | None = None
    created_at: str
    updated_at: str


class ModelingDecisionCreateReq(StrictModel):
    """Request payload for manually creating a durable Steward modeling decision."""

    title: str = Field(min_length=3, max_length=160)
    custom_direction: str = Field(min_length=3, max_length=2000)
    rationale: str | None = Field(default=None, max_length=2000)
    risk_category: str = "general"
    scope_entities: list[str] = Field(default_factory=list)
    scope_tables: list[str] = Field(default_factory=list)
    scope_concepts: list[str] = Field(default_factory=list)


class ModelingDecisionPatchReq(StrictModel):
    """Request payload for revising or revoking an existing durable modeling decision."""

    action: Literal["revise", "revoke"]
    title: str | None = Field(default=None, min_length=3, max_length=160)
    custom_direction: str | None = Field(default=None, min_length=3, max_length=2000)
    rationale: str | None = Field(default=None, max_length=2000)
    scope_entities: list[str] | None = None
    scope_tables: list[str] | None = None
    scope_concepts: list[str] | None = None

    @model_validator(mode="after")
    def _validate_revise_requires_direction(self) -> ModelingDecisionPatchReq:
        if self.action == "revise" and (
            self.custom_direction is None or not self.custom_direction.strip()
        ):
            raise ValueError("custom_direction is required when action is 'revise'.")
        return self


class ModelingDecisionsListResp(StrictModel):
    """Project modeling decisions list response with prompt token-budget accounting."""

    items: list[ProjectModelingDecision]
    active_prompt_tokens: int = Field(default=0, ge=0)
    token_budget_cap: int = Field(default=MAX_PROJECT_DECISIONS_TOKENS, ge=1)
    overflow_dropped_count: int = Field(default=0, ge=0)
    open_wave_id: str | None = None


__all__ = [
    "MAX_PROJECT_DECISIONS_TOKENS",
    "ModelingDecisionCreateReq",
    "ModelingDecisionOrigin",
    "ModelingDecisionPatchReq",
    "ModelingDecisionStatus",
    "ModelingDecisionsListResp",
    "ProjectModelingDecision",
]

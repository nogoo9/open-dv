"""Layer-1 Pydantic v2 contracts for Vault Lock-In & Structural Constraints."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from opendv.models.diagnostics import (
    BlastRadiusTier,
    ConstraintSeverity,
    HorizonCriticVerdict,
    PromotedConstraintFinding,
    StrictModel,
)
from opendv.models.vault_signals import DefectFamily, DvEntityRole, InputCoverage
from opendv.models.wire_dtos_visibility import FreshnessEnvelope, PageMeta

ConstraintKind = Literal["RISK", "COMMITMENT"]
ConstraintDomain = Literal[
    "HUB_IDENTITY_KEYS",
    "LINK_GRAIN_RELATIONSHIPS",
    "SATELLITE_GRANULARITY_HISTORY",
    "HASHING_SENTINELS_TYPES",
]
HorizonGateState = Literal[
    "AVAILABLE",
    "NOT_RUN",
    "EXPIRED_RUNTIME",
    "LOCKED_SEALED",
    "STALE",
]
GovernanceStatus = Literal["ACTIVE", "WAIVED", "ACCEPTED"]
SignalSource = Literal["ontology", "profile", "lexical", "structural"]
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


class ConstraintFinding(StrictModel):
    """Single deterministic structural lock-in risk or commitment finding."""

    finding_id: str
    rule_id: str
    kind: ConstraintKind
    domain: ConstraintDomain
    defect_family: DefectFamily
    blast_radius: BlastRadiusTier
    severity: ConstraintSeverity
    entity_name: str
    entity_role: DvEntityRole
    attribute_name: str | None = None
    concept_uri: str | None = None
    signal_source: SignalSource
    title: str
    summary: str
    breaking_business_shape: str
    impact: str
    recommended_action: str
    related_verifier_rule_ids: list[str] = Field(default_factory=list)
    governance_status: GovernanceStatus = "ACTIVE"
    waiver_id: str | None = None
    assumption_id: str | None = None
    assumption_scope_tag: Literal["entity_scoped", "legacy_brk_scope"] | None = None


class EvoGuaranteeItem(StrictModel):
    """Documented EVO-01..08 safe non-breaking absorption guarantee."""

    evo_id: EvoRuleId
    title: str
    mechanism: str
    applies_to_entities: list[str] = Field(default_factory=list)


class V8HorizonSummary(StrictModel):
    """Digest-matched Horizon V8 gate status summary for constraints and scoring."""

    status: HorizonGateState
    run_id: str | None = None
    verdict: HorizonCriticVerdict | None = None
    stale_reason: str | None = None
    promoted_constraints: list[PromotedConstraintFinding] = Field(default_factory=list)


class ConstraintsReport(StrictModel):
    """Unfiltered deterministic lock-in & structural constraint evaluation report."""

    schema_version: Literal[1] = 1
    ir_sha256: str
    wave_number: int = Field(ge=1)
    input_coverage: InputCoverage
    risk_count: int = Field(ge=0)
    commitment_count: int = Field(ge=0)
    by_blast_radius: dict[BlastRadiusTier, int]
    findings: list[ConstraintFinding]
    evo_guarantees: list[EvoGuaranteeItem]
    horizon_summary: V8HorizonSummary


class ConstraintsSpecResp(StrictModel):
    """Static catalog specification for deterministic constraint rules and EVO guarantees."""

    schema_version: Literal[1] = 1
    domains: list[ConstraintDomain]
    rules: list[dict[str, str]]
    evo_catalog: list[EvoGuaranteeItem]


class VaultConstraintsResp(StrictModel):
    """Cross-surface envelope for Vault lock-in constraints (managed REST or stateless CLI)."""

    freshness: FreshnessEnvelope | None = None
    page: PageMeta | None = None
    report: ConstraintsReport
    items: list[ConstraintFinding]


__all__ = [
    "ConstraintDomain",
    "ConstraintFinding",
    "ConstraintKind",
    "ConstraintsReport",
    "ConstraintsSpecResp",
    "EvoGuaranteeItem",
    "EvoRuleId",
    "GovernanceStatus",
    "HorizonGateState",
    "InputCoverage",
    "SignalSource",
    "V8HorizonSummary",
    "VaultConstraintsResp",
]

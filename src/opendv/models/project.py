"""Project state, workspace settings, revision payloads, bundles, and target manifests."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator

from opendv.models._project_staging import ReviewFlagKind, TentativeMatchSpec
from opendv.models.diagnostics import (
    DocumentCitationRef,
    ExternalMcpEvidenceRef,
    StrictModel,
)
from opendv.models.enrichment import ContradictionProvenance, EnrichmentRiskTier
from opendv.models.modeling_preferences import ModelingPreferences
from opendv.models.ontology import ConceptTableBinding, ExternalMapping
from opendv.models.ontology_deltas import OntologyDelta
from opendv.models.policy import (
    VALID_MODEL_OVERRIDE_TARGETS,
    VALID_V6B_RULE_IDS,
    CegarPolicy,
    ModelTier,
)
from opendv.models.sources import ConnectorConfigPayload, SourceSummary

PROJECT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
DOMAIN_NAMESPACE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
WINDOWS_RESERVED_NAMES: frozenset[str] = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)

HarnessProvider = Literal["agy", "claude-cli", "claude", "gemini"]
DbtSqlDialect = Literal[
    "duckdb",
    "databricks",
    "snowflake",
    "postgres",
    "bigquery",
    "tsql",
    "redshift",
    "clickhouse",
]
SecretBackend = Literal["keyring", "user_state_file"]
SecretPrecedence = Literal["store_first", "env_first"]
DiscoveryMode = Literal["incremental_new", "incremental_reverify", "full_rebuild"]
ActorKind = Literal["human", "agent", "system"]
DomainMode = Literal["fibo", "glossary", "arbitrary"]


_PROJECT_ID_CHAR_MAP: dict[str, str] = {
    ch: ch for ch in "abcdefghijklmnopqrstuvwxyz0123456789_-"
}


def validate_project_id(value: str) -> str:
    """Validate project_id regex and reject 'import' and Windows reserved device names."""
    if not PROJECT_ID_RE.fullmatch(value):
        raise ValueError(
            "project_id must match ^[a-z0-9][a-z0-9_-]{0,63}$"
        )
    lowered = value.lower()
    if lowered == "import" or lowered in WINDOWS_RESERVED_NAMES:
        raise ValueError(f"project_id {value!r} is reserved and forbidden")
    return "".join(_PROJECT_ID_CHAR_MAP[ch] for ch in value)


def validate_domain_namespace(value: str) -> str:
    """Validate domain_namespace against ^[a-z][a-z0-9_]{0,63}$."""
    if not DOMAIN_NAMESPACE_RE.fullmatch(value):
        raise ValueError("domain_namespace must match ^[a-z][a-z0-9_]{0,63}$")
    return value


_PATCH_NULLABLE_FIELDS: frozenset[str] = frozenset(
    {
        "max_turns",
        "max_tokens",
        "timeout_seconds",
        "model_overrides",
        "business_context_hints",
        "glossary_yaml",
        "glossary_label",
    }
)


def _validate_model_override_entry(target: str, model_id: str) -> str:
    if target not in VALID_MODEL_OVERRIDE_TARGETS:
        raise ValueError(
            f"Unknown model_overrides target '{target}'; "
            f"expected one of {sorted(VALID_MODEL_OVERRIDE_TARGETS)}"
        )
    cleaned = model_id.strip()
    if not cleaned:
        raise ValueError(f"model_overrides['{target}'] must not be empty or whitespace")
    return cleaned


def _validate_model_overrides_map(overrides: dict[str, str]) -> dict[str, str]:
    return {k: _validate_model_override_entry(k, v) for k, v in overrides.items()}


class TrustedWorkspaceSpec(StrictModel):
    """Approved workspace override pack digest recorded in OS user-state settings."""

    workspace_root: str
    agent_pack_sha256: str
    trusted_at: str


class WorkspaceSettings(StrictModel):
    """Global non-secret settings stored under <OS_USER_STATE>/opendv/settings.json."""

    schema_version: Literal["2.0"] = "2.0"
    secret_backend: SecretBackend = "keyring"
    secret_precedence: SecretPrecedence = "store_first"
    harness_provider: HarnessProvider = "agy"
    model_overrides: dict[str, str] = Field(default_factory=dict)
    v7_critic_tier: ModelTier = "FRONTIER_CRITIC"
    cegar_policy: CegarPolicy = "balanced"
    dbt_sql_dialect: DbtSqlDialect = "duckdb"
    max_turns: int | None = Field(default=None, ge=1, le=500)
    max_tokens: int | None = Field(default=None, ge=1)
    timeout_seconds: int | None = Field(default=None, ge=1, le=7200)
    connection_profiles: dict[str, ConnectorConfigPayload] = Field(default_factory=dict)
    trusted_workspaces: list[TrustedWorkspaceSpec] = Field(default_factory=list)
    modeling_preferences: ModelingPreferences = Field(default_factory=ModelingPreferences)
    stage1_max_concurrency: int = Field(default=2, ge=1, le=8)
    updated_at: str = ""

    @field_validator("model_overrides")
    @classmethod
    def _check_model_overrides(cls, v: dict[str, str]) -> dict[str, str]:
        return _validate_model_overrides_map(v)

    @model_validator(mode="after")
    def _validate_strict_tier_lock(self) -> WorkspaceSettings:
        if self.cegar_policy == "strict" and self.v7_critic_tier != "FRONTIER_CRITIC":
            raise ValueError("v7_critic_tier must be FRONTIER_CRITIC when cegar_policy is strict")
        dis = self.modeling_preferences.disabled_v6b_blocks
        invalid_rules = [r for r in dis if r not in VALID_V6B_RULE_IDS]
        if invalid_rules:
            raise ValueError(f"Invalid disabled_v6b_blocks rule ID(s): {invalid_rules}")
        if self.cegar_policy == "strict" and dis:
            raise ValueError("disabled_v6b_blocks must be empty under strict CEGAR policy")
        return self


class ProjectSettingsSnapshot(StrictModel):
    """Per-project settings snapshot persisted in projects.settings_snapshot_json."""

    harness_provider: HarnessProvider = "agy"
    model_overrides: dict[str, str] = Field(default_factory=dict)
    v7_critic_tier: ModelTier = "FRONTIER_CRITIC"
    cegar_policy: CegarPolicy = "balanced"
    dbt_sql_dialect: DbtSqlDialect = "duckdb"
    max_turns: int | None = Field(default=None, ge=1, le=500)
    max_tokens: int | None = Field(default=None, ge=1)
    timeout_seconds: int | None = Field(default=None, ge=1, le=7200)
    secret_precedence: SecretPrecedence = "store_first"
    discovery_mode: DiscoveryMode = "incremental_new"
    domain_mode: DomainMode = "fibo"
    modeling_preferences: ModelingPreferences = Field(default_factory=ModelingPreferences)
    business_context_hints: str | None = Field(default=None, max_length=12_000)
    proving_sample_rows: int = Field(default=200, ge=1, le=5000)
    real_row_proving: bool = True
    auto_approve_ocr: bool = False

    @field_validator("model_overrides")
    @classmethod
    def _check_model_overrides(cls, v: dict[str, str]) -> dict[str, str]:
        return _validate_model_overrides_map(v)

    @model_validator(mode="after")
    def _validate_strict_tier_lock(self) -> ProjectSettingsSnapshot:
        if self.cegar_policy == "strict" and self.v7_critic_tier != "FRONTIER_CRITIC":
            raise ValueError("v7_critic_tier must be FRONTIER_CRITIC when cegar_policy is strict")
        return self


def compute_workspace_agents_sha256(workspace_root: Path) -> str | None:
    """Compute canonical SHA-256 over .opendv/agents override SKILL.md and modeling guide."""
    override_root = workspace_root / ".opendv" / "agents"
    if not override_root.is_dir():
        return None
    candidates: list[Path] = [p for p in override_root.glob("*/SKILL.md") if p.is_file()]
    guide = override_root / "dv2-modeling-guide.md"
    if guide.is_file():
        candidates.append(guide)
    if not candidates:
        return None
    by_rel = {p.relative_to(override_root).as_posix(): p for p in candidates}
    hasher = hashlib.sha256()
    for rel in sorted(by_rel):
        text_lf = by_rel[rel].read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")
        hasher.update(rel.encode("utf-8") + b"\x00" + text_lf.encode("utf-8") + b"\x00")
    return hasher.hexdigest()


class ProjectSettingsPatchReq(StrictModel):
    """RFC 7396 patch payload for PATCH /api/v1/projects/{project_id}/settings."""

    harness_provider: HarnessProvider | None = None
    cegar_policy: CegarPolicy | None = None
    v7_critic_tier: ModelTier | None = None
    dbt_sql_dialect: DbtSqlDialect | None = None
    max_turns: int | None = Field(default=None, ge=1, le=500)
    max_tokens: int | None = Field(default=None, ge=1)
    timeout_seconds: int | None = Field(default=None, ge=1, le=7200)
    secret_precedence: SecretPrecedence | None = None
    discovery_mode: DiscoveryMode | None = None
    domain_mode: DomainMode | None = None
    model_overrides: dict[str, str | None] | None = None
    modeling_preferences: ModelingPreferences | None = None
    business_context_hints: str | None = Field(default=None, max_length=12_000)
    proving_sample_rows: int | None = Field(default=None, ge=1, le=5000)
    real_row_proving: bool | None = None
    auto_approve_ocr: bool | None = None
    glossary_yaml: str | None = Field(default=None, max_length=2_097_152)
    glossary_label: str | None = None

    @model_validator(mode="after")
    def _validate_patch(self) -> ProjectSettingsPatchReq:
        for field_name in self.model_fields_set - _PATCH_NULLABLE_FIELDS:
            if getattr(self, field_name) is None:
                raise ValueError(f"Field '{field_name}' cannot be null")
        if not self.model_fields_set or (
            self.model_fields_set == {"model_overrides"} and self.model_overrides == {}
        ):
            raise ValueError("Patch must specify at least one field")
        if "glossary_label" in self.model_fields_set and (
            "glossary_yaml" not in self.model_fields_set or self.glossary_yaml is None
        ):
            raise ValueError("glossary_label requires a non-null glossary_yaml in the same patch")
        if self.glossary_yaml is not None and not self.glossary_yaml.strip():
            raise ValueError("glossary_yaml must be non-empty and non-whitespace when non-null")
        if self.cegar_policy == "strict" and self.v7_critic_tier == "STANDARD_WORKER":
            raise ValueError("v7_critic_tier must be FRONTIER_CRITIC when cegar_policy is strict")
        if self.model_overrides is not None:
            normalized: dict[str, str | None] = {}
            for key, val in self.model_overrides.items():
                if key not in VALID_MODEL_OVERRIDE_TARGETS:
                    raise ValueError(
                        f"Unknown model_overrides target '{key}'; "
                        f"expected one of {sorted(VALID_MODEL_OVERRIDE_TARGETS)}"
                    )
                normalized[key] = (
                    None if val is None else _validate_model_override_entry(key, val)
                )
            self.model_overrides = normalized
        return self


ProjectSettingsUpdateReq = ProjectSettingsPatchReq
class ProjectState(StrictModel):
    """Full project state projection returned by GET /projects/{id}."""

    project_id: str
    domain_namespace: str
    active_ontology_rev_id: str | None = None
    open_wave_id: str | None = None
    latest_sealed_wave_id: str | None = None
    active_vault_ir_rev_id: str | None = None
    active_glossary_sha256: str | None = None
    active_glossary_label: str | None = None
    settings_snapshot: ProjectSettingsSnapshot
    source_count: int = Field(default=0, ge=0)
    table_count: int = Field(default=0, ge=0)
    has_active_lease: bool = False
    created_at: str
    updated_at: str

    @field_validator("project_id")
    @classmethod
    def _check_pid(cls, v: str) -> str:
        return validate_project_id(v)

    @field_validator("domain_namespace")
    @classmethod
    def _check_ns(cls, v: str) -> str:
        return validate_domain_namespace(v)


class ProjectSummary(StrictModel):
    """Compact project listing row returned by GET /projects."""

    project_id: str
    domain_namespace: str
    active_ontology_rev_id: str | None = None
    open_wave_id: str | None = None
    latest_sealed_wave_id: str | None = None
    active_vault_ir_rev_id: str | None = None
    updated_at: str

    @field_validator("project_id")
    @classmethod
    def _check_pid(cls, v: str) -> str:
        return validate_project_id(v)

    @field_validator("domain_namespace")
    @classmethod
    def _check_ns(cls, v: str) -> str:
        return validate_domain_namespace(v)


class RevisionMetadata(StrictModel):
    """Metadata envelope persisted alongside revisions.payload_json."""

    actor: ActorKind
    reason: str
    base_revision_id: str | None = None
    is_waiver_signed: bool = False
    waiver_rationale: str | None = None


class EvolutionLockSpec(StrictModel):
    """Sealed wave lock preventing destructive changes to deployed Hub BKs/Links/Sats."""

    wave_number: int = Field(ge=1)
    locked_hub_bks: dict[str, list[str]] = Field(default_factory=dict)
    locked_links: dict[str, list[str]] = Field(default_factory=dict)
    locked_source_columns: dict[str, list[str]] = Field(default_factory=dict)
    locked_sat_hash_diffs: dict[str, list[str]] = Field(default_factory=dict)
    physical_aliases: dict[str, str] = Field(default_factory=dict)
    iceberg_high_water_marks: dict[str, int] = Field(default_factory=dict)
    sat_epochs: dict[str, int] = Field(default_factory=dict)


class HorizonAssumptionSpec(StrictModel):
    """Persisted Steward acceptance/steering record for a Horizon BRK assumption."""

    assumption_id: str
    brk_code: str
    title: str
    notes: str
    steward_decision: Literal["ACCEPT", "STEER"]
    selected_option_ids: list[str] = Field(default_factory=list)
    added_fields: list[str] = Field(default_factory=list)


class ConceptMemorySpec(StrictModel):
    """User-pinned or muted term preference stored in revisions."""

    term: str
    state: Literal["PINNED", "MUTED", "UNSET"]
    concept_uri: str | None = None


class ProjectGlossarySpec(StrictModel):
    """Monotonic project-scoped YAML glossary revision payload stored in SQLite/bundles."""

    glossary_yaml: str
    sha256: str
    label: str | None = None
    active: bool = True

    @model_validator(mode="after")
    def _validate_glossary_spec(self) -> ProjectGlossarySpec:
        if self.active:
            if not self.glossary_yaml.strip():
                raise ValueError("glossary_yaml must be non-empty when active is True")
            expected = hashlib.sha256(self.glossary_yaml.encode("utf-8")).hexdigest()
            if self.sha256 != expected:
                raise ValueError("sha256 must match UTF-8 SHA-256 of glossary_yaml")
        elif self.glossary_yaml != "" or self.sha256 != "":
            raise ValueError("glossary_yaml and sha256 must be empty when active is False")
        return self


class StagedCandidateSpec(StrictModel):
    """Quarantined, waived, or promoted discovery candidate stored in revisions."""

    candidate_id: str
    concept_name: str
    concept_uri: str
    grounding_path: Literal["PATH_A1", "PATH_A2", "PATH_B1", "PATH_B2"]
    bm25_score: str | None = None
    table_bindings: list[ConceptTableBinding] = Field(default_factory=list)
    source_citations: list[DocumentCitationRef] = Field(default_factory=list)
    mcp_evidence: list[ExternalMcpEvidenceRef] = Field(default_factory=list)
    status: Literal["QUARANTINED", "WAIVED", "PROMOTED", "DISMISSED"]
    rationale: str | None = None
    run_id: str | None = None
    op_type: str = "AddConcept"
    synonyms: list[str] = Field(default_factory=list)
    external_mappings: list[ExternalMapping] = Field(default_factory=list)
    staged_ops: list[OntologyDelta] = Field(default_factory=list)
    review_flags: list[ReviewFlagKind] = Field(default_factory=list)
    contradictions: list[ContradictionProvenance] = Field(default_factory=list)
    requires_confirmation: bool = False
    tentative_match: TentativeMatchSpec | None = None
    risk_tier: EnrichmentRiskTier = "LOW_DESCRIPTIVE"
    origin: Literal["agent_delta", "grounded_projection", "doc_enrichment"] = "agent_delta"


class OntologyProposalSpec(StrictModel):
    """Uncommitted Step 6 proposal surfacing additive ontology updates in Step 5."""

    proposal_id: str
    wave_number: int = Field(ge=1)
    delta_ops: list[OntologyDelta]
    summary: str
    status: Literal["PENDING_STEWARD", "DISMISSED", "COMMITTED"]


class OntologyWaiverSpec(StrictModel):
    """Steward waiver record for waivable ONT-AP-001..005 rules."""

    waiver_id: str = ""
    rule_id: str
    concept_uri: str
    rationale: str
    created_at: str = ""


class BundleEntryDigest(StrictModel):
    """SHA-256 and uncompressed byte size for a single .opendv.zip member."""

    sha256: str
    uncompressed_bytes: int = Field(ge=0)


class BundleManifest(StrictModel):
    """Top-level manifest.json inside a portable .opendv.zip archive."""

    bundle_version: Literal["2.0"] = "2.0"
    mode: Literal["core_project_state", "full_demo"]
    project_id: str
    created_at: str
    source_os: Literal["posix", "nt"]
    entries: dict[str, BundleEntryDigest]

    @field_validator("project_id")
    @classmethod
    def _check_pid(cls, v: str) -> str:
        return validate_project_id(v)


class BundleProjectSnapshot(StrictModel):
    """Portable project.json snapshot inside an .opendv.zip archive."""

    project_id: str
    domain_namespace: str
    active_ontology_rev_id: str | None = None
    open_wave_id: str | None = None
    latest_sealed_wave_id: str | None = None
    active_vault_ir_rev_id: str | None = None
    settings_snapshot: ProjectSettingsSnapshot
    sources: list[SourceSummary]
    revision_keys: list[str]

    @field_validator("project_id")
    @classmethod
    def _check_pid(cls, v: str) -> str:
        return validate_project_id(v)

    @field_validator("domain_namespace")
    @classmethod
    def _check_ns(cls, v: str) -> str:
        return validate_domain_namespace(v)


class ImportReadinessReport(StrictModel):
    """Post-import readiness and missing secret/binary report."""

    project_id: str
    resolved_conflict: Literal["none", "renamed", "replaced"]
    readiness_flags: list[
        Literal["READY_OFFLINE", "NEEDS_LOCAL_SECRET_BINDING", "METADATA_ONLY_BINARY_ABSENT"]
    ]
    missing_secret_refs: list[str]
    missing_source_ids: list[str]
    unverified_receipt_ids: list[str]
    audit_claim_notice: str


class TargetManifest(StrictModel):
    """Step 7 per-target compilation and materialization manifest."""

    target_id: str
    last_compiled_wave: int = Field(ge=1)
    last_materialized_wave: int | None = None
    verification_tier: Literal["RUNTIME_VERIFIED", "SYNTAX_AND_CONTRACT_CHECKED"]
    certification_status: Literal["CERTIFIED", "CERTIFIED_FAST"]
    physical_aliases: dict[str, str] = Field(default_factory=dict)
    eval_receipts: list[str] = Field(default_factory=list)
    generated_files: list[str] = Field(default_factory=list)


__all__ = [
    "DOMAIN_NAMESPACE_RE",
    "PROJECT_ID_RE",
    "WINDOWS_RESERVED_NAMES",
    "ActorKind",
    "BundleEntryDigest",
    "BundleManifest",
    "BundleProjectSnapshot",
    "ConceptMemorySpec",
    "DbtSqlDialect",
    "DiscoveryMode",
    "DomainMode",
    "EvolutionLockSpec",
    "HarnessProvider",
    "HorizonAssumptionSpec",
    "ImportReadinessReport",
    "OntologyProposalSpec",
    "OntologyWaiverSpec",
    "ProjectGlossarySpec",
    "ProjectSettingsPatchReq",
    "ProjectSettingsSnapshot",
    "ProjectSettingsUpdateReq",
    "ProjectState",
    "ProjectSummary",
    "ReviewFlagKind",
    "RevisionMetadata",
    "SecretBackend",
    "SecretPrecedence",
    "StagedCandidateSpec",
    "TargetManifest",
    "TentativeMatchSpec",
    "TrustedWorkspaceSpec",
    "WorkspaceSettings",
    "compute_workspace_agents_sha256",
    "validate_domain_namespace",
    "validate_project_id",
]

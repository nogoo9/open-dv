"""Extended Layer-1 DTOs for glossary schemas, catalog descriptions, and draft/pin lifecycle.

Intentionally excluded from `opendv.models.__init__` to respect the D16 token budget.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, field_validator, model_validator

from opendv.models.diagnostics import StrictModel

GlossaryKind = Literal[
    "entity",
    "party_role",
    "event",
    "agreement",
    "identifier",
    "attribute",
    "code",
    "temporal",
    "quantity_measure",
    "relationship",
]
GlossaryExpectedType = Literal[
    "string",
    "integer",
    "number",
    "decimal",
    "boolean",
    "date",
    "timestamp",
]


class GlossaryTermSpec(StrictModel):
    """Single term definition inside a structured or flat enterprise glossary YAML."""

    label: str = Field(min_length=1)
    definition: str = Field(min_length=1)
    aliases: list[str] = Field(default_factory=list)
    kind: GlossaryKind | None = None
    domain_entity: str | None = None
    target_entity: str | None = None
    parent: str | None = None
    parents: list[str] = Field(default_factory=list)
    disjoint_with: list[str] = Field(default_factory=list)
    inverse_of: str | None = None
    expected_type: GlossaryExpectedType | None = None
    identifies: str | None = None
    identifier_scope: Literal["global_standard", "enterprise_sor", "local_source"] | None = None
    pii_category_hint: str | None = None
    allowed_values: list[str] = Field(default_factory=list)
    pattern: str | None = None
    validator_id: str | None = None
    played_by: str | None = None
    role: str | None = None


class GlossaryDocument(StrictModel):
    """Root glossary YAML document schema."""

    version: Literal[1]
    terms: dict[str, GlossaryTermSpec]

    @field_validator("terms")
    @classmethod
    def _validate_non_empty_terms(
        cls, value: dict[str, GlossaryTermSpec]
    ) -> dict[str, GlossaryTermSpec]:
        if not value:
            raise ValueError("Glossary 'terms' mapping must not be empty")
        return value


class RawDescriptionEntry(StrictModel):
    """PII-stripped raw table or column description from a catalog or sidecar."""

    source_id: str
    table_id: str
    column_name: str | None = None
    raw_text: str
    origin: Literal[
        "catalog_comment",
        "sidecar_csv",
        "sidecar_xlsx",
        "sidecar_md",
        "sidecar_sql",
        "sidecar_json",
        "sap_ddic",
        "query_log_alias",
    ]
    origin_locator: str
    pii_spans_stripped: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _validate_raw_text_bounds(self) -> RawDescriptionEntry:
        limit = 512 if self.column_name is not None else 1024
        if len(self.raw_text) > limit:
            raise ValueError(
                f"raw_text length ({len(self.raw_text)}) exceeds maximum {limit} chars"
            )
        return self


class SidecarMatchReport(StrictModel):
    """Summary and bounded samples of sidecar data-dictionary matching."""

    matched_tables: int = Field(default=0, ge=0)
    matched_columns: int = Field(default=0, ge=0)
    unmatched_total: int = Field(default=0, ge=0)
    ambiguous_total: int = Field(default=0, ge=0)
    unmatched_sidecar_entries: list[str] = Field(default_factory=list, max_length=100)
    ambiguous_table_matches: list[str] = Field(default_factory=list, max_length=100)
    parse_warnings: list[str] = Field(default_factory=list, max_length=100)
    coverage_pct: float = Field(default=0.0, ge=0.0, le=100.0, allow_inf_nan=False)


class CatalogDescriptionBundle(StrictModel):
    """Per-source persisted bundle of PII-stripped raw descriptions and sidecar report."""

    schema_version: Literal[1] = 1
    bundle_sha256: str
    entries: list[RawDescriptionEntry] = Field(default_factory=list)
    sidecar_report: SidecarMatchReport | None = None


class GlossaryCoverageStats(StrictModel):
    """Zero-LLM symbolic preview coverage metrics for a draft or patch glossary."""

    total_tables: int = Field(ge=0)
    total_columns: int = Field(ge=0)
    anchored_tables_pct: float = Field(ge=0.0, le=100.0, allow_inf_nan=False)
    covered_columns_pct: float = Field(ge=0.0, le=100.0, allow_inf_nan=False)
    high_conf_fks_wired: int = Field(ge=0)
    composite_fks_wired: int = Field(ge=0)
    self_hierarchies_wired: int = Field(ge=0)
    ap12_tables_detected: int = Field(ge=0)


class GlossaryPatchOp(StrictModel):
    """Single additive operation in a Wave-2 glossary patch proposal."""

    op: Literal["add_term", "add_alias", "add_allowed_values"]
    term_id: str = Field(min_length=1)
    term_spec: GlossaryTermSpec | None = None
    aliases: list[str] = Field(default_factory=list)
    allowed_values: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_op_payload(self) -> GlossaryPatchOp:
        if self.op == "add_term" and self.term_spec is None:
            raise ValueError("term_spec is required when op == 'add_term'")
        if self.op == "add_alias":
            if self.term_spec is not None:
                raise ValueError("term_spec must be None when op == 'add_alias'")
            if not self.aliases:
                raise ValueError("aliases must be non-empty when op == 'add_alias'")
        if self.op == "add_allowed_values":
            if self.term_spec is not None:
                raise ValueError("term_spec must be None when op == 'add_allowed_values'")
            if not self.allowed_values:
                raise ValueError("allowed_values must be non-empty when op == 'add_allowed_values'")
        return self


class PinnedGlossaryRevision(StrictModel):
    """Immutable steward-pinned or bundle-imported glossary revision."""

    schema_version: Literal[1] = 1
    rev_key: str
    glossary_sha256: str
    parent_sha256: str | None = None
    approved_by: str
    approved_at_utc: str
    provenance: Literal["local_steward_pinned", "imported_unverified"] = "local_steward_pinned"
    yaml_text: str
    term_count: int = Field(ge=0)
    label: str | None = None
    active: bool = True


class GlossaryDraftBundle(StrictModel):
    """Staged Phase-A cold-start glossary draft awaiting steward approval."""

    schema_version: Literal[1] = 1
    draft_sha256: str
    approval_status: Literal["PENDING_STEWARD_APPROVAL", "REJECTED", "APPROVED"]
    source_profile_fingerprints: dict[str, str]
    catalog_bundle_sha256: str | None = None
    draft_glossary_yaml: str
    term_evidence: dict[str, list[str]] = Field(default_factory=dict)
    coverage_preview: GlossaryCoverageStats
    completed_cluster_shards: list[str] = Field(default_factory=list)
    rejection_feedback: str | None = None


class GlossaryPatchProposal(StrictModel):
    """Staged Wave-2 additive glossary patch proposal awaiting steward approval."""

    schema_version: Literal[1] = 1
    patch_sha256: str
    base_glossary_sha256: str
    approval_status: Literal["PENDING_STEWARD_APPROVAL", "REJECTED", "APPROVED"]
    operations: list[GlossaryPatchOp] = Field(default_factory=list)
    coverage_preview: GlossaryCoverageStats
    rejection_feedback: str | None = None


__all__ = [
    "CatalogDescriptionBundle",
    "GlossaryCoverageStats",
    "GlossaryDocument",
    "GlossaryDraftBundle",
    "GlossaryExpectedType",
    "GlossaryKind",
    "GlossaryPatchOp",
    "GlossaryPatchProposal",
    "GlossaryTermSpec",
    "PinnedGlossaryRevision",
    "RawDescriptionEntry",
    "SidecarMatchReport",
]

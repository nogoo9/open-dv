"""Layer-1 modeling preferences, remediation hints, fragility summary, and cache DTOs."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal, Protocol, runtime_checkable

from pydantic import Field

from opendv.models.diagnostics import (
    AntiPatternJustification,
    GateId,
    RealDataCheckStatus,
    RealDataRuleResult,
    StrictModel,
)

SURROGATE_BK_RE_PATTERN: Final[str] = (
    r"(?i)^(?:id|pk|seq_id|row_id|uuid|surrogate_id|auto_id|.*_sk|.*_surrogate)$"
)
_SURROGATE_BK_RE: Final[re.Pattern[str]] = re.compile(SURROGATE_BK_RE_PATTERN)
SURROGATE_BK_RE: Final[re.Pattern[str]] = _SURROGATE_BK_RE

ColumnFormatShape = Literal[
    "ISO_DATE",
    "ISO_TIMESTAMP",
    "UUID",
    "EMAIL",
    "INT_SEQ",
    "DECIMAL",
    "CODE_UPPER",
    "FREE_TEXT",
    "MIXED",
]

NextActionEnum = Literal[
    "READY_FOR_DOWNSTREAM",
    "ASK_HUMAN_HOLD",
    "REPAIR_DRAFT_IR",
    "WAIVE_OR_ADJUST_PREFERENCES",
    "FAILED",
]

ModelingStatus = Literal[
    "CERTIFIED",
    "CERTIFIED_FAST",
    "HOLD_CHECKPOINTED",
    "UNCERTIFIED_DRAFT",
    "FAILED",
]
InferredCardinality = Literal[
    "ONE_TO_ONE",
    "MANY_TO_ONE",
    "ONE_TO_MANY",
    "MANY_TO_MANY",
]


class ModelingPreferences(StrictModel):
    """Tier-1 deterministic DV2.0 modeling preferences governing L1 codemods and V6b."""

    multi_source_hub_strategy: Literal[
        "unified_canonical_when_same_arity",
        "companion_hub_with_sal",
    ] = Field(
        default="unified_canonical_when_same_arity",
        description="Merge compatible multi-source Hubs or keep separate companion Hubs via SAL.",
    )
    low_cardinality_strategy: Literal["auto_ref_table", "keep_in_satellite"] = Field(
        default="auto_ref_table",
        description="Promote low-cardinality columns to Reference Tables or keep in Satellites.",
    )
    link_cardinality_strategy: Literal[
        "prefer_standard_or_mas",
        "allow_transactional_links",
    ] = Field(
        default="prefer_standard_or_mas",
        description="Prefer standard/MAS links or permit non-historized transactional links.",
    )
    esat_on_mutable_links: Literal[
        "auto_when_turnover_known",
        "always_on_driving_hub",
        "off",
    ] = Field(
        default="auto_when_turnover_known",
        description="When to attach Effectivity Satellites to mutable relationship Links.",
    )
    surrogate_key_strategy: Literal[
        "reject_when_natural_exists",
        "allow_with_bkcc_note",
    ] = Field(
        default="reject_when_natural_exists",
        description="Reject surrogate Hub BKs when a natural key candidate exists, or allow.",
    )
    disabled_v6b_blocks: list[str] = Field(
        default_factory=list,
        description="Valid V6b rule IDs downgraded from blocking under non-strict policies.",
    )
    clarify_mode: Literal["auto", "ask_on_ambiguity"] = Field(
        default="auto",
        description="Auto-resolve ambiguities or pause for human Hold clarification.",
    )
    max_survey_questions: int | None = Field(
        default=5,
        ge=1,
        description="Maximum clarification survey questions returned per discovery batch.",
    )
    max_interrupt_rounds: int = Field(
        default=2,
        ge=0,
        le=4,
        description="Maximum human hold interrupt rounds across synthesis and V7 critic.",
    )
    cross_provider_critics: Literal["auto", "required", "disabled"] = Field(
        default="auto",
        description="Pair V7/V8 critics with an orthogonal model family when available.",
    )


class RemediationHint(StrictModel):
    """Actionable remediation guidance for a failed verification or prover check."""

    gate: GateId = Field(description="Gate identifier that emitted this remediation hint.")
    rule_id: str = Field(description="Rule identifier (e.g. DV-DYN-004, DV-AP-003).")
    entity_name: str = Field(description="Target Hub, Link, Satellite, or Mart entity name.")
    suggested_fix: str = Field(description="Concrete declarative fix or waiver action.")
    waivable: bool = Field(
        default=False,
        description="Whether this finding may be resolved via an audited V6b waiver.",
    )
    skill_ref: str | None = Field(
        default=None,
        description="Progressive-disclosure anchor inside bundled data-vault-2-modeling skill.",
    )


class FragilitySurfaceSummary(StrictModel):
    """Zero-token deterministic summary of immutable wave-1 commitments for V8."""

    hub_bks: list[str] = Field(default_factory=list)
    link_arities: list[str] = Field(default_factory=list)
    single_active_sats: list[str] = Field(default_factory=list)
    narrow_numeric_cols: list[str] = Field(default_factory=list)
    bitemporal_gaps: list[str] = Field(default_factory=list)
    candidate_alt_bks: list[str] = Field(default_factory=list)


class ValueFreqItem(StrictModel):
    """PII-redacted value frequency bucket for a low-cardinality profiled column."""

    value: str = Field(description="Observed or PII-redacted scalar representation.")
    count: int = Field(ge=0, description="Observed occurrence count in sampled rows.")


class PkContainmentOverlap(StrictModel):
    """Asymmetric FK-to-PK containment overlap ratio computed over bounded local hashes."""

    left_source_id: str = Field(description="Source ID of the candidate FK column.")
    left_table_id: str = Field(description="Table ID of the candidate FK column.")
    left_col: str = Field(description="Candidate FK column name.")
    right_source_id: str = Field(description="Source ID of the target PK/BK column.")
    right_table_id: str = Field(description="Table ID of the target PK/BK column.")
    right_col: str = Field(description="Target PK or non-surrogate BK column name.")
    overlap_ratio: float = Field(
        ge=0.0,
        le=1.0,
        description="Fraction of distinct left hashes contained in right hashes.",
    )
    compared_hashes: int = Field(
        ge=1,
        description="Number of distinct non-null left hashes compared.",
    )
    edge_scope: Literal["intra_source", "cross_source"] | None = Field(
        default=None,
        description="Whether containment is within one source or across sources.",
    )
    edge_kind: Literal["foreign_key", "self_table_hierarchy", "composite_fk", "lookup"] | None = (
        Field(
            default=None,
            description="Structural role of the containment edge.",
        )
    )
    left_cols: list[str] = Field(
        default_factory=list,
        description="Ordered candidate FK column names for single or composite edges.",
    )
    right_cols: list[str] = Field(
        default_factory=list,
        description="Ordered target PK/BK column names for single or composite edges.",
    )
    reverse_overlap_ratio: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Fraction of distinct right hashes contained in left hashes.",
    )
    right_distinct: int | None = Field(
        default=None,
        ge=0,
        description="Number of distinct non-null non-sentinel right key values.",
    )
    left_is_complete: bool | None = Field(
        default=None,
        description="True when left table samples cover the full table.",
    )
    right_is_complete: bool | None = Field(
        default=None,
        description="True when right table samples/digests cover the full key space.",
    )
    confidence_tier: Literal["HIGH", "MEDIUM", "LOW_SUPPRESSED"] | None = Field(
        default=None,
        description="Calibrated containment confidence tier.",
    )
    suppression_reasons: list[str] = Field(
        default_factory=list,
        description="Deterministic reasons if edge was downgraded or suppressed.",
    )
    sentinel_filtered_count: int = Field(
        default=0,
        ge=0,
        description="Non-null left FK row occurrences excluded as sentinels prior to overlap.",
    )
    orphan_ratio: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        allow_inf_nan=False,
        description="Fraction of distinct non-sentinel left hashes absent from right hashes.",
    )
    inferred_cardinality: InferredCardinality | None = Field(
        default=None,
        description="Empirical FK-to-target cardinality inferred over non-sentinel rows.",
    )


class CachedTableSample(StrictModel):
    """PII-tokenized sample rows and completeness metadata cached for a single table."""

    table_id: str = Field(description="Canonical table identifier.")
    schema_fingerprint: str = Field(description="Canonical JCS SHA-256 table schema digest.")
    salt_digest: str = Field(description="16-hex SHA-256 prefix of the HMAC tokenization salt.")
    rows: list[dict[str, Any]] = Field(description="PII-tokenized sample row dictionaries.")
    row_count_est: int | None = Field(
        default=None,
        description="Estimated total row count in the physical source table.",
    )
    is_complete_table: bool = Field(
        description="True when cached rows represent the complete physical table.",
    )
    cached_sample_rows_limit: int = Field(
        ge=1,
        le=5000,
        description="Configured proving sample limit active when cached.",
    )
    target_key_digests: dict[str, list[int]] = Field(
        default_factory=dict,
        description=(
            "Bounded uint64 target key digests keyed by pk_ord-ordered comma-joined column names."
        ),
    )
    capped_digest_keys: list[str] = Field(
        default_factory=list,
        description="Comma-joined key specs whose target_key_digests hit the 10,000-key ceiling.",
    )


class ProvingSampleCacheFile(StrictModel):
    """Per-source proving sample sidecar JSON file stored outside .opendv.zip bundles."""

    source_id: str = Field(description="Source identifier.")
    project_id: str = Field(description="Owning project identifier.")
    created_at_utc: str = Field(description="UTC ISO-8601 creation timestamp.")
    salt_key_id: str = Field(description="Keyring/ephemeral identifier for the tokenization salt.")
    salt_digest: str = Field(description="16-hex SHA-256 prefix of the tokenization salt.")
    cached_sample_rows_limit: int = Field(
        ge=1,
        le=5000,
        description="Sample row ceiling used to build this cache.",
    )
    tables: dict[str, CachedTableSample] = Field(
        default_factory=dict,
        description="Cached table samples keyed by table_id.",
    )


@runtime_checkable
class ProvingRowStorePort(Protocol):
    """Layer-1 port for lazily writing, iterating, and batch-loading cached proving rows."""

    def write_table_rows(self, table_id: str, sample: CachedTableSample) -> None: ...

    def iter_table_rows(self, table_id: str) -> Iterator[Mapping[str, Any]]: ...

    def load_tables_for_batch(
        self, table_ids: Sequence[str]
    ) -> tuple[dict[str, list[dict[str, Any]]], dict[str, bool], str | None]: ...


class PartitioningDiagnostics(StrictModel):
    """Deterministic Stage-1 graph partitioning metrics for super-node & IDF clustering."""

    total_tables: int = Field(ge=0, description="Total physical tables partitioned.")
    extracted_supernode_tables: list[str] = Field(
        default_factory=list,
        description="Table IDs extracted as high-in-degree or registry anchor super-nodes.",
    )
    anchor_hub_count: int = Field(
        default=0, ge=0, description="Number of anchor hub clusters emitted."
    )
    leaf_cluster_count: int = Field(
        default=0, ge=0, description="Number of non-anchor leaf clusters emitted."
    )
    dropped_dense_columns: int = Field(
        default=0, ge=0, description="Count of dense/technical columns pruned prior to MinHash."
    )
    idf_edges_used: int = Field(
        default=0, ge=0, description="Count of IDF-weighted query/containment edges applied."
    )


class TableCluster(StrictModel):
    """Deterministic cluster of related source tables for shard and discovery grouping."""

    cluster_id: str = Field(description="Stable cluster identifier.")
    table_ids: list[str] = Field(
        default_factory=list,
        description="Member table_id values assigned to this cluster.",
    )
    is_anchor_hub: bool = Field(
        default=False,
        description="True when this cluster represents an extracted anchor/super-node Hub.",
    )


@dataclass(frozen=True)
class TableClusterResult:
    """Cluster assignments for a catalog of TableProfile objects."""

    clusters: list[list[str]]
    table_to_cluster: dict[str, str]
    shard_groups: dict[str, str]
    anchor_hub_tables: frozenset[str] = frozenset()
    anchor_hub_clusters: frozenset[str] = frozenset()
    diagnostics: PartitioningDiagnostics | None = None


__all__ = [
    "SURROGATE_BK_RE",
    "SURROGATE_BK_RE_PATTERN",
    "AntiPatternJustification",
    "CachedTableSample",
    "ColumnFormatShape",
    "FragilitySurfaceSummary",
    "InferredCardinality",
    "ModelingPreferences",
    "ModelingStatus",
    "NextActionEnum",
    "PartitioningDiagnostics",
    "PkContainmentOverlap",
    "ProvingRowStorePort",
    "ProvingSampleCacheFile",
    "RealDataCheckStatus",
    "RealDataRuleResult",
    "RemediationHint",
    "TableCluster",
    "TableClusterResult",
    "ValueFreqItem",
]

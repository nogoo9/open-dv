"""Layer-1 Pydantic v2 models for data sources, Graph B profiles, DocumentMap, and MCP."""

from __future__ import annotations

import math
from typing import Literal

from pydantic import Field, model_validator

from opendv.models.diagnostics import StrictModel
from opendv.models.modeling_preferences import (
    ColumnFormatShape,
    PkContainmentOverlap,
    ValueFreqItem,
)

CanonicalSentinel = Literal[
    "",
    "N/A",
    "NA",
    "NONE",
    "NULL",
    "UNKNOWN",
    "TBD",
    "-1",
    "-2",
]

SurrogateKind = Literal[
    "none",
    "monotonic_int",
    "random_uuid_v4",
    "prefixed_operational_id",
]

SourceKind = Literal[
    "sqlite",
    "duckdb",
    "parquet",
    "csv",
    "xlsx",
    "databricks_uc",
    "pdf",
    "markdown",
    "docx",
    "domain_note",
]

SourceStatus = Literal[
    "READY_OFFLINE",
    "NEEDS_LOCAL_SECRET_BINDING",
    "METADATA_ONLY_BINARY_ABSENT",
]


class ConnectorFieldSpec(StrictModel):
    """Metadata descriptor for a single connector configuration form field."""

    key: str
    label: str
    input_kind: Literal["text", "secret", "path", "select"]
    required: bool
    secret_ref: bool
    options: list[str] = Field(default_factory=list)


class ConnectorAdapterSpec(StrictModel):
    """Static descriptor for one of the 6 structured connector adapters."""

    adapter_id: str
    display_name: str
    fields: list[ConnectorFieldSpec]


class ConnectorConfigPayload(StrictModel):
    """Persisted non-sensitive configuration for a connector profile or attached source."""

    adapter_id: str
    display_name: str
    uri_or_path: str = ""
    options: dict[str, str | int | bool] = Field(default_factory=dict)
    secret_refs: list[str] = Field(default_factory=list)
    uploaded_relpath: str | None = None
    selected_tables: list[str] | None = None
    profile_timeout_seconds: int = Field(default=30, ge=1)


class SourceSummary(StrictModel):
    """Summary metadata for an attached project source."""

    source_id: str
    kind: str
    uri_or_filename: str
    status: SourceStatus
    table_count: int = Field(ge=0)
    page_count: int | None = None
    attached_at: str
    locked_in_wave: str | None = None
    approved_scan_pages: list[int] = Field(default_factory=list)
    connector_config: ConnectorConfigPayload | None = None


class ColumnShapeStats(StrictModel):
    """Pre-masking column value shape, pattern, and sentinel summary."""

    profiled_non_null_count: int = Field(ge=0)
    distinct_ratio: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    length_min: int | None = Field(default=None, ge=0)
    length_max: int | None = Field(default=None, ge=0)
    numeric_min: float | None = Field(default=None, allow_inf_nan=False)
    numeric_max: float | None = Field(default=None, allow_inf_nan=False)
    looks_like_enum: bool = False
    observed_enum_values: list[str] = Field(default_factory=list)
    surrogate_kind: SurrogateKind = "none"
    structural_patterns: dict[str, float] = Field(default_factory=dict)
    detected_sentinels: list[CanonicalSentinel] = Field(default_factory=list)
    pii_suppressed: bool = False

    @model_validator(mode="after")
    def _validate_pii_suppression(self) -> ColumnShapeStats:
        if self.pii_suppressed and (
            self.length_min is not None
            or self.length_max is not None
            or self.numeric_min is not None
            or self.numeric_max is not None
            or self.observed_enum_values
        ):
            raise ValueError(
                "pii_suppressed=True requires length/numeric bounds to be None "
                "and observed_enum_values to be empty"
            )
        if (
            self.length_min is not None
            and self.length_max is not None
            and self.length_min > self.length_max
        ):
            raise ValueError(
                f"length_min ({self.length_min}) must be <= length_max ({self.length_max})"
            )
        if (
            self.numeric_min is not None
            and self.numeric_max is not None
            and self.numeric_min > self.numeric_max
        ):
            raise ValueError(
                f"numeric_min ({self.numeric_min}) must be <= numeric_max ({self.numeric_max})"
            )
        for pat_key, pat_val in self.structural_patterns.items():
            if not math.isfinite(pat_val) or pat_val < 0.0 or pat_val > 1.0:
                raise ValueError(
                    f"structural_patterns['{pat_key}'] must be finite in [0.0, 1.0], got {pat_val}"
                )
        return self


class ColumnProfile(StrictModel):
    """Physical column profile in Graph B (up to 5 masked sample values)."""

    col_name: str = Field(description="Physical column name.")
    sql_type: str = Field(description="Source SQL data type string.")
    nullable: bool = Field(description="Whether the physical column permits NULL values.")
    is_pk: bool = Field(description="True if declared as part of the source primary key.")
    pk_ord: int | None = Field(default=None, description="1-based primary key ordinal position.")
    fk_ref: str | None = Field(
        default=None,
        description="Declared foreign key target in 'table.column' form.",
    )
    null_ratio: float = Field(
        ge=0.0,
        le=1.0,
        description="Observed fraction of NULL values across profiled rows.",
    )
    distinct_count_est: int = Field(
        ge=0,
        description="Estimated count of distinct non-null values.",
    )
    pii_tags: list[str] = Field(
        default_factory=list,
        description="Detected PII or secret classification tags.",
    )
    sample_values: list[str | None] = Field(
        default_factory=list,
        max_length=5,
        description="Up to 5 masked sample values for column inspection.",
    )
    format_shape: ColumnFormatShape = Field(
        default="MIXED",
        description="Deterministic column literal shape classification.",
    )
    surrogate_score: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Surrogate identifier likelihood in [0.0, 1.0].",
    )
    top_value_frequencies: list[ValueFreqItem] = Field(
        default_factory=list,
        description="PII-redacted top frequent values when distinct <= 20.",
    )
    shape_stats: ColumnShapeStats | None = Field(
        default=None,
        description="Pre-masking column value shape, pattern, and sentinel summary.",
    )


class ApproximateFdCluster(StrictModel):
    """Empirical approximate functional dependency cluster X -> {Y_1, ..., Y_k} (g3 <= epsilon)."""

    table_id: str | None = Field(
        default=None,
        description="Optional owning TableProfile.table_id when hoisted into cluster packets.",
    )
    determinant_cols: list[str] = Field(
        min_length=1,
        max_length=2,
        description="Ordered unary (|X|=1) or binary (|X|=2) sub-entity determinant column names.",
    )
    dependent_cols: list[str] = Field(
        min_length=2,
        description="Ordered non-PK dependent column names determined by determinant_cols.",
    )
    max_g3_error: float = Field(
        ge=0.0,
        le=1.0,
        allow_inf_nan=False,
        description="Worst-case Kivinen-Mannila g3 error across dependent_cols in [0.0, 1.0].",
    )
    g3_error_by_col: dict[str, float] = Field(
        default_factory=dict,
        description="Per-dependent-column g3 error e(X -> Y) in [0.0, 1.0].",
    )
    distinct_determinant_count: int = Field(
        ge=2,
        description="Distinct non-null non-sentinel determinant tuple count in sampled rows.",
    )
    sampled_row_count: int = Field(
        ge=1,
        description="Total sampled row count N evaluated.",
    )
    support_ratio: float = Field(
        default=1.0,
        ge=0.0,
        le=1.0,
        allow_inf_nan=False,
        description="Fraction of sampled rows carrying non-null non-sentinel determinant values.",
    )


class QueryLogJoinHint(StrictModel):
    """Empirical equi-join and role-playing alias hint mined from read-only SQL query logs."""

    left_table_id: str = Field(description="Resolved left TableProfile.table_id or raw table name.")
    left_cols: list[str] = Field(min_length=1, description="Ordered left join key column names.")
    right_table_id: str = Field(
        description="Resolved right TableProfile.table_id or raw table name."
    )
    right_cols: list[str] = Field(min_length=1, description="Ordered right join key column names.")
    join_kind: str = Field(default="INNER", description="Normalized SQL join type (INNER, LEFT).")
    left_role_alias: str | None = Field(
        default=None,
        description="Semantic role-playing table alias on left side (e.g. 'issuer').",
    )
    right_role_alias: str | None = Field(
        default=None,
        description="Semantic role-playing table alias on right side (e.g. 'custodian').",
    )
    occurrence_count: int = Field(default=1, ge=1, description="Observed query count.")


class QueryLogSurvivorshipHint(StrictModel):
    """Ordered column fallback priority mined from SQL COALESCE/NVL/IFNULL expressions."""

    target_alias: str | None = Field(
        default=None,
        description="PII-scrubbed SELECT business alias of the COALESCE expression.",
    )
    ordered_column_refs: list[str] = Field(
        min_length=2,
        description="Priority-ordered 'table_id.col_name' references inside COALESCE.",
    )
    occurrence_count: int = Field(default=1, ge=1)


class QueryLogDerivedMetricHint(StrictModel):
    """Literal-redacted derived business metric mined from CASE WHEN or arithmetic projections."""

    metric_alias: str = Field(min_length=1, description="PII-scrubbed business alias.")
    expression_kind: Literal["case_when", "arithmetic"] = Field(
        description="Whether derived from CASE WHEN branching or arithmetic operators.",
    )
    source_column_refs: list[str] = Field(
        min_length=1,
        description="Sorted 'table_id.col_name' inputs referenced by the expression.",
    )
    sanitized_formula: str = Field(
        description="Literal-redacted, PII-scrubbed SQL template (max 256 chars).",
    )
    occurrence_count: int = Field(default=1, ge=1)


class TableProfile(StrictModel):
    """Physical table profile inside SourceProfile."""

    table_id: str = Field(description="Canonical table identifier.")
    table_name: str = Field(description="Physical table name in the source.")
    row_count_est: int = Field(ge=0, description="Estimated physical row count.")
    columns: list[ColumnProfile] = Field(description="Ordered physical column profiles.")
    pk_uniqueness_ratio: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Primary-key uniqueness ratio over sampled/total rows.",
    )
    best_non_surrogate_bk_candidate_col: str | None = Field(
        default=None,
        description="Highest-scoring non-surrogate natural BK candidate column.",
    )
    best_non_surrogate_bk_uniqueness_ratio: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Uniqueness ratio of best non-surrogate BK candidate column.",
    )
    cluster_id: str | None = Field(
        default=None,
        description="Assigned deterministic cluster identifier.",
    )
    approx_fd_clusters: list[ApproximateFdCluster] = Field(
        default_factory=list,
        description=(
            "Empirical g3 <= epsilon approximate functional dependency sub-entity clusters."
        ),
    )


class SourceProfile(StrictModel):
    """Graph B physical schema profile for a structured source."""

    source_id: str = Field(description="Attached source identifier.")
    schema_fingerprint: str = Field(description="Canonical source schema fingerprint.")
    table_count: int = Field(ge=0, description="Number of profiled tables in this source.")
    tables: list[TableProfile] = Field(description="Profiled table descriptors.")
    pk_containment_overlaps: list[PkContainmentOverlap] = Field(
        default_factory=list,
        description="Asymmetric FK-to-PK local containment overlaps across sources.",
    )
    query_log_join_hints: list[QueryLogJoinHint] = Field(
        default_factory=list,
        description="Empirical equi-join and role-alias hints mined from SQL query logs.",
    )
    query_log_survivorship_hints: list[QueryLogSurvivorshipHint] = Field(
        default_factory=list,
        description="Column survivorship priority orders mined from SQL COALESCE expressions.",
    )
    query_log_derived_metrics: list[QueryLogDerivedMetricHint] = Field(
        default_factory=list,
        description="PII-scrubbed CASE WHEN and arithmetic derived metric hints from SQL logs.",
    )


class TableIndexEntry(StrictModel):
    """MinHash-clustered table index entry exposed in Step 3a."""

    table_id: str
    source_id: str
    table_name: str
    cluster_id: str
    col_count: int = Field(ge=0)
    pii_col_count: int = Field(ge=0)
    pk_cols: list[str] = Field(default_factory=list)
    fk_refs: list[str] = Field(default_factory=list)
    badge: Literal["NEW", "UPDATED", "UNCHANGED"]
    modeled_version: str | None = None


class TablePreviewPage(StrictModel):
    """Paged row preview for a profiled table."""

    table_id: str
    source_id: str
    columns: list[str]
    rows: list[list[str | None]]
    total_rows: int = Field(ge=0)


class OutlineNode(StrictModel):
    """Document outline heading node."""

    title: str
    page_start: int = Field(ge=1)
    level: int = Field(ge=1)


class PageMapSpec(StrictModel):
    """Per-page structural metadata and canonical text digest."""

    page_number: int = Field(ge=1)
    char_count: int = Field(ge=0)
    has_images: bool
    is_scanned_or_low_density: bool
    ocr_box_count: int = Field(ge=0)
    table_headers: list[str] = Field(default_factory=list)
    heading_preview: str = ""
    canonical_text_sha256: str


class DocumentMap(StrictModel):
    """Structured map of an attached PDF, Markdown, DOCX, or domain note."""

    doc_id: str
    filename: str
    format: Literal["pdf", "markdown", "docx", "domain_note"]
    page_count: int = Field(ge=1)
    approved_scan_pages: list[int] = Field(default_factory=list)
    outline: list[OutlineNode] = Field(default_factory=list)
    pages: list[PageMapSpec] = Field(default_factory=list)


class PageTextView(StrictModel):
    """PII-masked page text returned by Step 3b and Step 4 scouts."""

    doc_id: str
    page_number: int = Field(ge=1)
    masked_text: str
    is_scanned: bool
    scan_approved: bool


def _default_allowed_stages() -> list[Literal["step4_discovery"]]:
    return ["step4_discovery"]


class ExternalMcpServerSpec(StrictModel):
    """Configuration for a user-registered external MCP server."""

    server_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    transport: Literal["stdio", "streamable_http"]
    command: list[str] | None = None
    url: str | None = None
    secret_refs: list[str] = Field(default_factory=list)
    allowed_stages: list[Literal["step4_discovery"]] = Field(
        default_factory=_default_allowed_stages
    )
    allow_scout_calls: bool = False
    allow_document_pages: bool = False
    timeout_seconds: int = Field(default=30, ge=1)
    enabled: bool = True


__all__ = [
    "ApproximateFdCluster",
    "CanonicalSentinel",
    "ColumnProfile",
    "ColumnShapeStats",
    "ConnectorAdapterSpec",
    "ConnectorConfigPayload",
    "ConnectorFieldSpec",
    "DocumentMap",
    "ExternalMcpServerSpec",
    "OutlineNode",
    "PageMapSpec",
    "PageTextView",
    "QueryLogDerivedMetricHint",
    "QueryLogJoinHint",
    "QueryLogSurvivorshipHint",
    "SourceKind",
    "SourceProfile",
    "SourceStatus",
    "SourceSummary",
    "SurrogateKind",
    "TableIndexEntry",
    "TablePreviewPage",
    "TableProfile",
]

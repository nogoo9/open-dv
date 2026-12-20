"""Zone-1 staging UNNEST/extract DTOs and Zone-3 DraftPitSpec models (Layer-1)."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from opendv.models._portable_type_parser import PortableLogicalType
from opendv.models._predicate_eval import PredicateNode
from opendv.models.diagnostics import KeyTierEnum, StrictModel

LinkKind = Literal[
    "STANDARD",
    "TRANSACTIONAL",
    "SAME_AS",
    "HIERARCHICAL",
    "UNSTRUCTURED_EXTRACTION_LINK",
]

SatKind = Literal[
    "STANDARD",
    "MAS",
    "ESAT",
    "PII",
    "AI_PROVENANCE_SATELLITE",
    "EXT",
]

_SAFE_PATH_SEG_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")


class LateralUnnestSpec(StrictModel):
    """Declarative SQL-injection-free Zone-1 LATERAL UNNEST/JSON array flattening spec."""

    source_col: str = Field(
        min_length=1,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
        description="In-scope Z0 or earlier Z1 column identifier to unnest.",
    )
    json_array_path: tuple[str, ...] = Field(
        default=(),
        description="Optional safe JSON key path segments locating the array to unnest.",
    )
    unnest_alias: str = Field(
        min_length=1,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
        description="Identifier alias bound to each unnested element (never 'src' or '_b').",
    )
    ordinality_col: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
        description="Optional 1-based ordinality output column name.",
    )
    outer: bool = Field(
        default=False,
        description="True for LEFT/OUTER LATERAL preservation of empty/NULL arrays.",
    )

    @field_validator("json_array_path", mode="before")
    @classmethod
    def _validate_json_array_path(cls, value: Any) -> tuple[str, ...]:
        if value is None:
            return ()
        seq = tuple(value)
        for seg in seq:
            if not isinstance(seg, str) or not _SAFE_PATH_SEG_RE.fullmatch(seg):
                raise ValueError(f"Unsafe json_array_path segment: {seg!r}")
        return seq

    @model_validator(mode="after")
    def _validate_unnest_alias(self) -> LateralUnnestSpec:
        if self.unnest_alias in ("src", "_b"):
            raise ValueError(f"Reserved unnest_alias {self.unnest_alias!r} is forbidden")
        return self


class StructuredExtractSpec(StrictModel):
    """Declarative SQL-injection-free Zone-1 JSON-Path or Struct field projection spec."""

    target_col: str = Field(
        min_length=1,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
        description="Projected Zone-1 staging view output column name.",
    )
    source_ref: str = Field(
        min_length=1,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
        description="In-scope Z0 column or declared unnest_alias to extract from.",
    )
    extract_kind: Literal["JSON_PATH", "STRUCT_FIELD"] = Field(
        default="JSON_PATH",
        description="Extraction mechanism: JSON_PATH or native STRUCT_FIELD.",
    )
    path_segments: tuple[str | int, ...] = Field(
        default=(),
        description="Ordered safe field/key/index segments (bool forbidden, int >= 0).",
    )
    logical_type: PortableLogicalType = Field(
        default="UTF8_STRING",
        description="Target PortableLogicalType of the extracted Zone-1 column.",
    )
    nullable: bool = Field(
        default=True,
        description="Whether extracted values may be NULL.",
    )
    is_pii: bool = Field(
        default=False,
        description="Whether extracted values contain PII.",
    )

    @field_validator("path_segments", mode="before")
    @classmethod
    def _validate_path_segments(cls, value: Any) -> tuple[str | int, ...]:
        if value is None:
            return ()
        seq = tuple(value)
        for seg in seq:
            if isinstance(seg, bool):
                raise ValueError("bool is not a valid path_segments index")
            if isinstance(seg, int):
                if seg < 0:
                    raise ValueError(f"Negative path_segments index {seg} is forbidden")
            elif isinstance(seg, str):
                if not _SAFE_PATH_SEG_RE.fullmatch(seg):
                    raise ValueError(f"Unsafe path_segments identifier {seg!r}")
            else:
                raise ValueError(f"Unsupported path_segments element {seg!r}")
        return seq


class DraftStagingSpec(StrictModel):
    """Draft Zone-1 staging UNNEST and structured extraction declarations for a table."""

    source_id: str = Field(min_length=1, description="Source system identifier.")
    table_id: str = Field(min_length=1, description="Source table identifier.")
    lateral_unnests: list[LateralUnnestSpec] = Field(
        default_factory=list,
        description="Ordered Zone-1 LATERAL UNNEST specifications.",
    )
    structured_extracts: list[StructuredExtractSpec] = Field(
        default_factory=list,
        description="Ordered Zone-1 JSON-Path and Struct field extractions.",
    )


class DraftPitSpec(StrictModel):
    """Explicit Draft Zone-3 Hub-PIT or Link-PIT specification."""

    pit_name: str = Field(min_length=1, description="Zone Z3 PIT table name (pit_*).")
    root_entity: str = Field(min_length=1, description="Root Hub or Link entity name.")
    root_entity_kind: Literal["HUB", "LINK"] = Field(
        default="HUB",
        description="Whether root_entity is a HUB or LINK.",
    )
    target_satellites: list[str] = Field(
        default_factory=list,
        description="Target non-MAS Satellites tracked in this PIT.",
    )


class IRField(StrictModel):
    """Physical column definition with monotonic field_id for Iceberg/DDL stability."""

    field_id: int = Field(ge=1)
    name: str = Field(min_length=1)
    logical_type: PortableLogicalType
    nullable: bool
    is_pii: bool
    classification_tag: str | None = None


def _assert_monotonic_field_ids(fields: list[IRField], label: str) -> None:
    prev = 0
    for field in fields:
        if field.field_id <= prev:
            raise ValueError(
                f"{label} IRField.field_id must be strictly increasing "
                f"(got {field.field_id} after {prev})"
            )
        prev = field.field_id


class PhysicalLayoutHints(StrictModel):
    """Optional clustering, partitioning, and Iceberg tagging metadata."""

    cluster_by_cols: list[str] = Field(default_factory=list)
    partition_grain: str | None = None
    iceberg_tags: dict[str, str] = Field(default_factory=dict)


class LinkParticipantHashSpec(StrictModel):
    """Per-participant Algorithm A.5 hash specification inside a Link HashRecipeSpec."""

    hub_name: str = ""
    role_name: str
    target_hub_binding_table_id: str | None = None
    bkcc_literal: str | None = None
    bkcc_col: str | None = None
    key_tier: KeyTierEnum = "TIER_2_ENTERPRISE_SOR"
    source_columns: list[str]
    unknown_predicate: PredicateNode | None = None
    error_predicate: PredicateNode | None = None
    is_degenerate: bool = False
    is_nullable: bool | None = None


class HashRecipeSpec(StrictModel):
    """Storage-neutral Algorithm A.5 hash recipe lowered by target compilers."""

    target_col: str = Field(min_length=1)
    recipe_kind: Literal["HUB_HK", "LINK_HK", "SAT_HASH_DIFF"]
    bkcc_literal: str | None = None
    bkcc_col: str | None = None
    source_columns: list[str]
    sort_alphabetically: bool
    key_columns: list[str] = Field(default_factory=list)
    participant_specs: list[LinkParticipantHashSpec] = Field(default_factory=list)
    unknown_predicate: PredicateNode | None = None
    error_predicate: PredicateNode | None = None
    is_optional_inapplicable: bool = False


__all__ = [
    "DraftPitSpec",
    "DraftStagingSpec",
    "HashRecipeSpec",
    "IRField",
    "LateralUnnestSpec",
    "LinkKind",
    "LinkParticipantHashSpec",
    "PhysicalLayoutHints",
    "SatKind",
    "StructuredExtractSpec",
    "_assert_monotonic_field_ids",
]

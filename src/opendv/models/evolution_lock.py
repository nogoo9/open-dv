"""Sealed wave EvolutionLockSpec and fine-grained Hub/Link/Satellite grain lock models."""

from __future__ import annotations

from pydantic import Field

from opendv.models._portable_type_parser import PortableLogicalType
from opendv.models._vault_ir_z1_z3 import LinkKind, SatKind
from opendv.models.diagnostics import KeyTierEnum, StrictModel


class LockedHubGrainSpec(StrictModel):
    """Sealed physical and per-binding Business Key grain, KeyTier, BKCC, and type contract."""

    canonical_bk_tuple: tuple[str, ...] = ()
    binding_bk_tuples: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    key_tier: KeyTierEnum
    binding_key_tiers: dict[str, KeyTierEnum] = Field(default_factory=dict)
    bkcc_literals: dict[str, str | None] = Field(default_factory=dict)
    bkcc_cols: dict[str, str | None] = Field(default_factory=dict)
    bk_types: dict[str, PortableLogicalType] = Field(default_factory=dict)


class LockedLinkParticipantSpec(StrictModel):
    """Ordered Hub role participant contract inside a sealed Link (preserving self-links)."""

    hub_name: str
    role_name: str
    fk_col_name: str
    source_col_names: tuple[str, ...] = ()
    key_tier: KeyTierEnum | None = None
    bkcc_literal: str | None = None
    bkcc_col: str | None = None
    is_nullable: bool | None = None


class LockedLinkGrainSpec(StrictModel):
    """Sealed Link kind, ordered role participants, degenerate keys, and driving Hub."""

    link_kind: LinkKind
    participants: tuple[LockedLinkParticipantSpec, ...] = ()
    degenerate_keys: tuple[str, ...] = ()
    driving_hub: str | None = None


class LockedSatelliteSpec(StrictModel):
    """Sealed Satellite structural, temporal, hash-diff, and attribute type/nullability lock."""

    sat_kind: SatKind
    parent_name: str
    hash_diff_cols: tuple[str, ...] = ()
    child_dependent_keys: tuple[str, ...] = ()
    driving_keys: tuple[str, ...] = ()
    is_bitemporal: bool = False
    applied_dts_col: str | None = None
    extends_sat_name: str | None = None
    companion_epoch: int | None = Field(default=None, ge=1)
    attr_types: dict[str, PortableLogicalType] = Field(default_factory=dict)
    attr_nullability: dict[str, bool] = Field(default_factory=dict)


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
    locked_hub_specs: dict[str, LockedHubGrainSpec] = Field(default_factory=dict)
    locked_link_specs: dict[str, LockedLinkGrainSpec] = Field(default_factory=dict)
    locked_sat_specs: dict[str, LockedSatelliteSpec] = Field(default_factory=dict)
    locked_source_column_types: dict[str, dict[str, PortableLogicalType]] = Field(
        default_factory=dict
    )


__all__ = [
    "EvolutionLockSpec",
    "LockedHubGrainSpec",
    "LockedLinkGrainSpec",
    "LockedLinkParticipantSpec",
    "LockedSatelliteSpec",
]

"""Layer-1 Merkle JCS persistence manifests, entity slices, patches, and delta plans.

Intentionally excluded from `opendv.models.__init__` to respect the D16 token budget.
"""

from __future__ import annotations

from typing import Any, Final, Literal

from pydantic import Field

from opendv.models.diagnostics import StrictModel
from opendv.models.evolution_lock import LockedSatelliteSpec
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.ontology import ConceptTableBinding
from opendv.models.project_spi import ArtifactKind
from opendv.models.vault_ir import ColumnTriageEntry

MerkleEntityKind = Literal[
    "table_profile",
    "bronze_table",
    "staging_view",
    "hub",
    "link",
    "satellite",
    "ref_table",
    "pit_bridge",
    "business_rule_sat",
    "mart_view",
    "column_triage_slice",
    "concept_binding_slice",
    "catalog_description_slice",
    "table_overlap_slice",
    "evolution_column_slice",
    "evolution_sat_slice",
    "evolution_alias_slice",
]


DECOMPOSABLE_ARTIFACT_KINDS: Final[frozenset[ArtifactKind]] = frozenset(
    {
        ArtifactKind.VAULT_IR,
        ArtifactKind.SOURCE_PROFILE,
        ArtifactKind.ONTOLOGY,
        ArtifactKind.CATALOG_DESCRIPTIONS,
        ArtifactKind.EVOLUTION_LOCK,
    }
)
KIND_ALLOWED_LEAF_KINDS: Final[dict[ArtifactKind, frozenset[str]]] = {
    ArtifactKind.VAULT_IR: frozenset(
        {
            "bronze_table",
            "staging_view",
            "hub",
            "link",
            "satellite",
            "ref_table",
            "pit_bridge",
            "business_rule_sat",
            "mart_view",
            "column_triage_slice",
        }
    ),
    ArtifactKind.SOURCE_PROFILE: frozenset({"table_profile", "table_overlap_slice"}),
    ArtifactKind.ONTOLOGY: frozenset({"concept_binding_slice"}),
    ArtifactKind.CATALOG_DESCRIPTIONS: frozenset({"catalog_description_slice"}),
    ArtifactKind.EVOLUTION_LOCK: frozenset(
        {"evolution_column_slice", "evolution_sat_slice", "evolution_alias_slice"}
    ),
}


class MerkleArtifactManifest(StrictModel):
    """Flat key-sorted Merkle JCS manifest stored in `artifacts.payload_json`."""

    envelope_version: Literal["merkle_v1"] = "merkle_v1"
    artifact_kind: ArtifactKind
    header: dict[str, Any] = Field(default_factory=dict)
    sorted_leaves: dict[MerkleEntityKind, dict[str, str]] = Field(default_factory=dict)


class ColumnTriageSlice(StrictModel):
    """Per-table column triage slice stored as a Merkle JCS leaf."""

    table_id: str
    entries: list[ColumnTriageEntry] = Field(default_factory=list)


class ConceptTableBindingSlice(StrictModel):
    """Per-concept table-binding slice stored as a Merkle JCS leaf."""

    concept_id: str
    bindings: list[ConceptTableBinding] = Field(default_factory=list)


class CatalogDescriptionSlice(StrictModel):
    """Per-table column description slice stored as a Merkle JCS leaf."""

    table_id: str
    column_descriptions: dict[str, str] = Field(default_factory=dict)


class TableOverlapSlice(StrictModel):
    """Per-table PK/FK containment overlap slice stored as a Merkle JCS leaf."""

    table_id: str
    overlaps: list[PkContainmentOverlap] = Field(default_factory=list)


class EvolutionColumnSlice(StrictModel):
    """Per-table sealed EvolutionLock column/type/Iceberg HWM slice."""

    table_id: str
    locked_columns: list[str] = Field(default_factory=list)
    locked_types: dict[str, str] = Field(default_factory=dict)
    iceberg_high_water_marks: dict[str, int] = Field(default_factory=dict)


class EvolutionSatSlice(StrictModel):
    """Per-satellite sealed EvolutionLock specification slice."""

    sat_name: str
    locked_sat_spec: LockedSatelliteSpec


class EvolutionAliasSlice(StrictModel):
    """Per-entity physical alias mapping slice in EvolutionLock."""

    alias_key: str
    physical_alias: str


class ScopedVaultSlice(StrictModel):
    """Partial Vault IR hydration payload for dirty-slice synthesis and diffs."""

    project_id: str
    revision_id: str
    entity_keys_by_kind: dict[MerkleEntityKind, list[str]] = Field(default_factory=dict)
    entities: dict[MerkleEntityKind, dict[str, dict[str, Any]]] = Field(default_factory=dict)
    manifest_sha256: str


class VaultEntityPatch(StrictModel):
    """Entity-level upsert or delete patch against a Merkle-backed revision."""

    entity_kind: MerkleEntityKind
    entity_key: str
    operation: Literal["UPSERT", "DELETE"]
    payload: dict[str, Any] | None = None
    expected_prior_sha256: str | None = None


class DeltaSynthesisPlan(StrictModel):
    """Dirty-slice synthesis plan identifying dirty vs carried-forward entities."""

    dirty_table_ids: list[str] = Field(default_factory=list)
    dirty_entity_names: list[str] = Field(default_factory=list)
    carried_forward_entity_names: list[str] = Field(default_factory=list)
    invalidated_z3_names: list[str] = Field(default_factory=list)
    full_rebuild: bool = False


__all__ = [
    "DECOMPOSABLE_ARTIFACT_KINDS",
    "KIND_ALLOWED_LEAF_KINDS",
    "CatalogDescriptionSlice",
    "ColumnTriageSlice",
    "ConceptTableBindingSlice",
    "DeltaSynthesisPlan",
    "EvolutionAliasSlice",
    "EvolutionColumnSlice",
    "EvolutionSatSlice",
    "MerkleArtifactManifest",
    "MerkleEntityKind",
    "ScopedVaultSlice",
    "TableOverlapSlice",
    "VaultEntityPatch",
]

"""Shared Layer-1 Data Vault signal contracts, role resolver, and signal index."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal

from pydantic import Field

from opendv.models.business_vault import BusinessRuleSatSpec, DraftBusinessRuleSatSpec
from opendv.models.diagnostics import (
    AntiPatternJustification,
    BlastRadiusTier,
    ConstraintSeverity,
    StrictModel,
    VerifierDiagnostic,
)
from opendv.models.evolution_lock import EvolutionLockSpec
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptAttribute,
    GraphAOntology,
    OntologyRelationship,
)
from opendv.models.project import OntologyWaiverSpec
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import (
    DraftBridgeSpec,
    DraftHubSpec,
    DraftLinkSpec,
    DraftPitSpec,
    DraftSatelliteSpec,
    DraftStagingSpec,
)
from opendv.models.vault_ir_certified import (
    BronzeTableSpec,
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    MartViewSpec,
    PitBridgeSpec,
    RefTableSpec,
    StagingViewSpec,
)

DvEntityRole = Literal[
    "bronze",
    "ref",
    "staging",
    "hub",
    "link",
    "t_link",
    "sal",
    "sat",
    "sat_ext",
    "sat_ai",
    "mas",
    "esat",
    "sat_pii",
    "pit",
    "bridge",
    "mart_view",
]

DefectFamily = Literal[
    "HUB_KEY_TIER",
    "DEMOTED_NATURAL_KEY",
    "WEAK_DEPENDENT_HUB",
    "LINK_ARITY",
    "TRANSACTIONAL_LINK_MUTABILITY",
    "OPTIONAL_LINK_ZERO_KEY_RISK",
    "SAL_TEMPORAL_GAP",
    "SINGLE_ACTIVE_SAT",
    "FAT_OR_MIXED_VELOCITY_SAT",
    "BITEMPORAL_GAP",
    "QUERY_FANOUT_NO_PIT",
    "NUMERIC_PRECISION",
    "CLOSED_ENUM",
]

SEQ_COL_RE = re.compile(r"(?i)(?:^line_no$|^seq_no$|^item_idx$|_seq$|_line_no$)")

VERIFIER_RULE_TO_DEFECT_FAMILY: Final[dict[str, DefectFamily]] = {
    "DV-AP-002": "LINK_ARITY",
    "DV-AP-003": "HUB_KEY_TIER",
    "DV-AP-004": "WEAK_DEPENDENT_HUB",
    "DV-AP-005": "FAT_OR_MIXED_VELOCITY_SAT",
    "DV-AP-007": "TRANSACTIONAL_LINK_MUTABILITY",
    "DV-AP-008": "BITEMPORAL_GAP",
    "DV-AP-012": "QUERY_FANOUT_NO_PIT",
}

_LINK_KIND_TO_ROLE: Final[dict[str, DvEntityRole]] = {
    "STANDARD": "link",
    "HIERARCHICAL": "link",
    "UNSTRUCTURED_EXTRACTION_LINK": "link",
    "TRANSACTIONAL": "t_link",
    "SAME_AS": "sal",
}

_SAT_KIND_TO_ROLE: Final[dict[str, DvEntityRole]] = {
    "STANDARD": "sat",
    "MAS": "mas",
    "ESAT": "esat",
    "PII": "sat_pii",
    "EXT": "sat_ext",
    "AI_PROVENANCE_SATELLITE": "sat_ai",
}

VaultEntityInput = (
    CertifiedHubSpec
    | CertifiedLinkSpec
    | CertifiedSatelliteSpec
    | BusinessRuleSatSpec
    | PitBridgeSpec
    | RefTableSpec
    | BronzeTableSpec
    | StagingViewSpec
    | MartViewSpec
    | DraftHubSpec
    | DraftLinkSpec
    | DraftSatelliteSpec
    | DraftBusinessRuleSatSpec
    | DraftPitSpec
    | DraftBridgeSpec
    | DraftStagingSpec
    | Mapping[str, Any]
)


class InputCoverage(StrictModel):
    """Weighted evidence completeness summary across optional runtime/design inputs."""

    ratio: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    has_profiles: bool
    has_ontology: bool
    has_symbolic_verifier: bool
    has_matched_v6_prover: bool
    has_matched_v8_horizon: bool
    missing_inputs: list[str] = Field(default_factory=list)


def resolve_dv_entity_role(entity: VaultEntityInput) -> DvEntityRole:
    """Resolve canonical DvEntityRole for a certified/draft IR entity or raw IR mapping."""
    if isinstance(entity, (CertifiedHubSpec, DraftHubSpec)):
        return "hub"
    if isinstance(entity, (CertifiedLinkSpec, DraftLinkSpec)):
        return _LINK_KIND_TO_ROLE[entity.link_kind]
    if isinstance(entity, (CertifiedSatelliteSpec, DraftSatelliteSpec)):
        return _SAT_KIND_TO_ROLE[entity.sat_kind]
    if isinstance(entity, (BusinessRuleSatSpec, DraftBusinessRuleSatSpec)):
        return "sat"
    if isinstance(entity, PitBridgeSpec):
        return "bridge" if entity.object_kind == "BRIDGE" else "pit"
    if isinstance(entity, DraftPitSpec):
        return "pit"
    if isinstance(entity, DraftBridgeSpec):
        return "bridge"
    if isinstance(entity, RefTableSpec):
        return "ref"
    if isinstance(entity, BronzeTableSpec):
        return "bronze"
    if isinstance(entity, (StagingViewSpec, DraftStagingSpec)):
        return "staging"
    if isinstance(entity, MartViewSpec):
        return "mart_view"
    if isinstance(entity, Mapping):
        if "hub_name" in entity:
            return "hub"
        if "link_kind" in entity:
            kind = str(entity["link_kind"] or "STANDARD")
            return _LINK_KIND_TO_ROLE.get(kind, "link")
        if "sat_kind" in entity:
            skind = str(entity["sat_kind"] or "STANDARD")
            if skind == "AI_PROVENANCE":
                return "sat_ai"
            return _SAT_KIND_TO_ROLE.get(skind, "sat")
        if "object_kind" in entity:
            return "bridge" if str(entity["object_kind"]) == "BRIDGE" else "pit"
        if "rule_id" in entity and "sat_name" in entity:
            return "sat"
        if "pit_name" in entity:
            return "pit"
        if "bridge_name" in entity:
            return "bridge"
        if "ref_name" in entity:
            return "ref"
        if "table_name" in entity:
            return "bronze"
        if (
            "col_lineage_mappings" in entity
            or "lateral_unnests" in entity
            or "structured_extracts" in entity
        ):
            return "staging"
        if "select_exprs" in entity or "root_entity" in entity:
            return "mart_view"
        raise TypeError(
            f"Unsupported Vault entity mapping for role resolution: {sorted(entity)}"
        )
    raise TypeError(f"Unsupported Vault entity type for role resolution: {type(entity).__name__}")


def is_diagnostic_waived(
    diag: VerifierDiagnostic,
    *,
    justifications: Sequence[AntiPatternJustification] = (),
    ontology_waivers: Sequence[OntologyWaiverSpec] = (),
) -> bool:
    """Return True if a V6b diagnostic is waived by justifications or OntologyWaiverSpecs."""
    if not diag.waivable:
        return False
    for just in justifications:
        if (just.actor == "human" or just.reviewed_by_v7) and (
            (just.rule_id == diag.rule_id and just.entity_name == diag.entity_name)
            or (
                diag.suggested_waiver_id is not None
                and just.waiver_id == diag.suggested_waiver_id
            )
        ):
            return True
    if diag.rule_id.startswith("ONT-AP-"):
        for ow in ontology_waivers:
            if ow.rule_id == diag.rule_id and (
                (diag.concept_uri is not None and ow.concept_uri == diag.concept_uri)
                or (
                    diag.suggested_waiver_id is not None
                    and ow.waiver_id == diag.suggested_waiver_id
                )
            ):
                return True
    return False


@dataclass(frozen=True, slots=True)
class VaultSignalIndex:
    """Indexed ontology, source-profile, and evolution-lock signals for O(N) checks."""

    concepts_by_uri: dict[str, CanonicalBusinessConcept]
    relationships_by_uri: dict[str, OntologyRelationship]
    bindings_by_table_col: dict[
        tuple[str, str], tuple[CanonicalBusinessConcept, ConceptAttribute | None]
    ]
    table_profiles: dict[str, TableProfile]
    column_profiles: dict[tuple[str, str], ColumnProfile]
    profiled_column_keys: frozenset[tuple[str, str]]
    lock_by_hub: dict[str, list[str]]
    lock_by_link: dict[str, list[str]]


def build_vault_signal_index(
    ir: CertifiedVaultIR,
    profiles: Sequence[SourceProfile] = (),
    ontology: GraphAOntology | None = None,
    locks: EvolutionLockSpec | None = None,
) -> VaultSignalIndex:
    """Build an immutable VaultSignalIndex from IR, profiles, locks, and ontology."""
    _ = ir
    concepts_by_uri: dict[str, CanonicalBusinessConcept] = {}
    relationships_by_uri: dict[str, OntologyRelationship] = {}
    bindings_by_table_col: dict[
        tuple[str, str], tuple[CanonicalBusinessConcept, ConceptAttribute | None]
    ] = {}
    if ontology is not None:
        concepts_by_uri = {c.concept_uri: c for c in ontology.concepts}
        relationships_by_uri = {r.relationship_uri: r for r in ontology.relationships}
        for concept in ontology.concepts:
            attr_by_name = {a.name: a for a in concept.attributes}
            for tb in concept.table_bindings:
                attr = (
                    attr_by_name.get(tb.attribute_name)
                    if tb.attribute_name is not None
                    else attr_by_name.get(tb.col_name)
                )
                bindings_by_table_col[(tb.table_id, tb.col_name)] = (concept, attr)

    table_profiles: dict[str, TableProfile] = {}
    column_profiles: dict[tuple[str, str], ColumnProfile] = {}
    for prof in profiles:
        for tbl in prof.tables:
            table_profiles[tbl.table_id] = tbl
            for col in tbl.columns:
                column_profiles[(tbl.table_id, col.col_name)] = col

    lock_by_hub: dict[str, list[str]] = {}
    lock_by_link: dict[str, list[str]] = {}
    if locks is not None:
        for hub_name in dict.fromkeys([*locks.locked_hub_specs, *locks.locked_hub_bks]):
            h_spec = locks.locked_hub_specs.get(hub_name)
            legacy_bks = locks.locked_hub_bks.get(hub_name, [])
            if h_spec is not None and h_spec.canonical_bk_tuple:
                lock_by_hub[hub_name] = list(h_spec.canonical_bk_tuple)
            elif legacy_bks:
                lock_by_hub[hub_name] = list(legacy_bks)
            else:
                lock_by_hub[hub_name] = []
        for link_name in dict.fromkeys([*locks.locked_link_specs, *locks.locked_links]):
            l_spec = locks.locked_link_specs.get(link_name)
            legacy_links = locks.locked_links.get(link_name, [])
            if l_spec is not None and l_spec.participants:
                lock_by_link[link_name] = [p.hub_name for p in l_spec.participants]
            elif legacy_links:
                lock_by_link[link_name] = list(legacy_links)
            else:
                lock_by_link[link_name] = []

    return VaultSignalIndex(
        concepts_by_uri=concepts_by_uri,
        relationships_by_uri=relationships_by_uri,
        bindings_by_table_col=bindings_by_table_col,
        table_profiles=table_profiles,
        column_profiles=column_profiles,
        profiled_column_keys=frozenset(column_profiles.keys()),
        lock_by_hub=lock_by_hub,
        lock_by_link=lock_by_link,
    )


__all__ = [
    "SEQ_COL_RE",
    "VERIFIER_RULE_TO_DEFECT_FAMILY",
    "BlastRadiusTier",
    "ConstraintSeverity",
    "DefectFamily",
    "DvEntityRole",
    "InputCoverage",
    "VaultEntityInput",
    "VaultSignalIndex",
    "build_vault_signal_index",
    "is_diagnostic_waived",
    "resolve_dv_entity_role",
]

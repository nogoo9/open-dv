"""Shared deterministic rule catalog, signal helpers, and finding builder for constraints."""

from __future__ import annotations

import re
from typing import Final

from opendv.models.constraints import (
    ConstraintDomain,
    ConstraintFinding,
    ConstraintKind,
    SignalSource,
)
from opendv.models.diagnostics import BlastRadiusTier, ConstraintSeverity
from opendv.models.json_hasher import sha256_jcs
from opendv.models.sources import ColumnProfile, TableProfile
from opendv.models.vault_signals import DefectFamily, DvEntityRole

VALIDITY_TEMPORAL_ROLES: Final[frozenset[str]] = frozenset(
    {"bitemporal_effective", "valid_at", "valid_from", "valid_to"}
)
MAS_COL_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)(?:_seq|_line|_item|_ord|_idx|status|state|type)$"
)
CHILD_KEY_COL_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)(?:_line_no|_seq_no|_item_idx|_seq|_line|_item|_ord|_idx)$"
)
TEMP_COL_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)(?:_at|_dts|_date|effective|valid|applied|as_of)"
)
BLAST_RADIUS_TIERS: Final[tuple[BlastRadiusTier, ...]] = (
    "IRREVERSIBLE_REKEY",
    "NEW_STRUCTURE_REQUIRED",
    "DOWNSTREAM_QUERY_DEBT",
    "ADDITIVE_MITIGABLE",
)
CONSTRAINT_DOMAINS: Final[list[ConstraintDomain]] = [
    "HUB_IDENTITY_KEYS",
    "LINK_GRAIN_RELATIONSHIPS",
    "SATELLITE_GRANULARITY_HISTORY",
    "HASHING_SENTINELS_TYPES",
]


class RuleCatalogMeta:
    """Static metadata for a single deterministic CON-* constraint rule."""

    __slots__ = (
        "blast_radius",
        "defect_family",
        "domain",
        "linked_v6b",
        "rule_id",
        "severity",
        "summary",
    )

    def __init__(
        self,
        rule_id: str,
        domain: ConstraintDomain,
        defect_family: DefectFamily,
        blast_radius: BlastRadiusTier,
        severity: ConstraintSeverity,
        linked_v6b: tuple[str, ...],
        summary: str,
    ) -> None:
        self.rule_id = rule_id
        self.domain = domain
        self.defect_family = defect_family
        self.blast_radius = blast_radius
        self.severity = severity
        self.linked_v6b = linked_v6b
        self.summary = summary


RULE_CATALOG: Final[dict[str, RuleCatalogMeta]] = {
    meta.rule_id: meta
    for meta in (
        RuleCatalogMeta(
            "CON-HUB-001",
            "HUB_IDENTITY_KEYS",
            "HUB_KEY_TIER",
            "IRREVERSIBLE_REKEY",
            "HIGH",
            ("DV-AP-003",),
            "Hub business key tier or surrogate profile risks cross-source key collisions.",
        ),
        RuleCatalogMeta(
            "CON-HUB-002",
            "HUB_IDENTITY_KEYS",
            "DEMOTED_NATURAL_KEY",
            "DOWNSTREAM_QUERY_DEBT",
            "MEDIUM",
            (),
            "Standard external identifier or business key resides only in a Satellite.",
        ),
        RuleCatalogMeta(
            "CON-HUB-003",
            "HUB_IDENTITY_KEYS",
            "WEAK_DEPENDENT_HUB",
            "IRREVERSIBLE_REKEY",
            "HIGH",
            ("DV-AP-004",),
            "Hub modeled on a dependent sequence or low-cardinality lookup without parent key.",
        ),
        RuleCatalogMeta(
            "CON-LNK-001",
            "LINK_GRAIN_RELATIONSHIPS",
            "LINK_ARITY",
            "NEW_STRUCTURE_REQUIRED",
            "HIGH",
            ("DV-AP-002",),
            "Link participant arity freezes unit-of-work grain upon release seal.",
        ),
        RuleCatalogMeta(
            "CON-LNK-002",
            "LINK_GRAIN_RELATIONSHIPS",
            "TRANSACTIONAL_LINK_MUTABILITY",
            "NEW_STRUCTURE_REQUIRED",
            "HIGH",
            ("DV-AP-007",),
            "Link kind mismatches mutable state signals or immutable event semantics.",
        ),
        RuleCatalogMeta(
            "CON-LNK-003",
            "LINK_GRAIN_RELATIONSHIPS",
            "OPTIONAL_LINK_ZERO_KEY_RISK",
            "DOWNSTREAM_QUERY_DEBT",
            "MEDIUM",
            (),
            "Nullable Link participant routes NULL references into zero-key sentinel records.",
        ),
        RuleCatalogMeta(
            "CON-LNK-004",
            "LINK_GRAIN_RELATIONSHIPS",
            "SAL_TEMPORAL_GAP",
            "DOWNSTREAM_QUERY_DEBT",
            "MEDIUM",
            (),
            "Same-As Link lacks an attached Satellite to track crosswalk provenance or validity.",
        ),
        RuleCatalogMeta(
            "CON-SAT-001",
            "SATELLITE_GRANULARITY_HISTORY",
            "SINGLE_ACTIVE_SAT",
            "NEW_STRUCTURE_REQUIRED",
            "HIGH",
            (),
            "Standard Satellite single-row grain risks PK collisions if multiplicity grows.",
        ),
        RuleCatalogMeta(
            "CON-SAT-002",
            "SATELLITE_GRANULARITY_HISTORY",
            "FAT_OR_MIXED_VELOCITY_SAT",
            "ADDITIVE_MITIGABLE",
            "MEDIUM",
            ("DV-AP-005",),
            "Satellite mixes source feeds, wide attribute count, or mixed-velocity write amp.",
        ),
        RuleCatalogMeta(
            "CON-SAT-003",
            "SATELLITE_GRANULARITY_HISTORY",
            "BITEMPORAL_GAP",
            "ADDITIVE_MITIGABLE",
            "MEDIUM",
            ("DV-AP-008",),
            "Entity tracks system ingestion time only without bitemporal or effectivity coverage.",
        ),
        RuleCatalogMeta(
            "CON-SAT-004",
            "SATELLITE_GRANULARITY_HISTORY",
            "QUERY_FANOUT_NO_PIT",
            "DOWNSTREAM_QUERY_DEBT",
            "MEDIUM",
            ("DV-AP-012",),
            "High-fanout Hub or Information Mart lacks a Zone Z3 PIT query accelerator.",
        ),
        RuleCatalogMeta(
            "CON-TYP-001",
            "HASHING_SENTINELS_TYPES",
            "NUMERIC_PRECISION",
            "ADDITIVE_MITIGABLE",
            "LOW",
            (),
            "Narrow INT32 or Decimal(<18) Satellite attribute risks overflow on growth.",
        ),
        RuleCatalogMeta(
            "CON-TYP-002",
            "HASHING_SENTINELS_TYPES",
            "CLOSED_ENUM",
            "ADDITIVE_MITIGABLE",
            "INFO",
            (),
            "Reference table locks a fixed closed set of enumeration codes.",
        ),
    )
}


def effective_distinct_ratio(
    col_profile: ColumnProfile | None,
    table_profile: TableProfile | None,
) -> float | None:
    """Compute distinct ratio using shape_stats first, falling back to distinct_count_est."""
    if col_profile is None:
        return None
    if col_profile.shape_stats is not None:
        return col_profile.shape_stats.distinct_ratio
    if table_profile is None:
        return None
    return col_profile.distinct_count_est / max(1, table_profile.row_count_est)


def build_finding(
    rule_id: str,
    *,
    kind: ConstraintKind,
    entity_name: str,
    entity_role: DvEntityRole,
    signal_source: SignalSource,
    title: str,
    summary: str,
    breaking_business_shape: str,
    impact: str,
    recommended_action: str,
    attribute_name: str | None = None,
    concept_uri: str | None = None,
) -> ConstraintFinding:
    """Build a deterministic ConstraintFinding backed by RULE_CATALOG metadata."""
    meta = RULE_CATALOG[rule_id]
    digest = sha256_jcs(
        {
            "rule_id": rule_id,
            "kind": kind,
            "entity_name": entity_name,
            "attribute_name": attribute_name or "",
            "concept_uri": concept_uri or "",
        }
    )[:16]
    return ConstraintFinding(
        finding_id=f"con-{digest}",
        rule_id=rule_id,
        kind=kind,
        domain=meta.domain,
        defect_family=meta.defect_family,
        blast_radius=meta.blast_radius,
        severity=meta.severity if kind == "RISK" else "INFO",
        entity_name=entity_name,
        entity_role=entity_role,
        attribute_name=attribute_name,
        concept_uri=concept_uri,
        signal_source=signal_source,
        title=title,
        summary=summary,
        breaking_business_shape=breaking_business_shape,
        impact=impact,
        recommended_action=recommended_action,
        related_verifier_rule_ids=list(meta.linked_v6b),
    )

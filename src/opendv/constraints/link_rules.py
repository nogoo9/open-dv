"""Deterministic Link grain & relationship lock-in rules (`CON-LNK-001..004`)."""

from __future__ import annotations

import re
from typing import Final

from opendv.constraints._catalog import VALIDITY_TEMPORAL_ROLES, build_finding
from opendv.models.constraints import ConstraintFinding, SignalSource
from opendv.models.ontology import OntologyRelationship
from opendv.models.vault_ir_certified import CertifiedLinkSpec, CertifiedVaultIR
from opendv.models.vault_signals import VaultSignalIndex, resolve_dv_entity_role

_MUTABLE_STATUS_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)(?:^|_)(?:status|state|stage|phase|updated_at|modified_at|is_active|cancelled|canceled)(?:$|_)"
)
_IMMUTABLE_EVENT_COLS: Final[frozenset[str]] = frozenset({"event_dts", "occurred_at"})
_COMMITMENT_ARITY_KINDS: Final[frozenset[str]] = frozenset(
    {"STANDARD", "HIERARCHICAL", "UNSTRUCTURED_EXTRACTION_LINK"}
)
_MEGA_LINK_ARITY_MIN: Final[int] = 5
_STANDARD_ARITY_MIN: Final[int] = 2
_STANDARD_ARITY_MAX: Final[int] = 4


def _check_link_arity(
    lnk: CertifiedLinkSpec,
    rel: OntologyRelationship | None,
) -> ConstraintFinding | None:
    role = resolve_dv_entity_role(lnk)
    n_parts = len(lnk.participants)
    sig_src: SignalSource = "ontology" if rel is not None else "structural"
    if n_parts >= _MEGA_LINK_ARITY_MIN:
        return build_finding(
            "CON-LNK-001",
            kind="RISK",
            entity_name=lnk.link_name,
            entity_role=role,
            signal_source=sig_src,
            title=f"High-arity Mega-Link {lnk.link_name} ({n_parts} participants)",
            summary=(
                f"Link {lnk.link_name} joins {n_parts} Hub participants, increasing sparse "
                "zero-key coupling and grain lock-in."
            ),
            breaking_business_shape=(
                "Optional or later-wave processes add or split participants in the event."
            ),
            impact="Locked Link grain requires creating a new extended Link structure.",
            recommended_action=(
                "Split optional participants into companion Links or confirm atomic grain."
            ),
        )
    if lnk.link_kind in _COMMITMENT_ARITY_KINDS and (
        _STANDARD_ARITY_MIN <= n_parts <= _STANDARD_ARITY_MAX
    ):
        return build_finding(
            "CON-LNK-001",
            kind="COMMITMENT",
            entity_name=lnk.link_name,
            entity_role=role,
            signal_source=sig_src,
            title=f"Link {lnk.link_name} locks {n_parts}-way unit-of-work arity",
            summary=(
                f"{lnk.link_kind} Link {lnk.link_name} locks {n_parts} participants "
                f"({', '.join(p.hub_name for p in lnk.participants)})."
            ),
            breaking_business_shape="Business process adds another participant Hub to this event.",
            impact="Cannot alter locked Link grain in place; requires a new extended Link.",
            recommended_action="Verify unit-of-work participants before sealing this wave.",
        )
    return None


def _has_mutable_ontology_signal(
    lnk: CertifiedLinkSpec,
    rel: OntologyRelationship | None,
    signal_index: VaultSignalIndex,
) -> bool:
    if rel is not None:
        if any(a.temporal_role in VALIDITY_TEMPORAL_ROLES for a in rel.link_attributes):
            return True
        for curi in (rel.source_concept_uri, rel.target_concept_uri):
            concept = signal_index.concepts_by_uri.get(curi)
            if concept is not None and any(
                tag.lower() == "mutable_event" for tag in concept.governance_tags
            ):
                return True
    for sb in lnk.source_bindings:
        for col in {*sb.col_mappings.keys(), *sb.col_mappings.values()}:
            binding = signal_index.bindings_by_table_col.get((sb.table_id, col))
            if binding is None:
                continue
            concept, attr = binding
            if any(tag.lower() == "mutable_event" for tag in concept.governance_tags):
                return True
            if attr is not None and attr.temporal_role in VALIDITY_TEMPORAL_ROLES:
                return True
    return False


def _check_link_mutability(
    lnk: CertifiedLinkSpec,
    rel: OntologyRelationship | None,
    signal_index: VaultSignalIndex,
    mut_col_by_table: dict[str, str],
    event_col_by_table: dict[str, str],
) -> ConstraintFinding | None:
    role = resolve_dv_entity_role(lnk)
    if lnk.link_kind == "TRANSACTIONAL":
        ont_mut = _has_mutable_ontology_signal(lnk, rel, signal_index)
        prof_mut_cols = [
            mut_col_by_table[sb.table_id]
            for sb in lnk.source_bindings
            if sb.table_id in mut_col_by_table
        ]
        lex_mut_cols = [a.name for a in lnk.attributes if _MUTABLE_STATUS_RE.search(a.name)]
        if ont_mut or prof_mut_cols or lex_mut_cols:
            sig_src: SignalSource = (
                "ontology" if ont_mut else ("profile" if prof_mut_cols else "lexical")
            )
            sample_col = (
                prof_mut_cols[0]
                if prof_mut_cols
                else (lex_mut_cols[0] if lex_mut_cols else None)
            )
            return build_finding(
                "CON-LNK-002",
                kind="RISK",
                entity_name=lnk.link_name,
                entity_role=role,
                attribute_name=sample_col,
                signal_source=sig_src,
                title=f"Transactional Link {lnk.link_name} shows mutable state signals",
                summary=(
                    f"Non-historized TRANSACTIONAL Link {lnk.link_name} carries mutable "
                    "status/update attributes that violate insert-only event semantics."
                ),
                breaking_business_shape=(
                    "Source rows update status/state after initial event arrival."
                ),
                impact="Non-historized Link drops state transitions without a Satellite.",
                recommended_action=(
                    "Convert to a STANDARD Link with an attached Satellite or ESAT."
                ),
            )
        return build_finding(
            "CON-LNK-002",
            kind="COMMITMENT",
            entity_name=lnk.link_name,
            entity_role=role,
            signal_source="ontology" if rel is not None else "structural",
            title=f"Transactional Link {lnk.link_name} locks append-only event grain",
            summary=(
                f"TRANSACTIONAL Link {lnk.link_name} commits an immutable event structure "
                "with no mutable state or validity signals detected."
            ),
            breaking_business_shape="Event records later become mutable or require status edits.",
            impact="Requires migrating mutable state to a STANDARD Link + Satellite.",
            recommended_action="Confirm event immutability prior to sealing the wave.",
        )

    if lnk.link_kind == "STANDARD":
        ont_event = rel is not None and any(
            a.temporal_role == "event_timestamp" for a in rel.link_attributes
        )
        prof_event_cols = [
            event_col_by_table[sb.table_id]
            for sb in lnk.source_bindings
            if sb.table_id in event_col_by_table
        ]
        if ont_event or prof_event_cols:
            return build_finding(
                "CON-LNK-002",
                kind="RISK",
                entity_name=lnk.link_name,
                entity_role=role,
                attribute_name=prof_event_cols[0] if prof_event_cols else None,
                signal_source="ontology" if ont_event else "profile",
                title=f"Immutable event modeled as STANDARD Link {lnk.link_name}",
                summary=(
                    f"STANDARD Link {lnk.link_name} sources immutable event timestamp columns "
                    "without TRANSACTIONAL (t_lnk_*) modeling."
                ),
                breaking_business_shape="High-volume immutable event stream grows unchecked.",
                impact="Standard Link carries unnecessary hash-diff/effectivity overhead.",
                recommended_action="Model immutable event feeds as a TRANSACTIONAL t_lnk_* Link.",
            )
    return None


def _check_optional_link_participants(
    lnk: CertifiedLinkSpec,
    signal_index: VaultSignalIndex,
) -> list[ConstraintFinding]:
    role = resolve_dv_entity_role(lnk)
    findings: list[ConstraintFinding] = []
    for part in lnk.participants:
        if part.is_nullable is True:
            sig_src: SignalSource = "structural"
            is_risk = True
        elif part.is_nullable is None:
            is_risk = False
            sig_src = "profile"
            for sb in lnk.source_bindings:
                for sc in part.source_col_names:
                    mapped_col = sb.col_mappings.get(sc, sc)
                    cp = signal_index.column_profiles.get(
                        (sb.table_id, sc)
                    ) or signal_index.column_profiles.get((sb.table_id, mapped_col))
                    if cp is not None and cp.null_ratio > 0.0:
                        is_risk = True
                        break
                if is_risk:
                    break
        else:
            is_risk = False
            sig_src = "structural"

        if is_risk:
            findings.append(
                build_finding(
                    "CON-LNK-003",
                    kind="RISK",
                    entity_name=lnk.link_name,
                    entity_role=role,
                    attribute_name=part.fk_col_name,
                    signal_source=sig_src,
                    title=f"Optional Link participant '{part.role_name}' in {lnk.link_name}",
                    summary=(
                        f"Participant '{part.role_name}' ({part.fk_col_name}) on {lnk.link_name} "
                        "permits NULL values, routing missing references to zero-key sentinels."
                    ),
                    breaking_business_shape=(
                        "Downstream inner joins fail to match sentinel (-1/-2) Hub records."
                    ),
                    impact="Requires explicit zero-key filtering or companion Link splitting.",
                    recommended_action=(
                        "Confirm optional -1/-2 sentinel handling or split sparse FKs."
                    ),
                )
            )
    return findings


def evaluate_link_rules(
    ir: CertifiedVaultIR,
    signal_index: VaultSignalIndex,
) -> list[ConstraintFinding]:
    """Evaluate CON-LNK-001..004 across all Links in CertifiedVaultIR."""
    sat_parents = {s.parent_name for s in ir.satellites} | {
        b.parent_name for b in ir.business_rule_sats
    }
    mut_col_by_table: dict[str, str] = {}
    event_col_by_table: dict[str, str] = {}
    for tid, tp in signal_index.table_profiles.items():
        for col in tp.columns:
            if tid not in mut_col_by_table and _MUTABLE_STATUS_RE.search(col.col_name):
                mut_col_by_table[tid] = col.col_name
            if tid not in event_col_by_table and col.col_name.lower() in _IMMUTABLE_EVENT_COLS:
                event_col_by_table[tid] = col.col_name

    findings: list[ConstraintFinding] = []
    for lnk in ir.links:
        rel = (
            signal_index.relationships_by_uri.get(lnk.relationship_uri)
            if lnk.relationship_uri
            else None
        )
        arity_finding = _check_link_arity(lnk, rel)
        if arity_finding is not None:
            findings.append(arity_finding)
        mut_finding = _check_link_mutability(
            lnk, rel, signal_index, mut_col_by_table, event_col_by_table
        )
        if mut_finding is not None:
            findings.append(mut_finding)
        findings.extend(_check_optional_link_participants(lnk, signal_index))
        if lnk.link_kind == "SAME_AS" and lnk.link_name not in sat_parents:
            findings.append(
                build_finding(
                    "CON-LNK-004",
                    kind="RISK",
                    entity_name=lnk.link_name,
                    entity_role="sal",
                    signal_source="ontology" if rel is not None else "structural",
                    title=f"Same-As Link {lnk.link_name} has zero attached Satellites",
                    summary=(
                        f"SAL crosswalk {lnk.link_name} lacks an attached Satellite to record "
                        "crosswalk confidence, rule provenance, or effective dates."
                    ),
                    breaking_business_shape=(
                        "Entity merges/unmerges require historical crosswalk provenance."
                    ),
                    impact="Downstream queries cannot audit or time-travel SAL mappings.",
                    recommended_action="Attach a Satellite or ESAT to track SAL provenance.",
                )
            )
    return findings

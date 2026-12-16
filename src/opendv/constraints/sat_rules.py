"""Deterministic Satellite granularity, velocity, and PIT rules (`CON-SAT-001..004`)."""

from __future__ import annotations

from typing import Final

from opendv.constraints._catalog import (
    CHILD_KEY_COL_RE,
    MAS_COL_RE,
    TEMP_COL_RE,
    VALIDITY_TEMPORAL_ROLES,
    build_finding,
    effective_distinct_ratio,
)
from opendv.models.constraints import ConstraintFinding, SignalSource
from opendv.models.sat_volatility import _BYTES_PER_MB, estimate_sat_write_amplification
from opendv.models.vault_ir_certified import CertifiedSatelliteSpec, CertifiedVaultIR
from opendv.models.vault_signals import VaultSignalIndex, resolve_dv_entity_role

_MAS_DISTINCT_RATIO_CUTOFF: Final[float] = 0.20
_FAT_SAT_ATTR_COUNT: Final[int] = 25
_MIXED_VEL_ATTR_COUNT: Final[int] = 10
_MIXED_VEL_LOG_SPAN: Final[float] = 2.0
_MIXED_VEL_WRITE_AMP_MB: Final[int] = 50
_FANOUT_SAT_COUNT: Final[int] = 3
_MART_JOIN_FANOUT: Final[int] = 4
_MART_SAT_MIN: Final[int] = 2
_TIMELINE_LINK_COLS: Final[frozenset[str]] = frozenset(
    {"effective_from", "effective_to", "applied_dts"}
)


def _check_single_active_sat(
    sat: CertifiedSatelliteSpec,
    signal_index: VaultSignalIndex,
) -> ConstraintFinding | None:
    if sat.sat_kind != "STANDARD" or sat.child_dependent_keys:
        return None
    role = resolve_dv_entity_role(sat)
    tp = signal_index.table_profiles.get(sat.source_table_id)
    ont_hit: tuple[str, str] | None = None
    prof_hit: str | None = None
    lex_hit: str | None = None

    for attr in sat.attributes:
        binding = signal_index.bindings_by_table_col.get((sat.source_table_id, attr.name))
        if binding is not None and ont_hit is None:
            concept, _ = binding
            if any(tag.lower() == "multi_active" for tag in concept.governance_tags):
                ont_hit = (attr.name, concept.concept_uri)
        cp = signal_index.column_profiles.get((sat.source_table_id, attr.name))
        ratio = effective_distinct_ratio(cp, tp)
        if (
            prof_hit is None
            and CHILD_KEY_COL_RE.search(attr.name)
            and ratio is not None
            and ratio < _MAS_DISTINCT_RATIO_CUTOFF
        ):
            prof_hit = attr.name
        if lex_hit is None and (MAS_COL_RE.search(attr.name) or CHILD_KEY_COL_RE.search(attr.name)):
            lex_hit = attr.name

    if ont_hit or prof_hit or lex_hit:
        sig_src: SignalSource = (
            "ontology" if ont_hit else ("profile" if prof_hit else "lexical")
        )
        attr_name = ont_hit[0] if ont_hit else (prof_hit or lex_hit)
        concept_uri = ont_hit[1] if ont_hit else None
        return build_finding(
            "CON-SAT-001",
            kind="RISK",
            entity_name=sat.sat_name,
            entity_role=role,
            attribute_name=attr_name,
            concept_uri=concept_uri,
            signal_source=sig_src,
            title=f"Single-active Satellite {sat.sat_name} shows multi-active signals",
            summary=(
                f"STANDARD Satellite {sat.sat_name} lacks child_dependent_keys despite "
                f"multi-active signal on '{attr_name}'."
            ),
            breaking_business_shape=(
                "Source begins sending multiple active rows per timestamp (1:N child grain)."
            ),
            impact="Primary key violations on load; requires creating a new MAS table.",
            recommended_action=(
                "Convert or pair with a Multi-Active Satellite (MAS) + CDK before seal."
            ),
        )
    return build_finding(
        "CON-SAT-001",
        kind="COMMITMENT",
        entity_name=sat.sat_name,
        entity_role=role,
        signal_source="structural",
        title=f"Satellite {sat.sat_name} locks single-active grain on {sat.parent_name}",
        summary=(
            f"STANDARD Satellite {sat.sat_name} commits single-row per (parent_hk, load_dts) "
            "without child_dependent_keys."
        ),
        breaking_business_shape=(
            "Source begins sending multiple active rows per timestamp (1:N child grain)."
        ),
        impact="Primary key violations on load; requires creating a new MAS table.",
        recommended_action="Confirm 1:1 grain per parent key and load timestamp.",
    )


def _check_fat_or_mixed_velocity(
    sat: CertifiedSatelliteSpec,
    signal_index: VaultSignalIndex,
) -> ConstraintFinding | None:
    if sat.sat_kind not in ("STANDARD", "PII", "MAS", "EXT"):
        return None
    multi_source = len({sb.source_id for sb in sat.source_bindings}) >= 2
    wide_sat = len(sat.attributes) >= _FAT_SAT_ATTR_COUNT
    write_amp, _, log_span = estimate_sat_write_amplification(
        sat.attributes,
        sat.source_table_id,
        signal_index.table_profiles,
        signal_index.column_profiles,
        cdc_volatility=None,
    )
    mixed_vel = (
        sat.sat_kind == "STANDARD"
        and len(sat.attributes) >= _MIXED_VEL_ATTR_COUNT
        and log_span >= _MIXED_VEL_LOG_SPAN
        and write_amp >= _MIXED_VEL_WRITE_AMP_MB * _BYTES_PER_MB
    )
    if not (multi_source or wide_sat or mixed_vel):
        return None
    sig_src: SignalSource = (
        "profile"
        if mixed_vel and sat.source_table_id in signal_index.table_profiles
        else "structural"
    )
    return build_finding(
        "CON-SAT-002",
        kind="RISK",
        entity_name=sat.sat_name,
        entity_role=resolve_dv_entity_role(sat),
        signal_source=sig_src,
        title=f"Fat or mixed-velocity Satellite {sat.sat_name}",
        summary=(
            f"Satellite {sat.sat_name} has {len(sat.attributes)} attributes"
            + (" across multiple sources" if multi_source else "")
            + (" with high mixed-velocity write amplification" if mixed_vel else "")
            + "."
        ),
        breaking_business_shape=(
            "High-churn columns force frequent full-row Satellite inserts for static fields."
        ),
        impact="Inflates storage write amplification and mixes multi-source ownership.",
        recommended_action=(
            "Split by source system or rate-of-change into focused companion Satellites."
        ),
    )


def _check_bitemporal_gap(
    sat: CertifiedSatelliteSpec,
    signal_index: VaultSignalIndex,
) -> ConstraintFinding | None:
    if sat.sat_kind != "STANDARD" or sat.is_bitemporal or sat.applied_dts_col is not None:
        return None
    role = resolve_dv_entity_role(sat)
    ont_hit: tuple[str, str] | None = None
    prof_hit: str | None = None
    lex_hit: str | None = None

    for attr in sat.attributes:
        binding = signal_index.bindings_by_table_col.get((sat.source_table_id, attr.name))
        if binding is not None and ont_hit is None:
            concept, c_attr = binding
            if c_attr is not None and c_attr.temporal_role in VALIDITY_TEMPORAL_ROLES:
                ont_hit = (attr.name, concept.concept_uri)
        cp = signal_index.column_profiles.get((sat.source_table_id, attr.name))
        is_temp_name = bool(TEMP_COL_RE.search(attr.name))
        if (
            prof_hit is None
            and is_temp_name
            and cp is not None
            and (
                cp.format_shape in ("ISO_DATE", "ISO_TIMESTAMP")
                or "TIMESTAMP" in cp.sql_type.upper()
                or "DATE" in cp.sql_type.upper()
            )
        ):
            prof_hit = attr.name
        if lex_hit is None and is_temp_name:
            lex_hit = attr.name

    if ont_hit or prof_hit or lex_hit:
        sig_src: SignalSource = (
            "ontology" if ont_hit else ("profile" if prof_hit else "lexical")
        )
        attr_name = ont_hit[0] if ont_hit else (prof_hit or lex_hit)
        return build_finding(
            "CON-SAT-003",
            kind="RISK",
            entity_name=sat.sat_name,
            entity_role=role,
            attribute_name=attr_name,
            concept_uri=ont_hit[1] if ont_hit else None,
            signal_source=sig_src,
            title=f"Bitemporal gap on {sat.sat_name} despite temporal column '{attr_name}'",
            summary=(
                f"STANDARD Satellite {sat.sat_name} has is_bitemporal=False and no "
                f"applied_dts_col despite validity signal '{attr_name}'."
            ),
            breaking_business_shape=(
                "Late-arriving or backdated corrections must reconstruct as-of business dates."
            ),
            impact="Cannot distinguish business effective date from system load_dts.",
            recommended_action=(
                "Enable is_bitemporal=True and bind applied_dts_col before sealing."
            ),
        )
    return build_finding(
        "CON-SAT-003",
        kind="COMMITMENT",
        entity_name=sat.sat_name,
        entity_role=role,
        signal_source="structural",
        title=f"Satellite {sat.sat_name} commits ingestion-time load_dts tracking only",
        summary=(
            f"STANDARD Satellite {sat.sat_name} operates without bitemporal applied_dts."
        ),
        breaking_business_shape=(
            "Late-arriving or backdated corrections must reconstruct as-of business dates."
        ),
        impact="Cannot distinguish business effective date from arrival timestamp.",
        recommended_action="Confirm business effective-date tracking is unneeded.",
    )


def _check_timeline_links(
    ir: CertifiedVaultIR,
    signal_index: VaultSignalIndex,
) -> list[ConstraintFinding]:
    esat_parents = {s.parent_name for s in ir.satellites if s.sat_kind == "ESAT"}
    findings: list[ConstraintFinding] = []
    for lnk in ir.links:
        if lnk.link_kind != "STANDARD" or lnk.link_name in esat_parents:
            continue
        rel = (
            signal_index.relationships_by_uri.get(lnk.relationship_uri)
            if lnk.relationship_uri
            else None
        )
        ont_eff = rel is not None and any(
            a.temporal_role in VALIDITY_TEMPORAL_ROLES for a in rel.link_attributes
        )
        prof_eff_cols = [
            col.col_name
            for sb in lnk.source_bindings
            if (tp := signal_index.table_profiles.get(sb.table_id)) is not None
            for col in tp.columns
            if col.col_name.lower() in _TIMELINE_LINK_COLS
        ]
        if ont_eff or prof_eff_cols:
            findings.append(
                build_finding(
                    "CON-SAT-003",
                    kind="RISK",
                    entity_name=lnk.link_name,
                    entity_role=resolve_dv_entity_role(lnk),
                    attribute_name=prof_eff_cols[0] if prof_eff_cols else None,
                    signal_source="ontology" if ont_eff else "profile",
                    title=f"Timeline Link {lnk.link_name} missing Effectivity Satellite",
                    summary=(
                        f"STANDARD Link {lnk.link_name} carries effective-date signals "
                        "without an attached esat_* Effectivity Satellite."
                    ),
                    breaking_business_shape=(
                        "Relationship validity windows start/end across time without history."
                    ),
                    impact="Cannot query point-in-time active relationships.",
                    recommended_action="Attach an esat_* Effectivity Satellite to the Link.",
                )
            )
    return findings


def _check_fanout_no_pit(
    ir: CertifiedVaultIR,
) -> list[ConstraintFinding]:
    pit_hubs = {pb.root_hub for pb in ir.pit_bridges if pb.object_kind == "PIT"}
    non_mas_sat_counts: dict[str, int] = {}
    for sat in ir.satellites:
        if sat.sat_kind != "MAS" and not sat.child_dependent_keys:
            non_mas_sat_counts[sat.parent_name] = non_mas_sat_counts.get(sat.parent_name, 0) + 1

    findings: list[ConstraintFinding] = []
    for hub in ir.hubs:
        if hub.is_planned_concept:
            continue
        sat_count = non_mas_sat_counts.get(hub.hub_name, 0)
        if sat_count >= _FANOUT_SAT_COUNT and hub.hub_name not in pit_hubs:
            findings.append(
                build_finding(
                    "CON-SAT-004",
                    kind="RISK",
                    entity_name=hub.hub_name,
                    entity_role="hub",
                    signal_source="structural",
                    title=f"High-fanout Hub {hub.hub_name} ({sat_count} Satellites) lacks PIT",
                    summary=(
                        f"Hub {hub.hub_name} owns {sat_count} non-MAS Satellites without a "
                        "Zone Z3 PIT table."
                    ),
                    breaking_business_shape=(
                        "Point-in-time queries join 3+ Satellites via expensive AS-OF scans."
                    ),
                    impact="Degrades downstream Information Mart query latency.",
                    recommended_action="Add a Zone Z3 pit_* Point-In-Time table for the Hub.",
                )
            )
    for mart in ir.information_marts:
        if (
            len(mart.joined_entities) >= _MART_JOIN_FANOUT
            and mart.root_entity not in pit_hubs
            and non_mas_sat_counts.get(mart.root_entity, 0) >= _MART_SAT_MIN
        ):
            findings.append(
                build_finding(
                    "CON-SAT-004",
                    kind="RISK",
                    entity_name=mart.view_name,
                    entity_role="mart_view",
                    signal_source="structural",
                    title=f"Information Mart {mart.view_name} fans out without PIT",
                    summary=(
                        f"Mart {mart.view_name} joins {len(mart.joined_entities)} entities "
                        f"from {mart.root_entity} without a Zone Z3 PIT table."
                    ),
                    breaking_business_shape=(
                        "Mart joins multiply temporal Satellite ranges without snapshot alignment."
                    ),
                    impact="High query cost and non-deterministic temporal join fanout.",
                    recommended_action="Add a Zone Z3 PIT table on the root Hub.",
                )
            )
    return findings


def evaluate_sat_rules(
    ir: CertifiedVaultIR,
    signal_index: VaultSignalIndex,
) -> list[ConstraintFinding]:
    """Evaluate CON-SAT-001..004 across Satellites, Links, Hubs, and Marts."""
    findings: list[ConstraintFinding] = []
    for sat in ir.satellites:
        sas = _check_single_active_sat(sat, signal_index)
        if sas is not None:
            findings.append(sas)
        fat = _check_fat_or_mixed_velocity(sat, signal_index)
        if fat is not None:
            findings.append(fat)
        gap = _check_bitemporal_gap(sat, signal_index)
        if gap is not None:
            findings.append(gap)
    findings.extend(_check_timeline_links(ir, signal_index))
    findings.extend(_check_fanout_no_pit(ir))
    return findings

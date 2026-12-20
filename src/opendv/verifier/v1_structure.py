"""Gate V1: Storage-neutral Z0..Z4 bipartite DAG topology and column triage checks.

Zero duckdb, sqlglot, or opendv.sources imports.
"""

from __future__ import annotations

from collections.abc import Sequence

from opendv.models.conformance import (
    EnterpriseConformancePack,
    LogicalPortContractSpec,
    MountedEntityContractSpec,
)
from opendv.models.diagnostics import AntiPatternJustification, VerifierDiagnostic
from opendv.models.modeling_decisions import ProjectModelingDecision
from opendv.models.modeling_preferences import ModelingPreferences
from opendv.models.ontology import CanonicalBusinessConcept, GraphAOntology
from opendv.models.project import EvolutionLockSpec, OntologyWaiverSpec
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir_certified import CertifiedHubSpec, CertifiedVaultIR
from opendv.verifier._v1_bridge_rules import (
    are_hubs_sal_connected,
    source_cols_by_table,
    validate_link_participant_bindings,
    validate_pit_bridges,
    validate_survivorship_and_z4_types,
)
from opendv.verifier._v1_dag_rules import check_v1_dag_rules, v1_diag
from opendv.verifier._v1b_link_helpers import are_hubs_linked_subentities
from opendv.verifier._v1b_ontology_alignment import (
    norm_entity_slug,
    verify_v1b_forward_ontology_alignment,
)
from opendv.verifier._v25_conf_rules import (
    validate_pit_bridges_with_mounts,
    verify_v1_conformance,
)


def _validate_hub_inv05_and_raw_bks(
    ir: CertifiedVaultIR, profiles: Sequence[SourceProfile]
) -> list[VerifierDiagnostic]:
    diags: list[VerifierDiagnostic] = []
    src_cols_by_tbl = source_cols_by_table(ir, profiles)
    stg_by_tbl = {stg.source_table_id: stg for stg in ir.staging_views}
    canon_to_raws: dict[str, dict[str, set[str]]] = {}
    raw_to_canons: dict[str, dict[str, set[str]]] = {}

    for h in ir.hubs:
        if h.attributes:
            diags.append(
                v1_diag(
                    "INV-05",
                    "BLOCKER",
                    h.hub_name,
                    f"Hub {h.hub_name} violates INV-05: Hub attributes must be empty.",
                )
            )
        if h.is_planned_concept:
            continue
        for bk in h.business_keys:
            tbl_cols = src_cols_by_tbl.get(bk.table_id)
            if tbl_cols is not None and bk.col_name not in tbl_cols:
                diags.append(
                    v1_diag(
                        "DV-COL-002",
                        "BLOCKER",
                        h.hub_name,
                        f"Hub {h.hub_name} raw BK '{bk.col_name}' missing from '{bk.table_id}'.",
                    )
                )
            canon = bk.canonical_col_name or bk.col_name
            canon_to_raws.setdefault(bk.table_id, {}).setdefault(canon, set()).add(bk.col_name)
            raw_to_canons.setdefault(bk.table_id, {}).setdefault(bk.col_name, set()).add(canon)
            stg = stg_by_tbl.get(bk.table_id)
            if stg is not None and bk.canonical_col_name and bk.canonical_col_name != bk.col_name:
                mapped = stg.col_lineage_mappings.get(bk.canonical_col_name)
                if mapped is not None and mapped != bk.col_name:
                    diags.append(
                        v1_diag(
                            "DV-COL-002",
                            "BLOCKER",
                            stg.view_name,
                            f"StagingViewSpec {stg.view_name} canonical BK "
                            f"'{bk.canonical_col_name}' ({bk.col_name}) "
                            f"collides with '{mapped}'.",
                        )
                    )
                elif tbl_cols is not None and bk.canonical_col_name in tbl_cols:
                    diags.append(
                        v1_diag(
                            "DV-COL-002",
                            "BLOCKER",
                            stg.view_name,
                            f"StagingViewSpec {stg.view_name} canonical BK "
                            f"'{bk.canonical_col_name}' collides with source column.",
                        )
                    )

    for tbl_id, c_map in canon_to_raws.items():
        entity = stg_by_tbl[tbl_id].view_name if tbl_id in stg_by_tbl else tbl_id
        for canon, raws in c_map.items():
            if len(raws) > 1:
                diags.append(
                    v1_diag(
                        "DV-COL-002",
                        "BLOCKER",
                        entity,
                        f"Staging {entity} ({tbl_id}) maps multiple raw BKs "
                        f"{sorted(raws)} to '{canon}'.",
                    )
                )
        for raw, canons in raw_to_canons.get(tbl_id, {}).items():
            if len(canons) > 1:
                diags.append(
                    v1_diag(
                        "DV-COL-002",
                        "BLOCKER",
                        entity,
                        f"Staging {entity} ({tbl_id}) maps raw BK '{raw}' to "
                        f"conflicting canonical columns {sorted(canons)}.",
                    )
                )
    return diags


def _index_ontology_concepts(
    ontology: GraphAOntology,
) -> tuple[
    dict[str, CanonicalBusinessConcept],
    dict[str, CanonicalBusinessConcept],
    dict[tuple[str, str, str], CanonicalBusinessConcept],
]:
    return (
        {c.concept_uri: c for c in ontology.concepts},
        {norm_entity_slug(c.concept_name): c for c in ontology.concepts},
        {
            (tb.source_id, tb.table_id, tb.col_name): c
            for c in ontology.concepts
            for tb in c.table_bindings
        },
    )


def _match_hub_concept(
    h: CertifiedHubSpec,
    concepts_by_uri: dict[str, CanonicalBusinessConcept],
    concept_by_slug: dict[str, CanonicalBusinessConcept],
    concept_by_binding: dict[tuple[str, str, str], CanonicalBusinessConcept],
) -> CanonicalBusinessConcept | None:
    if h.concept_uri is not None:
        return concepts_by_uri.get(h.concept_uri)
    matched = concept_by_slug.get(norm_entity_slug(h.hub_name))
    if matched is not None:
        return matched
    for bk in h.business_keys:
        matched = concept_by_binding.get((bk.source_id, bk.table_id, bk.col_name))
        if matched is not None:
            return matched
    return None


def _matched_hub_uri_for_excl(
    h: CertifiedHubSpec,
    ontology: GraphAOntology,
    concepts_by_uri: dict[str, CanonicalBusinessConcept],
    concept_by_slug: dict[str, CanonicalBusinessConcept],
    concept_by_binding: dict[tuple[str, str, str], CanonicalBusinessConcept],
) -> str | None:
    matched_c = _match_hub_concept(h, concepts_by_uri, concept_by_slug, concept_by_binding)
    if matched_c is not None:
        return matched_c.concept_uri
    if h.concept_uri is not None:
        return h.concept_uri
    for c in ontology.concepts:
        for bk in h.business_keys:
            for tb in c.table_bindings:
                if (
                    tb.table_id == bk.table_id
                    and tb.col_name.casefold() == bk.col_name.casefold()
                    and (not tb.source_id or not bk.source_id or tb.source_id == bk.source_id)
                ):
                    return c.concept_uri
    return None


def _is_steward_excluded_key_only_hub(
    h: CertifiedHubSpec,
    src_cols_by_tbl: dict[str, set[str]],
    excl_keys: set[tuple[str, str]],
    active_rel_concepts: set[str],
    matched_uri: str | None,
) -> bool:
    hub_tables = {b.table_id for b in h.business_keys} | {sb.table_id for sb in h.source_bindings}
    if not hub_tables:
        return False
    bk_keys = {
        (b.table_id, b.col_name.casefold()) for b in h.business_keys
    } | {
        (b.table_id, b.canonical_col_name.casefold())
        for b in h.business_keys
        if b.canonical_col_name
    }
    for tid in hub_tables:
        cols = src_cols_by_tbl.get(tid)
        if not cols:
            return False
        for col in cols:
            key = (tid, col.casefold())
            if key not in bk_keys and key not in excl_keys:
                return False
    return matched_uri is None or matched_uri not in active_rel_concepts


def verify_v1_structure(
    ir: CertifiedVaultIR,
    *,
    profiles: Sequence[SourceProfile] = (),
    ontology: GraphAOntology | None = None,
    justifications: Sequence[AntiPatternJustification] = (),
    ontology_waivers: Sequence[OntologyWaiverSpec] = (),
    active_modeling_decisions: Sequence[ProjectModelingDecision] = (),
    modeling_preferences: ModelingPreferences | None = None,
    evolution_locks: EvolutionLockSpec | None = None,
    conformance_pack: EnterpriseConformancePack | None = None,
    mounted_contracts: Sequence[MountedEntityContractSpec] = (),
    logical_ports: Sequence[LogicalPortContractSpec] = (),
) -> list[VerifierDiagnostic]:
    """Run Gate V1 symbolic DAG topology and column triage checks."""
    diags = check_v1_dag_rules(
        ir, mounted_contracts=mounted_contracts, logical_ports=logical_ports
    )
    ont_index = _index_ontology_concepts(ontology) if ontology is not None else None
    if (
        ontology is not None
        and ontology.column_exclusions
        and ont_index is not None
        and any(d.rule_id == "DV-STR-013" for d in diags)
    ):
        hubs_by_name = {h.hub_name: h for h in ir.hubs}
        src_cols_by_tbl = source_cols_by_table(ir, profiles)
        excl_keys = {(e.table_id, e.col_name.casefold()) for e in ontology.column_exclusions}
        active_rel_concepts = {
            u
            for r in ontology.relationships
            if not r.is_planned_deferral
            for u in (r.source_concept_uri, r.target_concept_uri)
        }
        diags = [
            d
            for d in diags
            if not (
                d.rule_id == "DV-STR-013"
                and (h := hubs_by_name.get(d.entity_name)) is not None
                and _is_steward_excluded_key_only_hub(
                    h,
                    src_cols_by_tbl,
                    excl_keys,
                    active_rel_concepts,
                    _matched_hub_uri_for_excl(h, ontology, *ont_index),
                )
            )
        ]
    diags.extend(_validate_hub_inv05_and_raw_bks(ir, profiles))
    diags.extend(validate_survivorship_and_z4_types(ir))
    if ir.mounted_contracts or mounted_contracts or ir.logical_ports or logical_ports:
        diags.extend(validate_pit_bridges_with_mounts(ir, mounted_contracts, logical_ports))
    else:
        diags.extend(validate_pit_bridges(ir))
    diags.extend(validate_link_participant_bindings(ir, profiles))
    diags.extend(
        verify_v1_conformance(
            ir,
            conformance_pack=conformance_pack,
            mounted_contracts=mounted_contracts,
            logical_ports=logical_ports,
        )
    )

    # DV-STR-DUP: reject duplicate entity names in CertifiedVaultIR
    for kind, names in (
        ("Hub", [h.hub_name for h in ir.hubs]),
        ("Link", [lnk.link_name for lnk in ir.links]),
        ("Satellite", [s.sat_name for s in ir.satellites]),
    ):
        seen_names: set[str] = set()
        reported_dups: set[str] = set()
        for name in names:
            if name in seen_names and name not in reported_dups:
                reported_dups.add(name)
                diags.append(
                    v1_diag(
                        "DV-STR-DUP",
                        "BLOCKER",
                        name,
                        f"Duplicate {kind} name '{name}' in CertifiedVaultIR.",
                    )
                )
            seen_names.add(name)

    # Reject Hub/Link hash-key column collisions (e.g. hub_X and lnk_X both producing hk_X)
    hub_hk_owners = {h.columns[0].name: h.hub_name for h in ir.hubs if h.columns}
    seen_link_hks: dict[str, str] = {}
    for lnk in ir.links:
        if not lnk.columns:
            continue
        l_hk = lnk.columns[0].name
        if l_hk in hub_hk_owners:
            diags.append(
                v1_diag(
                    "DV-STR-DUP",
                    "BLOCKER",
                    lnk.link_name,
                    f"Link '{lnk.link_name}' hash key '{l_hk}' collides with "
                    f"Hub '{hub_hk_owners[l_hk]}'; rename the Link.",
                )
            )
        elif l_hk in seen_link_hks and seen_link_hks[l_hk] != lnk.link_name:
            diags.append(
                v1_diag(
                    "DV-STR-DUP",
                    "BLOCKER",
                    lnk.link_name,
                    f"Link '{lnk.link_name}' hash key '{l_hk}' collides with "
                    f"Link '{seen_link_hks[l_hk]}'; rename the Link.",
                )
            )
        else:
            seen_link_hks[l_hk] = lnk.link_name

    # PHANTOM_HUB_REJECTED & DV-COL-002 (non-planned hubs)
    for h in ir.hubs:
        if h.is_planned_concept:
            continue
        if h.physical_hints is None:
            diags.append(
                v1_diag(
                    "PHANTOM_HUB_REJECTED",
                    "BLOCKER",
                    h.hub_name,
                    f"Hub {h.hub_name} lacks physical_hints.",
                )
            )
        if not h.business_keys:
            diags.append(
                v1_diag(
                    "DV-COL-002",
                    "BLOCKER",
                    h.hub_name,
                    f"Non-planned Hub {h.hub_name} has zero BusinessKeyParts.",
                )
            )
        if not h.source_bindings and not any(e.target_ref == h.hub_name for e in ir.column_triage):
            diags.append(
                v1_diag(
                    "PHANTOM_HUB_REJECTED",
                    "BLOCKER",
                    h.hub_name,
                    f"Hub {h.hub_name} has no physical source_bindings or triage mappings.",
                )
            )

    # DV-COL-001: 100% column triage, 0 UNRESOLVED, hk_* FIXED_BINARY_32 not null
    triage_keys = {(e.table_id, e.col_name): e for e in ir.column_triage}
    for prof in profiles:
        for tbl in prof.tables:
            for col in tbl.columns:
                if (tbl.table_id, col.col_name) not in triage_keys:
                    diags.append(
                        v1_diag(
                            "DV-COL-001",
                            "BLOCKER",
                            tbl.table_id,
                            f"Unaccounted Graph B column '{tbl.table_id}.{col.col_name}'.",
                        )
                    )
    for entry in ir.column_triage:
        if entry.disposition == "UNRESOLVED":
            diags.append(
                v1_diag(
                    "DV-COL-001",
                    "BLOCKER",
                    entry.table_id,
                    f"Column '{entry.table_id}.{entry.col_name}' remains UNRESOLVED.",
                )
            )
        elif entry.disposition == "OMITTED_INTENTIONALLY" and len(entry.rationale.strip()) < 15:
            diags.append(
                v1_diag(
                    "DV-COL-001",
                    "BLOCKER",
                    entry.table_id,
                    f"OMITTED_INTENTIONALLY on '{entry.table_id}.{entry.col_name}' "
                    "needs >= 15 chars.",
                )
            )

    for h in ir.hubs:
        if h.is_planned_concept:
            continue
        for hk in (c for c in h.columns if c.name.startswith("hk_")):
            if hk.nullable or hk.logical_type != "FIXED_BINARY_32":
                diags.append(
                    v1_diag(
                        "DV-COL-001",
                        "BLOCKER",
                        h.hub_name,
                        f"Primary key {h.hub_name}.{hk.name} must be non-null FIXED_BINARY_32.",
                    )
                )

    # ANTI_SILO_VIOLATION & DV-G4-001 (ontology grounding check)
    if ontology is not None and ont_index is not None:
        uri_to_hubs: dict[str, list[str]] = {}
        for h in ir.hubs:
            matched_c = _match_hub_concept(h, *ont_index)
            if matched_c is None:
                if not h.is_planned_concept and not h.hub_name.endswith("_canonical"):
                    diags.append(
                        v1_diag(
                            "DV-G4-001",
                            "ERROR",
                            h.hub_name,
                            f"Hub {h.hub_name} has no matching concept in GraphAOntology.",
                        )
                    )
            else:
                uri_to_hubs.setdefault(matched_c.concept_uri, []).append(h.hub_name)

        for uri, mapped_hubs in uri_to_hubs.items():
            non_canon = [hn for hn in mapped_hubs if not hn.endswith("_canonical")]
            if (
                len(non_canon) > 1
                and not are_hubs_sal_connected(ir, non_canon)
                and not are_hubs_linked_subentities(ir, non_canon)
            ):
                diags.append(
                    v1_diag(
                        "ANTI_SILO_VIOLATION",
                        "ERROR",
                        non_canon[0],
                        f"Multiple Hubs ({', '.join(non_canon)}) bind same concept_uri '{uri}'.",
                        concept_uri=uri,
                    )
                )

        diags.extend(
            verify_v1b_forward_ontology_alignment(
                ir,
                profiles=profiles,
                ontology=ontology,
                justifications=justifications,
                ontology_waivers=ontology_waivers,
                active_modeling_decisions=active_modeling_decisions,
                modeling_preferences=modeling_preferences,
                evolution_locks=evolution_locks,
                conformance_pack=conformance_pack,
                mounted_contracts=mounted_contracts,
            )
        )

    return diags


__all__ = ["verify_v1_structure"]

"""Z0..Z4 promotion from post-L1 DraftVaultIR into CertifiedVaultIR.

Zero duckdb, sqlglot, or opendv.sources imports.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Literal

from opendv.models.business_vault import DraftMartViewSpec
from opendv.models.ontology import GraphAOntology
from opendv.models.project import EvolutionLockSpec
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import DraftVaultIR, PredicateNode
from opendv.models.vault_ir_certified import (
    CertifiedVaultIR,
    HashRecipeSpec,
    RefTableSpec,
    SchemaWaveDelta,
    SeedRecordsSpec,
)
from opendv.verifier._l1_alg_a2 import materialize_bound_ontology_enums
from opendv.verifier._l1_hub_promote_helpers import promote_draft_hubs
from opendv.verifier._l1_link_promote_helpers import lower_draft_bridges
from opendv.verifier._l1_overlay_helpers import collect_mounted_and_ports
from opendv.verifier._l1_promote_helpers import promote_draft_links, promote_draft_satellites
from opendv.verifier._l1_z3_builders import promote_business_rule_sats
from opendv.verifier._l1_zone_builders import (
    build_z0_z1_specs,
    build_z3_z4_specs,
    collect_prior_field_ids,
    register_virtual_z1_columns,
)


def _collect_locked_entity_names(locks: EvolutionLockSpec | None) -> list[str]:
    if locks is None:
        return []
    return sorted({*locks.locked_hub_bks, *locks.locked_links, *locks.locked_sat_hash_diffs,
                   *locks.locked_hub_specs, *locks.locked_link_specs, *locks.locked_sat_specs})


def promote_draft_to_certified(
    draft: DraftVaultIR,
    *,
    profiles: Sequence[SourceProfile] = (),
    ontology: GraphAOntology | None = None,
    low_cardinality_strategy: Literal["auto_ref_table", "keep_in_satellite"] = "auto_ref_table",
    locks: EvolutionLockSpec | None = None,
    prior_ir: CertifiedVaultIR | None = None,
    ref_tables: Sequence[RefTableSpec] = (),
    link_filters: Mapping[str, PredicateNode] | None = None,
    z1_lineage_overrides: Mapping[str, Mapping[str, str]] | None = None,
    dedup_order_cols_by_sat: Mapping[str, Sequence[str]] | None = None,
    draft_marts: Sequence[DraftMartViewSpec] = (),
) -> CertifiedVaultIR:
    """Promote post-L1 DraftVaultIR into CertifiedVaultIR across Zones Z0..Z4."""
    hwm_map = locks.iceberg_high_water_marks if locks else {}
    prior_fids = collect_prior_field_ids(prior_ir)
    filters = link_filters or {}
    z1_ovr = z1_lineage_overrides or {}
    dedup_map = dedup_order_cols_by_sat or {}
    hub_recipes_by_table: dict[str, list[HashRecipeSpec]] = {}
    col_idx: dict[tuple[str, str], ColumnProfile] = {}
    tbl_idx: dict[str, TableProfile] = {}
    profile_cols_by_table: dict[str, set[str]] = {}
    for prof in profiles:
        for tbl in prof.tables:
            tbl_idx[tbl.table_id] = tbl
            profile_cols_by_table[tbl.table_id] = {c.col_name for c in tbl.columns}
            for col in tbl.columns:
                col_idx[(tbl.table_id, col.col_name)] = col
    register_virtual_z1_columns(draft.staging_specs, profile_cols_by_table, col_idx)

    hubs_cert = promote_draft_hubs(
        draft.hubs,
        prior_field_ids=prior_fids,
        hwm_map=hwm_map,
        hub_recipes_by_table=hub_recipes_by_table,
    )
    hub_cert_by_name = {h.hub_name: h for h in hubs_cert}
    ref_hub_by_name = {
        **({h.hub_name: h for h in prior_ir.hubs} if prior_ir is not None else {}),
        **hub_cert_by_name,
    }
    links_cert, skipped_sal_links = promote_draft_links(
        draft.links,
        hub_cert_by_name=ref_hub_by_name,
        profile_cols_by_table=profile_cols_by_table,
        col_idx=col_idx,
        hub_recipes_by_table=hub_recipes_by_table,
        filters=filters,
        prior_fids=prior_fids,
        hwm_map=hwm_map,
    )
    link_cert_by_name = {lnk.link_name: lnk for lnk in links_cert}
    ref_link_by_name = {
        **({lnk.link_name: lnk for lnk in prior_ir.links} if prior_ir is not None else {}),
        **link_cert_by_name,
    }
    sats_cert = promote_draft_satellites(
        draft.satellites,
        skipped_sal_links=skipped_sal_links,
        hub_names=set(ref_hub_by_name),
        hub_cert_by_name=ref_hub_by_name,
        link_cert_by_name=ref_link_by_name,
        profile_cols_by_table=profile_cols_by_table,
        col_idx=col_idx,
        hub_recipes_by_table=hub_recipes_by_table,
        dedup_map=dedup_map,
        prior_fids=prior_fids,
        hwm_map=hwm_map,
    )

    bronze_tables, staging_views = build_z0_z1_specs(
        profiles,
        hub_recipes_by_table,
        z1_ovr,
        prior_fids=prior_fids,
        hwm_map=hwm_map,
        hubs=draft.hubs,
        staging_specs=draft.staging_specs,
    )
    ref_hubs_all = list(ref_hub_by_name.values())
    ref_links_all = list(ref_link_by_name.values())
    pit_bridges, marts = build_z3_z4_specs(
        hubs_cert,
        sats_cert,
        links_cert,
        prior_fids=prior_fids,
        hwm_map=hwm_map,
        draft_pits=draft.pits,
        draft_marts=draft_marts,
        ref_hubs=ref_hubs_all,
        ref_links=ref_links_all,
        prior_sats=prior_ir.satellites if prior_ir else (),
    )
    bridge_specs = lower_draft_bridges(draft.bridges, ref_hubs_all, ref_links_all)
    pit_bridges = [*pit_bridges, *bridge_specs]

    wave_delta: SchemaWaveDelta | None = None
    if draft.wave_number >= 2:
        from_w = (
            locks.wave_number
            if locks and locks.wave_number < draft.wave_number
            else draft.wave_number - 1
        )
        locked_ents = _collect_locked_entity_names(locks)
        ext_names = [cs.sat_name for cs in sats_cert if cs.extends_sat_name is not None]
        added_ents = [
            *(ch.hub_name for ch in hubs_cert if ch.hub_name not in locked_ents),
            *(lnk.link_name for lnk in links_cert if lnk.link_name not in locked_ents),
            *(
                cs.sat_name
                for cs in sats_cert
                if cs.sat_name not in locked_ents and cs.extends_sat_name is None
            ),
        ]
        wave_delta = SchemaWaveDelta(
            from_wave=from_w,
            to_wave=draft.wave_number,
            added_entities=sorted(added_ents),
            added_sat_extensions=sorted(ext_names),
            locked_entities=locked_ents,
        )

    final_ref_tables = (
        materialize_bound_ontology_enums(
            ontology, ref_tables, draft.hubs, col_idx, tbl_idx,
            max_enum_cardinality=0 if low_cardinality_strategy == "keep_in_satellite" else 50,
        )
        if ontology is not None
        else list(ref_tables)
    )
    mounts, ports = collect_mounted_and_ports(draft.mounted_contracts, prior_ir=prior_ir)

    return CertifiedVaultIR(
        project_id=draft.project_id,
        ontology_version=draft.ontology_version,
        wave_number=draft.wave_number,
        bronze_tables=bronze_tables,
        staging_views=staging_views,
        hubs=hubs_cert,
        links=links_cert,
        satellites=sats_cert,
        reference_tables=final_ref_tables,
        pit_bridges=pit_bridges,
        business_rule_sats=promote_business_rule_sats(
            draft.business_rule_sats,
            ref_hubs_all,
            ref_links_all,
            prior_fids=prior_fids,
            hwm_map=hwm_map,
            prior_bv_sats=prior_ir.business_rule_sats if prior_ir else (),
        ),
        information_marts=marts,
        seed_records=SeedRecordsSpec(),
        column_triage=list(draft.column_triage),
        justifications=list(draft.justifications),
        wave_delta=wave_delta,
        mounted_contracts=mounts,
        logical_ports=ports,
    )


__all__ = ["promote_draft_to_certified"]

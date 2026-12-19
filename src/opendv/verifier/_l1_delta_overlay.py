"""Deterministic delta IR overlay onto prior CertifiedVaultIR (Wave N carry-forward).

Zero duckdb, sqlglot, or opendv.sources imports (REQ-CORE-01 Layer-2 verifier).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from opendv.models.business_vault import BusinessRuleSatSpec
from opendv.models.conformance import MountedEntityContractSpec
from opendv.models.diagnostics import AntiPatternJustification
from opendv.models.merkle import DeltaSynthesisPlan
from opendv.models.project import EvolutionLockSpec
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir import ColumnTriageEntry, DraftVaultIR
from opendv.models.vault_ir_certified import (
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    MartViewSpec,
    PitBridgeSpec,
)
from opendv.verifier._l1_overlay_helpers import (
    collect_mounted_and_ports,
    invalidate_transitive_z3_z4,
    merge_mounted_contracts,
    merge_shared_hub,
    merge_shared_link,
    merge_shared_sat,
    merge_staging_specs,
    preserve_hwm_fields,
    strip_dirty_from_prior_hub,
    strip_dirty_from_prior_link,
    strip_dirty_from_prior_sat,
)


def _infer_dirty_tables(cert_delta: CertifiedVaultIR) -> set[str]:
    dirty: set[str] = set()
    dirty.update(b.source_table_id for b in cert_delta.bronze_tables)
    dirty.update(v.source_table_id for v in cert_delta.staging_views)
    for h in cert_delta.hubs:
        dirty.update(sb.table_id for sb in h.source_bindings)
        dirty.update(bk.table_id for bk in h.business_keys)
    for lnk in cert_delta.links:
        dirty.update(sb.table_id for sb in lnk.source_bindings)
    for sat in cert_delta.satellites:
        dirty.add(sat.source_table_id)
        dirty.update(sb.table_id for sb in sat.source_bindings)
    dirty.update(e.table_id for e in cert_delta.column_triage)
    return dirty


def _sorted_merge[T](items: Mapping[Any, T]) -> list[T]:
    return [items[k] for k in sorted(items)]


def _entity_names(ir: CertifiedVaultIR) -> set[str]:
    return (
        {h.hub_name for h in ir.hubs}
        | {lnk.link_name for lnk in ir.links}
        | {s.sat_name for s in ir.satellites}
        | {pb.object_name for pb in ir.pit_bridges}
        | {bv.sat_name for bv in ir.business_rule_sats}
        | {mv.view_name for mv in ir.information_marts}
        | {rt.ref_name for rt in ir.reference_tables}
    )


def overlay_delta_onto_prior_ir(
    delta_ir: CertifiedVaultIR | DraftVaultIR,
    prior_ir: CertifiedVaultIR | None,
    *,
    dirty_table_ids: Sequence[str] = (),
    profiles: Sequence[SourceProfile] = (),
    locks: EvolutionLockSpec | None = None,
    mounted_contracts: Sequence[MountedEntityContractSpec] = (),
    full_rebuild: bool = False,
) -> tuple[CertifiedVaultIR, DeltaSynthesisPlan]:
    """Overlay a dirty-slice IR onto prior_ir, preserving clean Wave-N entities and HWMs."""
    if isinstance(delta_ir, DraftVaultIR):
        from opendv.verifier._l1_promote import promote_draft_to_certified

        cert_delta = promote_draft_to_certified(
            delta_ir,
            profiles=profiles,
            locks=locks,
            prior_ir=None if full_rebuild else prior_ir,
        )
    else:
        cert_delta = delta_ir

    hwm_map = locks.iceberg_high_water_marks if locks is not None else {}
    if prior_ir is None or full_rebuild:
        mounts, ports = collect_mounted_and_ports(
            cert_delta.mounted_contracts, prior_ir=None, extra_mounts=mounted_contracts
        )
        out_full = cert_delta.model_copy(
            update={"mounted_contracts": mounts, "logical_ports": ports}
        )
        profile_tids = {t.table_id for p in profiles for t in p.tables}
        plan = DeltaSynthesisPlan(
            dirty_table_ids=sorted(
                set(dirty_table_ids) | profile_tids | _infer_dirty_tables(out_full)
            ),
            dirty_entity_names=sorted(_entity_names(out_full)),
            carried_forward_entity_names=[],
            invalidated_z3_names=[],
            full_rebuild=True,
        )
        return out_full, plan

    dirty_tables = set(dirty_table_ids) if dirty_table_ids else _infer_dirty_tables(cert_delta)
    prior_hubs = {h.hub_name: h for h in prior_ir.hubs}
    prior_links = {lnk.link_name: lnk for lnk in prior_ir.links}
    prior_sats = {s.sat_name: s for s in prior_ir.satellites}
    delta_hubs = {h.hub_name: h for h in cert_delta.hubs}
    delta_links = {lnk.link_name: lnk for lnk in cert_delta.links}
    delta_sats = {s.sat_name: s for s in cert_delta.satellites}

    dirty_hub_names = set(delta_hubs) | {
        h.hub_name
        for h in prior_ir.hubs
        if any(sb.table_id in dirty_tables for sb in h.source_bindings)
        or any(bk.table_id in dirty_tables for bk in h.business_keys)
    }
    dirty_link_names = set(delta_links) | {
        lnk.link_name
        for lnk in prior_ir.links
        if any(sb.table_id in dirty_tables for sb in lnk.source_bindings)
    }
    dirty_sat_names = set(delta_sats) | {
        s.sat_name
        for s in prior_ir.satellites
        if s.source_table_id in dirty_tables
        or any(sb.table_id in dirty_tables for sb in s.source_bindings)
    }

    carried: set[str] = set()
    hub_map: dict[str, CertifiedHubSpec] = {}
    for name, ph in prior_hubs.items():
        if name in delta_hubs:
            hub_map[name] = merge_shared_hub(ph, delta_hubs[name], dirty_tables, hwm_map)
        elif name not in dirty_hub_names:
            hub_map[name] = ph
            carried.add(name)
        elif (stripped_h := strip_dirty_from_prior_hub(ph, dirty_tables)) is not None:
            hub_map[name] = stripped_h
    for name, dh in delta_hubs.items():
        if name not in hub_map:
            hub_map[name] = dh.model_copy(
                update={"columns": preserve_hwm_fields(name, dh.columns, (), hwm_map)}
            )

    link_map: dict[str, CertifiedLinkSpec] = {}
    for name, pl in prior_links.items():
        if name in delta_links:
            link_map[name] = merge_shared_link(pl, delta_links[name], dirty_tables, hwm_map)
        elif name not in dirty_link_names:
            link_map[name] = pl
            carried.add(name)
        elif (stripped_l := strip_dirty_from_prior_link(pl, dirty_tables)) is not None:
            link_map[name] = stripped_l
    for name, dl in delta_links.items():
        if name not in link_map:
            link_map[name] = dl.model_copy(
                update={"columns": preserve_hwm_fields(name, dl.columns, (), hwm_map)}
            )

    sat_map: dict[str, CertifiedSatelliteSpec] = {}
    for name, ps in prior_sats.items():
        if name in delta_sats:
            sat_map[name] = merge_shared_sat(ps, delta_sats[name], dirty_tables, hwm_map)
        elif name not in dirty_sat_names:
            sat_map[name] = ps
            carried.add(name)
        elif (stripped_s := strip_dirty_from_prior_sat(ps, dirty_tables)) is not None:
            sat_map[name] = stripped_s
    for name, ds in delta_sats.items():
        if name not in sat_map:
            sat_map[name] = ds.model_copy(
                update={"columns": preserve_hwm_fields(name, ds.columns, (), hwm_map)}
            )

    prior_bronze = {b.table_name: b for b in prior_ir.bronze_tables}
    bronze_map = {n: b for n, b in prior_bronze.items() if b.source_table_id not in dirty_tables}
    for b in cert_delta.bronze_tables:
        pb = prior_bronze.get(b.table_name)
        bronze_map[b.table_name] = b.model_copy(
            update={
                "columns": preserve_hwm_fields(
                    b.table_name, b.columns, pb.columns if pb else (), hwm_map
                )
            }
        )

    prior_stg = {v.view_name: v for v in prior_ir.staging_views}
    staging_map = {n: v for n, v in prior_stg.items() if v.source_table_id not in dirty_tables}
    for v in cert_delta.staging_views:
        pv = prior_stg.get(v.view_name)
        staging_map[v.view_name] = v.model_copy(
            update={
                "projected_fields": preserve_hwm_fields(
                    v.view_name,
                    v.projected_fields,
                    pv.projected_fields if pv else (),
                    hwm_map,
                )
            }
        )

    ref_map = {rt.ref_name: rt for rt in prior_ir.reference_tables}
    delta_ref_names = {rt.ref_name for rt in cert_delta.reference_tables}
    carried.update(set(ref_map) - delta_ref_names)
    for rt in cert_delta.reference_tables:
        ref_map[rt.ref_name] = rt

    mounts, ports = collect_mounted_and_ports(
        cert_delta.mounted_contracts, prior_ir=prior_ir, extra_mounts=mounted_contracts
    )
    prior_mount_by_key = {
        (m.upstream_project_id, m.entity_name): (
            m.contract_epoch,
            m.upstream_wave_number,
            m.contract_sha256,
        )
        for m in prior_ir.mounted_contracts
    }
    changed_mount_entities: set[str] = set()
    for mc in mounts:
        mk = (mc.upstream_project_id, mc.entity_name)
        sig = (mc.contract_epoch, mc.upstream_wave_number, mc.contract_sha256)
        if prior_mount_by_key.get(mk) != sig:
            changed_mount_entities.add(mc.entity_name)
            changed_mount_entities.update(lp.port_view_name for lp in mc.logical_ports)
            if mc.hub_contract is not None:
                changed_mount_entities.update(
                    lp.port_view_name for lp in mc.hub_contract.exported_ports
                )

    delta_pit_names = {pb.object_name for pb in cert_delta.pit_bridges}
    delta_bv_names = {bv.sat_name for bv in cert_delta.business_rule_sats}
    delta_mart_names = {mv.view_name for mv in cert_delta.information_marts}
    invalidated_z2 = dirty_hub_names | dirty_link_names | dirty_sat_names
    inv_pits, inv_bvs, inv_marts = invalidate_transitive_z3_z4(
        prior_ir,
        invalidated_z2 | changed_mount_entities | delta_ref_names,
        delta_pit_names,
        delta_bv_names,
        delta_mart_names,
    )

    pit_map: dict[str, PitBridgeSpec] = {
        pb.object_name: pb
        for pb in prior_ir.pit_bridges
        if pb.object_name not in inv_pits and pb.object_name not in delta_pit_names
    }
    carried.update(pit_map)
    for pit in cert_delta.pit_bridges:
        pit_map[pit.object_name] = pit

    prior_bvs = {bv.sat_name: bv for bv in prior_ir.business_rule_sats}
    bv_map: dict[str, BusinessRuleSatSpec] = {
        n: bv
        for n, bv in prior_bvs.items()
        if n not in inv_bvs and n not in delta_bv_names
    }
    carried.update(bv_map)
    for bv in cert_delta.business_rule_sats:
        pbv = prior_bvs.get(bv.sat_name)
        bv_map[bv.sat_name] = bv.model_copy(
            update={
                "columns": preserve_hwm_fields(
                    bv.sat_name, bv.columns, pbv.columns if pbv else (), hwm_map
                )
            }
        )

    prior_marts = {mv.view_name: mv for mv in prior_ir.information_marts}
    mart_map: dict[str, MartViewSpec] = {
        n: mv
        for n, mv in prior_marts.items()
        if n not in inv_marts and n not in delta_mart_names
    }
    carried.update(mart_map)
    for mv in cert_delta.information_marts:
        pmv = prior_marts.get(mv.view_name)
        mart_map[mv.view_name] = mv.model_copy(
            update={
                "columns": preserve_hwm_fields(
                    mv.view_name, mv.columns, pmv.columns if pmv else (), hwm_map
                )
            }
        )

    triage_map: dict[tuple[str, str], ColumnTriageEntry] = {
        (e.table_id, e.col_name): e
        for e in prior_ir.column_triage
        if e.table_id not in dirty_tables
    }
    for e in cert_delta.column_triage:
        triage_map[(e.table_id, e.col_name)] = e

    just_map: dict[tuple[str, str, str], AntiPatternJustification] = {
        (j.rule_id, j.entity_name, j.waiver_id): j for j in prior_ir.justifications
    }
    for j in cert_delta.justifications:
        jk = (j.rule_id, j.entity_name, j.waiver_id)
        prev_j = just_map.get(jk)
        if prev_j is None or not (
            j.actor != "human"
            and (prev_j.actor == "human" or (prev_j.reviewed_by_v7 and not j.reviewed_by_v7))
        ):
            just_map[jk] = j

    overlaid = CertifiedVaultIR(
        project_id=cert_delta.project_id,
        ontology_version=cert_delta.ontology_version,
        wave_number=max(cert_delta.wave_number, prior_ir.wave_number),
        bronze_tables=_sorted_merge(bronze_map),
        staging_views=_sorted_merge(staging_map),
        hubs=_sorted_merge(hub_map),
        links=_sorted_merge(link_map),
        satellites=_sorted_merge(sat_map),
        reference_tables=_sorted_merge(ref_map),
        pit_bridges=_sorted_merge(pit_map),
        business_rule_sats=_sorted_merge(bv_map),
        information_marts=_sorted_merge(mart_map),
        seed_records=cert_delta.seed_records,
        column_triage=_sorted_merge(triage_map),
        justifications=_sorted_merge(just_map),
        wave_delta=cert_delta.wave_delta or prior_ir.wave_delta,
        mounted_contracts=mounts,
        logical_ports=ports,
    )
    dirty_entities = sorted(
        invalidated_z2 | delta_pit_names | delta_bv_names | delta_mart_names | delta_ref_names
    )
    plan = DeltaSynthesisPlan(
        dirty_table_ids=sorted(dirty_tables),
        dirty_entity_names=dirty_entities,
        carried_forward_entity_names=sorted(carried),
        invalidated_z3_names=sorted(inv_pits | inv_bvs | inv_marts),
        full_rebuild=False,
    )
    return overlaid, plan


__all__ = [
    "collect_mounted_and_ports",
    "merge_mounted_contracts",
    "merge_staging_specs",
    "overlay_delta_onto_prior_ir",
]

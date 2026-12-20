"""Shared merge, HWM field-ID preservation, and transitive Z3/Z4 invalidation helpers.

Zero duckdb, sqlglot, or opendv.sources imports (REQ-CORE-01 Layer-2 verifier).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from opendv.models.conformance import LogicalPortContractSpec, MountedEntityContractSpec
from opendv.models.vault_ir import BusinessKeyPart, DraftHubSpec, DraftStagingSpec
from opendv.models.vault_ir_certified import (
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    HashRecipeSpec,
    IRField,
    LoadSemanticsSpec,
    SourceBindingSpec,
)
from opendv.verifier._l1_zone_builders import build_hash_recipes_for_hub

_TIER_RANK: dict[str, int] = {
    "TIER_1_GLOBAL_STANDARD": 1,
    "TIER_2_ENTERPRISE_SOR": 2,
    "TIER_3_LOCAL_SCOPED": 3,
}
_SAT_KIND_PRIORITY: dict[str, int] = {
    "PII": 1,
    "ESAT": 2,
    "MAS": 3,
    "AI_PROVENANCE_SATELLITE": 4,
    "EXT": 5,
    "STANDARD": 6,
}


def merge_staging_specs(specs: Sequence[DraftStagingSpec]) -> list[DraftStagingSpec]:
    """Deterministically merge DraftStagingSpec records keyed by (source_id, table_id)."""
    by_key: dict[tuple[str, str], DraftStagingSpec] = {}
    for spec in specs:
        key = (spec.source_id, spec.table_id)
        prev = by_key.get(key)
        if prev is None:
            by_key[key] = spec.model_copy(deep=True)
            continue
        seen_unnest = {u.unnest_alias for u in prev.lateral_unnests}
        merged_unnests = list(prev.lateral_unnests)
        for u in spec.lateral_unnests:
            if u.unnest_alias not in seen_unnest:
                seen_unnest.add(u.unnest_alias)
                merged_unnests.append(u)
        seen_ext = {e.target_col for e in prev.structured_extracts}
        merged_exts = list(prev.structured_extracts)
        for e in spec.structured_extracts:
            if e.target_col not in seen_ext:
                seen_ext.add(e.target_col)
                merged_exts.append(e)
        by_key[key] = prev.model_copy(
            update={
                "lateral_unnests": merged_unnests,
                "structured_extracts": merged_exts,
            }
        )
    return [by_key[k] for k in sorted(by_key)]


def merge_mounted_contracts(
    contracts: Sequence[MountedEntityContractSpec],
) -> list[MountedEntityContractSpec]:
    """Deduplicate MountedEntityContractSpec records deterministically by (project, entity)."""
    by_key: dict[tuple[str, str], MountedEntityContractSpec] = {}
    for mc in contracts:
        key = (mc.upstream_project_id, mc.entity_name)
        prev = by_key.get(key)
        if prev is None:
            by_key[key] = mc.model_copy(deep=True)
            continue
        cur_rank = (mc.contract_epoch, mc.upstream_wave_number, mc.contract_sha256)
        prev_rank = (prev.contract_epoch, prev.upstream_wave_number, prev.contract_sha256)
        if cur_rank > prev_rank:
            by_key[key] = mc.model_copy(deep=True)
    return [by_key[k] for k in sorted(by_key)]


def collect_mounted_and_ports(
    draft_mounts: Sequence[MountedEntityContractSpec],
    prior_ir: CertifiedVaultIR | None = None,
    extra_mounts: Sequence[MountedEntityContractSpec] = (),
) -> tuple[list[MountedEntityContractSpec], list[LogicalPortContractSpec]]:
    """Merge mounted contracts and derive deterministic LogicalPortContractSpec list."""
    prior_mounts = prior_ir.mounted_contracts if prior_ir is not None else ()
    merged_mounts = merge_mounted_contracts([*prior_mounts, *draft_mounts, *extra_mounts])
    port_map: dict[tuple[str, str], LogicalPortContractSpec] = {}
    if prior_ir is not None:
        for lp in prior_ir.logical_ports:
            port_map[(lp.upstream_project_id, lp.port_view_name)] = lp
    for mc in merged_mounts:
        for lp in mc.logical_ports:
            port_map[(lp.upstream_project_id, lp.port_view_name)] = lp
        if mc.hub_contract is not None:
            for lp in mc.hub_contract.exported_ports:
                port_map[(lp.upstream_project_id, lp.port_view_name)] = lp
    return merged_mounts, [port_map[k] for k in sorted(port_map)]


def preserve_hwm_fields(
    entity_name: str,
    fields: Sequence[IRField],
    prior_fields: Sequence[IRField],
    hwm_map: Mapping[str, int],
) -> list[IRField]:
    """Keep prior field IDs and allocate strictly increasing IDs above Iceberg HWMs."""
    existing_ids = {f.name: f.field_id for f in prior_fields}
    next_id = max([hwm_map.get(entity_name, 0), *existing_ids.values()], default=0) + 1
    out: list[IRField] = []
    seen: set[str] = set()
    last_id = 0
    kept_prior = sorted(
        (f for f in fields if f.name in existing_ids),
        key=lambda f: existing_ids[f.name],
    )
    for f in kept_prior:
        if f.name in seen:
            continue
        seen.add(f.name)
        fid = existing_ids[f.name]
        last_id = fid if fid > last_id else last_id + 1
        out.append(f.model_copy(update={"field_id": last_id}))
    next_id = max(next_id, last_id + 1)
    for f in fields:
        if f.name in seen:
            continue
        seen.add(f.name)
        fid = f.field_id if f.field_id >= next_id else next_id
        next_id = fid + 1
        out.append(f.model_copy(update={"field_id": fid}))
    return out


def _preserve_pk_and_hwm(
    entity_name: str,
    prior_cols: Sequence[IRField],
    delta_cols: Sequence[IRField],
    hwm_map: Mapping[str, int],
) -> list[IRField]:
    """Keep leading prior PK (`hk_*`) column while preserving monotonic field IDs."""
    if not prior_cols:
        return preserve_hwm_fields(entity_name, delta_cols, prior_cols, hwm_map)
    pk = prior_cols[0]
    drop_first = bool(
        delta_cols and delta_cols[0].name != pk.name and delta_cols[0].name.startswith("hk_")
    )
    rest = delta_cols[1:] if drop_first else delta_cols
    candidate = [pk, *(c for c in rest if c.name != pk.name)]
    return preserve_hwm_fields(entity_name, candidate, prior_cols, hwm_map)


def _merge_load_semantics(
    prior_ls: LoadSemanticsSpec | None,
    delta_ls: LoadSemanticsSpec | None,
    dirty_tables: set[str],
) -> LoadSemanticsSpec | None:
    if prior_ls is not None and prior_ls.source_table_id not in dirty_tables:
        return prior_ls
    return delta_ls if delta_ls is not None else prior_ls


def merge_certified_bindings(
    prior_bindings: Sequence[SourceBindingSpec],
    delta_bindings: Sequence[SourceBindingSpec],
    dirty_tables: set[str],
) -> list[SourceBindingSpec]:
    """Preserve clean SourceBindingSpecs not touching dirty_tables alongside delta bindings."""
    by_key: dict[tuple[str, str], SourceBindingSpec] = {
        (sb.source_id, sb.table_id): sb
        for sb in prior_bindings
        if sb.table_id not in dirty_tables
    }
    for sb in delta_bindings:
        by_key[(sb.source_id, sb.table_id)] = sb
    return [by_key[k] for k in sorted(by_key)]


def _rebuild_hub_hash_recipe(
    hub: CertifiedHubSpec,
    bks: Sequence[BusinessKeyPart],
) -> HashRecipeSpec | None:
    if hub.is_planned_concept or not bks:
        return hub.hash_recipe
    hub_recipe, _ = build_hash_recipes_for_hub(
        DraftHubSpec(
            hub_name=hub.hub_name,
            concept_uri=hub.concept_uri,
            business_keys=list(bks),
            key_tier=hub.key_tier,
            source_bindings=[],
            is_planned_concept=hub.is_planned_concept,
            survivorship_priority=list(hub.survivorship_priority),
        )
    )
    if hub_recipe is not None and hub_recipe.target_col != hub.hk_col_name:
        return hub_recipe.model_copy(update={"target_col": hub.hk_col_name})
    return hub_recipe


def merge_shared_hub(
    prior_hub: CertifiedHubSpec,
    delta_hub: CertifiedHubSpec,
    dirty_tables: set[str],
    hwm_map: Mapping[str, int],
) -> CertifiedHubSpec:
    """Merge shared Hub clean bindings, ordered BKs, hash_recipe, survivorship, and HWMs."""
    clean_bks = [bk for bk in prior_hub.business_keys if bk.table_id not in dirty_tables]
    seen_bk = {(bk.source_id, bk.table_id, bk.col_name) for bk in clean_bks}
    merged_bks = list(clean_bks)
    for bk in delta_hub.business_keys:
        bkey = (bk.source_id, bk.table_id, bk.col_name)
        if bkey not in seen_bk:
            seen_bk.add(bkey)
            merged_bks.append(bk)
    preserved_tier = min(
        prior_hub.key_tier,
        delta_hub.key_tier,
        key=lambda t: _TIER_RANK.get(t, 99),
    )
    merged_cols = _preserve_pk_and_hwm(
        prior_hub.hub_name, prior_hub.columns, delta_hub.columns, hwm_map
    )
    anchor_hub = delta_hub.model_copy(
        update={
            "key_tier": preserved_tier,
            "concept_uri": prior_hub.concept_uri or delta_hub.concept_uri,
            "is_planned_concept": prior_hub.is_planned_concept and delta_hub.is_planned_concept,
            "columns": merged_cols,
        }
    )
    rebuilt_recipe = (
        prior_hub.hash_recipe
        if merged_bks == prior_hub.business_keys and prior_hub.hash_recipe is not None
        else (
            _rebuild_hub_hash_recipe(anchor_hub, merged_bks)
            if (
                merged_bks != delta_hub.business_keys
                or prior_hub.business_keys != delta_hub.business_keys
                or anchor_hub.hk_col_name != delta_hub.hk_col_name
            )
            else delta_hub.hash_recipe
        )
    )
    return anchor_hub.model_copy(
        update={
            "source_bindings": merge_certified_bindings(
                prior_hub.source_bindings, delta_hub.source_bindings, dirty_tables
            ),
            "business_keys": merged_bks,
            "hash_recipe": rebuilt_recipe,
            "load_semantics": _merge_load_semantics(
                prior_hub.load_semantics, delta_hub.load_semantics, dirty_tables
            ),
            "survivorship_priority": list(
                dict.fromkeys([*prior_hub.survivorship_priority, *delta_hub.survivorship_priority])
            ),
        }
    )


def strip_dirty_from_prior_hub(
    prior_hub: CertifiedHubSpec,
    dirty_tables: set[str],
) -> CertifiedHubSpec | None:
    """Retain surviving clean bindings/BKs on an omitted shared Hub, recomputing hash_recipe."""
    clean_bindings = [sb for sb in prior_hub.source_bindings if sb.table_id not in dirty_tables]
    clean_bks = [bk for bk in prior_hub.business_keys if bk.table_id not in dirty_tables]
    if not clean_bindings and not clean_bks:
        return None
    recipe = (
        _rebuild_hub_hash_recipe(prior_hub, clean_bks)
        if clean_bks != prior_hub.business_keys
        else prior_hub.hash_recipe
    )
    load_sem = prior_hub.load_semantics
    if load_sem is not None and load_sem.source_table_id in dirty_tables:
        load_sem = (
            clean_bindings[0].load_semantics
            or load_sem.model_copy(update={"source_table_id": clean_bindings[0].table_id})
            if clean_bindings
            else None
        )
    return prior_hub.model_copy(
        update={
            "source_bindings": clean_bindings,
            "business_keys": clean_bks,
            "hash_recipe": recipe,
            "load_semantics": load_sem,
        }
    )


def strip_dirty_from_prior_link(
    prior_link: CertifiedLinkSpec,
    dirty_tables: set[str],
) -> CertifiedLinkSpec | None:
    """Retain surviving clean bindings on an omitted shared Link."""
    clean_bindings = [sb for sb in prior_link.source_bindings if sb.table_id not in dirty_tables]
    if not clean_bindings:
        return None
    load_sem = prior_link.load_semantics
    hash_rec = prior_link.hash_recipe
    if load_sem is not None and load_sem.source_table_id in dirty_tables:
        load_sem = clean_bindings[0].load_semantics or load_sem.model_copy(
            update={"source_table_id": clean_bindings[0].table_id}
        )
        hash_rec = clean_bindings[0].hash_recipe or hash_rec
    return prior_link.model_copy(
        update={
            "source_bindings": clean_bindings,
            "load_semantics": load_sem,
            "hash_recipe": hash_rec,
        }
    )


def strip_dirty_from_prior_sat(
    prior_sat: CertifiedSatelliteSpec,
    dirty_tables: set[str],
) -> CertifiedSatelliteSpec | None:
    """Retain surviving clean bindings on an omitted shared Satellite."""
    clean_bindings = [sb for sb in prior_sat.source_bindings if sb.table_id not in dirty_tables]
    if prior_sat.source_table_id in dirty_tables:
        if not clean_bindings:
            return None
        b0 = clean_bindings[0]
        load_sem = b0.load_semantics or (
            prior_sat.load_semantics.model_copy(update={"source_table_id": b0.table_id})
            if prior_sat.load_semantics is not None
            else None
        )
        return prior_sat.model_copy(
            update={
                "source_id": b0.source_id,
                "source_table_id": b0.table_id,
                "source_bindings": clean_bindings,
                "load_semantics": load_sem,
            }
        )
    if prior_sat.source_bindings and not clean_bindings:
        return None
    return prior_sat.model_copy(update={"source_bindings": clean_bindings})


def merge_shared_link(
    prior_link: CertifiedLinkSpec,
    delta_link: CertifiedLinkSpec,
    dirty_tables: set[str],
    hwm_map: Mapping[str, int],
) -> CertifiedLinkSpec:
    """Merge shared Link clean bindings, preserved grain metadata, and monotonic IRField IDs."""
    return delta_link.model_copy(
        update={
            "relationship_uri": prior_link.relationship_uri or delta_link.relationship_uri,
            "link_kind": prior_link.link_kind,
            "participants": list(prior_link.participants),
            "driving_hub": prior_link.driving_hub or delta_link.driving_hub,
            "degenerate_keys": sorted(
                set(prior_link.degenerate_keys) | set(delta_link.degenerate_keys)
            ),
            "hash_recipe": prior_link.hash_recipe or delta_link.hash_recipe,
            "load_semantics": _merge_load_semantics(
                prior_link.load_semantics, delta_link.load_semantics, dirty_tables
            ),
            "source_bindings": merge_certified_bindings(
                prior_link.source_bindings, delta_link.source_bindings, dirty_tables
            ),
            "columns": _preserve_pk_and_hwm(
                prior_link.link_name, prior_link.columns, delta_link.columns, hwm_map
            ),
        }
    )


def merge_shared_sat(
    prior_sat: CertifiedSatelliteSpec,
    delta_sat: CertifiedSatelliteSpec,
    dirty_tables: set[str],
    hwm_map: Mapping[str, int],
) -> CertifiedSatelliteSpec:
    """Merge shared Satellite clean bindings, preserved kind/parent, and monotonic IRField IDs."""
    best_kind = min(
        prior_sat.sat_kind,
        delta_sat.sat_kind,
        key=lambda k: _SAT_KIND_PRIORITY.get(k, 99),
    )
    eff_epoch = max(
        (e for e in (prior_sat.companion_epoch, delta_sat.companion_epoch) if e is not None),
        default=None,
    )
    attr_by_name = {a.name: a for a in prior_sat.attributes}
    for attr in delta_sat.attributes:
        attr_by_name[attr.name] = attr
    return delta_sat.model_copy(
        update={
            "sat_kind": best_kind,
            "parent_name": prior_sat.parent_name,
            "extends_sat_name": prior_sat.extends_sat_name or delta_sat.extends_sat_name,
            "companion_epoch": eff_epoch,
            "is_bitemporal": prior_sat.is_bitemporal or delta_sat.is_bitemporal,
            "applied_dts_col": prior_sat.applied_dts_col or delta_sat.applied_dts_col,
            "hash_recipe": prior_sat.hash_recipe or delta_sat.hash_recipe,
            "load_semantics": _merge_load_semantics(
                prior_sat.load_semantics, delta_sat.load_semantics, dirty_tables
            ),
            "attributes": list(attr_by_name.values()),
            "source_bindings": merge_certified_bindings(
                prior_sat.source_bindings, delta_sat.source_bindings, dirty_tables
            ),
            "columns": preserve_hwm_fields(
                prior_sat.sat_name, delta_sat.columns, prior_sat.columns, hwm_map
            ),
        }
    )


def invalidate_transitive_z3_z4(
    prior_ir: CertifiedVaultIR,
    invalidated_z2: set[str],
    delta_pit_names: set[str],
    delta_bv_names: set[str],
    delta_mart_names: set[str],
) -> tuple[set[str], set[str], set[str]]:
    """Compute fixed-point Z2 -> Z3 -> Z4 invalidation sets across prior_ir dependents."""
    inv_pits: set[str] = set()
    inv_bvs: set[str] = set()
    inv_marts: set[str] = set()
    inv_z3: set[str] = set(delta_pit_names | delta_bv_names)
    inv_z4: set[str] = set(delta_mart_names)
    changed = True
    while changed:
        changed = False
        upstream = invalidated_z2 | inv_z3 | inv_z4
        for pb in prior_ir.pit_bridges:
            if pb.object_name in inv_pits:
                continue
            deps = {pb.root_hub, *pb.target_satellites_or_links, *(h.link_name for h in pb.hops)}
            if pb.recursive_hal_link:
                deps.add(pb.recursive_hal_link)
            if pb.object_name in delta_pit_names or (deps & upstream):
                inv_pits.add(pb.object_name)
                inv_z3.add(pb.object_name)
                changed = True
        for bv in prior_ir.business_rule_sats:
            if bv.sat_name in inv_bvs:
                continue
            deps = {bv.parent_name, *(inp.entity_name for inp in bv.inputs)}
            if bv.sat_name in delta_bv_names or (deps & upstream):
                inv_bvs.add(bv.sat_name)
                inv_z3.add(bv.sat_name)
                changed = True
        for mv in prior_ir.information_marts:
            if mv.view_name in inv_marts:
                continue
            deps = {mv.root_entity, *mv.joined_entities}
            if mv.view_name in delta_mart_names or (deps & upstream):
                inv_marts.add(mv.view_name)
                (inv_z3 if mv.zone_id == "Z3" else inv_z4).add(mv.view_name)
                changed = True
    return inv_pits, inv_bvs, inv_marts


__all__ = [
    "collect_mounted_and_ports",
    "invalidate_transitive_z3_z4",
    "merge_certified_bindings",
    "merge_mounted_contracts",
    "merge_shared_hub",
    "merge_shared_link",
    "merge_shared_sat",
    "merge_staging_specs",
    "preserve_hwm_fields",
    "strip_dirty_from_prior_hub",
    "strip_dirty_from_prior_link",
    "strip_dirty_from_prior_sat",
]

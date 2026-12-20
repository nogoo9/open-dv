"""Pure Layer-2 EvolutionLockSpec extractors and table-scoped legacy fallbacks.

Zero duckdb, sqlglot, or opendv.sources imports.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from opendv.models.conformance import MountedEntityContractSpec
from opendv.models.diagnostics import KeyTierEnum
from opendv.models.evolution_lock import (
    EvolutionLockSpec,
    LockedHubGrainSpec,
    LockedLinkGrainSpec,
    LockedLinkParticipantSpec,
    LockedSatelliteSpec,
)
from opendv.models.vault_ir import (
    BusinessKeyPart,
    DraftVaultIR,
    PortableLogicalType,
    hub_canonical_bk_cols,
)
from opendv.models.vault_ir_certified import (
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    StagingViewSpec,
)

_SOFT_NULL_EXPR_RE = re.compile(r"(?i)^\s*(?:CAST\s*\(\s*NULL\b|NULL\s*(?:AS\b|$))")


def extract_locked_source_column_types(
    ir: CertifiedVaultIR,
) -> dict[str, dict[str, PortableLogicalType]]:
    """Extract strictly table-scoped {source_table_id: {col_name: PortableLogicalType}}."""
    out: dict[str, dict[str, PortableLogicalType]] = {
        b.source_table_id: {c.name: c.logical_type for c in b.columns}
        for b in ir.bronze_tables
    }
    bronze_tids = {b.source_table_id for b in ir.bronze_tables}
    for stg in ir.staging_views:
        if stg.source_table_id and stg.source_table_id not in bronze_tids:
            tmap = out.setdefault(stg.source_table_id, {})
            for col in stg.projected_fields:
                if col.classification_tag is None:
                    tmap[col.name] = col.logical_type
    for sat in ir.satellites:
        bound_sbs = [sb for sb in sat.source_bindings if sb.table_id]
        if bound_sbs:
            for sb in bound_sbs:
                if sb.table_id not in bronze_tids:
                    tmap = out.setdefault(sb.table_id, {})
                    for attr in sat.attributes:
                        tmap.setdefault(
                            sb.col_mappings.get(attr.name, attr.name), attr.logical_type
                        )
        elif sat.source_table_id and sat.source_table_id not in bronze_tids:
            tmap = out.setdefault(sat.source_table_id, {})
            for attr in sat.attributes:
                tmap.setdefault(attr.name, attr.logical_type)
    return out


def extract_locked_hub_grain(
    hub: CertifiedHubSpec,
    ir: CertifiedVaultIR | None = None,
) -> LockedHubGrainSpec:
    """Extract sealed canonical and per-binding BK grain, KeyTier, BKCC, and BK types."""
    canon_cols = hub_canonical_bk_cols(hub)
    if not canon_cols and hub.hash_recipe is not None:
        canon_cols = list(hub.hash_recipe.source_columns)
    canonical_bk_tuple = tuple(canon_cols)

    bks_by_tid: dict[str, list[BusinessKeyPart]] = {}
    for bk in hub.business_keys:
        bks_by_tid.setdefault(bk.table_id, []).append(bk)
    sb_by_tid = {sb.table_id: sb for sb in hub.source_bindings}

    binding_bk_tuples: dict[str, tuple[str, ...]] = {}
    binding_key_tiers: dict[str, KeyTierEnum] = {}
    bkcc_literals: dict[str, str | None] = {}
    bkcc_cols: dict[str, str | None] = {}

    for tid, tbl_bks in bks_by_tid.items():
        binding_bk_tuples[tid] = tuple(dict.fromkeys(bk.col_name for bk in tbl_bks))
        bk0 = tbl_bks[0]
        binding_key_tiers[tid] = bk0.key_tier
        if bk0.key_tier == "TIER_1_GLOBAL_STANDARD":
            bkcc_literals[tid] = "GLOBAL"
            bkcc_cols[tid] = None
        else:
            sb = sb_by_tid.get(tid)
            raw_val = bk0.bkcc_value.strip().upper() if bk0.bkcc_value else ""
            if raw_val:
                bkcc_literals[tid] = raw_val
            elif sb is not None and sb.hash_recipe is not None:
                bkcc_literals[tid] = sb.hash_recipe.bkcc_literal
            else:
                bkcc_literals[tid] = None
            bkcc_cols[tid] = bk0.bkcc_col

    for sb in hub.source_bindings:
        if sb.hash_recipe is not None and sb.table_id not in binding_bk_tuples:
            binding_bk_tuples[sb.table_id] = tuple(sb.hash_recipe.source_columns)
            binding_key_tiers[sb.table_id] = sb.key_tier or hub.key_tier
            bkcc_literals[sb.table_id] = sb.hash_recipe.bkcc_literal
            bkcc_cols[sb.table_id] = sb.hash_recipe.bkcc_col

    canon_set = set(canonical_bk_tuple)
    bk_types: dict[str, PortableLogicalType] = {
        col.name: col.logical_type
        for col in hub.columns
        if col.name in canon_set or col.classification_tag == "BUSINESS_KEY"
    }
    if ir is not None:
        bronze_types: dict[tuple[str, str], PortableLogicalType] = {
            (b.source_table_id, c.name): c.logical_type
            for b in ir.bronze_tables
            for c in b.columns
        }
        for bk in hub.business_keys:
            canon_col = bk.canonical_col_name or bk.col_name
            if canon_col not in bk_types:
                bt = bronze_types.get((bk.table_id, bk.col_name))
                if bt is not None:
                    bk_types[canon_col] = bt

    return LockedHubGrainSpec(
        canonical_bk_tuple=canonical_bk_tuple,
        binding_bk_tuples=binding_bk_tuples,
        key_tier=hub.key_tier,
        binding_key_tiers=binding_key_tiers,
        bkcc_literals=bkcc_literals,
        bkcc_cols=bkcc_cols,
        bk_types=bk_types,
    )


def extract_locked_link_grain(lnk: CertifiedLinkSpec) -> LockedLinkGrainSpec:
    """Extract sealed Link kind, ordered participants (incl. self-links), and degenerate keys."""
    non_degen_ps = [
        ps
        for ps in (lnk.hash_recipe.participant_specs if lnk.hash_recipe is not None else ())
        if not ps.is_degenerate
    ]
    aligned = len(non_degen_ps) == len(lnk.participants) and all(
        (ps.hub_name, ps.role_name) == (p.hub_name, p.role_name)
        for ps, p in zip(non_degen_ps, lnk.participants, strict=True)
    )
    part_specs: list[LockedLinkParticipantSpec] = []
    for idx, p in enumerate(lnk.participants):
        ps = non_degen_ps[idx] if aligned else None
        eff_tier = (
            p.key_tier
            if p.key_tier is not None
            else (ps.key_tier if ps is not None else None)
        )
        eff_lit = (
            p.bkcc_value.strip().upper()
            if (p.bkcc_value and p.bkcc_value.strip())
            else (ps.bkcc_literal if ps is not None else None)
        )
        if eff_tier == "TIER_1_GLOBAL_STANDARD":
            eff_col: str | None = None
            eff_lit = eff_lit or "GLOBAL"
        else:
            eff_col = (
                p.bkcc_col
                if p.bkcc_col is not None
                else (ps.bkcc_col if ps is not None else None)
            )
        eff_null = (
            p.is_nullable
            if p.is_nullable is not None
            else (ps.is_nullable if ps is not None else None)
        )
        src_cols = (
            tuple(p.source_col_names)
            if p.source_col_names
            else (tuple(ps.source_columns) if ps is not None else ())
        )
        part_specs.append(
            LockedLinkParticipantSpec(
                hub_name=p.hub_name,
                role_name=p.role_name,
                fk_col_name=p.fk_col_name,
                source_col_names=src_cols,
                key_tier=eff_tier,
                bkcc_literal=eff_lit,
                bkcc_col=eff_col,
                is_nullable=eff_null,
            )
        )
    return LockedLinkGrainSpec(
        link_kind=lnk.link_kind,
        participants=tuple(part_specs),
        degenerate_keys=tuple(lnk.degenerate_keys),
        driving_hub=lnk.driving_hub,
    )


def extract_locked_sat_spec(sat: CertifiedSatelliteSpec) -> LockedSatelliteSpec:
    """Extract sealed Satellite lock across all sat_kind values (incl. ESAT and AI_PROVENANCE)."""
    hash_diff_cols = (
        () if sat.sat_kind == "ESAT" else tuple(sorted(a.name for a in sat.attributes))
    )
    return LockedSatelliteSpec(
        sat_kind=sat.sat_kind,
        parent_name=sat.parent_name,
        hash_diff_cols=hash_diff_cols,
        child_dependent_keys=tuple(sat.child_dependent_keys),
        driving_keys=tuple(sat.driving_keys),
        is_bitemporal=sat.is_bitemporal,
        applied_dts_col=sat.applied_dts_col,
        extends_sat_name=sat.extends_sat_name,
        companion_epoch=sat.companion_epoch,
        attr_types={a.name: a.logical_type for a in sat.attributes},
        attr_nullability={a.name: a.nullable for a in sat.attributes},
    )


def resolve_prior_types_by_table(
    locks: EvolutionLockSpec,
    *,
    prior_ir: CertifiedVaultIR | None = None,
    draft: DraftVaultIR | None = None,
) -> dict[str, dict[str, PortableLogicalType]]:
    """Return strictly table-scoped {table_id: {col_name: PortableLogicalType}}."""
    out: dict[str, dict[str, PortableLogicalType]] = {
        tid: dict(cmap) for tid, cmap in locks.locked_source_column_types.items()
    }
    if draft is not None:
        for ds in draft.satellites:
            s_spec = locks.locked_sat_specs.get(ds.sat_name)
            if s_spec is None:
                continue
            for sb in ds.source_bindings:
                if not sb.table_id:
                    continue
                tmap = out.setdefault(sb.table_id, {})
                for attr_name, attr_type in s_spec.attr_types.items():
                    tmap.setdefault(sb.col_mappings.get(attr_name, attr_name), attr_type)
    if prior_ir is not None:
        for b in prior_ir.bronze_tables:
            tmap = out.setdefault(b.source_table_id, {})
            for bfld in b.columns:
                tmap[bfld.name] = bfld.logical_type
        for ps in prior_ir.satellites:
            bound_sbs = [csb for csb in ps.source_bindings if csb.table_id]
            if bound_sbs:
                for csb in bound_sbs:
                    tmap = out.setdefault(csb.table_id, {})
                    for attr in ps.attributes:
                        tmap[csb.col_mappings.get(attr.name, attr.name)] = attr.logical_type
            elif ps.source_table_id:
                tmap = out.setdefault(ps.source_table_id, {})
                for attr in ps.attributes:
                    tmap[attr.name] = attr.logical_type
    return out


def resolve_locked_bk_cols_by_table(
    locks: EvolutionLockSpec,
    *,
    prior_ir: CertifiedVaultIR | None = None,
    draft: DraftVaultIR | None = None,
) -> dict[str, set[str]]:
    """Return {table_id: set[source_bk_col_name]} for all locked Hub bindings."""
    out: dict[str, set[str]] = {}
    for h_spec in locks.locked_hub_specs.values():
        for tid, bk_cols in h_spec.binding_bk_tuples.items():
            out.setdefault(tid, set()).update(bk_cols)
    if not locks.locked_hub_specs and locks.locked_hub_bks:
        if prior_ir is not None:
            for h in prior_ir.hubs:
                if h.hub_name in locks.locked_hub_bks:
                    if h.business_keys:
                        for bk in h.business_keys:
                            out.setdefault(bk.table_id, set()).add(bk.col_name)
                    else:
                        for sb in h.source_bindings:
                            if sb.hash_recipe is not None:
                                out.setdefault(sb.table_id, set()).update(
                                    sb.hash_recipe.source_columns
                                )
        if draft is not None:
            for dh in draft.hubs:
                locked_bks = locks.locked_hub_bks.get(dh.hub_name)
                if locked_bks:
                    locked_set = set(locked_bks)
                    for bk in dh.business_keys:
                        if bk.col_name in locked_set:
                            out.setdefault(bk.table_id, set()).add(bk.col_name)
    return out


def collect_staging_bk_soft_null_msgs(
    hub_name: str,
    tid: str,
    bk_cols: tuple[str, ...] | list[str],
    stg_by_table: Mapping[str, StagingViewSpec],
    locked_source_columns: Mapping[str, list[str]],
) -> list[str]:
    """Return DV-EVO-003 messages for locked Hub BK columns dropped or soft-nulled in Z1."""
    stg = stg_by_table.get(tid)
    if stg is None:
        return []
    lin = stg.col_lineage_mappings
    locked_src_set = set(locked_source_columns.get(tid, ()))
    return [
        f"Locked Hub {hub_name} BK {tid}.{bk_col} dropped/soft-nulled in Z1."
        for bk_col in bk_cols
        if (bk_col in lin and _SOFT_NULL_EXPR_RE.search(lin[bk_col]))
        or (bk_col in locked_src_set and bk_col not in lin)
    ]


def collect_hub_grain_violations(
    hub: CertifiedHubSpec,
    h_spec: LockedHubGrainSpec,
    stg_by_table: Mapping[str, StagingViewSpec],
    locked_source_columns: Mapping[str, list[str]],
) -> list[str]:
    """Return DV-EVO-003 violation messages for a Hub against its LockedHubGrainSpec."""
    msgs: list[str] = []
    hub_name = hub.hub_name
    actual_canon = tuple(hub_canonical_bk_cols(hub))
    if actual_canon != h_spec.canonical_bk_tuple:
        msgs.append(
            f"Locked Hub {hub_name} canonical BK mutated: "
            f"{h_spec.canonical_bk_tuple} != {actual_canon}."
        )
    if hub.key_tier != h_spec.key_tier:
        msgs.append(f"Locked Hub {hub_name} key_tier mutated: {h_spec.key_tier} != {hub.key_tier}.")
    for tid, locked_tup in h_spec.binding_bk_tuples.items():
        tbl_bks = [bk for bk in hub.business_keys if bk.table_id == tid]
        sb = next((b for b in hub.source_bindings if b.table_id == tid), None)
        if not tbl_bks and (sb is None or sb.hash_recipe is None):
            msgs.append(f"Locked Hub {hub_name} dropped binding {tid}.")
        if tbl_bks:
            actual_tup = tuple(dict.fromkeys(bk.col_name for bk in tbl_bks))
            if actual_tup != locked_tup:
                msgs.append(f"Hub {hub_name} {tid} BKs mutated: {locked_tup} != {actual_tup}.")
            bk0 = tbl_bks[0]
            if bk0.key_tier == "TIER_1_GLOBAL_STANDARD":
                bk0_lit: str | None = "GLOBAL"
                bk0_col: str | None = None
            else:
                raw_val = bk0.bkcc_value.strip().upper() if bk0.bkcc_value else ""
                bk0_lit = raw_val or (
                    sb.hash_recipe.bkcc_literal if sb and sb.hash_recipe else None
                )
                bk0_col = bk0.bkcc_col
            if tid in h_spec.bkcc_literals and bk0_lit != h_spec.bkcc_literals[tid]:
                msgs.append(f"Hub {hub_name} {tid} BKCC literal mutated.")
            if tid in h_spec.bkcc_cols and bk0_col != h_spec.bkcc_cols[tid]:
                msgs.append(f"Hub {hub_name} {tid} bkcc_col mutated.")
            if tid in h_spec.binding_key_tiers and any(
                bk.key_tier != h_spec.binding_key_tiers[tid] for bk in tbl_bks
            ):
                msgs.append(f"Hub {hub_name} {tid} key_tier mutated.")
        if sb is not None and sb.hash_recipe is not None:
            rec = sb.hash_recipe
            if tuple(rec.source_columns) != locked_tup:
                msgs.append(f"Hub {hub_name} {tid} recipe columns mutated.")
            if tid in h_spec.bkcc_literals and rec.bkcc_literal != h_spec.bkcc_literals[tid]:
                msgs.append(f"Hub {hub_name} {tid} recipe BKCC literal mutated.")
            eff_tier = h_spec.binding_key_tiers.get(tid, h_spec.key_tier)
            if (
                tid in h_spec.bkcc_cols
                and eff_tier != "TIER_1_GLOBAL_STANDARD"
                and rec.bkcc_col != h_spec.bkcc_cols[tid]
            ):
                msgs.append(f"Hub {hub_name} {tid} recipe bkcc_col mutated.")
        msgs.extend(
            collect_staging_bk_soft_null_msgs(
                hub_name, tid, locked_tup, stg_by_table, locked_source_columns
            )
        )
    return msgs


def collect_link_grain_violations(
    lnk: CertifiedLinkSpec,
    l_spec: LockedLinkGrainSpec,
) -> list[str]:
    """Return DV-EVO-004 violation messages for a Link against its LockedLinkGrainSpec."""
    link_name = lnk.link_name
    if extract_locked_link_grain(lnk) != l_spec:
        return [f"Locked Link {link_name} grain/participants/BKCC mutated."]
    if lnk.hash_recipe is not None and lnk.hash_recipe.participant_specs:
        ps_list = lnk.hash_recipe.participant_specs
        non_degen = [(ps.hub_name, ps.role_name) for ps in ps_list if not ps.is_degenerate]
        expected_pairs = [(p.hub_name, p.role_name) for p in l_spec.participants]
        degen_ps = tuple(ps.role_name for ps in ps_list if ps.is_degenerate)
        if non_degen != expected_pairs or (
            bool(degen_ps)
            and bool(degen_ps or l_spec.degenerate_keys)
            and degen_ps != l_spec.degenerate_keys
        ):
            return [f"Locked Link {link_name} participant_specs drifted."]
    return []


def collect_hwm_violations(
    ir: CertifiedVaultIR,
    locks: EvolutionLockSpec,
    prior_ir: CertifiedVaultIR | None,
) -> list[tuple[str, str]]:
    """Return (entity_name, message) pairs for DV-EVO-006 Iceberg HWM regressions."""
    prior_field_ids: dict[str, dict[str, int]] = {}
    if prior_ir is not None:
        for ename, cols in (
            *((h.hub_name, h.columns) for h in prior_ir.hubs),
            *((lk.link_name, lk.columns) for lk in prior_ir.links),
            *((s.sat_name, s.columns) for s in prior_ir.satellites),
        ):
            prior_field_ids[ename] = {c.name: c.field_id for c in cols}

    out: list[tuple[str, str]] = []
    for ename, cols in (
        *((h.hub_name, h.columns) for h in ir.hubs),
        *((lk.link_name, lk.columns) for lk in ir.links),
        *((s.sat_name, s.columns) for s in ir.satellites),
    ):
        hwm = locks.iceberg_high_water_marks.get(ename)
        if hwm is None:
            continue
        if prior_ir is None:
            if cols and max(f.field_id for f in cols) < hwm:
                out.append((ename, f"{ename} max field_id < HWM={hwm}."))
            continue
        p_ids = prior_field_ids.get(ename, {})
        for fld in cols:
            if fld.name not in p_ids and fld.field_id <= hwm:
                out.append((ename, f"New {ename}.{fld.name} field_id={fld.field_id} <= {hwm}."))
            elif fld.name in p_ids and fld.field_id != p_ids[fld.name]:
                out.append((ename, f"Locked {ename}.{fld.name} changed field_id."))
    return out


def extract_contract_epochs(
    ir: CertifiedVaultIR,
    *,
    mounted_contracts: Sequence[MountedEntityContractSpec] = (),
) -> dict[str, int]:
    """Return canonical {contract_id: contract_epoch} across mounted contracts."""
    epochs: dict[str, int] = {}
    for mc in (*ir.mounted_contracts, *mounted_contracts):
        key = f"{mc.upstream_project_id}:{mc.entity_name}"
        epochs[key] = max(epochs.get(key, -1), mc.contract_epoch)
        if mc.hub_contract is not None:
            hkey = f"hub:{mc.hub_contract.hub_name}"
            epochs[hkey] = max(epochs.get(hkey, -1), mc.hub_contract.contract_epoch)
    return epochs


__all__ = [
    "collect_hub_grain_violations",
    "collect_hwm_violations",
    "collect_link_grain_violations",
    "collect_staging_bk_soft_null_msgs",
    "extract_contract_epochs",
    "extract_locked_hub_grain",
    "extract_locked_link_grain",
    "extract_locked_sat_spec",
    "extract_locked_source_column_types",
    "resolve_locked_bk_cols_by_table",
    "resolve_prior_types_by_table",
]

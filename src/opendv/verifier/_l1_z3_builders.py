"""Zone Z3 (PIT / ESAT_INTERVALS) and Z4 (Information Mart) IR builders.

Zero duckdb, sqlglot, or opendv.sources imports.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

from opendv.models.business_vault import (
    BusinessRuleSatSpec,
    DraftBusinessRuleSatSpec,
    DraftMartViewSpec,
)
from opendv.models.vault_ir import (
    DecimalType,
    DraftField,
    DraftPitSpec,
    PortableLogicalType,
    hub_canonical_bk_cols,
)
from opendv.models.vault_ir_certified import (
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    MartViewSpec,
    PhysicalLayoutHints,
    PitBridgeSpec,
)
from opendv.verifier._l1_drift_and_bucket_a import (
    _portable_to_sql_hint,
    is_lossless_type_widening,
)
from opendv.verifier._l1_drift_and_bucket_a import (
    q_id as _q_id,
)

if TYPE_CHECKING:
    from opendv.verifier._l1_zone_builders import FieldSpec


def _order_sats_by_priority(
    sats: Sequence[CertifiedSatelliteSpec],
    priority: Sequence[str],
) -> list[CertifiedSatelliteSpec]:
    prio_idx = {key: idx for idx, key in enumerate(priority)}

    def _key(sat: CertifiedSatelliteSpec) -> tuple[int, int, int, str]:
        st_key = f"{sat.source_id}:{sat.source_table_id}"
        ep = -(sat.companion_epoch or 1)
        if st_key in prio_idx:
            return (0, prio_idx[st_key], ep, sat.sat_name)
        if sat.source_id in prio_idx:
            return (0, prio_idx[sat.source_id], ep, sat.sat_name)
        return (1, 0, ep, sat.sat_name)

    return sorted(sats, key=_key)


def _common_widened_type(types: Sequence[PortableLogicalType]) -> PortableLogicalType | None:
    if not types:
        return None
    cur: PortableLogicalType = types[0]
    for nxt in types[1:]:
        if cur == nxt or is_lossless_type_widening(nxt, cur):
            continue
        if is_lossless_type_widening(cur, nxt):
            cur = nxt
        elif isinstance(cur, DecimalType) and isinstance(nxt, DecimalType):
            max_i = max(cur.precision - cur.scale, nxt.precision - nxt.scale)
            max_s = max(cur.scale, nxt.scale)
            cur = DecimalType(precision=min(38, max_i + max_s), scale=max_s)
        elif (
            (isinstance(cur, DecimalType) and nxt in ("INT32", "INT64"))
            or (isinstance(nxt, DecimalType) and cur in ("INT32", "INT64"))
        ):
            dec = cur if isinstance(cur, DecimalType) else nxt
            iv = nxt if isinstance(cur, DecimalType) else cur
            assert isinstance(dec, DecimalType)
            req = 10 if iv == "INT32" else 19
            prec = min(38, max(req, dec.precision - dec.scale) + dec.scale)
            cur = DecimalType(precision=prec, scale=dec.scale)
        else:
            return None
    return cur


def _superseded_sat_cols(ordered_sats: Sequence[CertifiedSatelliteSpec]) -> set[tuple[str, str]]:
    by_name = {s.sat_name: s for s in ordered_sats}
    attrs_map = {s.sat_name: {a.name: a for a in s.attributes} for s in ordered_sats}
    superseded: set[tuple[str, str]] = set()
    for ext in ordered_sats:
        base_name, seen = ext.extends_sat_name, {ext.sat_name}
        while base_name and base_name not in seen and base_name in by_name:
            seen.add(base_name)
            b_attrs = attrs_map[base_name]
            for attr in ext.attributes:
                old = b_attrs.get(attr.name)
                if old is not None and not is_lossless_type_widening(
                    old.logical_type, attr.logical_type
                ):
                    superseded.add((base_name, attr.name))
            base_name = by_name[base_name].extends_sat_name
    return superseded


def _build_esat_interval_mart(
    sat: CertifiedSatelliteSpec,
    lnk: CertifiedLinkSpec,
    *,
    prior_fids: Mapping[str, Mapping[str, int]],
    hwm_map: Mapping[str, int],
) -> MartViewSpec:
    from opendv.verifier._l1_zone_builders import assign_ir_fields, dedup_field_specs

    hk_lnk = (
        sat.columns[0].name
        if sat.columns
        else (lnk.columns[0].name if lnk.columns else f"hk_{sat.parent_name}")
    )
    dks = list(sat.driving_keys) or [
        f"hk_{lnk.driving_hub.removeprefix('hub_')}" if lnk.driving_hub else "driving_hk"
    ]
    sat_col_names = {c.name for c in sat.columns}
    dk_exprs = [
        f"{sat.sat_name}.{dk}" if dk in sat_col_names else f"{sat.parent_name}.{dk}"
        for dk in dks
    ]
    eff_ts = (
        f"{sat.sat_name}.{sat.applied_dts_col}"
        if (sat.is_bitemporal and sat.applied_dts_col)
        else f"{sat.sat_name}.load_dts"
    )
    lead_expr = (
        f"LEAD({eff_ts}) OVER (PARTITION BY {', '.join(dk_exprs)} "
        f"ORDER BY {eff_ts}, {sat.sat_name}.load_dts)"
    )
    view_name = f"business_vault.vw_{sat.sat_name}_intervals"
    specs: list[FieldSpec] = [
        (hk_lnk, "FIXED_BINARY_32", False, False, "HASH_KEY"),
        *((dk, "FIXED_BINARY_32", False, False, "HASH_FK") for dk in dks),
        ("effective_from", "TIMESTAMP_UTC_US", False, False, "EFFECTIVE_FROM"),
        ("effective_to", "TIMESTAMP_UTC_US", True, False, "EFFECTIVE_TO"),
        ("is_current", "BOOLEAN", False, False, "IS_CURRENT"),
    ]
    return MartViewSpec(
        view_name=view_name,
        zone_id="Z3",
        view_kind="ESAT_INTERVALS",
        root_entity=sat.sat_name,
        joined_entities=[sat.parent_name],
        columns=assign_ir_fields(
            view_name, dedup_field_specs(specs), prior_field_ids=prior_fids, hwm_map=hwm_map
        ),
        select_exprs={
            hk_lnk: f"{sat.sat_name}.{hk_lnk}",
            **dict(zip(dks, dk_exprs, strict=True)),
            "effective_from": eff_ts,
            "effective_to": lead_expr,
            "is_current": f"({lead_expr} IS NULL)",
        },
    )


def build_z3_z4_specs(
    hubs_cert: Sequence[CertifiedHubSpec],
    sats_cert: Sequence[CertifiedSatelliteSpec],
    links_cert: Sequence[CertifiedLinkSpec],
    *,
    prior_fids: Mapping[str, Mapping[str, int]],
    hwm_map: Mapping[str, int],
    draft_pits: Sequence[DraftPitSpec] = (),
    draft_marts: Sequence[DraftMartViewSpec] = (),
    ref_hubs: Sequence[CertifiedHubSpec] = (),
    ref_links: Sequence[CertifiedLinkSpec] = (),
    prior_sats: Sequence[CertifiedSatelliteSpec] = (),
) -> tuple[list[PitBridgeSpec], list[MartViewSpec]]:
    """Build Z3 PIT / ESAT_INTERVALS and Z4 information_mart.vw_* MartViewSpec objects."""
    from opendv.verifier._l1_zone_builders import assign_ir_fields

    pit_bridges: list[PitBridgeSpec] = []
    marts: list[MartViewSpec] = []
    planned_hubs = {h.hub_name for h in hubs_cert if h.is_planned_concept}
    links_by_name = {lnk.link_name: lnk for lnk in links_cert}

    for ch in hubs_cert:
        if ch.is_planned_concept:
            continue
        slug = ch.hub_name.removeprefix("hub_")
        canon_bks = hub_canonical_bk_cols(ch)
        pit_sats = [
            cs
            for cs in sats_cert
            if cs.parent_name == ch.hub_name
            and not (cs.sat_kind == "MAS" or bool(cs.child_dependent_keys))
        ]
        if len(pit_sats) >= 2:
            pit_bridges.append(
                PitBridgeSpec(
                    object_name=f"pit_{slug}",
                    object_kind="PIT",
                    zone_id="Z3",
                    root_hub=ch.hub_name,
                    target_satellites_or_links=sorted(cs.sat_name for cs in pit_sats),
                    grain_cols=[f"hk_{slug}", "snapshot_dts"],
                )
            )
        vw_sats = _order_sats_by_priority(
            [cs for cs in pit_sats if cs.sat_kind != "PII"], ch.survivorship_priority
        )
        superseded = _superseded_sat_cols(vw_sats)
        view_name = f"information_mart.vw_{slug}_current"
        col_specs_m: list[FieldSpec] = [
            (f"hk_{slug}", "FIXED_BINARY_32", False, False, "HASH_KEY"),
            *((col, "UTF8_STRING", False, False, "BUSINESS_KEY") for col in canon_bks),
        ]
        select_exprs: dict[str, str] = {
            f"hk_{slug}": f"{_q_id(ch.hub_name)}.{_q_id(f'hk_{slug}')}",
            **{col: f"{_q_id(ch.hub_name)}.{_q_id(col)}" for col in canon_bks},
        }
        reserved = {sp[0] for sp in col_specs_m}
        arms_by_col: dict[str, list[tuple[CertifiedSatelliteSpec, DraftField]]] = {}
        joined_sats: list[str] = []
        for cs in vw_sats:
            used = False
            for a in cs.attributes:
                if a.name not in reserved and (cs.sat_name, a.name) not in superseded:
                    arms_by_col.setdefault(a.name, []).append((cs, a))
                    used = True
            if used:
                joined_sats.append(cs.sat_name)

        for col_name, arms in arms_by_col.items():
            _, a0 = arms[0]
            if len(arms) == 1:
                col_specs_m.append(
                    (col_name, a0.logical_type, a0.nullable, a0.is_pii, a0.classification_tag)
                )
                select_exprs[col_name] = f"{_q_id(arms[0][0].sat_name)}.{_q_id(a0.name)}"
                continue
            tgt_t = _common_widened_type([a.logical_type for _, a in arms]) or a0.logical_type
            exprs: list[str] = []
            for cs, a in arms:
                ref = f"{_q_id(cs.sat_name)}.{_q_id(a.name)}"
                ex = f"NULLIF(TRIM({ref}), '')" if a.logical_type == "UTF8_STRING" else ref
                if a.logical_type != tgt_t:
                    ex = f"CAST({ex} AS {_portable_to_sql_hint(tgt_t)})"
                exprs.append(ex)
            select_exprs[col_name] = f"COALESCE({', '.join(exprs)})"
            col_specs_m.append((
                col_name, tgt_t, all(a.nullable for _, a in arms),
                any(a.is_pii for _, a in arms), a0.classification_tag,
            ))

        marts.append(
            MartViewSpec(
                view_name=view_name, zone_id="Z4", view_kind="CURRENT",
                root_entity=ch.hub_name, joined_entities=joined_sats,
                columns=assign_ir_fields(
                    view_name, col_specs_m, prior_field_ids=prior_fids, hwm_map=hwm_map
                ),
                select_exprs=select_exprs,
            )
        )

    for lnk_c in links_cert:
        if lnk_c.link_kind == "TRANSACTIONAL" or any(
            p.hub_name in planned_hubs for p in lnk_c.participants
        ):
            continue
        link_pit_sats = [
            cs
            for cs in sats_cert
            if cs.parent_name == lnk_c.link_name
            and not (cs.sat_kind == "MAS" or bool(cs.child_dependent_keys))
        ]
        if len(link_pit_sats) >= 2:
            lnk_slug = (
                lnk_c.link_name.removeprefix("lnk_")
                .removeprefix("t_lnk_")
                .removeprefix("sal_")
                .removeprefix("hal_")
            )
            pit_bridges.append(
                PitBridgeSpec(
                    object_name=f"pit_lnk_{lnk_slug}",
                    object_kind="PIT",
                    zone_id="Z3",
                    root_hub=lnk_c.link_name,
                    root_entity_kind="LINK",
                    target_satellites_or_links=sorted(cs.sat_name for cs in link_pit_sats),
                    grain_cols=[lnk_c.hk_col_name, "snapshot_dts"],
                )
            )

    hubs_by_name = {**{h.hub_name: h for h in ref_hubs}, **{h.hub_name: h for h in hubs_cert}}
    all_links_by_name = {**{lk.link_name: lk for lk in ref_links}, **links_by_name}
    all_planned_hubs = planned_hubs | {h.hub_name for h in ref_hubs if h.is_planned_concept}
    seen_pit_names = {pb.object_name for pb in pit_bridges}
    seen_pit_roots = {(pb.root_hub, pb.root_entity_kind) for pb in pit_bridges}
    for dp in draft_pits:
        if (
            dp.pit_name in seen_pit_names
            or (dp.root_entity, dp.root_entity_kind) in seen_pit_roots
        ):
            continue
        if dp.root_entity_kind == "LINK":
            lnk_opt = all_links_by_name.get(dp.root_entity)
            if lnk_opt is not None and any(
                p.hub_name in all_planned_hubs for p in lnk_opt.participants
            ):
                continue
            if lnk_opt is not None:
                root_hk = lnk_opt.hk_col_name
            elif dp.root_entity.startswith(("sal_", "hal_")):
                root_hk = f"hk_{dp.root_entity}"
            else:
                root_hk = f"hk_{dp.root_entity.removeprefix('lnk_').removeprefix('t_lnk_')}"
        else:
            ch_opt = hubs_by_name.get(dp.root_entity)
            if ch_opt is not None and ch_opt.is_planned_concept:
                continue
            root_hk = (
                ch_opt.hk_col_name
                if ch_opt is not None
                else f"hk_{dp.root_entity.removeprefix('hub_')}"
            )
        targets = (
            sorted(dict.fromkeys(dp.target_satellites))
            if dp.target_satellites
            else sorted(
                cs.sat_name
                for cs in sats_cert
                if cs.parent_name == dp.root_entity
                and not (cs.sat_kind == "MAS" or bool(cs.child_dependent_keys))
            )
        )
        pit_bridges.append(
            PitBridgeSpec(
                object_name=dp.pit_name,
                object_kind="PIT",
                zone_id="Z3",
                root_hub=dp.root_entity,
                root_entity_kind=dp.root_entity_kind,
                target_satellites_or_links=targets,
                grain_cols=[root_hk, "snapshot_dts"],
            )
        )
        seen_pit_names.add(dp.pit_name)
        seen_pit_roots.add((dp.root_entity, dp.root_entity_kind))

    for sat in sats_cert:
        if sat.sat_kind == "ESAT" and sat.zone_id == "Z2":
            lnk = links_by_name.get(sat.parent_name)
            if lnk is not None and not any(p.hub_name in planned_hubs for p in lnk.participants):
                marts.append(
                    _build_esat_interval_mart(sat, lnk, prior_fids=prior_fids, hwm_map=hwm_map)
                )

    if draft_marts:
        from opendv.verifier._l1_promote_helpers import lower_draft_marts

        marts.extend(
            lower_draft_marts(
                draft_marts,
                existing_view_names={mv.view_name for mv in marts},
                hubs_by_name=hubs_by_name,
                links_by_name=all_links_by_name,
                sats_cert=sats_cert,
                prior_sats=prior_sats,
                prior_fids=prior_fids,
                hwm_map=hwm_map,
            )
        )

    return pit_bridges, marts


def promote_business_rule_sats(
    draft_bv_sats: Sequence[DraftBusinessRuleSatSpec],
    hubs_cert: Sequence[CertifiedHubSpec],
    links_cert: Sequence[CertifiedLinkSpec],
    *,
    prior_fids: Mapping[str, Mapping[str, int]],
    hwm_map: Mapping[str, int],
    prior_bv_sats: Sequence[BusinessRuleSatSpec] = (),
) -> list[BusinessRuleSatSpec]:
    """Promote DraftBusinessRuleSatSpec list into Zone-3 BusinessRuleSatSpec objects."""
    if not draft_bv_sats:
        return []
    from opendv.verifier._l1_zone_builders import assign_ir_fields

    eff_prior_fids: dict[str, Mapping[str, int]] = {
        b.sat_name: {c.name: c.field_id for c in b.columns} for b in prior_bv_sats if b.columns
    }
    eff_prior_fids.update(prior_fids)
    hub_hk_map = {h.hub_name: h.hk_col_name for h in hubs_cert}
    link_hk_map = {lk.link_name: lk.hk_col_name for lk in links_cert}
    out: list[BusinessRuleSatSpec] = []
    for bv in draft_bv_sats:
        parent_hk = hub_hk_map.get(bv.parent_name) or link_hk_map.get(bv.parent_name)
        if parent_hk is None:
            if bv.parent_name.startswith("hub_"):
                parent_hk = f"hk_{bv.parent_name.removeprefix('hub_')}"
            elif bv.parent_name.startswith(("sal_", "hal_")):
                parent_hk = f"hk_{bv.parent_name}"
            else:
                parent_hk = f"hk_{bv.parent_name.removeprefix('lnk_').removeprefix('t_lnk_')}"
        specs: list[FieldSpec] = [
            (parent_hk, "FIXED_BINARY_32", False, False, "HASH_KEY"),
            ("load_dts", "TIMESTAMP_UTC_US", False, False, "AUDIT_DTS"),
            ("rec_src", "UTF8_STRING", False, False, "AUDIT_SRC"),
            ("hash_diff", "FIXED_BINARY_32", False, False, "HASH_DIFF"),
            *(
                (cf.name, cf.logical_type, cf.nullable, cf.is_pii, None)
                for cf in bv.computed_fields
            ),
        ]
        out.append(
            BusinessRuleSatSpec(
                sat_name=bv.sat_name,
                zone_id="Z3",
                parent_name=bv.parent_name,
                parent_hk_col=parent_hk,
                rule_id=bv.rule_id,
                inputs=list(bv.inputs),
                filter_predicate=bv.filter_predicate,
                computed_fields=list(bv.computed_fields),
                columns=assign_ir_fields(
                    bv.sat_name,
                    specs,
                    prior_field_ids=eff_prior_fids,
                    hwm_map=hwm_map,
                ),
                physical_hints=PhysicalLayoutHints(
                    cluster_by_cols=[parent_hk, "load_dts"],
                    iceberg_tags={"zone": "Z3", "sat_kind": "BUSINESS_RULE"},
                ),
                rationale=bv.rationale,
            )
        )
    return out


__all__ = [
    "_build_esat_interval_mart",
    "build_z3_z4_specs",
    "promote_business_rule_sats",
]

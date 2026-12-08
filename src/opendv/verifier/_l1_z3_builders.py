"""Zone Z3 (PIT / ESAT_INTERVALS) and Z4 (Information Mart) IR builders.

Zero duckdb, sqlglot, or opendv.sources imports.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

from opendv.models.vault_ir import (
    DecimalType,
    DraftField,
    PortableLogicalType,
    hub_canonical_bk_cols,
)
from opendv.models.vault_ir_certified import (
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    MartViewSpec,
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

    for sat in sats_cert:
        if sat.sat_kind == "ESAT" and sat.zone_id == "Z2":
            lnk = links_by_name.get(sat.parent_name)
            if lnk is not None and not any(p.hub_name in planned_hubs for p in lnk.participants):
                marts.append(
                    _build_esat_interval_mart(sat, lnk, prior_fids=prior_fids, hwm_map=hwm_map)
                )

    return pit_bridges, marts


__all__ = [
    "_build_esat_interval_mart",
    "build_z3_z4_specs",
]

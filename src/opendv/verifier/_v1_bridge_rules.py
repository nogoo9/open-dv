"""Gate V1 Bridge, Survivorship, and Link Participant rules.

Zero duckdb, sqlglot, or opendv.sources imports.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import networkx as nx  # type: ignore[import-untyped]

from opendv.models.diagnostics import VerifierDiagnostic
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir import (
    BridgeHopSpec,
    DraftBridgeSpec,
    DraftHubSpec,
    DraftLinkSpec,
    PortableLogicalType,
)
from opendv.models.vault_ir_certified import (
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    PitBridgeSpec,
    SourceBindingSpec,
)
from opendv.verifier._l1_drift_and_bucket_a import is_lossless_type_widening
from opendv.verifier._v1_dag_rules import v1_diag

_HubMap = Mapping[str, CertifiedHubSpec | DraftHubSpec]
_LnkMap = Mapping[str, CertifiedLinkSpec | DraftLinkSpec]


def source_cols_by_table(
    ir: CertifiedVaultIR,
    profiles: Sequence[SourceProfile],
) -> dict[str, set[str]]:
    """Index physical and Z1 virtual columns by table_id from profiles, bronze, or staging."""
    cols_by_tbl: dict[str, set[str]] = {}
    for prof in profiles:
        for tbl in prof.tables:
            cols_by_tbl[tbl.table_id] = {c.col_name for c in tbl.columns}
    for bronze in ir.bronze_tables:
        if bronze.source_table_id not in cols_by_tbl and bronze.columns:
            cols_by_tbl[bronze.source_table_id] = {c.name for c in bronze.columns}
    for stg in ir.staging_views:
        vcols = {se.target_col for se in stg.structured_extracts} | {
            lu.ordinality_col for lu in stg.lateral_unnests if lu.ordinality_col is not None
        }
        if vcols:
            cols_by_tbl.setdefault(stg.source_table_id, set()).update(vcols)
    return cols_by_tbl


def _types_compatible(t1: PortableLogicalType, t2: PortableLogicalType) -> bool:
    return t1 == t2 or is_lossless_type_widening(t1, t2) or is_lossless_type_widening(t2, t1)


def _is_z4_excluded_sat(
    sat: CertifiedSatelliteSpec,
    sat_by_name: Mapping[str, CertifiedSatelliteSpec],
) -> bool:
    cur: CertifiedSatelliteSpec | None = sat
    seen: set[str] = set()
    while cur is not None:
        if cur.sat_kind in ("PII", "MAS", "ESAT") or bool(cur.child_dependent_keys):
            return True
        if not cur.extends_sat_name or cur.extends_sat_name in seen:
            break
        seen.add(cur.sat_name)
        cur = sat_by_name.get(cur.extends_sat_name)
    return False


def validate_survivorship_and_z4_types(ir: CertifiedVaultIR) -> list[VerifierDiagnostic]:
    """Validate survivorship_priority ownership and Z4 COALESCE type compatibility (DV-STR-017)."""
    diags: list[VerifierDiagnostic] = []
    sats_by_hub: dict[str, list[CertifiedSatelliteSpec]] = {}
    for sat in ir.satellites:
        sats_by_hub.setdefault(sat.parent_name, []).append(sat)

    for hub in ir.hubs:
        hub_sats = sats_by_hub.get(hub.hub_name, [])
        owned_sources = {sb.source_id for sb in hub.source_bindings} | {
            s.source_id for s in hub_sats
        }
        owned_pairs = {(sb.source_id, sb.table_id) for sb in hub.source_bindings} | {
            (s.source_id, s.source_table_id) for s in hub_sats
        }
        owned_pair_strs = {f"{src}:{tbl}" for src, tbl in owned_pairs}

        seen_prio: set[str] = set()
        for entry in hub.survivorship_priority:
            clean = entry.strip()
            if not clean:
                diags.append(
                    _blk("DV-STR-017", hub.hub_name, f"Hub {hub.hub_name} blank priority.")
                )
                continue
            if clean in seen_prio:
                diags.append(
                    _blk("DV-STR-017", hub.hub_name, f"Hub {hub.hub_name} dup priority '{clean}'.")
                )
                continue
            seen_prio.add(clean)
            is_owned = clean in owned_sources or clean in owned_pair_strs
            if not is_owned and ":" in clean:
                src_part, rest = clean.split(":", 1)
                is_owned = (src_part, rest) in owned_pairs or (src_part, clean) in owned_pairs
            if not is_owned:
                diags.append(
                    _blk("DV-STR-017", hub.hub_name, f"Hub {hub.hub_name} '{clean}' not owned.")
                )

        sat_by_name = {s.sat_name: s for s in hub_sats}
        z4_sats = [s for s in hub_sats if not _is_z4_excluded_sat(s, sat_by_name)]
        attrs_by_pair: dict[tuple[str, str], dict[str, PortableLogicalType]] = {}
        for sat in sorted(
            z4_sats,
            key=lambda s: (s.companion_epoch or 1, 1 if s.extends_sat_name else 0, s.sat_name),
        ):
            pair = (sat.source_id, sat.source_table_id)
            pair_map = attrs_by_pair.setdefault(pair, {})
            for attr in sat.attributes:
                pair_map[attr.name] = attr.logical_type

        if len(attrs_by_pair) < 2:
            continue
        pairs_by_attr: dict[str, list[tuple[tuple[str, str], PortableLogicalType]]] = {}
        for pair in sorted(attrs_by_pair):
            for attr_name, ltype in attrs_by_pair[pair].items():
                pairs_by_attr.setdefault(attr_name, []).append((pair, ltype))

        for attr_name, entries in sorted(pairs_by_attr.items()):
            if len(entries) < 2:
                continue
            first_pair, first_type = entries[0]
            for other_pair, other_type in entries[1:]:
                if not _types_compatible(first_type, other_type):
                    diags.append(
                        _blk(
                            "DV-STR-017",
                            hub.hub_name,
                            f"Hub {hub.hub_name} Z4 '{attr_name}' incompatible: "
                            f"{first_pair[0]}:{first_pair[1]} ({first_type}) vs "
                            f"{other_pair[0]}:{other_pair[1]} ({other_type}).",
                        )
                    )
                    break

    return diags


def _blk(rule: str, entity: str, msg: str) -> VerifierDiagnostic:
    return v1_diag(rule, "BLOCKER", entity, msg)


def _d16(entity: str, msg: str) -> VerifierDiagnostic:
    return v1_diag("DV-STR-016", "BLOCKER", entity, msg)


def validate_bridge_hop_chain(
    bridge_name: str,
    root_hub: str,
    hops: Sequence[BridgeHopSpec],
    hubs_by_name: _HubMap,
    links_by_name: _LnkMap,
    *,
    target_satellites_or_links: Sequence[str] = (),
) -> list[VerifierDiagnostic]:
    """Validate connected non-cyclic BridgeHopSpec chain (DV-STR-016)."""
    diags: list[VerifierDiagnostic] = []
    if root_hub not in hubs_by_name:
        return [_d16(bridge_name, f"Bridge {bridge_name} unknown root_hub '{root_hub}'.")]

    if not hops:
        if not target_satellites_or_links:
            diags.append(_d16(bridge_name, f"Bridge {bridge_name} has 0 hops."))
        else:
            for tgt in target_satellites_or_links:
                if tgt not in links_by_name:
                    diags.append(_d16(bridge_name, f"Bridge {bridge_name} unknown Link '{tgt}'."))
        return diags

    current_hub = root_hub
    seen_edges: set[tuple[str, str, str]] = set()
    for idx, hop in enumerate(hops):
        pfx = f"Bridge {bridge_name} hop[{idx}]"
        lnk = links_by_name.get(hop.link_name)
        if lnk is None:
            return [_d16(bridge_name, f"{pfx} unknown '{hop.link_name}'.")]

        fk_map = {p.fk_col_name: p for p in lnk.participants}
        if hop.from_fk_col is not None:
            if hop.from_fk_col not in fk_map:
                return [_d16(bridge_name, f"{pfx} missing from_fk_col '{hop.from_fk_col}'.")]
            from_part = fk_map[hop.from_fk_col]
            if from_part.hub_name != current_hub:
                return [_d16(bridge_name, f"{pfx} '{hop.from_fk_col}' != '{current_hub}'.")]
        else:
            matching_from = [p for p in lnk.participants if p.hub_name == current_hub]
            if hop.to_fk_col is not None and len(matching_from) > 1:
                matching_from = [p for p in matching_from if p.fk_col_name != hop.to_fk_col]
            if len(matching_from) != 1:
                reason = "does not connect to" if not matching_from else "needs from_fk_col for"
                return [_d16(bridge_name, f"{pfx} '{lnk.link_name}' {reason} '{current_hub}'.")]
            from_part = matching_from[0]

        if hop.to_fk_col is not None:
            if hop.to_fk_col not in fk_map:
                return [_d16(bridge_name, f"{pfx} missing to_fk_col '{hop.to_fk_col}'.")]
            to_part = fk_map[hop.to_fk_col]
            if to_part.fk_col_name == from_part.fk_col_name:
                return [_d16(bridge_name, f"{pfx} loops on FK '{from_part.fk_col_name}'.")]
        else:
            candidates = [p for p in lnk.participants if p.fk_col_name != from_part.fk_col_name]
            if len(candidates) != 1:
                return [_d16(bridge_name, f"{pfx} '{lnk.link_name}' needs to_fk_col.")]
            to_part = candidates[0]

        edge = (lnk.link_name, from_part.fk_col_name, to_part.fk_col_name)
        rev_edge = (lnk.link_name, to_part.fk_col_name, from_part.fk_col_name)
        is_hal_self = (
            lnk.link_kind == "HIERARCHICAL" or lnk.link_name.startswith("hal_")
        ) and from_part.hub_name == to_part.hub_name
        if rev_edge in seen_edges or (edge in seen_edges and not is_hal_self):
            return [_d16(bridge_name, f"{pfx} directed edge cycle on {edge}.")]
        seen_edges.add(edge)
        current_hub = to_part.hub_name

    return diags


def _validate_recursive_bridge_spec(
    bridge_name: str,
    root_hub: str,
    rec_link_name: str | None,
    max_depth: int | None,
    hubs_by_name: _HubMap,
    links_by_name: _LnkMap,
) -> list[VerifierDiagnostic]:
    """Validate bounded recursive hal_* Bridge specification (DV-STR-016)."""
    diags: list[VerifierDiagnostic] = []
    if max_depth is None or not (1 <= max_depth <= 32):
        diags.append(_d16(bridge_name, f"Bridge {bridge_name} max_recursion_depth must be 1..32."))
    if root_hub not in hubs_by_name:
        diags.append(_d16(bridge_name, f"Bridge {bridge_name} unknown root_hub '{root_hub}'."))
    if not rec_link_name or not rec_link_name.strip():
        return [*diags, _d16(bridge_name, f"Bridge {bridge_name} needs recursive_hal_link.")]
    lnk = links_by_name.get(rec_link_name)
    if lnk is None:
        return [*diags, _d16(bridge_name, f"Bridge {bridge_name} unknown link '{rec_link_name}'.")]
    if lnk.link_kind != "HIERARCHICAL" and not lnk.link_name.startswith("hal_"):
        diags.append(_d16(bridge_name, f"Bridge {bridge_name} '{rec_link_name}' not HIERARCHICAL."))
    root_fks = {p.fk_col_name for p in lnk.participants if p.hub_name == root_hub and p.fk_col_name}
    if len(root_fks) < 2 or any(p.hub_name != root_hub for p in lnk.participants):
        diags.append(
            _d16(
                bridge_name,
                f"Bridge {bridge_name} '{rec_link_name}' must self-connect '{root_hub}' (>=2 FKs).",
            )
        )
    return diags


def _validate_pit_entry(
    pb: PitBridgeSpec,
    hubs_by_name: Mapping[str, CertifiedHubSpec],
    links_by_name: Mapping[str, CertifiedLinkSpec],
    sats_by_name: Mapping[str, CertifiedSatelliteSpec],
) -> list[VerifierDiagnostic]:
    """Validate one PIT entry in CertifiedVaultIR.pit_bridges (DV-STR-016)."""
    name, root, diags = pb.object_name, pb.root_hub, []
    if pb.recursive_hal_link is not None or pb.max_recursion_depth is not None:
        diags.append(_d16(name, f"PIT {name} cannot set recursive_hal_link."))
    if pb.root_entity_kind == "LINK":
        lnk = links_by_name.get(root)
        if lnk is None or lnk.link_kind == "TRANSACTIONAL":
            diags.append(_d16(name, f"PIT {name} invalid Link '{root}'."))
    elif root not in hubs_by_name:
        diags.append(_d16(name, f"PIT {name} unknown Hub '{root}'."))
    if not pb.target_satellites_or_links:
        return [*diags, _d16(name, f"PIT {name} needs >= 1 target Satellite.")]
    for sat_name in pb.target_satellites_or_links:
        sat = sats_by_name.get(sat_name)
        if sat is None:
            diags.append(_d16(name, f"PIT {name} unknown Sat '{sat_name}'."))
        elif sat.parent_name != root:
            diags.append(_d16(name, f"PIT {name} '{sat_name}' parent != '{root}'."))
        elif sat.sat_kind == "MAS" or bool(sat.child_dependent_keys):
            diags.append(_d16(name, f"PIT {name} cannot target MAS '{sat_name}'."))
    return diags


def validate_draft_bridge(
    bridge: DraftBridgeSpec,
    hubs_by_name: Mapping[str, DraftHubSpec],
    links_by_name: Mapping[str, DraftLinkSpec],
) -> list[VerifierDiagnostic]:
    """Validate a DraftBridgeSpec hop chain and optional recursive HAL spec."""
    b = bridge
    diags = validate_bridge_hop_chain(
        b.bridge_name, b.root_hub, b.hops, hubs_by_name, links_by_name
    )
    if b.recursive_hal_link is not None or b.max_recursion_depth is not None:
        diags.extend(
            _validate_recursive_bridge_spec(
                b.bridge_name,
                b.root_hub,
                b.recursive_hal_link,
                b.max_recursion_depth,
                hubs_by_name,
                links_by_name,
            )
        )
    return diags


def validate_pit_bridges(ir: CertifiedVaultIR) -> list[VerifierDiagnostic]:
    """Validate all PIT and BRIDGE entries in CertifiedVaultIR.pit_bridges."""
    hubs = {h.hub_name: h for h in ir.hubs}
    links = {lnk.link_name: lnk for lnk in ir.links}
    sats = {s.sat_name: s for s in ir.satellites}
    diags: list[VerifierDiagnostic] = []
    for pb in ir.pit_bridges:
        if pb.object_kind == "BRIDGE":
            diags.extend(
                validate_bridge_hop_chain(
                    pb.object_name,
                    pb.root_hub,
                    pb.hops,
                    hubs,
                    links,
                    target_satellites_or_links=pb.target_satellites_or_links,
                )
            )
            if pb.recursive_hal_link is not None or pb.max_recursion_depth is not None:
                diags.extend(
                    _validate_recursive_bridge_spec(
                        pb.object_name,
                        pb.root_hub,
                        pb.recursive_hal_link,
                        pb.max_recursion_depth,
                        hubs,
                        links,
                    )
                )
        else:
            diags.extend(_validate_pit_entry(pb, hubs, links, sats))
    return diags


def _check_hub_binding_match(
    link_name: str,
    role_name: str,
    ref_hub: CertifiedHubSpec,
    sb: SourceBindingSpec,
    target_tbl: str | None,
    diags: list[VerifierDiagnostic],
) -> None:
    if ref_hub.is_planned_concept:
        return
    hub_tbl_ids = {hsb.table_id for hsb in ref_hub.source_bindings}
    if target_tbl is not None and target_tbl not in hub_tbl_ids:
        diags.append(
            _blk(
                "DV-STR-003",
                link_name,
                f"Link {link_name} '{role_name}' target '{target_tbl}' "
                f"missing on {ref_hub.hub_name}.",
            )
        )
        return
    if not hub_tbl_ids:
        return
    hub_by_src: dict[str, list[str]] = {}
    for hsb in ref_hub.source_bindings:
        hub_by_src.setdefault(hsb.source_id, []).append(hsb.table_id)
    resolved = (
        target_tbl in hub_tbl_ids
        if target_tbl is not None
        else (
            sb.table_id in hub_tbl_ids
            or len(hub_by_src.get(sb.source_id, [])) == 1
            or len(ref_hub.source_bindings) == 1
        )
    )
    if not resolved:
        diags.append(
            _blk(
                "DV-STR-003",
                link_name,
                f"Link {link_name} '{role_name}' '{sb.table_id}' unresolved on {ref_hub.hub_name}.",
            )
        )


def _check_bkcc_col_exists(
    link_name: str,
    role_name: str,
    bkcc_col: str | None,
    key_tier: str,
    table_id: str,
    src_cols_by_tbl: Mapping[str, set[str]],
    diags: list[VerifierDiagnostic],
) -> None:
    if bkcc_col and key_tier != "TIER_1_GLOBAL_STANDARD":
        tbl_cols = src_cols_by_tbl.get(table_id)
        if tbl_cols is not None and bkcc_col not in tbl_cols:
            diags.append(
                _blk(
                    "DV-COL-012",
                    link_name,
                    f"Link {link_name} '{role_name}' bkcc '{bkcc_col}' missing from '{table_id}'.",
                )
            )


def validate_link_participant_bindings(
    ir: CertifiedVaultIR,
    profiles: Sequence[SourceProfile],
) -> list[VerifierDiagnostic]:
    """Validate Link participant target_hub_binding_table_id, participant_specs, and bkcc_col."""
    diags: list[VerifierDiagnostic] = []
    hubs_by_name = {h.hub_name: h for h in ir.hubs}
    src_cols_by_tbl = source_cols_by_table(ir, profiles)

    for lnk in ir.links:
        for sb in lnk.source_bindings:
            items: list[tuple[str, str | None, str | None, str | None, str, bool]] = [
                (
                    p.role_name,
                    p.hub_name,
                    p.target_hub_binding_table_id,
                    p.bkcc_col,
                    p.key_tier or hubs_by_name[p.hub_name].key_tier,
                    False,
                )
                for p in lnk.participants
                if p.hub_name in hubs_by_name
            ]
            if sb.hash_recipe is not None:
                items.extend(
                    (
                        ps.role_name,
                        ps.hub_name,
                        ps.target_hub_binding_table_id,
                        ps.bkcc_col,
                        ps.key_tier,
                        ps.is_degenerate,
                    )
                    for ps in sb.hash_recipe.participant_specs
                )
            for role, hname, tgt_tbl, bkcc, tier, is_deg in items:
                if not is_deg and hname and hname in hubs_by_name:
                    _check_hub_binding_match(
                        lnk.link_name, role, hubs_by_name[hname], sb, tgt_tbl, diags
                    )
                _check_bkcc_col_exists(
                    lnk.link_name, role, bkcc, tier, sb.table_id, src_cols_by_tbl, diags
                )
    return diags


def are_hubs_sal_connected(ir: CertifiedVaultIR, hub_names: Sequence[str]) -> bool:
    """Return True if all given Hubs belong to one connected component via sal_* Links."""
    non_canon = [hn for hn in hub_names if not hn.endswith("_canonical")]
    if len(non_canon) <= 1:
        return True
    sal_graph: nx.Graph = nx.Graph()
    for hn in non_canon:
        sal_graph.add_node(hn)
    for lnk in ir.links:
        if lnk.link_kind == "SAME_AS" or lnk.link_name.startswith("sal_"):
            p_hubs = [p.hub_name for p in lnk.participants if p.hub_name]
            for i in range(len(p_hubs)):
                for j in range(i + 1, len(p_hubs)):
                    sal_graph.add_edge(p_hubs[i], p_hubs[j])
    reachable = nx.node_connected_component(sal_graph, non_canon[0])
    return all(hn in reachable for hn in non_canon)


__all__ = [
    "are_hubs_sal_connected",
    "source_cols_by_table",
    "validate_bridge_hop_chain",
    "validate_draft_bridge",
    "validate_link_participant_bindings",
    "validate_pit_bridges",
    "validate_survivorship_and_z4_types",
]

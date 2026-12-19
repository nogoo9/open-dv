"""Layer-4 LOD neighborhood BFS helper for /vault/entities (D16 split from _visibility_vault)."""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence
from typing import Any

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.wire_dtos_visibility import LineageEdgeSpec, VaultEntitySummary


def build_entity_adjacency(ir_payload: Mapping[str, Any]) -> dict[str, set[str]]:
    """Build undirected entity graph across Z0-Z4 + logical ports for LOD BFS."""
    adj: dict[str, set[str]] = {}

    def _link(a: str, b: str) -> None:
        if a and b and a != b:
            adj.setdefault(a, set()).add(b)
            adj.setdefault(b, set()).add(a)

    bronze_by_src: dict[tuple[str, str], list[str]] = {}
    for b in ir_payload.get("bronze_tables") or ():
        if isinstance(b, Mapping):
            nm = str(b.get("table_name") or "")
            adj.setdefault(nm, set())
            bronze_by_src.setdefault(
                (str(b.get("source_id") or ""), str(b.get("source_table_id") or "")), []
            ).append(nm)

    stg_by_src: dict[tuple[str, str], list[str]] = {}
    for s in ir_payload.get("staging_views") or ():
        if isinstance(s, Mapping):
            nm = str(s.get("view_name") or "")
            adj.setdefault(nm, set())
            src_key = (str(s.get("source_id") or ""), str(s.get("source_table_id") or ""))
            stg_by_src.setdefault(src_key, []).append(nm)
            for b_nm in bronze_by_src.get(src_key, ()):
                _link(nm, b_nm)

    for r in ir_payload.get("reference_tables") or ():
        if isinstance(r, Mapping) and (nm := str(r.get("ref_name") or "")):
            adj.setdefault(nm, set())

    def _link_bindings(ent_name: str, raw: Mapping[str, Any]) -> None:
        for sb in raw.get("source_bindings") or ():
            if isinstance(sb, Mapping):
                key = (str(sb.get("source_id") or ""), str(sb.get("table_id") or ""))
                for stg_nm in stg_by_src.get(key, ()):
                    _link(ent_name, stg_nm)

    for h in ir_payload.get("hubs") or ():
        if isinstance(h, Mapping) and (nm := str(h.get("hub_name") or "")):
            adj.setdefault(nm, set())
            _link_bindings(nm, h)

    for lk in ir_payload.get("links") or ():
        if isinstance(lk, Mapping) and (nm := str(lk.get("link_name") or "")):
            adj.setdefault(nm, set())
            _link_bindings(nm, lk)
            for p in lk.get("participants") or ():
                if isinstance(p, Mapping):
                    _link(nm, str(p.get("hub_name") or ""))
            if dh := str(lk.get("driving_hub") or ""):
                _link(nm, dh)

    for sat in ir_payload.get("satellites") or ():
        if isinstance(sat, Mapping) and (nm := str(sat.get("sat_name") or "")):
            adj.setdefault(nm, set())
            _link(nm, str(sat.get("parent_name") or ""))
            _link(nm, str(sat.get("extends_sat_name") or ""))
            _link_bindings(nm, sat)
            src_key = (str(sat.get("source_id") or ""), str(sat.get("source_table_id") or ""))
            for stg_nm in stg_by_src.get(src_key, ()):
                _link(nm, stg_nm)

    for pb in ir_payload.get("pit_bridges") or ():
        if isinstance(pb, Mapping) and (nm := str(pb.get("object_name") or "")):
            adj.setdefault(nm, set())
            _link(nm, str(pb.get("root_hub") or ""))
            _link(nm, str(pb.get("recursive_hal_link") or ""))
            for tgt in pb.get("target_satellites_or_links") or ():
                _link(nm, str(tgt or ""))
            for hop in pb.get("hops") or ():
                if isinstance(hop, Mapping):
                    for k in ("link_name", "hub_name", "sat_name", "from_entity", "to_entity"):
                        _link(nm, str(hop.get(k) or ""))

    for bv in ir_payload.get("business_rule_sats") or ():
        if isinstance(bv, Mapping) and (nm := str(bv.get("sat_name") or "")):
            adj.setdefault(nm, set())
            _link(nm, str(bv.get("parent_name") or ""))
            for inp in bv.get("inputs") or ():
                if isinstance(inp, Mapping):
                    _link(nm, str(inp.get("entity_name") or ""))

    for m in ir_payload.get("information_marts") or ():
        if isinstance(m, Mapping) and (nm := str(m.get("view_name") or "")):
            adj.setdefault(nm, set())
            _link(nm, str(m.get("root_entity") or ""))
            for je in m.get("joined_entities") or ():
                _link(nm, str(je or ""))

    for lp in ir_payload.get("logical_ports") or ():
        if isinstance(lp, Mapping):
            _link(str(lp.get("port_view_name") or ""), str(lp.get("entity_name") or ""))

    return adj


def compute_entity_in_degrees(ir_payload: Mapping[str, Any]) -> dict[str, int]:
    """Return structural degree per entity; Hubs match selectDefaultLodCenter in-degree."""
    adj = build_entity_adjacency(ir_payload)
    hub_deg: dict[str, int] = {
        nm: 0
        for h in (ir_payload.get("hubs") or ())
        if isinstance(h, Mapping) and (nm := str(h.get("hub_name") or ""))
    }
    for lk in ir_payload.get("links") or ():
        if not isinstance(lk, Mapping):
            continue
        part_hubs: set[str] = set()
        for p in lk.get("participants") or ():
            if isinstance(p, Mapping) and (hn := str(p.get("hub_name") or "")):
                part_hubs.add(hn)
                if hn in hub_deg:
                    hub_deg[hn] += 1
        dh = str(lk.get("driving_hub") or "")
        if dh and dh not in part_hubs and dh in hub_deg:
            hub_deg[dh] += 1
    for sat in ir_payload.get("satellites") or ():
        if isinstance(sat, Mapping) and (pn := str(sat.get("parent_name") or "")) in hub_deg:
            hub_deg[pn] += 1
    for bv in ir_payload.get("business_rule_sats") or ():
        if not isinstance(bv, Mapping):
            continue
        pn = str(bv.get("parent_name") or "")
        if pn in hub_deg:
            hub_deg[pn] += 1
        for inp in bv.get("inputs") or ():
            if isinstance(inp, Mapping):
                en = str(inp.get("entity_name") or "")
                if en and en != pn and en in hub_deg:
                    hub_deg[en] += 1
    for pb in ir_payload.get("pit_bridges") or ():
        if isinstance(pb, Mapping) and (rh := str(pb.get("root_hub") or "")) in hub_deg:
            hub_deg[rh] += 1
    for m in ir_payload.get("information_marts") or ():
        if not isinstance(m, Mapping):
            continue
        re = str(m.get("root_entity") or "")
        if re in hub_deg:
            hub_deg[re] += 1
        for je in m.get("joined_entities") or ():
            jen = str(je or "")
            if jen and jen != re and jen in hub_deg:
                hub_deg[jen] += 1
    return {nm: hub_deg[nm] if nm in hub_deg else len(adj.get(nm, ())) for nm in adj}


def select_default_lod_center(entries: Sequence[VaultEntitySummary]) -> str | None:
    """Pick Hub with highest structural deg_in (lexicographic tie-break), else first entity."""
    hubs = [e for e in entries if e.dv_role == "hub"]
    if hubs:
        return min(hubs, key=lambda h: (-h.deg_in, h.entity_name)).entity_name
    return entries[0].entity_name if entries else None


def build_lod_edges(
    ir_payload: Mapping[str, Any], included_names: set[str]
) -> list[LineageEdgeSpec]:
    """Emit deduplicated structural edges connecting only entities in `included_names`."""
    edges: list[LineageEdgeSpec] = []
    seen: set[str] = set()

    def _emit(src: str, dst: str) -> None:
        if not src or not dst or src == dst:
            return
        if src not in included_names or dst not in included_names:
            return
        eid = f"{src}->{dst}"
        if eid in seen:
            return
        seen.add(eid)
        edges.append(
            LineageEdgeSpec(
                edge_id=eid,
                source_node_id=src,
                target_node_id=dst,
                match_confidence="exact_column",
            )
        )

    bronze_by_src: dict[tuple[str, str], list[str]] = {}
    for b in ir_payload.get("bronze_tables") or ():
        if isinstance(b, Mapping) and (nm := str(b.get("table_name") or "")):
            bronze_by_src.setdefault(
                (str(b.get("source_id") or ""), str(b.get("source_table_id") or "")), []
            ).append(nm)

    stg_by_src: dict[tuple[str, str], list[str]] = {}
    for s in ir_payload.get("staging_views") or ():
        if isinstance(s, Mapping) and (nm := str(s.get("view_name") or "")):
            key = (str(s.get("source_id") or ""), str(s.get("source_table_id") or ""))
            stg_by_src.setdefault(key, []).append(nm)
            for b_nm in bronze_by_src.get(key, ()):
                _emit(b_nm, nm)

    def _emit_bindings(ent_name: str, raw: Mapping[str, Any]) -> None:
        for sb in raw.get("source_bindings") or ():
            if isinstance(sb, Mapping):
                key = (str(sb.get("source_id") or ""), str(sb.get("table_id") or ""))
                for stg_nm in stg_by_src.get(key, ()):
                    _emit(stg_nm, ent_name)

    for h in ir_payload.get("hubs") or ():
        if isinstance(h, Mapping) and (nm := str(h.get("hub_name") or "")):
            _emit_bindings(nm, h)

    for lk in ir_payload.get("links") or ():
        if isinstance(lk, Mapping) and (nm := str(lk.get("link_name") or "")):
            _emit_bindings(nm, lk)
            for p in lk.get("participants") or ():
                if isinstance(p, Mapping):
                    _emit(str(p.get("hub_name") or ""), nm)
            _emit(str(lk.get("driving_hub") or ""), nm)

    for sat in ir_payload.get("satellites") or ():
        if isinstance(sat, Mapping) and (nm := str(sat.get("sat_name") or "")):
            _emit(str(sat.get("parent_name") or ""), nm)
            _emit(str(sat.get("extends_sat_name") or ""), nm)
            _emit_bindings(nm, sat)
            key = (str(sat.get("source_id") or ""), str(sat.get("source_table_id") or ""))
            for stg_nm in stg_by_src.get(key, ()):
                _emit(stg_nm, nm)

    for pb in ir_payload.get("pit_bridges") or ():
        if isinstance(pb, Mapping) and (nm := str(pb.get("object_name") or "")):
            _emit(str(pb.get("root_hub") or ""), nm)
            _emit(str(pb.get("recursive_hal_link") or ""), nm)
            for tgt in pb.get("target_satellites_or_links") or ():
                _emit(nm, str(tgt or ""))
            for hop in pb.get("hops") or ():
                if isinstance(hop, Mapping):
                    for k in ("link_name", "hub_name", "sat_name", "from_entity", "to_entity"):
                        _emit(str(hop.get(k) or ""), nm)

    for bv in ir_payload.get("business_rule_sats") or ():
        if isinstance(bv, Mapping) and (nm := str(bv.get("sat_name") or "")):
            _emit(str(bv.get("parent_name") or ""), nm)
            for inp in bv.get("inputs") or ():
                if isinstance(inp, Mapping):
                    _emit(str(inp.get("entity_name") or ""), nm)

    for m in ir_payload.get("information_marts") or ():
        if isinstance(m, Mapping) and (nm := str(m.get("view_name") or "")):
            _emit(str(m.get("root_entity") or ""), nm)
            for je in m.get("joined_entities") or ():
                _emit(str(je or ""), nm)

    for lp in ir_payload.get("logical_ports") or ():
        if isinstance(lp, Mapping):
            _emit(str(lp.get("port_view_name") or ""), str(lp.get("entity_name") or ""))

    return edges


def lod_neighborhood_hops(
    ir_payload: Mapping[str, Any], lod_center: str, lod_hops: int
) -> dict[str, int]:
    """Return {entity_name: hop_distance} within `lod_hops` BFS distance of `lod_center`."""
    if lod_hops < 1 or lod_hops > 3:
        raise OpenDVError(
            f"Invalid lod_hops={lod_hops} (expected 1..3).",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    adj = build_entity_adjacency(ir_payload)
    if lod_center not in adj:
        return {}
    dist: dict[str, int] = {lod_center: 0}
    queue: deque[str] = deque([lod_center])
    while queue:
        cur = queue.popleft()
        cur_d = dist[cur]
        if cur_d >= lod_hops:
            continue
        for nxt in sorted(adj.get(cur, ())):
            if nxt not in dist:
                dist[nxt] = cur_d + 1
                queue.append(nxt)
    return dist

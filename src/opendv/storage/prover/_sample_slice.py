"""Dependency-closed <=20-table neighborhood slicer for Sample-Row Proof.

Strictly Layer 2a: imports ONLY opendv.models and opendv.storage.sql_compiler._ddl_common.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.wire_dtos_visibility import VaultZoneId
from opendv.storage.sql_compiler._ddl_common import (
    is_pit_bridge_excluded,
    planned_exclusion_sets,
)

ZONE_ORDER: dict[VaultZoneId, int] = {"Z0": 0, "Z1": 1, "Z2": 2, "Z3": 3, "Z4": 4}


@dataclass(frozen=True, slots=True)
class SampleSliceSelection:
    """Dependency-closed <=20-table neighborhood slice and pruned neighbors."""

    included_tables: list[str]
    truncated_neighbors: list[str]
    scoped_ir: CertifiedVaultIR


def active_entities(ir: CertifiedVaultIR) -> dict[str, tuple[VaultZoneId, str, Any]]:
    """Return active (non-planned) entities keyed by logical entity name."""
    planned_hubs, excluded_links, excluded_sats = planned_exclusion_sets(ir)
    out: dict[str, tuple[VaultZoneId, str, Any]] = {}
    for b in ir.bronze_tables:
        out[b.table_name] = ("Z0", "bronze", b)
    for r in ir.reference_tables:
        out[r.ref_name] = ("Z0", "ref", r)
    for stg in ir.staging_views:
        out[stg.view_name] = ("Z1", "staging", stg)
    for h in ir.hubs:
        if h.hub_name not in planned_hubs:
            out[h.hub_name] = (h.zone_id, "hub", h)
    for lnk in ir.links:
        if lnk.link_name not in excluded_links:
            out[lnk.link_name] = (lnk.zone_id, "link", lnk)
    for sat in ir.satellites:
        if sat.sat_name not in excluded_sats:
            out[sat.sat_name] = (sat.zone_id, "sat", sat)
    for pb in ir.pit_bridges:
        if not is_pit_bridge_excluded(pb, planned_hubs, excluded_links):
            out[pb.object_name] = (pb.zone_id, "pit_bridge", pb)
    for m in ir.information_marts:
        if (
            m.root_entity not in planned_hubs
            and m.root_entity not in excluded_links
            and m.root_entity not in excluded_sats
        ):
            out[m.view_name] = (m.zone_id, "mart", m)
    return out


def _build_dependency_graphs(
    ir: CertifiedVaultIR, active: Mapping[str, tuple[VaultZoneId, str, Any]]
) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    upstream: dict[str, set[str]] = {name: set() for name in active}
    downstream: dict[str, set[str]] = {name: set() for name in active}
    bronze_tid = {
        b.source_table_id: b.table_name for b in ir.bronze_tables if b.table_name in active
    }
    stg_tid = {s.source_table_id: s.view_name for s in ir.staging_views if s.view_name in active}

    def _link(child: str, parent: str) -> None:
        if child in active and parent in active and child != parent:
            upstream[child].add(parent)
            downstream[parent].add(child)

    for stg in ir.staging_views:
        if stg.view_name in active and stg.source_table_id in bronze_tid:
            _link(stg.view_name, bronze_tid[stg.source_table_id])
    for h in ir.hubs:
        if h.hub_name in active:
            for sb in h.source_bindings:
                if sb.table_id in stg_tid:
                    _link(h.hub_name, stg_tid[sb.table_id])
                if sb.table_id in bronze_tid:
                    _link(h.hub_name, bronze_tid[sb.table_id])
    for lnk in ir.links:
        if lnk.link_name in active:
            for p in lnk.participants:
                _link(lnk.link_name, p.hub_name)
            for sb in lnk.source_bindings:
                if sb.table_id in stg_tid:
                    _link(lnk.link_name, stg_tid[sb.table_id])
    for sat in ir.satellites:
        if sat.sat_name in active:
            _link(sat.sat_name, sat.parent_name)
            if sat.source_table_id in stg_tid:
                _link(sat.sat_name, stg_tid[sat.source_table_id])
    for pb in ir.pit_bridges:
        if pb.object_name in active:
            _link(pb.object_name, pb.root_hub)
            for tgt in pb.target_satellites_or_links:
                _link(pb.object_name, tgt)
    for m in ir.information_marts:
        if m.view_name in active:
            _link(m.view_name, m.root_entity)
            for je in m.joined_entities:
                _link(m.view_name, je)
    return upstream, downstream


def _closure_for(
    entity: str, upstream: Mapping[str, set[str]], stop_set: set[str] | None = None
) -> list[str]:
    visited: list[str] = []
    seen: set[str] = set()

    def _dfs(cur: str) -> None:
        if cur in seen or (stop_set is not None and cur in stop_set):
            return
        seen.add(cur)
        for dep in sorted(upstream.get(cur, ())):
            _dfs(dep)
        visited.append(cur)

    _dfs(entity)
    return visited


def select_dependency_closed_slice(
    ir: CertifiedVaultIR,
    *,
    focus_entities: Sequence[str],
    max_tables: int = 20,
) -> SampleSliceSelection:
    """Select <= max_tables dependency-closed neighborhood pruning downstream sats/marts first."""
    active = active_entities(ir)
    if not active:
        return SampleSliceSelection(included_tables=[], truncated_neighbors=[], scoped_ir=ir)

    upstream, downstream = _build_dependency_graphs(ir, active)
    seeds = [e for e in focus_entities if e in active]
    if not seeds:
        fallback = next((e for e, (z, _, _) in sorted(active.items()) if z == "Z4"), None)
        if fallback is None:
            fallback = next(
                (e for e, (_, kind, _) in sorted(active.items()) if kind == "hub"), None
            )
        seeds = [fallback or sorted(active)[0]]

    selected: set[str] = set()
    truncated: list[str] = []

    def _try_admit(name: str) -> bool:
        if name in selected:
            return True
        needed = _closure_for(name, upstream, stop_set=selected)
        if len(selected) + len(needed) <= max_tables:
            selected.update(needed)
            return True
        return False

    for seed in seeds:
        _try_admit(seed)

    priority_order = {
        "hub": 0,
        "link": 1,
        "ref": 2,
        "staging": 3,
        "bronze": 4,
        "sat": 5,
        "pit_bridge": 6,
        "mart": 7,
    }
    neighbors: list[str] = []
    for s in list(selected):
        neighbors.extend(sorted(upstream.get(s, ())))
        neighbors.extend(sorted(downstream.get(s, ())))
    for s in list(neighbors):
        if s in active and active[s][1] in ("hub", "link"):
            neighbors.extend(sorted(downstream.get(s, ())))

    queued = set(seeds)
    dedup_neighbors = sorted(
        {n for n in neighbors if n not in selected and n in active and n not in queued},
        key=lambda n: (priority_order.get(active[n][1], 9), n),
    )
    for n in dedup_neighbors:
        if not _try_admit(n):
            truncated.append(n)

    for name in list(selected):
        if upstream.get(name, set()) - selected:
            selected.discard(name)
            if name not in truncated:
                truncated.append(name)

    ordered = sorted(selected, key=lambda n: (ZONE_ORDER[active[n][0]], n))
    scoped_ir = ir.model_copy(
        update={
            "bronze_tables": [b for b in ir.bronze_tables if b.table_name in selected],
            "reference_tables": [r for r in ir.reference_tables if r.ref_name in selected],
            "staging_views": [s for s in ir.staging_views if s.view_name in selected],
            "hubs": [h for h in ir.hubs if h.hub_name in selected],
            "links": [lk for lk in ir.links if lk.link_name in selected],
            "satellites": [sat for sat in ir.satellites if sat.sat_name in selected],
            "pit_bridges": [pb for pb in ir.pit_bridges if pb.object_name in selected],
            "information_marts": [m for m in ir.information_marts if m.view_name in selected],
        }
    )
    return SampleSliceSelection(
        included_tables=ordered,
        truncated_neighbors=sorted(set(truncated)),
        scoped_ir=scoped_ir,
    )

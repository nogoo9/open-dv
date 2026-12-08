"""Layer 4 Stage-3 Bounded 3-Hop Source -> Concept -> DV Entity Lineage Read Model."""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from typing import Any, Literal

from opendv.models.project_spi import ArtifactKind
from opendv.models.wire_dtos_vault import VaultPreviewLineage
from opendv.models.wire_dtos_visibility import (
    LineageEdgeSpec,
    LineageNodeSpec,
    LineageRowSpec,
    MatchConfidence,
    VaultLineageResp,
    VaultZoneId,
)
from opendv.project.core.service import ProjectService
from opendv.service._mcp_ports import list_all_project_artifacts
from opendv.service.workflows._visibility_freshness import (
    build_page_meta,
    load_active_ontology_raw,
    prepare_vault_read_context,
)

_SAT_ROLES: dict[str, str] = {
    "STANDARD": "sat",
    "EXT": "sat_ext",
    "AI_PROVENANCE": "sat_ai",
    "MAS": "mas",
    "ESAT": "esat",
    "PII": "sat_pii",
}


def _build_concept_indices(
    ont_raw: Mapping[str, Any] | None,
) -> tuple[dict[str, tuple[str, str]], dict[tuple[str, str], tuple[str, str]]]:
    concept_by_table: dict[str, tuple[str, str]] = {}
    concept_by_col: dict[tuple[str, str], tuple[str, str]] = {}
    for c in (ont_raw or {}).get("concepts") or ():
        if not isinstance(c, Mapping):
            continue
        curi = str(c.get("concept_uri") or "")
        cname = str(c.get("concept_name") or curi)
        for tb in c.get("table_bindings") or ():
            if isinstance(tb, Mapping):
                tid = str(tb.get("table_id") or "")
                col = str(tb.get("col_name") or "")
                if tid:
                    concept_by_table.setdefault(tid, (curi, cname))
                    if col:
                        concept_by_col[(tid, col)] = (curi, cname)
    return concept_by_table, concept_by_col


def _extract_lineage_rows(
    ir_raw: Mapping[str, Any],
    concept_by_table: Mapping[str, tuple[str, str]],
    concept_by_col: Mapping[tuple[str, str], tuple[str, str]],
) -> tuple[list[LineageRowSpec], set[tuple[str, str]]]:
    rows: list[LineageRowSpec] = []
    mapped_cols: set[tuple[str, str]] = set()
    for stg in ir_raw.get("staging_views") or ():
        if not isinstance(stg, Mapping):
            continue
        sid = str(stg.get("source_id") or "")
        tid = str(stg.get("source_table_id") or "")
        dv_ent = str(stg.get("view_name") or "")
        for dv_col, src_col in (stg.get("col_lineage_mappings") or {}).items():
            mapped_cols.add((tid, str(src_col)))
            c_info = concept_by_col.get((tid, str(src_col))) or concept_by_table.get(tid)
            conf: MatchConfidence = (
                "exact_column" if (tid, str(src_col)) in concept_by_col else "table_level_inferred"
            )
            rows.append(
                LineageRowSpec(
                    source_id=sid,
                    table_id=tid,
                    source_col=str(src_col),
                    concept_uri=c_info[0] if c_info else None,
                    concept_name=c_info[1] if c_info else None,
                    dv_entity=dv_ent,
                    dv_zone="Z1",
                    dv_col=str(dv_col),
                    match_confidence=conf,
                )
            )

    for sat in ir_raw.get("satellites") or ():
        if not isinstance(sat, Mapping):
            continue
        dv_ent = str(sat.get("sat_name") or "")
        z: VaultZoneId = sat.get("zone_id") or "Z2"
        sid = str(sat.get("source_id") or "")
        tid = str(sat.get("source_table_id") or "")
        for col in sat.get("columns") or ():
            if not isinstance(col, Mapping):
                continue
            cname = str(col.get("name") or "")
            if cname.startswith("hk_") or cname in ("load_dts", "rec_src", "hash_diff"):
                continue
            mapped_cols.add((tid, cname))
            c_info = concept_by_col.get((tid, cname)) or concept_by_table.get(tid)
            conf = "exact_column" if (tid, cname) in concept_by_col else "table_level_inferred"
            rows.append(
                LineageRowSpec(
                    source_id=sid,
                    table_id=tid,
                    source_col=cname,
                    concept_uri=c_info[0] if c_info else None,
                    concept_name=c_info[1] if c_info else None,
                    dv_entity=dv_ent,
                    dv_zone=z,
                    dv_col=cname,
                    match_confidence=conf,
                )
            )
    return rows, mapped_cols


def _emit_source_bindings(
    bindings: Any,
    dv_ent: str,
    dv_zone: VaultZoneId,
    dv_role: str | None,
    emit_fn: Any,
) -> None:
    for sb in bindings or ():
        if not isinstance(sb, Mapping):
            continue
        tid = str(sb.get("table_id") or "")
        col_map = sb.get("col_mappings") or {}
        if col_map:
            for src_col in col_map.values():
                emit_fn(tid, str(src_col), dv_ent, dv_zone, dv_role)
        else:
            emit_fn(tid, "", dv_ent, dv_zone, dv_role)


def _bfs_truncate_lineage(
    all_nodes: dict[str, LineageNodeSpec],
    all_edges: dict[str, LineageEdgeSpec],
    adj: dict[str, set[str]],
    eff_focus: str | None,
    start_nid: str,
    max_nodes: int,
) -> VaultPreviewLineage:
    total_nodes = len(all_nodes)
    cap = max(0, max_nodes)
    selected_ids: list[str] = []
    seen: set[str] = set()
    if cap > 0 and all_nodes:
        seeds: list[str] = [start_nid] if start_nid and start_nid in all_nodes else []
        seeds.extend(sorted(all_nodes, key=lambda nid: (-len(adj.get(nid, ())), nid)))
        for seed in seeds:
            if seed in seen or len(selected_ids) >= cap:
                continue
            queue: deque[str] = deque([seed])
            seen.add(seed)
            while queue and len(selected_ids) < cap:
                cur = queue.popleft()
                selected_ids.append(cur)
                for nbr in sorted(adj.get(cur, ())):
                    if nbr not in seen and (len(selected_ids) + len(queue)) < cap:
                        seen.add(nbr)
                        queue.append(nbr)
    selected_set = set(selected_ids)
    kept_nodes = [
        all_nodes[nid].model_copy(
            update={"is_focus": (nid == start_nid or all_nodes[nid].label == eff_focus)}
        )
        for nid in selected_ids
    ]
    kept_edges = [
        e
        for e in all_edges.values()
        if e.source_node_id in selected_set and e.target_node_id in selected_set
    ]
    return VaultPreviewLineage(
        nodes=kept_nodes,
        edges=kept_edges,
        focus_entity=eff_focus,
        truncated=len(selected_ids) < total_nodes,
        total_nodes=total_nodes,
    )


def project_lineage_from_ir_dict(
    ir_payload: Mapping[str, Any],
    *,
    ont_raw: Mapping[str, Any] | None = None,
    focus_entity: str | None = None,
    max_nodes: int = 60,
) -> VaultPreviewLineage:
    """Project a BFS-bounded <=60-node 3-hop + structural Hub/Link/Sat slice from raw IR dict."""
    concept_by_table, concept_by_col = _build_concept_indices(ont_raw)
    all_nodes: dict[str, LineageNodeSpec] = {}
    all_edges: dict[str, LineageEdgeSpec] = {}

    def _reg_node(nid: str, label: str, layer: Any, role: str | None = None) -> None:
        if nid not in all_nodes:
            all_nodes[nid] = LineageNodeSpec(
                node_id=nid, label=label, layer=layer, dv_role=role, is_focus=False
            )

    def _reg_edge(src_id: str, dst_id: str, conf: MatchConfidence) -> None:
        eid = f"{src_id}->{dst_id}"
        if src_id in all_nodes and dst_id in all_nodes and eid not in all_edges:
            all_edges[eid] = LineageEdgeSpec(
                edge_id=eid, source_node_id=src_id, target_node_id=dst_id, match_confidence=conf
            )

    def _emit_3hop(
        tid: str, src_col: str, dv_ent: str, dv_zone: VaultZoneId, dv_role: str | None
    ) -> None:
        if not tid or not dv_ent:
            return
        s_node, d_node = f"src:{tid}", f"dv:{dv_ent}"
        _reg_node(s_node, tid.split(":")[-1] or tid, "source")
        _reg_node(d_node, dv_ent, dv_zone, dv_role)
        c_info = (
            (concept_by_col.get((tid, src_col)) if src_col else None)
            or concept_by_table.get(tid)
        )
        conf: MatchConfidence = (
            "exact_column"
            if src_col and (tid, src_col) in concept_by_col
            else "table_level_inferred"
        )
        if c_info and (c_info[0] or c_info[1]):
            c_node = f"c:{c_info[0] or c_info[1]}"
            _reg_node(c_node, c_info[1], "concept")
            _reg_edge(s_node, c_node, conf)
            _reg_edge(c_node, d_node, conf)
        else:
            _reg_edge(s_node, d_node, conf)

    for stg in ir_payload.get("staging_views") or ():
        if isinstance(stg, Mapping) and stg.get("view_name"):
            _reg_node(f"dv:{stg['view_name']}", str(stg["view_name"]), "Z1", "staging")
    for h in ir_payload.get("hubs") or ():
        if isinstance(h, Mapping) and h.get("hub_name"):
            name = str(h["hub_name"])
            zone: VaultZoneId = h.get("zone_id") or "Z2"
            _reg_node(f"dv:{name}", name, zone, "hub")
            _emit_source_bindings(h.get("source_bindings"), name, zone, "hub", _emit_3hop)
            for bk in h.get("business_keys") or ():
                if isinstance(bk, Mapping):
                    _emit_3hop(
                        str(bk.get("table_id") or ""),
                        str(bk.get("col_name") or ""),
                        name,
                        zone,
                        "hub",
                    )
    for lk in ir_payload.get("links") or ():
        if isinstance(lk, Mapping) and lk.get("link_name"):
            name = str(lk["link_name"])
            kind = str(lk.get("link_kind") or "STANDARD")
            role = "sal" if kind == "SAME_AS" else ("t_link" if kind == "TRANSACTIONAL" else "link")
            zone = lk.get("zone_id") or "Z2"
            _reg_node(f"dv:{name}", name, zone, role)
            for part in lk.get("participants") or ():
                if isinstance(part, Mapping) and part.get("hub_name"):
                    _reg_edge(f"dv:{part['hub_name']}", f"dv:{name}", "exact_column")
            _emit_source_bindings(lk.get("source_bindings"), name, zone, role, _emit_3hop)
    for sat in ir_payload.get("satellites") or ():
        if isinstance(sat, Mapping) and sat.get("sat_name"):
            name = str(sat["sat_name"])
            role = _SAT_ROLES.get(str(sat.get("sat_kind") or "STANDARD"), "sat")
            zone = sat.get("zone_id") or "Z2"
            _reg_node(f"dv:{name}", name, zone, role)
            if sat.get("parent_name"):
                _reg_edge(f"dv:{sat['parent_name']}", f"dv:{name}", "exact_column")
            _emit_source_bindings(sat.get("source_bindings"), name, zone, role, _emit_3hop)
    for pb in ir_payload.get("pit_bridges") or ():
        if isinstance(pb, Mapping) and pb.get("object_name"):
            name = str(pb["object_name"])
            role = "bridge" if str(pb.get("object_kind") or "PIT") == "BRIDGE" else "pit"
            _reg_node(f"dv:{name}", name, "Z3", role)
            if pb.get("root_hub"):
                _reg_edge(f"dv:{pb['root_hub']}", f"dv:{name}", "exact_column")
            for tgt in pb.get("target_satellites_or_links") or ():
                if tgt:
                    _reg_edge(f"dv:{name}", f"dv:{tgt}", "exact_column")
    for m in ir_payload.get("information_marts") or ():
        if isinstance(m, Mapping) and m.get("view_name"):
            name = str(m["view_name"])
            _reg_node(f"dv:{name}", name, m.get("zone_id") or "Z4", "mart_view")
            if m.get("root_entity"):
                _reg_edge(f"dv:{m['root_entity']}", f"dv:{name}", "exact_column")
            for je in m.get("joined_entities") or ():
                if je:
                    _reg_edge(f"dv:{je}", f"dv:{name}", "exact_column")

    rows, _ = _extract_lineage_rows(ir_payload, concept_by_table, concept_by_col)
    for r in rows:
        if r.dv_entity:
            d_nid = f"dv:{r.dv_entity}"
            d_role = all_nodes[d_nid].dv_role if d_nid in all_nodes else None
            _emit_3hop(r.table_id, r.source_col, r.dv_entity, r.dv_zone or "Z2", d_role)

    adj: dict[str, set[str]] = {nid: set() for nid in all_nodes}
    for edge in all_edges.values():
        adj[edge.source_node_id].add(edge.target_node_id)
        adj[edge.target_node_id].add(edge.source_node_id)

    hub_names = sorted(
        str(h.get("hub_name") or "")
        for h in (ir_payload.get("hubs") or ())
        if isinstance(h, Mapping) and str(h.get("hub_name") or "")
    )
    if focus_entity:
        eff_focus: str | None = focus_entity
    elif hub_names:
        eff_focus = min(hub_names, key=lambda name: (-len(adj.get(f"dv:{name}", ())), name))
    elif all_nodes:
        eff_focus = all_nodes[min(all_nodes, key=lambda nid: (-len(adj.get(nid, ())), nid))].label
    else:
        eff_focus = None

    start_nid = ""
    if eff_focus:
        if eff_focus in all_nodes:
            start_nid = eff_focus
        elif f"dv:{eff_focus}" in all_nodes:
            start_nid = f"dv:{eff_focus}"
        else:
            start_nid = next((nid for nid, n in all_nodes.items() if n.label == eff_focus), "")

    return _bfs_truncate_lineage(all_nodes, all_edges, adj, eff_focus, start_nid, max_nodes)


def get_vault_lineage(
    project_service: ProjectService,
    project_id: str,
    *,
    focus_entity: str | None = None,
    q: str | None = None,
    zone: str | None = None,
    cluster: str | None = None,
    limit: int = 50,
    offset: int = 0,
    wave_id: str | None = None,
) -> VaultLineageResp:
    """Project bounded <=60-node 3-hop Source/Doc -> Concept -> DV Entity lineage."""
    clean_pid, eff_limit, eff_offset, _, ir_env, freshness = prepare_vault_read_context(
        project_service, project_id, wave_id=wave_id, limit=limit, offset=offset
    )
    assert isinstance(ir_env.payload, dict)
    ir_raw = ir_env.payload
    _, ont_raw = load_active_ontology_raw(project_service, clean_pid)

    marts = sorted(
        str(m.get("view_name") or "")
        for m in (ir_raw.get("information_marts") or ())
        if isinstance(m, Mapping)
    )
    hubs = sorted(
        str(h.get("hub_name") or "") for h in (ir_raw.get("hubs") or ()) if isinstance(h, Mapping)
    )
    default_mart = next((m for m in marts if m.startswith("vw_")), marts[0] if marts else None)
    eff_focus = focus_entity or default_mart or (hubs[0] if hubs else None)

    concept_by_table, concept_by_col = _build_concept_indices(ont_raw)

    nodes_map: dict[str, LineageNodeSpec] = {}
    edges_map: dict[str, LineageEdgeSpec] = {}

    def _add_node(nid: str, label: str, layer: Any, role: str | None = None) -> None:
        if nid not in nodes_map and len(nodes_map) < 60:
            nodes_map[nid] = LineageNodeSpec(
                node_id=nid,
                label=label,
                layer=layer,
                dv_role=role,
                is_focus=(label == eff_focus),
            )

    def _add_edge(
        src_id: str, dst_id: str, conf: Literal["exact_column", "table_level_inferred"]
    ) -> None:
        eid = f"{src_id}->{dst_id}"
        if src_id in nodes_map and dst_id in nodes_map and eid not in edges_map:
            edges_map[eid] = LineageEdgeSpec(
                edge_id=eid, source_node_id=src_id, target_node_id=dst_id, match_confidence=conf
            )

    rows, mapped_cols = _extract_lineage_rows(ir_raw, concept_by_table, concept_by_col)

    q_clean = (q or "").strip().lower()
    filtered_rows = [
        r
        for r in rows
        if (not zone or r.dv_zone == zone.upper())
        and (not cluster or cluster.lower() in (r.table_id + (r.concept_name or "")).lower())
        and (
            not q_clean
            or q_clean in r.table_id.lower()
            or q_clean in r.source_col.lower()
            or q_clean in (r.concept_name or "").lower()
            or q_clean in (r.dv_entity or "").lower()
        )
    ]

    for r in filtered_rows[:25]:
        s_node = f"src:{r.table_id}"
        _add_node(s_node, r.table_id.split(":")[-1], "source")
        if r.concept_name:
            c_node = f"c:{r.concept_uri}"
            _add_node(c_node, r.concept_name, "concept")
            _add_edge(s_node, c_node, r.match_confidence)
        else:
            c_node = s_node
        if r.dv_entity:
            d_node = f"dv:{r.dv_entity}"
            _add_node(d_node, r.dv_entity, r.dv_zone or "Z2")
            _add_edge(c_node, d_node, r.match_confidence)

    if eff_focus:
        _add_node(f"dv:{eff_focus}", eff_focus, "Z4" if eff_focus.startswith("vw_") else "Z2")

    omitted_all = [
        f"{t.get('table_id')}.{t.get('col_name')}"
        for t in (ir_raw.get("column_triage") or ())
        if isinstance(t, Mapping) and str(t.get("disposition") or "") == "OMITTED_INTENTIONALLY"
    ]
    omitted_set = {
        (str(t.get("table_id") or ""), str(t.get("col_name") or ""))
        for t in (ir_raw.get("column_triage") or ())
        if isinstance(t, Mapping) and str(t.get("disposition") or "") == "OMITTED_INTENTIONALLY"
    }
    unmapped_all: list[str] = []
    for p_env in list_all_project_artifacts(
        project_service,
        clean_pid,
        kind=ArtifactKind.SOURCE_PROFILE,
        is_active_only=True,
        include_payload=True,
    ):
        if not isinstance(p_env.payload, dict):
            continue
        for tbl in p_env.payload.get("tables") or ():
            if not isinstance(tbl, Mapping):
                continue
            tid = str(tbl.get("table_id") or "")
            for c in tbl.get("columns") or ():
                if not isinstance(c, Mapping):
                    continue
                cn = str(c.get("col_name") or "")
                if (
                    (tid, cn) not in mapped_cols
                    and (tid, cn) not in omitted_set
                    and (tid, cn) not in concept_by_col
                ):
                    unmapped_all.append(f"{tid}.{cn}")

    planned = [
        str(h.get("hub_name") or "")
        for h in (ir_raw.get("hubs") or ())
        if isinstance(h, Mapping) and h.get("is_planned_concept")
    ]
    page_meta, sliced_rows = build_page_meta(filtered_rows, limit=eff_limit, offset=eff_offset)
    return VaultLineageResp(
        freshness=freshness,
        page=page_meta,
        focus_entity=eff_focus,
        nodes=list(nodes_map.values()),
        edges=list(edges_map.values()),
        rows=sliced_rows,
        unmapped_count=len(unmapped_all),
        omitted_count=len(omitted_all),
        unmapped_columns=unmapped_all[:200],
        omitted_columns=omitted_all[:200],
        planned_concepts=planned,
    )

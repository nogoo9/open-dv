"""Layer 4 Stage-3 Bounded 3-Hop Source -> Concept -> DV Entity Lineage Read Model."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from opendv.models.project_spi import ArtifactKind
from opendv.models.wire_dtos_visibility import (
    LineageEdgeSpec,
    LineageNodeSpec,
    LineageRowSpec,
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

    rows: list[LineageRowSpec] = []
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
            conf: Literal["exact_column", "table_level_inferred"] = (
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

"""Layer 4 Stage-3 Vault Entities, Scoped DDL/DML Detail & 3-Hop Lineage Read Models."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, get_args

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.project import DbtSqlDialect
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.vault_signals import DvEntityRole, resolve_dv_entity_role
from opendv.models.wire_dtos_visibility import (
    EntityColumnSpec,
    VaultEntitiesPageResp,
    VaultEntityDetailResp,
    VaultEntitySummary,
)
from opendv.project.core.service import ProjectService
from opendv.service._guided_errors import safe_entity_label
from opendv.service.guided_translator import GuidedUxTranslator
from opendv.service.workflows._vault_revisions import resolve_evolution_lock_for_wave
from opendv.service.workflows._visibility_freshness import (
    build_page_meta,
    prepare_vault_read_context,
)
from opendv.service.workflows._visibility_vault_lod import (
    build_lod_edges,
    compute_entity_in_degrees,
    lod_neighborhood_hops,
    select_default_lod_center,
)
from opendv.storage.dialects import lower_logical_type
from opendv.storage.sql_compiler.entity_ddl import compile_entity_scoped_sql

_VALID_DIALECTS: frozenset[str] = frozenset(get_args(DbtSqlDialect))


def _mounted_info_by_entity(ir_payload: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Index mounted_contracts by entity_name and exported port_view_name."""
    info: dict[str, dict[str, Any]] = {}
    for mc in ir_payload.get("mounted_contracts") or ():
        if not isinstance(mc, Mapping):
            continue
        ent = str(mc.get("entity_name") or "")
        meta = {
            "mount_role": mc.get("mount_role"),
            "upstream_project_id": mc.get("upstream_project_id"),
            "upstream_wave_number": mc.get("upstream_wave_number"),
        }
        if ent:
            info[ent] = meta
        for lp in mc.get("logical_ports") or ():
            if isinstance(lp, Mapping) and lp.get("port_view_name"):
                info[str(lp["port_view_name"])] = meta
    return info


def _ir_dict_summaries(
    ir_payload: Mapping[str, Any],
    wave_number: int,
    deg_map: Mapping[str, int] | None = None,
) -> list[VaultEntitySummary]:
    """Build lightweight VaultEntitySummary rows from raw IR dict (zero full-IR validation)."""
    out: list[VaultEntitySummary] = []
    degs = deg_map or {}
    mounted_map = _mounted_info_by_entity(ir_payload)
    planned_hubs = {
        str(h.get("hub_name") or "")
        for h in (ir_payload.get("hubs") or ())
        if isinstance(h, Mapping) and h.get("is_planned_concept")
    }
    w_tag = f"W{wave_number:03d}"

    for b in ir_payload.get("bronze_tables") or ():
        if not isinstance(b, Mapping):
            continue
        name = str(b.get("table_name") or "")
        cols = b.get("columns") or []
        out.append(
            VaultEntitySummary(
                entity_name=name,
                zone="Z0",
                dv_role="bronze",
                col_count=len(cols),
                deg_in=degs.get(name, 0),
                is_pii=any(isinstance(c, Mapping) and c.get("is_pii") for c in cols),
                wave_tag=w_tag,
                plain_summary=f"Raw landed snapshot for {safe_entity_label(name)}.",
            )
        )
    for r in ir_payload.get("reference_tables") or ():
        if not isinstance(r, Mapping):
            continue
        name = str(r.get("ref_name") or "")
        out.append(
            VaultEntitySummary(
                entity_name=name,
                zone="Z0",
                dv_role="ref",
                col_count=2,
                deg_in=degs.get(name, 0),
                is_pii=False,
                wave_tag=w_tag,
                plain_summary=f"Reference lookup codes for {safe_entity_label(name)}.",
            )
        )
    for s in ir_payload.get("staging_views") or ():
        if not isinstance(s, Mapping):
            continue
        name = str(s.get("view_name") or "")
        proj = s.get("projected_fields") or []
        out.append(
            VaultEntitySummary(
                entity_name=name,
                zone="Z1",
                dv_role="staging",
                col_count=len(proj) + len(s.get("hash_recipes") or []),
                deg_in=degs.get(name, 0),
                is_pii=any(isinstance(c, Mapping) and c.get("is_pii") for c in proj),
                wave_tag=w_tag,
                plain_summary=(
                    f"Staging hash & column preparation view for {safe_entity_label(name)}."
                ),
            )
        )
    for h in ir_payload.get("hubs") or ():
        if not isinstance(h, Mapping):
            continue
        name = str(h.get("hub_name") or "")
        cols = h.get("columns") or []
        is_planned = bool(h.get("is_planned_concept"))
        m_meta = mounted_map.get(name)
        out.append(
            VaultEntitySummary(
                entity_name=name,
                zone="Z2",
                dv_role="hub",
                col_count=len(cols),
                deg_in=degs.get(name, 0),
                is_pii=any(isinstance(c, Mapping) and c.get("is_pii") for c in cols),
                is_planned_concept=is_planned,
                wave_tag=w_tag,
                plain_summary=f"Core business key anchor for {safe_entity_label(name)}.",
                mount_role=m_meta.get("mount_role") if m_meta else None,
                upstream_project_id=m_meta.get("upstream_project_id") if m_meta else None,
                upstream_wave_number=m_meta.get("upstream_wave_number") if m_meta else None,
            )
        )
    for lk in ir_payload.get("links") or ():
        if not isinstance(lk, Mapping):
            continue
        name = str(lk.get("link_name") or "")
        cols = lk.get("columns") or []
        parts = lk.get("participants") or []
        is_planned = any(
            isinstance(p, Mapping) and str(p.get("hub_name") or "") in planned_hubs for p in parts
        )
        role: DvEntityRole = resolve_dv_entity_role(lk)
        out.append(
            VaultEntitySummary(
                entity_name=name,
                zone=lk.get("zone_id") or "Z2",
                dv_role=role,
                col_count=len(cols),
                deg_in=degs.get(name, 0),
                is_pii=any(isinstance(c, Mapping) and c.get("is_pii") for c in cols),
                is_planned_concept=is_planned,
                wave_tag=w_tag,
                plain_summary=f"Relationship association table {safe_entity_label(name)}.",
            )
        )
    for sat in ir_payload.get("satellites") or ():
        if not isinstance(sat, Mapping):
            continue
        name = str(sat.get("sat_name") or "")
        cols = sat.get("columns") or []
        parent = str(sat.get("parent_name") or "")
        role = resolve_dv_entity_role(sat)
        is_planned = parent in planned_hubs
        out.append(
            VaultEntitySummary(
                entity_name=name,
                zone=sat.get("zone_id") or "Z2",
                dv_role=role,
                parent_or_hub=parent or None,
                col_count=len(cols),
                deg_in=degs.get(name, 0),
                is_pii=(role == "sat_pii")
                or any(isinstance(c, Mapping) and c.get("is_pii") for c in cols),
                is_planned_concept=is_planned,
                wave_tag=w_tag,
                plain_summary=(
                    f"Historical attribute satellite attached to {safe_entity_label(parent)}."
                ),
            )
        )
    for bv in ir_payload.get("business_rule_sats") or ():
        if not isinstance(bv, Mapping):
            continue
        name = str(bv.get("sat_name") or "")
        cols = bv.get("columns") or bv.get("computed_fields") or []
        parent = str(bv.get("parent_name") or "")
        out.append(
            VaultEntitySummary(
                entity_name=name,
                zone="Z3",
                dv_role=resolve_dv_entity_role(bv),
                parent_or_hub=parent or None,
                col_count=len(cols),
                deg_in=degs.get(name, 0),
                is_pii=any(isinstance(c, Mapping) and c.get("is_pii") for c in cols),
                is_planned_concept=(parent in planned_hubs),
                wave_tag=w_tag,
                plain_summary=(
                    f"Business-rule derived satellite attached to {safe_entity_label(parent)}."
                ),
            )
        )
    for pb in ir_payload.get("pit_bridges") or ():
        if not isinstance(pb, Mapping):
            continue
        name = str(pb.get("object_name") or "")
        root = str(pb.get("root_hub") or "")
        out.append(
            VaultEntitySummary(
                entity_name=name,
                zone="Z3",
                dv_role=resolve_dv_entity_role(pb),
                parent_or_hub=root or None,
                col_count=len(pb.get("grain_cols") or []) + len(pb.get("traversed_hk_cols") or []),
                deg_in=degs.get(name, 0),
                is_pii=False,
                is_planned_concept=(root in planned_hubs),
                wave_tag=w_tag,
                plain_summary=f"Query-acceleration helper for {safe_entity_label(root)}.",
            )
        )
    for m in ir_payload.get("information_marts") or ():
        if not isinstance(m, Mapping):
            continue
        name = str(m.get("view_name") or "")
        cols = m.get("columns") or []
        root = str(m.get("root_entity") or "")
        out.append(
            VaultEntitySummary(
                entity_name=name,
                zone=m.get("zone_id") or "Z4",
                dv_role="mart_view",
                parent_or_hub=root or None,
                col_count=len(cols),
                deg_in=degs.get(name, 0),
                is_pii=any(isinstance(c, Mapping) and c.get("is_pii") for c in cols),
                is_planned_concept=(root in planned_hubs),
                wave_tag=w_tag,
                plain_summary=f"Analytics-ready consumption view over {safe_entity_label(root)}.",
            )
        )
    return out


def list_vault_entities(
    project_service: ProjectService,
    project_id: str,
    *,
    wave_id: str | None = None,
    zone: str | None = None,
    role: str | None = None,
    cluster: str | None = None,
    q: str | None = None,
    wave_only: bool = False,
    lod_center: str | None = None,
    lod_hops: int = 1,
    limit: int = 50,
    offset: int = 0,
) -> VaultEntitiesPageResp:
    """List paginated Data Vault Z0-Z4 entities from raw committed IR payload."""
    _, eff_limit, eff_offset, _, ir_env, freshness = prepare_vault_read_context(
        project_service, project_id, wave_id=wave_id, limit=limit, offset=offset
    )
    assert isinstance(ir_env.payload, dict)
    center_clean = (lod_center or "").strip()
    hop_dist = (
        lod_neighborhood_hops(ir_env.payload, center_clean, lod_hops)
        if center_clean
        else None
    )
    wave_num = int(ir_env.payload.get("wave_number") or 1)
    deg_map = compute_entity_in_degrees(ir_env.payload)
    entries = _ir_dict_summaries(ir_env.payload, wave_num, deg_map=deg_map)
    default_center = select_default_lod_center(entries)

    delta_added: set[str] = set()
    delta_raw = ir_env.payload.get("wave_delta")
    if isinstance(delta_raw, Mapping):
        for k in ("added_hubs", "added_links", "added_satellites", "added_marts"):
            delta_added.update(str(x) for x in (delta_raw.get(k) or ()))

    facets: dict[str, dict[str, int]] = {"zone": {}, "dv_role": {}}
    q_clean = (q or "").strip().lower()
    c_clean = (cluster or "").strip().lower()
    filtered: list[VaultEntitySummary] = []
    for item in entries:
        facets["zone"][item.zone] = facets["zone"].get(item.zone, 0) + 1
        facets["dv_role"][item.dv_role] = facets["dv_role"].get(item.dv_role, 0) + 1
        if hop_dist is not None and item.entity_name not in hop_dist:
            continue
        if zone and item.zone != zone.upper():
            continue
        if role and item.dv_role != role.lower():
            continue
        if wave_only and delta_added and item.entity_name not in delta_added:
            continue
        if (
            c_clean
            and c_clean not in item.entity_name.lower()
            and c_clean not in (item.parent_or_hub or "").lower()
        ):
            continue
        if (
            q_clean
            and q_clean not in item.entity_name.lower()
            and q_clean not in (item.parent_or_hub or "").lower()
            and q_clean not in item.plain_summary.lower()
        ):
            continue
        filtered.append(item)

    if hop_dist is not None:
        filtered.sort(key=lambda item: (hop_dist[item.entity_name], item.entity_name))

    page_meta, sliced = build_page_meta(filtered, limit=eff_limit, offset=eff_offset, facets=facets)
    lod_edges = (
        build_lod_edges(ir_env.payload, {item.entity_name for item in sliced})
        if center_clean and len(sliced) <= 150
        else []
    )
    return VaultEntitiesPageResp(
        freshness=freshness,
        page=page_meta,
        items=sliced,
        default_lod_center=default_center,
        lod_edges=lod_edges,
    )


def _entity_ir_details(
    ir: CertifiedVaultIR, entity_name: str, dialect: DbtSqlDialect
) -> tuple[list[EntityColumnSpec], list[str], dict[str, Any]]:
    tid = (
        "sqlserver_fabric"
        if dialect == "tsql"
        else ("duckdb_local" if dialect == "duckdb" else dialect)
    )
    cols: list[EntityColumnSpec] = []
    neighbors: set[str] = set()
    raw_obj: dict[str, Any] = {}

    def _cols_from_ir_fields(fields: list[Any], default_role: str) -> list[EntityColumnSpec]:
        return [
            EntityColumnSpec(
                col_name=f.name,
                sql_type=lower_logical_type(f.logical_type, tid),
                role="hash_key"
                if f.name.startswith("hk_")
                else (
                    "system"
                    if f.name in ("load_dts", "rec_src", "bkcc", "hash_diff")
                    else default_role
                ),
                nullable=f.nullable,
                is_pii=f.is_pii,
            )
            for f in fields
        ]

    for b in ir.bronze_tables:
        if b.table_name == entity_name:
            return _cols_from_ir_fields(b.columns, "source"), [], b.model_dump(mode="json")
    for r in ir.reference_tables:
        if r.ref_name == entity_name:
            cols = [
                EntityColumnSpec(
                    col_name=r.code_col, sql_type="VARCHAR", role="code", nullable=False
                ),
                EntityColumnSpec(
                    col_name=r.label_col, sql_type="VARCHAR", role="label", nullable=False
                ),
            ]
            return cols, [], r.model_dump(mode="json")
    for s in ir.staging_views:
        if s.view_name == entity_name:
            cols = _cols_from_ir_fields(s.projected_fields, "projected")
            for hr in s.hash_recipes:
                cols.append(
                    EntityColumnSpec(
                        col_name=hr.target_col,
                        sql_type="CHAR(64)",
                        role="hash_recipe",
                        nullable=False,
                    )
                )
            b_match = next(
                (b.table_name for b in ir.bronze_tables if b.source_table_id == s.source_table_id),
                None,
            )
            if b_match:
                neighbors.add(b_match)
            return cols, sorted(neighbors), s.model_dump(mode="json")
    for h in ir.hubs:
        if h.hub_name == entity_name:
            for sat in ir.satellites:
                if sat.parent_name == entity_name:
                    neighbors.add(sat.sat_name)
            for lk in ir.links:
                if any(p.hub_name == entity_name for p in lk.participants):
                    neighbors.add(lk.link_name)
            return (
                _cols_from_ir_fields(h.columns, "business_key"),
                sorted(neighbors),
                h.model_dump(mode="json"),
            )
    for lk in ir.links:
        if lk.link_name == entity_name:
            for p in lk.participants:
                neighbors.add(p.hub_name)
            for sat in ir.satellites:
                if sat.parent_name == entity_name:
                    neighbors.add(sat.sat_name)
            return (
                _cols_from_ir_fields(lk.columns, "foreign_key"),
                sorted(neighbors),
                lk.model_dump(mode="json"),
            )
    for sat in ir.satellites:
        if sat.sat_name == entity_name:
            neighbors.add(sat.parent_name)
            return (
                _cols_from_ir_fields(sat.columns, "attribute"),
                sorted(neighbors),
                sat.model_dump(mode="json"),
            )
    for pb in ir.pit_bridges:
        if pb.object_name == entity_name:
            neighbors.add(pb.root_hub)
            neighbors.update(pb.target_satellites_or_links)
            cols = [
                EntityColumnSpec(col_name=g, sql_type="VARCHAR", role="grain")
                for g in pb.grain_cols
            ]
            return cols, sorted(neighbors), pb.model_dump(mode="json")
    for bv in ir.business_rule_sats:
        if bv.sat_name == entity_name:
            neighbors.add(bv.parent_name)
            neighbors.update(inp.entity_name for inp in bv.inputs)
            return (
                _cols_from_ir_fields(bv.columns, "computed"),
                sorted(neighbors),
                bv.model_dump(mode="json"),
            )
    for m in ir.information_marts:
        if m.view_name == entity_name:
            neighbors.add(m.root_entity)
            neighbors.update(m.joined_entities)
            return (
                _cols_from_ir_fields(m.columns, "mart_projection"),
                sorted(neighbors),
                m.model_dump(mode="json"),
            )
    return cols, [], raw_obj


def get_vault_entity_detail(
    project_service: ProjectService,
    project_id: str,
    entity_name: str,
    *,
    dialect: str = "duckdb",
    wave_id: str | None = None,
) -> VaultEntityDetailResp:
    """Return scoped plain-English explainer, columns, neighbors, DDL, DML, and IR."""
    if dialect not in _VALID_DIALECTS:
        raise OpenDVError(
            f"Unsupported dialect '{dialect}'; expected one of {sorted(_VALID_DIALECTS)}.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    typed_dialect: DbtSqlDialect = dialect  # type: ignore[assignment]
    clean_pid, _, _, target_wave, ir_env, freshness = prepare_vault_read_context(
        project_service, project_id, wave_id=wave_id
    )
    ir = CertifiedVaultIR.model_validate(ir_env.payload)
    eff_wave_id = target_wave.wave_id if target_wave else wave_id
    assert isinstance(ir_env.payload, dict)
    summaries = _ir_dict_summaries(ir_env.payload, ir.wave_number)
    summary = next((s for s in summaries if s.entity_name == entity_name), None)
    if summary is None:
        raise OpenDVError(
            f"Vault entity '{entity_name}' not found in CertifiedVaultIR.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    locks = resolve_evolution_lock_for_wave(project_service, clean_pid, eff_wave_id, None)
    scoped_sql = compile_entity_scoped_sql(ir, entity_name, dialect=typed_dialect, locks=locks)
    why_txt, hint_sql = GuidedUxTranslator().explain_entity_why_and_query_hint(ir, entity_name)
    cols, neighbors, scoped_ir_json = _entity_ir_details(ir, entity_name, typed_dialect)
    return VaultEntityDetailResp(
        freshness=freshness,
        summary=summary,
        why_plain_english=why_txt,
        query_hint_sql=hint_sql,
        columns=cols,
        neighbor_entities=neighbors,
        dialect=typed_dialect,
        scoped_ddl=scoped_sql.scoped_ddl,
        scoped_dml=scoped_sql.scoped_dml,
        scoped_ir_json=scoped_ir_json,
    )

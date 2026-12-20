"""Zone Z0 and Z2/Z3 Hub, Link, and Seed DML builders + full DML orchestration.

Strictly Layer 2a: imports only opendv.models, dialects, _ddl_common, _dml_common, _sat_dml.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from opendv.models.business_vault import BusinessRuleSatSpec
from opendv.models.conformance import EnterpriseCrosswalkContractSpec
from opendv.models.vault_ir import hub_canonical_bk_cols
from opendv.models.vault_ir_certified import (
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedVaultIR,
    StagingViewSpec,
)
from opendv.storage.dialects import SqlDialectProfile
from opendv.storage.sql_compiler._business_sat_compiler import build_business_sat_dml
from opendv.storage.sql_compiler._ddl_common import (
    is_pit_bridge_excluded,
    planned_exclusion_sets,
    qualify_name,
    quote_ident,
)
from opendv.storage.sql_compiler._dml_common import (
    build_hub_seed_dml,
    build_link_seed_dml,
    build_ref_seed_dml,
    build_sat_ghost_dml,
    idempotent_insert_from_select,
)
from opendv.storage.sql_compiler._federation_compiler import (
    qualify_with_schema,
    resolve_federation_context,
)
from opendv.storage.sql_compiler._federation_dml import build_crosswalk_sal_dml
from opendv.storage.sql_compiler._sat_dml import build_sat_load_dml
from opendv.storage.sql_compiler._scalar_exprs import (
    TSQL_COLLATION,
    format_scalar_sql,
    predicate_to_sqlglot,
)
from opendv.storage.sql_compiler._z3_z4_dml import build_pit_bridge_dml
from opendv.storage.sql_compiler.ddl_builders import excluded_business_sat_names
from opendv.storage.sql_compiler.dialect_hashing import zero_key_hex_sql


def build_hub_source_selects(
    hub: CertifiedHubSpec,
    ir: CertifiedVaultIR,
    profile: SqlDialectProfile,
    source_ref_fn: Callable[[StagingViewSpec], str],
) -> tuple[list[str], str, list[str]]:
    """Build `(cols, hk_col, select_sqls)` across all matching Hub source_bindings."""
    dialect = profile.sqlglot_dialect or "duckdb"
    hk_col = hub.columns[0].name
    q_hk = quote_ident(hk_col, dialect)
    canon_bks = set(hub_canonical_bk_cols(hub))
    sys_cols = {hk_col, "bkcc", "load_dts", "rec_src"}
    cols = [
        c.name
        for c in hub.columns
        if (not canon_bks) or c.name in sys_cols or c.name in canon_bks
    ]
    bk_by_tbl_canon = {
        (bk.table_id, bk.canonical_col_name or bk.col_name): bk.col_name
        for bk in hub.business_keys
    }
    stg_by_tbl = {s.source_table_id: s for s in ir.staging_views}
    hub_col_map = {c.name: c for c in hub.columns}
    zero_00 = zero_key_hex_sql(dialect, is_error=False)
    zero_ff = zero_key_hex_sql(dialect, is_error=True)

    selects: list[str] = []
    for sb in hub.source_bindings:
        stg = stg_by_tbl.get(sb.table_id)
        if stg is None:
            continue
        stg_ref = source_ref_fn(stg)
        stg_proj = (
            {f.name for f in stg.projected_fields}
            | set(stg.col_lineage_mappings.keys())
            | {r.target_col for r in stg.hash_recipes}
        )
        eff_tier = sb.key_tier or hub.key_tier
        recipe = sb.hash_recipe or hub.hash_recipe
        if eff_tier == "TIER_1_GLOBAL_STANDARD":
            bkcc_expr = "'GLOBAL'"
        else:
            raw_lit = recipe.bkcc_literal if recipe and recipe.bkcc_literal else "GLOBAL"
            bkcc_lit = raw_lit.replace("'", "''")
            bkcc_col = recipe.bkcc_col if recipe else None
            q_bkcc = quote_ident(bkcc_col, dialect) if bkcc_col else None
            bkcc_expr = (
                f"COALESCE(NULLIF(UPPER(TRIM(src.{q_bkcc})), ''), '{bkcc_lit}')"
                if q_bkcc
                else f"'{bkcc_lit}'"
            )

        grp_cols: list[str] = [f"src.{q_hk}", bkcc_expr]
        sel_cols: list[str] = []
        for c in cols:
            if c == hk_col:
                sel_cols.append(f"src.{q_hk} AS {q_hk}")
            elif c == "bkcc":
                sel_cols.append(f"{bkcc_expr} AS bkcc")
            elif c == "load_dts":
                sel_cols.append("MIN(src.load_dts) AS load_dts")
            elif c == "rec_src":
                sel_cols.append("MIN(src.rec_src) AS rec_src")
            else:
                mapped = sb.col_mappings.get(c)
                if mapped is not None:
                    src_col = mapped
                elif c in stg_proj:
                    src_col = c
                elif (raw_bk := bk_by_tbl_canon.get((sb.table_id, c))) is not None and (
                    raw_bk in stg_proj
                ):
                    src_col = raw_bk
                else:
                    src_col = sb.col_mappings.get(c, c)
                q_src = quote_ident(src_col, dialect)
                c_field = hub_col_map.get(c)
                if c_field is not None and c_field.logical_type == "UTF8_STRING":
                    bk_expr = format_scalar_sql(
                        f"src.{q_src}", "UTF8_STRING", dialect, is_business_key=True
                    )
                    if not c_field.nullable:
                        if dialect == "clickhouse":
                            bk_expr = f"ifNull({bk_expr}, '')"
                        elif dialect == "tsql":
                            bk_expr = f"COALESCE({bk_expr}, '' COLLATE {TSQL_COLLATION})"
                        else:
                            bk_expr = f"COALESCE({bk_expr}, '')"
                else:
                    bk_expr = f"src.{q_src}"
                sel_cols.append(f"{bk_expr} AS {quote_ident(c, dialect)}")
                grp_cols.append(bk_expr)

        where_parts = [f"src.{q_hk} <> {zero_00}", f"src.{q_hk} <> {zero_ff}"]
        flt = (sb.load_semantics.filter_ast if sb.load_semantics else None) or (
            hub.load_semantics.filter_ast if hub.load_semantics else None
        )
        if flt is not None:
            where_parts.append(predicate_to_sqlglot(flt, table_alias="src").sql(dialect=dialect))

        selects.append(
            f"SELECT {', '.join(sel_cols)}\n"
            f"FROM {stg_ref} AS src\n"
            f"WHERE {' AND '.join(where_parts)}\n"
            f"GROUP BY {', '.join(grp_cols)}"
        )
    return cols, hk_col, selects


def build_hub_load_dml(
    hub: CertifiedHubSpec,
    ir: CertifiedVaultIR,
    profile: SqlDialectProfile,
    aliases: Mapping[str, str],
    *,
    target_schema_override: str | None = None,
) -> list[str]:
    """Emit idempotent Hub load DML from all bound Z1 staging views."""
    dialect = profile.sqlglot_dialect or "duckdb"
    hub_full = (
        qualify_with_schema(target_schema_override, hub.hub_name, aliases, dialect)
        if target_schema_override
        else qualify_name(hub.zone_id, hub.hub_name, aliases, dialect)
    )
    cols, hk_col, selects = build_hub_source_selects(
        hub, ir, profile, lambda stg: qualify_name("Z1", stg.view_name, aliases, dialect)
    )
    return [
        idempotent_insert_from_select(hub_full, cols, [hk_col], sel, profile) for sel in selects
    ]


def build_link_load_dml(
    lnk: CertifiedLinkSpec,
    ir: CertifiedVaultIR,
    profile: SqlDialectProfile,
    aliases: Mapping[str, str],
) -> list[str]:
    """Emit idempotent Link load DML honoring filter_ast, APPROVED gate, and sal_* rules."""
    dialect = profile.sqlglot_dialect or "duckdb"
    lnk_full = qualify_name(lnk.zone_id, lnk.link_name, aliases, dialect)
    hk_col = lnk.columns[0].name
    q_hk = quote_ident(hk_col, dialect)
    cols = [c.name for c in lnk.columns]
    col_types = {c.name: c.logical_type for c in lnk.columns}
    fk_set = {p.fk_col_name for p in lnk.participants}
    deg_set = set(lnk.degenerate_keys)
    stg_by_tbl = {s.source_table_id: s for s in ir.staging_views}
    hub_tiers = {h.hub_name: h.key_tier for h in ir.hubs}
    hub_bind_tiers = {
        (h.hub_name, b.table_id): (b.key_tier or h.key_tier)
        for h in ir.hubs
        for b in h.source_bindings
    }
    zero_00 = zero_key_hex_sql(dialect, is_error=False)
    zero_ff = zero_key_hex_sql(dialect, is_error=True)

    stmts: list[str] = []
    for sb in lnk.source_bindings:
        stg = stg_by_tbl.get(sb.table_id)
        if stg is None:
            continue
        stg_full = qualify_name("Z1", stg.view_name, aliases, dialect)

        sel_cols: list[str] = []
        grp_cols: list[str] = []
        for c in cols:
            qc = quote_ident(c, dialect)
            if c == "load_dts":
                sel_cols.append("MIN(src.load_dts) AS load_dts")
            elif c == "rec_src":
                sel_cols.append("MIN(src.rec_src) AS rec_src")
            elif c in deg_set:
                src_c = sb.col_mappings.get(c, c)
                q_sc = quote_ident(src_c, dialect)
                ltype = col_types.get(c, "UTF8_STRING")
                if ltype == "UTF8_STRING":
                    norm_d = format_scalar_sql(
                        f"src.{q_sc}", ltype, dialect, is_business_key=False
                    )
                    if dialect == "tsql":
                        deg_expr = f"COALESCE({norm_d}, 'UNKNOWN' COLLATE {TSQL_COLLATION})"
                    elif dialect == "clickhouse":
                        deg_expr = f"if(isNull({norm_d}), 'UNKNOWN', assumeNotNull({norm_d}))"
                    else:
                        deg_expr = f"COALESCE({norm_d}, 'UNKNOWN')"
                else:
                    deg_expr = f"src.{q_sc}"
                sel_cols.append(f"{deg_expr} AS {qc}")
                grp_cols.append(deg_expr)
            elif c == hk_col or c in fk_set:
                src_c = sb.col_mappings.get(c, c)
                q_sc = quote_ident(src_c, dialect)
                sel_cols.append(f"src.{q_sc} AS {qc}")
                grp_cols.append(f"src.{q_sc}")
            else:
                src_c = sb.col_mappings.get(c, c)
                sel_cols.append(f"MIN(src.{quote_ident(src_c, dialect)}) AS {qc}")

        where_parts = [f"src.{q_hk} <> {zero_00}", f"src.{q_hk} <> {zero_ff}"]
        sem = sb.load_semantics or lnk.load_semantics
        if sem is not None and sem.filter_ast is not None:
            where_parts.append(
                predicate_to_sqlglot(sem.filter_ast, table_alias="src").sql(dialect=dialect)
            )
        if (sem and sem.require_review_status == "APPROVED") or (
            lnk.link_kind == "UNSTRUCTURED_EXTRACTION_LINK"
        ):
            where_parts.append("src.steward_gate_status = 'APPROVED'")

        extra_anti = ""
        is_symmetric_sal = False
        if lnk.link_kind == "SAME_AS" and len(lnk.participants) == 2:
            p0, p1 = lnk.participants[0], lnk.participants[1]
            t0 = (
                p0.key_tier
                or hub_bind_tiers.get((p0.hub_name, p0.target_hub_binding_table_id or sb.table_id))
                or hub_tiers.get(p0.hub_name)
            )
            t1 = (
                p1.key_tier
                or hub_bind_tiers.get((p1.hub_name, p1.target_hub_binding_table_id or sb.table_id))
                or hub_tiers.get(p1.hub_name)
            )
            is_symmetric_sal = (p0.hub_name == p1.hub_name) and (t0 == t1)
            if is_symmetric_sal:
                fk0, fk1 = p0.fk_col_name, p1.fk_col_name
                q_fk0, q_fk1 = quote_ident(fk0, dialect), quote_ident(fk1, dialect)
                q_sfk0 = quote_ident(sb.col_mappings.get(fk0, fk0), dialect)
                q_sfk1 = quote_ident(sb.col_mappings.get(fk1, fk1), dialect)
                where_parts.append(f"src.{q_sfk0} <> src.{q_sfk1}")
                extra_anti = f"ex.{q_fk0} = src_q.{q_fk1} AND ex.{q_fk1} = src_q.{q_fk0}"
                if dialect not in ("duckdb", "redshift", "clickhouse", "postgres"):
                    where_parts.append(
                        f"NOT EXISTS (SELECT 1 FROM {lnk_full} AS ex "
                        f"WHERE ex.{q_fk0} = src.{q_sfk1} AND ex.{q_fk1} = src.{q_sfk0})"
                    )

        base_select = (
            f"SELECT {', '.join(sel_cols)}\n"
            f"FROM {stg_full} AS src\n"
            f"WHERE {' AND '.join(where_parts)}\n"
            f"GROUP BY {', '.join(grp_cols)}"
        )
        if is_symmetric_sal:
            q_fk0 = quote_ident(lnk.participants[0].fk_col_name, dialect)
            q_fk1 = quote_ident(lnk.participants[1].fk_col_name, dialect)
            c0 = (
                f"CASE WHEN _sal_g.{q_fk0} <= _sal_g.{q_fk1} "
                f"THEN _sal_g.{q_fk0} ELSE _sal_g.{q_fk1} END"
            )
            c1 = (
                f"CASE WHEN _sal_g.{q_fk0} <= _sal_g.{q_fk1} "
                f"THEN _sal_g.{q_fk1} ELSE _sal_g.{q_fk0} END"
            )
            q_cols = [quote_ident(c, dialect) for c in cols]
            select_sql = (
                f"SELECT {', '.join(f'_sal_w.{qc}' for qc in q_cols)}\n"
                f"FROM (\n"
                f"    SELECT {', '.join(f'_sal_g.{qc}' for qc in q_cols)},\n"
                f"           ROW_NUMBER() OVER (PARTITION BY {c0}, {c1} "
                f"ORDER BY _sal_g.load_dts ASC, _sal_g.{q_hk} ASC) AS _sal_rn\n"
                f"    FROM (\n{base_select}\n    ) AS _sal_g\n"
                f") AS _sal_w\n"
                f"WHERE _sal_w._sal_rn = 1"
            )
        else:
            select_sql = base_select

        stmts.append(
            idempotent_insert_from_select(
                lnk_full, cols, [hk_col], select_sql, profile, extra_not_exists=extra_anti
            )
        )
    return stmts


def order_business_rule_sats(
    bv_sats: Sequence[BusinessRuleSatSpec],
) -> list[BusinessRuleSatSpec]:
    """Stable topological order so chained `bv_sat_*` dependencies load upstream-first."""
    by_name = {bv.sat_name: bv for bv in bv_sats}
    emitted: set[str] = set()
    visiting: set[str] = set()
    ordered: list[BusinessRuleSatSpec] = []

    def _visit(bv: BusinessRuleSatSpec) -> None:
        if bv.sat_name in emitted or bv.sat_name in visiting:
            return
        visiting.add(bv.sat_name)
        for inp in bv.inputs:
            dep = by_name.get(inp.entity_name)
            if dep is not None and dep.sat_name != bv.sat_name:
                _visit(dep)
        visiting.remove(bv.sat_name)
        emitted.add(bv.sat_name)
        ordered.append(bv)

    for bv in bv_sats:
        _visit(bv)
    return ordered


def compile_full_dml(
    ir: CertifiedVaultIR,
    profile: SqlDialectProfile,
    aliases: Mapping[str, str],
    hd_col_map: Mapping[tuple[str, str], str],
    *,
    crosswalk_contracts: Sequence[EnterpriseCrosswalkContractSpec] = (),
    core_schema_override: str | None = None,
) -> list[str]:
    """Compile ordered Z0/Z2/Z3 seed inserts and idempotent vault load DML."""
    planned_hubs, excluded_links, excluded_sats = planned_exclusion_sets(ir)
    fed = (
        resolve_federation_context(ir, core_schema_override=core_schema_override)
        if (ir.mounted_contracts or ir.logical_ports)
        else None
    )
    ext_ro_hubs = fed.external_ro_hubs if fed is not None else frozenset()
    feeder_hubs = fed.feeder_hubs if fed is not None else frozenset()
    stg_by_tbl: dict[str, StagingViewSpec] = {s.source_table_id: s for s in ir.staging_views}
    stmts: list[str] = []

    for r in ir.reference_tables:
        stmts.extend(build_ref_seed_dml(r, profile, aliases))
    for h in ir.hubs:
        if (
            h.hub_name not in planned_hubs
            and h.hub_name not in ext_ro_hubs
            and h.hub_name not in feeder_hubs
        ):
            stmts.extend(build_hub_seed_dml(h, ir.seed_records, profile, aliases))
    for lnk in ir.links:
        if lnk.link_name not in excluded_links:
            stmts.extend(build_link_seed_dml(lnk, ir.seed_records, profile, aliases))
    for sat in ir.satellites:
        if sat.sat_name not in excluded_sats:
            stmts.append(build_sat_ghost_dml(sat, ir.seed_records, profile, aliases))

    for h in ir.hubs:
        if h.hub_name in planned_hubs or h.hub_name in ext_ro_hubs:
            continue
        t_schema = (
            fed.hub_schemas.get(h.hub_name)
            if (fed is not None and h.hub_name in feeder_hubs)
            else None
        )
        stmts.extend(build_hub_load_dml(h, ir, profile, aliases, target_schema_override=t_schema))
    for lnk in ir.links:
        if lnk.link_name not in excluded_links:
            stmts.extend(build_link_load_dml(lnk, ir, profile, aliases))
    for cw in crosswalk_contracts:
        stmts.extend(
            build_crosswalk_sal_dml(
                cw, ir, profile, aliases, core_schema_override=core_schema_override
            )
        )
    for sat in ir.satellites:
        if sat.sat_name not in excluded_sats:
            stg = stg_by_tbl.get(sat.source_table_id)
            if stg is not None:
                stmts.append(build_sat_load_dml(sat, stg, ir, profile, aliases, hd_col_map))

    for pb in ir.pit_bridges:
        if not is_pit_bridge_excluded(pb, planned_hubs, excluded_links):
            stmts.extend(
                build_pit_bridge_dml(
                    pb, ir, ir.seed_records, profile, aliases,
                    core_schema_override=core_schema_override,
                )
            )
    excluded_bv = excluded_business_sat_names(ir, planned_hubs, excluded_links, excluded_sats)
    for bv in order_business_rule_sats(ir.business_rule_sats):
        if bv.sat_name not in excluded_bv:
            stmts.extend(
                build_business_sat_dml(
                    bv, ir, profile, aliases, core_schema_override=core_schema_override
                )
            )
    return stmts


__all__ = [
    "build_business_sat_dml",
    "build_crosswalk_sal_dml",
    "build_hub_load_dml",
    "build_hub_seed_dml",
    "build_hub_source_selects",
    "build_link_load_dml",
    "build_link_seed_dml",
    "build_pit_bridge_dml",
    "build_ref_seed_dml",
    "build_sat_ghost_dml",
    "build_sat_load_dml",
    "compile_full_dml",
]

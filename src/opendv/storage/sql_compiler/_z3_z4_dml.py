"""Zone Z3 PIT and Multi-Hop Bridge SELECT & DML builders.

Strictly Layer 2a: imports only opendv.models, dialects, _ddl_common, _dml_common, dialect_hashing.
"""

from __future__ import annotations

from collections.abc import Mapping

from opendv.models.project import DbtSqlDialect
from opendv.models.vault_ir import PortableLogicalType
from opendv.models.vault_ir_certified import (
    CertifiedVaultIR,
    PitBridgeSpec,
    SeedRecordsSpec,
)
from opendv.storage.dialects import SqlDialectProfile, lower_logical_type
from opendv.storage.sql_compiler._dbt_esat_dml import (
    build_dbt_esat_sql,
    rewrite_dbt_vault_refs,
)
from opendv.storage.sql_compiler._ddl_common import (
    quote_cols as _qc,
)
from opendv.storage.sql_compiler._ddl_common import (
    quote_ident as _qi,
)
from opendv.storage.sql_compiler._ddl_common import (
    resolve_bridge_hop_columns,
    resolve_pit_bridge_columns,
)
from opendv.storage.sql_compiler._dml_common import (
    assert_clean_dml,
    ghost_col_default_sql,
    ts_literal_sql,
)
from opendv.storage.sql_compiler._federation_compiler import qualify_federated_name
from opendv.storage.sql_compiler._recursive_bridge_dml import (
    build_recursive_hal_bridge_select_sql,
    format_recursive_bridge_insert_sql,
)
from opendv.storage.sql_compiler.dialect_hashing import zero_key_hex_sql


def _eff_ts_expr(
    expr: str,
    app_col: str | None,
    app_ltype: PortableLogicalType,
    t_ts: str,
    dialect: DbtSqlDialect,
) -> str:
    if app_col and app_ltype == "DATE32":
        return f"CAST({expr} AS {t_ts})"
    if app_col and app_ltype == "UTF8_STRING":
        cast_fn = (
            "TRY_CAST"
            if dialect in ("duckdb", "snowflake", "bigquery", "databricks")
            else "CAST"
        )
        return f"{cast_fn}({expr} AS {t_ts})"
    return expr


def build_pit_bridge_select_sql(
    pb: PitBridgeSpec,
    ir: CertifiedVaultIR,
    seed: SeedRecordsSpec,
    profile: SqlDialectProfile,
    aliases: Mapping[str, str],
    *,
    core_schema_override: str | None = None,
) -> tuple[list[str], str] | None:
    """Build column list and SELECT query for Z3 PIT or multi-hop Bridge tables."""
    if pb.object_kind == "BRIDGE" and pb.recursive_hal_link is not None:
        return build_recursive_hal_bridge_select_sql(pb, ir, profile, aliases)

    dialect = profile.sqlglot_dialect or "duckdb"
    hubs_by_name = {h.hub_name: h for h in ir.hubs}
    links_by_name = {lk.link_name: lk for lk in ir.links}
    root_zone = "Z2"
    if pb.object_kind == "PIT":
        lnk_root = (
            links_by_name.get(pb.root_hub)
            if (pb.root_entity_kind == "LINK" or pb.root_hub not in hubs_by_name)
            else None
        )
        if lnk_root is not None:
            root_zone = lnk_root.zone_id
        elif (hub_root := hubs_by_name.get(pb.root_hub)) is not None:
            root_zone = hub_root.zone_id
    elif (hub_root := hubs_by_name.get(pb.root_hub)) is not None:
        root_zone = hub_root.zone_id
    hub_full = qualify_federated_name(
        root_zone, pb.root_hub, aliases, dialect, ir, core_schema_override=core_schema_override
    )
    zero_00 = zero_key_hex_sql(dialect, is_error=False)
    zero_ff = zero_key_hex_sql(dialect, is_error=True)
    ghost_ts = ts_literal_sql(seed.ghost_load_dts, profile.target_id, dialect)
    t_ts = lower_logical_type("TIMESTAMP_UTC_US", profile.target_id)

    if pb.object_kind == "PIT":
        src_root_hk, root_hk, targets = resolve_pit_bridge_columns(
            pb, ir, profile.max_ident_bytes
        )
        q_srhk, q_rhk = _qi(src_root_hk, dialect), _qi(root_hk, dialect)
        sats_by_name = {s.sat_name: s for s in ir.satellites}
        if not any(tgt in sats_by_name for tgt, *_ in targets):
            return None
        snap_parts: list[str] = [
            f"SELECT {q_srhk} AS _hk, load_dts AS _snap FROM {hub_full} "
            f"WHERE {q_srhk} <> {zero_00} AND {q_srhk} <> {zero_ff}"
        ]
        for tgt, _, _, app_col, app_ltype in targets:
            s = sats_by_name.get(tgt)
            if s is None:
                continue
            s_full = qualify_federated_name(
                s.zone_id, s.sat_name, aliases, dialect, ir,
                core_schema_override=core_schema_override,
            )
            q_phk = _qi(s.columns[0].name, dialect)
            eff_col = s.applied_dts_col if (s.is_bitemporal and s.applied_dts_col) else "load_dts"
            q_eff = _qi(eff_col, dialect)
            snap_expr = _eff_ts_expr(q_eff, app_col, app_ltype, t_ts, dialect)
            null_flt = (
                f" AND {snap_expr} IS NOT NULL"
                if (app_col and app_ltype == "UTF8_STRING")
                else ""
            )
            snap_parts.append(
                f"SELECT {q_phk} AS _hk, {snap_expr} AS _snap FROM {s_full} "
                f"WHERE {q_phk} <> {zero_00} AND {q_phk} <> {zero_ff}{null_flt}"
            )
        union_kw = (
            "\n    UNION DISTINCT\n    "
            if dialect in ("bigquery", "clickhouse")
            else "\n    UNION\n    "
        )
        # Hoist snap_union once into a single CTE so PIT cost stays O(K) instead of O(K^2).
        snap_union = union_kw.join(snap_parts)

        cols = [root_hk, "snapshot_dts"]
        sel_exprs = [f"pts._hk AS {q_rhk}", "pts._snap AS snapshot_dts"]
        joins: list[str] = []
        for idx, (tgt, hk_col, ldts_col, app_col, app_ltype) in enumerate(targets):
            s = sats_by_name.get(tgt)
            q_hkc, q_ldc = _qi(hk_col, dialect), _qi(ldts_col, dialect)
            q_appc = _qi(app_col, dialect) if app_col is not None else None
            cols.extend([hk_col, ldts_col])
            if app_col is not None:
                cols.append(app_col)
            if s is None:
                sel_exprs.extend([f"{zero_00} AS {q_hkc}", f"{ghost_ts} AS {q_ldc}"])
                if q_appc is not None:
                    sel_exprs.append(f"{ghost_ts} AS {q_appc}")
                continue
            s_full = qualify_federated_name(
                s.zone_id, s.sat_name, aliases, dialect, ir,
                core_schema_override=core_schema_override,
            )
            q_phk = _qi(s.columns[0].name, dialect)
            eff_col = s.applied_dts_col if (s.is_bitemporal and s.applied_dts_col) else "load_dts"
            q_eff = _qi(eff_col, dialect)
            alias_s = f"s{idx}"
            sel_exprs.append(f"COALESCE({alias_s}._s_hk, {zero_00}) AS {q_hkc}")
            sel_exprs.append(f"COALESCE({alias_s}._s_dts, {ghost_ts}) AS {q_ldc}")
            extra_sel = ""
            if q_appc is not None and s.applied_dts_col:
                ghost_app = ghost_col_default_sql(
                    s.applied_dts_col, app_ltype, False, seed, profile.target_id, dialect
                )
                sel_exprs.append(f"COALESCE({alias_s}._s_app, {ghost_app}) AS {q_appc}")
                extra_sel = f", sat.{_qi(s.applied_dts_col, dialect)} AS _s_app"
            eff_cmp = _eff_ts_expr(f"sat.{q_eff}", app_col, app_ltype, t_ts, dialect)
            joins.append(
                f"LEFT JOIN (\n"
                f"    SELECT p._hk AS _p_hk, p._snap AS _p_snap, "
                f"sat.{q_phk} AS _s_hk, sat.load_dts AS _s_dts{extra_sel},\n"
                f"           ROW_NUMBER() OVER (PARTITION BY p._hk, p._snap "
                f"ORDER BY {eff_cmp} DESC, sat.load_dts DESC) AS _rn\n"
                f"    FROM snap_pts AS p\n"
                f"    INNER JOIN {s_full} AS sat ON sat.{q_phk} = p._hk "
                f"AND {eff_cmp} <= p._snap AND sat.{q_phk} <> {zero_00}\n"
                f") AS {alias_s} ON {alias_s}._p_hk = pts._hk "
                f"AND {alias_s}._p_snap = pts._snap AND {alias_s}._rn = 1"
            )
        select_sql = (
            f"WITH snap_pts AS (\n    {snap_union}\n)\n"
            f"SELECT {', '.join(sel_exprs)}\n"
            f"FROM snap_pts AS pts\n" + "\n".join(joins)
        )
        return cols, select_sql

    src_root_hk, root_hk, hop_specs = resolve_bridge_hop_columns(
        pb, ir, profile.max_ident_bytes
    )
    q_srhk, q_rhk = _qi(src_root_hk, dialect), _qi(root_hk, dialect)
    cols = [root_hk]
    sel_exprs = [f"h.{q_srhk} AS {q_rhk}"]
    joins = []
    links_by_name = {lk.link_name: lk for lk in ir.links}
    active_hops: set[int] = set()

    for idx, hop in enumerate(hop_specs):
        q_blhk = _qi(hop.brg_link_hk_col, dialect)
        q_bhk = _qi(hop.brg_to_hub_hk_col, dialect) if hop.brg_to_hub_hk_col else None
        cols.append(hop.brg_link_hk_col)
        if hop.brg_to_hub_hk_col is not None:
            cols.append(hop.brg_to_hub_hk_col)
        lnk = links_by_name.get(hop.link_name)
        if lnk is None or (hop.join_parent_idx >= 0 and hop.join_parent_idx not in active_hops):
            sel_exprs.append(f"{zero_00} AS {q_blhk}")
            if q_bhk is not None:
                sel_exprs.append(f"{zero_00} AS {q_bhk}")
            continue
        active_hops.add(idx)
        l_full = qualify_federated_name(
            lnk.zone_id, lnk.link_name, aliases, dialect, ir,
            core_schema_override=core_schema_override,
        )
        la = f"l{idx}"
        parent_alias = "h" if hop.join_parent_idx < 0 else f"l{hop.join_parent_idx}"
        q_slhk = _qi(hop.src_link_hk_col, dialect)
        sel_exprs.append(f"COALESCE({la}.{q_slhk}, {zero_00}) AS {q_blhk}")
        if q_bhk is not None and hop.to_fk_col is not None:
            sel_exprs.append(f"COALESCE({la}.{_qi(hop.to_fk_col, dialect)}, {zero_00}) AS {q_bhk}")
        q_from_fk = _qi(hop.from_fk_col, dialect)
        q_join_parent = _qi(hop.join_parent_col, dialect)
        joins.append(
            f"LEFT JOIN {l_full} AS {la} "
            f"ON {la}.{q_from_fk} = {parent_alias}.{q_join_parent} "
            f"AND {la}.{q_slhk} <> {zero_00} "
            f"AND {la}.{q_slhk} <> {zero_ff}"
        )

    cols.append("load_dts")
    sel_exprs.append("h.load_dts AS load_dts")
    select_sql = (
        f"SELECT {', '.join(sel_exprs)}\nFROM {hub_full} AS h\n"
        + ("\n".join(joins) + "\n" if joins else "")
        + f"WHERE h.{q_srhk} <> {zero_00} AND h.{q_srhk} <> {zero_ff}"
    )
    return cols, select_sql


def build_pit_bridge_dml(
    pb: PitBridgeSpec,
    ir: CertifiedVaultIR,
    seed: SeedRecordsSpec,
    profile: SqlDialectProfile,
    aliases: Mapping[str, str],
    *,
    core_schema_override: str | None = None,
) -> list[str]:
    """Emit steady-state TRUNCATE TABLE + INSERT batch refresh DML for Z3 PIT/Bridge."""
    built = build_pit_bridge_select_sql(
        pb, ir, seed, profile, aliases, core_schema_override=core_schema_override
    )
    if built is None:
        return []
    cols, select_sql = built
    dialect = profile.sqlglot_dialect or "duckdb"
    pb_full = qualify_federated_name(
        "Z3", pb.object_name, aliases, dialect, ir, core_schema_override=core_schema_override
    )
    trunc_stmt = assert_clean_dml(f"TRUNCATE TABLE {pb_full}", dialect)
    if pb.object_kind == "BRIDGE" and pb.recursive_hal_link is not None:
        return [trunc_stmt, format_recursive_bridge_insert_sql(pb_full, cols, select_sql, profile)]
    if dialect == "tsql" and select_sql.startswith("WITH "):
        cte_part, outer_part = select_sql.split("\nSELECT ", 1)
        ins_stmt = assert_clean_dml(
            f"{cte_part}\nINSERT INTO {pb_full} ({_qc(cols, dialect)})\nSELECT {outer_part};",
            dialect,
        )
        return [trunc_stmt, ins_stmt]
    settings = "\nSETTINGS join_use_nulls = 1" if dialect == "clickhouse" else ""
    ins_stmt = assert_clean_dml(
        f"INSERT INTO {pb_full} ({_qc(cols, dialect)})\n{select_sql}{settings}",
        dialect,
    )
    return [trunc_stmt, ins_stmt]


__all__ = [
    "build_dbt_esat_sql",
    "build_pit_bridge_dml",
    "build_pit_bridge_select_sql",
    "rewrite_dbt_vault_refs",
]

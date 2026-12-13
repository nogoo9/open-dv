"""Satellite (STANDARD, PII, EXT, AI_PROVENANCE, MAS, ESAT, Bitemporal) load DML builders.

Strictly Layer 2a: imports opendv.models, dialects, _ddl_common, _dml_common, _sat_bitemporal_dml.
"""

from __future__ import annotations

from collections.abc import Mapping

from opendv.models.project import DbtSqlDialect
from opendv.models.vault_ir_certified import (
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    StagingViewSpec,
)
from opendv.storage.dialects import SqlDialectProfile
from opendv.storage.sql_compiler._ddl_common import qualify_name
from opendv.storage.sql_compiler._ddl_common import quote_cols as _qc
from opendv.storage.sql_compiler._ddl_common import quote_ident as _qi
from opendv.storage.sql_compiler._dml_common import assert_clean_dml
from opendv.storage.sql_compiler._sat_bitemporal_dml import (
    build_bitemporal_sat_delta_sql,
    build_esat_dml,
    sat_upsert_sql,
    sat_where_and_dedup,
)
from opendv.storage.sql_compiler.dialect_hashing import zero_key_hex_sql

_sat_upsert_sql = sat_upsert_sql
_sat_where_and_dedup = sat_where_and_dedup
_build_esat_dml = build_esat_dml


def _sat_staging_select_and_pk(
    sat: CertifiedSatelliteSpec,
    stg: StagingViewSpec,
    hd_col_map: Mapping[tuple[str, str], str],
    dialect: DbtSqlDialect,
) -> tuple[str, list[str], str, list[str], list[str], str | None, str]:
    parent_hk = sat.columns[0].name if sat.columns else "parent_hk"
    has_hd = sat.sat_kind != "ESAT" and sat.hash_recipe is not None
    stg_hd_col = hd_col_map.get((stg.view_name, sat.sat_name), "hash_diff")
    applied_col = sat.applied_dts_col if (sat.is_bitemporal and sat.applied_dts_col) else None

    is_mas = sat.sat_kind == "MAS" or bool(sat.child_dependent_keys)
    part_cols = [parent_hk]
    if is_mas and sat.child_dependent_keys:
        part_cols.extend(sat.child_dependent_keys)

    pk_cols = [parent_hk, "load_dts"]
    if applied_col:
        pk_cols.append(applied_col)
    if is_mas and sat.child_dependent_keys:
        pk_cols.extend(sat.child_dependent_keys)

    sat_sb = next(
        (b for b in sat.source_bindings if b.table_id == stg.source_table_id),
        sat.source_bindings[0] if sat.source_bindings else None,
    )
    col_maps = sat_sb.col_mappings if sat_sb else {}
    stg_proj_names = (
        {f.name for f in stg.projected_fields}
        | set(stg.col_lineage_mappings.keys())
        | {r.target_col for r in stg.hash_recipes}
    )
    stg_pk_cols = [
        k
        if (
            k in stg_proj_names
            or k in (parent_hk, "load_dts")
            or (k == applied_col and k not in col_maps)
        )
        else col_maps.get(k, k)
        for k in pk_cols
    ]
    select_parts: list[str] = []
    for c in sat.columns:
        qc = _qi(c.name, dialect)
        if c.name == "hash_diff" and has_hd:
            select_parts.append(f"src.{_qi(stg_hd_col, dialect)} AS hash_diff")
        elif (
            c.name in stg_proj_names
            or c.name in (parent_hk, "load_dts", "rec_src")
            or (c.name == applied_col and c.name not in col_maps)
        ):
            select_parts.append(f"src.{qc}")
        else:
            mapped = col_maps.get(c.name, c.name)
            qm = _qi(mapped, dialect)
            part = f"src.{qm} AS {qc}" if mapped != c.name else f"src.{qc}"
            select_parts.append(part)

    where_sql, dedup_order = _sat_where_and_dedup(
        sat,
        sat_sb,
        col_maps,
        parent_hk,
        applied_col,
        dialect,
        hd_col=stg_hd_col if has_hd else None,
    )
    return (
        ", ".join(select_parts),
        part_cols,
        where_sql,
        pk_cols,
        stg_pk_cols,
        applied_col,
        dedup_order,
    )


def build_sat_load_dml(
    sat: CertifiedSatelliteSpec,
    stg: StagingViewSpec,
    ir: CertifiedVaultIR,
    profile: SqlDialectProfile,
    aliases: Mapping[str, str],
    hd_col_map: Mapping[tuple[str, str], str],
) -> str:
    """Emit idempotent true-delta Satellite load DML across all 8 SQL dialects."""
    if sat.sat_kind == "ESAT":
        return _build_esat_dml(sat, stg, ir, profile, aliases)

    dialect = profile.sqlglot_dialect or "duckdb"
    sat_full = qualify_name(sat.zone_id, sat.sat_name, aliases, dialect)
    stg_full = qualify_name("Z1", stg.view_name, aliases, dialect)
    parent_hk = sat.columns[0].name if sat.columns else "parent_hk"
    q_phk = _qi(parent_hk, dialect)
    zero_00 = zero_key_hex_sql(dialect, is_error=False)
    zero_ff = zero_key_hex_sql(dialect, is_error=True)

    sel_list, part_cols, where_sql, pk_cols, stg_pk_cols, applied_col, dedup_order = (
        _sat_staging_select_and_pk(sat, stg, hd_col_map, dialect)
    )
    all_cols = [c.name for c in sat.columns]
    cols_csv = _qc(all_cols, dialect)
    part_csv = _qc(part_cols, dialect)
    q_all = [_qi(c, dialect) for c in all_cols]
    q_part = [_qi(p, dialect) for p in part_cols]
    q_pk = [_qi(k, dialect) for k in pk_cols]
    q_stg_pk = [_qi(k, dialect) for k in stg_pk_cols]
    pk_join = " AND ".join(f"ex.{qk} = d.{qk}" for qk in q_pk)

    if dialect == "clickhouse" and not applied_col:
        part_d = ", ".join(f"d.{qp}" for qp in q_part)
        part_src = ", ".join(f"src.{qk}" for qk in q_stg_pk)
        cur_on = " AND ".join(f"s.{qp} = cur.{qp}" for qp in q_part)
        anti_on = " AND ".join(f"s.{qk} = ex.{qk}" for qk in q_pk)
        sql = (
            f"INSERT INTO {sat_full} ({cols_csv})\n"
            f"SELECT {', '.join(f's.{qc}' for qc in q_all)}\n"
            f"FROM (\n"
            f"    SELECT {', '.join(f'd.{qc}' for qc in q_all)},\n"
            f"           LAG(d.hash_diff) OVER (PARTITION BY {part_d} "
            f"ORDER BY d.load_dts ASC) AS _prev_hd\n"
            f"    FROM (\n"
            f"        SELECT {sel_list}, ROW_NUMBER() OVER (PARTITION BY {part_src} "
            f"ORDER BY {dedup_order}) AS _rn\n"
            f"        FROM {stg_full} AS src WHERE {where_sql}\n"
            f"    ) AS d WHERE d._rn = 1\n"
            f") AS s\n"
            f"LEFT JOIN (\n"
            f"    SELECT {part_csv}, argMax(hash_diff, load_dts) AS latest_hd\n"
            f"    FROM {sat_full} WHERE {q_phk} <> {zero_00} AND {q_phk} <> {zero_ff} "
            f"GROUP BY {part_csv}\n"
            f") AS cur ON {cur_on}\n"
            f"LEFT ANTI JOIN {sat_full} AS ex ON {anti_on}\n"
            f"WHERE (s._prev_hd IS NULL OR s._prev_hd <> s.hash_diff)\n"
            f"  AND (cur.{q_phk} IS NULL OR s.hash_diff <> cur.latest_hd)\n"
            f"SETTINGS join_use_nulls = 1"
        )
        return assert_clean_dml(sql, dialect)

    part_src = ", ".join(f"src.{qk}" for qk in q_stg_pk)
    dedup_src = (
        f"SELECT {sel_list}, ROW_NUMBER() OVER (PARTITION BY {part_src} "
        f"ORDER BY {dedup_order}) AS _rn\n"
        f"    FROM {stg_full} AS src WHERE {where_sql}"
    )

    if applied_col:
        delta_q = build_bitemporal_sat_delta_sql(
            sat_full=sat_full,
            q_phk=q_phk,
            q_all=q_all,
            cols_csv=cols_csv,
            part_csv=part_csv,
            dedup_src=dedup_src,
            pk_join=pk_join,
            applied_col=applied_col,
            dialect=dialect,
        )
    else:
        batch_delta = (
            f"SELECT {cols_csv},\n"
            f"       LAG(hash_diff) OVER (PARTITION BY {part_csv} "
            f"ORDER BY load_dts ASC) AS _prev_hd\n"
            f"FROM (\n    {dedup_src}\n) AS dd WHERE _rn = 1"
        )
        latest_tgt = (
            f"SELECT {part_csv}, hash_diff AS latest_hd, "
            f"ROW_NUMBER() OVER (PARTITION BY {part_csv} ORDER BY load_dts DESC) AS _lrn\n"
            f"FROM {sat_full} WHERE {q_phk} <> {zero_00} AND {q_phk} <> {zero_ff}"
        )
        cur_on = " AND ".join(f"b.{qp} = cur.{qp}" for qp in q_part)
        ex_on = " AND ".join(f"ex.{qk} = b.{qk}" for qk in q_pk)
        delta_q = (
            f"SELECT {', '.join(f'b.{qc}' for qc in q_all)} FROM (\n    {batch_delta}\n) AS b\n"
            f"LEFT JOIN (\n    {latest_tgt}\n) AS cur ON {cur_on} AND cur._lrn = 1\n"
            f"WHERE (b._prev_hd IS NULL OR b._prev_hd <> b.hash_diff)\n"
            f"  AND (cur.{q_phk} IS NULL OR b.hash_diff <> cur.latest_hd)\n"
            f"  AND NOT EXISTS (SELECT 1 FROM {sat_full} AS ex WHERE {ex_on})"
        )

    return _sat_upsert_sql(sat_full, all_cols, pk_cols, delta_q, dialect)


__all__ = ["build_sat_load_dml"]

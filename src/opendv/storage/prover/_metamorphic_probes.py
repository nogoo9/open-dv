"""DuckDB Metamorphic Relations MR-1 (Batch/Perm), MR-2 (Idempotent/Append), MR-3 (Attr Order).

Strictly Layer 2a: imports opendv.models, duckdb, stdlib, and sibling storage/sql_compiler modules.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any, Literal

import duckdb

from opendv.models.competency import MetamorphicRelationResult, MetamorphicSuiteReport
from opendv.models.ir_kernel import execute_hash_recipe
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir import DecimalType
from opendv.models.vault_ir_certified import CertifiedSatelliteSpec, CertifiedVaultIR, IRField
from opendv.storage.prover._batch_probes import (
    exec_bundle_ddl,
    exec_statements,
    q_fed,
    resolve_fed,
)
from opendv.storage.prover._row_insert import insert_rows_duckdb, seed_pass1_hub_rows_from_edges
from opendv.storage.prover.edge_batches import _table_eq_hints
from opendv.storage.sql_compiler._ddl_common import planned_exclusion_sets, qualify_name
from opendv.storage.sql_compiler._ddl_common import quote_ident as _q
from opendv.storage.sql_compiler._scalar_exprs import encode_token_sql, format_scalar_sql
from opendv.storage.sql_compiler.compiler import CompiledSqlBundle, SqlGlotVaultCompiler
from opendv.storage.sql_compiler.dialect_hashing import sha256_binary_sql

_Snap = dict[str, list[tuple[tuple[int, str], ...]]]
_Rows = Mapping[str, Sequence[Mapping[str, Any]]] | None


def open_duckdb_conn(
    *, memory_limit: str = "1GB", threads: int = 2
) -> duckdb.DuckDBPyConnection:
    """Open an isolated, configuration-locked :memory: DuckDB connection."""
    return duckdb.connect(
        ":memory:",
        config={
            "memory_limit": memory_limit, "threads": threads,
            "enable_external_access": False, "lock_configuration": True,
        },
    )


def _norm(v: Any) -> tuple[int, str]:
    if v is None:
        return (0, "")
    return (1, bytes(v).hex() if isinstance(v, (bytes, bytearray, memoryview)) else str(v))


def _qrows(
    conn: duckdb.DuckDBPyConnection, sql: str, drop_load: bool = False
) -> tuple[list[str], list[tuple[Any, ...]]]:
    rel = conn.sql(sql)
    cd = [
        (c, str(d).upper()) for c, d in zip(rel.columns, rel.dtypes, strict=True)
        if not (drop_load and c == "load_dts")
    ]
    if not cd:
        return [], []
    p = [
        f"STRFTIME({_q(c)} AT TIME ZONE 'UTC', '%Y-%m-%dT%H:%M:%S.%fZ') AS {_q(c)}"
        if "TIME ZONE" in u or u == "TIMESTAMPTZ" else _q(c) for c, u in cd
    ]
    return [c for c, _ in cd], conn.execute(f"SELECT {', '.join(p)} FROM ({sql}) AS _s").fetchall()


def _dval(c: IRField, tag: str, s: int, i: int) -> Any:
    lt = c.logical_type
    if lt in ("INT32", "INT64"):
        return 900000 + s * 100 + i
    if isinstance(lt, DecimalType):
        return round(1000.25 + s + i, 2)
    return {
        "BOOLEAN": True, "DATE32": "2026-06-15",
        "TIMESTAMP_UTC_US": f"2026-06-15T12:{s % 60:02d}:{i % 60:02d}Z",
        "JSON_DOCUMENT": f'{{"t":"{tag}"}}',
    }.get(str(lt), f"{tag}_{s}_{i}")


def prepare_bronze_rows(
    ir: CertifiedVaultIR, profiles: Sequence[SourceProfile], rows_by_tbl: _Rows, *, tag: str = "",
) -> dict[str, list[dict[str, Any]]]:
    """Normalize caller Bronze rows or synthesize deterministic per-table fixtures."""
    _ = profiles
    if rows_by_tbl is not None:
        return {
            b.source_table_id: [{c.name: r.get(c.name) for c in b.columns} for r in rs]
            for b in ir.bronze_tables
            if (rs := rows_by_tbl.get(b.source_table_id, rows_by_tbl.get(b.table_name))) is not None
        }
    hints, out = {} if tag else _table_eq_hints(ir), {}
    for ix, b in enumerate(ir.bronze_tables):
        h, base = hints.get(b.source_table_id, {}), (500 + ix * 5 if tag else 10 + ix * 10)
        out[b.source_table_id] = [
            {c.name: h.get(c.name, _dval(c, tag or "MR_SEED", base + ri, ci))
             for ci, c in enumerate(b.columns)}
            for ri in range(1 if tag else 2)
        ]
    if not tag:
        seed_pass1_hub_rows_from_edges(ir, out)
    return out


def _norm_dml(
    dml: Sequence[str] | None, ir: CertifiedVaultIR, b: CompiledSqlBundle
) -> Sequence[str]:
    if dml is None:
        return b.dml_statements
    out = list(dml)
    for sv in ir.staging_views:
        alias = f"staging.stg_{sv.source_table_id.replace('.', '_')}"
        if alias != (fq := qualify_name("Z1", sv.view_name, b.physical_aliases)):
            out = [s.replace(alias, fq) for s in out]
    return out


def run_vault_batch(
    conn: duckdb.DuckDBPyConnection, ir: CertifiedVaultIR, b: CompiledSqlBundle,
    rows: Mapping[str, Sequence[Mapping[str, Any]]], dml: Sequence[str], *, init_ddl: bool = True,
) -> None:
    """Create vault DDL (optional), insert Bronze rows, and execute DML statements."""
    if init_ddl:
        exec_bundle_ddl(conn, b)
    for bt in ir.bronze_tables:
        if rs := (rows.get(bt.source_table_id) or rows.get(bt.table_name)):
            insert_rows_duckdb(
                conn, qualify_name("Z0", bt.table_name, b.physical_aliases),
                [c.name for c in bt.columns], rs,
            )
    exec_statements(conn, dml)


def _snap(
    conn: duckdb.DuckDBPyConnection, ir: CertifiedVaultIR, al: Mapping[str, str],
    *, norm: bool, pits: bool = False,
) -> tuple[_Snap, set[str]]:
    ph, el, es = planned_exclusion_sets(ir)
    tgts: list[tuple[str, str, Sequence[str], str]] = [
        *((h.hub_name, h.zone_id, (), "") for h in ir.hubs if h.hub_name not in ph),
        *((k.link_name, k.zone_id, (), "") for k in ir.links if k.link_name not in el),
        *((s.sat_name, s.zone_id, [s.columns[0].name, *s.child_dependent_keys],
           f"{_q(ap)} DESC, load_dts DESC" if s.is_bitemporal and (ap := s.applied_dts_col)
           else "load_dts DESC")
          for s in ir.satellites if s.sat_name not in es),
    ]
    z2 = {t[0] for t in tgts}
    tgts.extend((
        *((b.sat_name, b.zone_id, [b.parent_hk_col], "load_dts DESC")
          for b in ir.business_rule_sats),
        *((p.object_name, p.zone_id, (), "") for p in ir.pit_bridges
          if pits and p.root_hub not in ph and p.object_name not in ph),
        *((m.view_name, m.zone_id, (), "") for m in ir.information_marts
          if m.view_kind == "CURRENT" and m.root_entity not in ph),
    ))
    out, fed = _Snap(), resolve_fed(ir)
    for name, zone, parts, ord_s in tgts:
        q = (
            f" QUALIFY ROW_NUMBER() OVER (PARTITION BY {', '.join(_q(c) for c in parts)}"
            f" ORDER BY {ord_s}) = 1" if norm and parts else ""
        )
        _, rows = _qrows(conn, f"SELECT * FROM {q_fed(zone, name, al, ir, fed)}{q}", norm)
        out[name] = sorted(tuple(_norm(v) for v in r) for r in rows)
    return out, z2


def _res(
    mr_id: Literal["MR-1", "MR-2", "MR-3"], bad: dict[str, str], n: int, pfx: str
) -> MetamorphicRelationResult:
    msg = ", ".join(f"{k} ({v})" for k, v in bad.items())
    return MetamorphicRelationResult(
        mr_id=mr_id, passed=not bad,
        detail=f"{pfx}: {msg}" if bad else f"{mr_id} passed ({n})",
        mismatched_entities=list(bad),
    )


def probe_mr1_permutation_and_microbatch_invariance(
    ir: CertifiedVaultIR, profiles: Sequence[SourceProfile] = (), *,
    source_rows_by_table: _Rows = None, dml_override: Sequence[str] | None = None,
    compiled_bundle: CompiledSqlBundle | None = None,
) -> MetamorphicRelationResult:
    """MR-1: Assert canonical, reversed, and 2-batch loads converge identically."""
    b = compiled_bundle or SqlGlotVaultCompiler("duckdb_local").compile(ir)
    ra, al = prepare_bronze_rows(ir, profiles, source_rows_by_table), b.physical_aliases
    dml, snaps = _norm_dml(dml_override, ir, b), list[_Snap]()
    for batches in (
        [ra], [{k: v[::-1] for k, v in ra.items()}],
        [{k: v[::2] for k, v in ra.items()}, {k: v[1::2] for k, v in ra.items()}],
    ):
        conn = open_duckdb_conn()
        try:
            for idx, batch in enumerate(batches):
                run_vault_batch(conn, ir, b, batch, dml, init_ddl=(idx == 0))
            snaps.append(_snap(conn, ir, al, norm=True)[0])
        finally:
            conn.close()
    bad = {
        k: f"A={len(snaps[0][k])} B={len(snaps[1][k])} C={len(snaps[2][k])}"
        for k in snaps[0] if snaps[0][k] != snaps[1][k] or snaps[0][k] != snaps[2][k]
    }
    return _res("MR-1", bad, len(snaps[0]), "MR-1 divergence")


def probe_mr2_k_step_idempotency_and_monotonic_append(
    ir: CertifiedVaultIR, profiles: Sequence[SourceProfile] = (), *,
    source_rows_by_table: _Rows = None, disjoint_append_rows_by_table: _Rows = None,
    k_replays: int = 3, dml_override: Sequence[str] | None = None,
    compiled_bundle: CompiledSqlBundle | None = None,
) -> MetamorphicRelationResult:
    """MR-2: Assert k-step replay has zero delta and disjoint append is monotonic."""
    b = compiled_bundle or SqlGlotVaultCompiler("duckdb_local").compile(ir)
    al, dml, da = b.physical_aliases, _norm_dml(dml_override, ir, b), disjoint_append_rows_by_table
    init_r = prepare_bronze_rows(ir, profiles, source_rows_by_table)
    app_r = prepare_bronze_rows(ir, profiles, da, tag="" if da is not None else "MR2_APPEND")
    conn, bad = open_duckdb_conn(), dict[str, str]()
    try:
        run_vault_batch(conn, ir, b, init_r, dml)
        base, z2 = _snap(conn, ir, al, norm=False, pits=True)
        for step in range(max(1, k_replays)):
            exec_statements(conn, dml)
            rep, _ = _snap(conn, ir, al, norm=False, pits=True)
            for k, r0 in base.items():
                if rep[k] != r0:
                    bad.setdefault(k, f"replay_{step + 1} ({len(r0)}->{len(rep[k])})")
        run_vault_batch(conn, ir, b, app_r, dml, init_ddl=False)
        after, _ = _snap(conn, ir, al, norm=False, pits=True)
    finally:
        conn.close()
    tids = {t for t, rs in app_r.items() if rs}
    fed = {s.sat_name for s in ir.satellites if s.source_table_id in tids} | {
        nm for nm, bds in (
            *((h.hub_name, h.source_bindings) for h in ir.hubs),
            *((k.link_name, k.source_bindings) for k in ir.links),
        ) if tids & {y.table_id for y in bds}
    }
    for k in sorted(z2):
        n0, n1 = len(base[k]), len(after[k])
        if not (Counter(base[k]) <= Counter(after[k])):
            bad.setdefault(k, f"non-monotonic ({n0}->{n1})")
        elif k in fed and n1 <= n0:
            bad.setdefault(k, f"no growth ({n0})")
    return _res("MR-2", bad, len(base), "MR-2 violation")


def _rev_cols(cols: Sequence[IRField], ns: set[str]) -> list[IRField]:
    oc = [c for c in cols if c.name not in ns] + [c for c in cols if c.name in ns][::-1]
    return [c.model_copy(update={"field_id": i}) for i, c in enumerate(oc, 1)]


def _permute_ir(ir: CertifiedVaultIR) -> CertifiedVaultIR:
    return ir.model_copy(update={
        "satellites": [
            s.model_copy(update={
                "attributes": s.attributes[::-1],
                "columns": _rev_cols(s.columns, {a.name for a in s.attributes}),
                "hash_recipe": hr.model_copy(update={"source_columns": hr.source_columns[::-1]})
                if (hr := s.hash_recipe) else None,
            }) for s in ir.satellites
        ],
        "staging_views": [
            sv.model_copy(update={"hash_recipes": [
                r.model_copy(update={"source_columns": r.source_columns[::-1]})
                if r.recipe_kind == "SAT_HASH_DIFF" else r for r in sv.hash_recipes
            ]}) for sv in ir.staging_views
        ],
        "business_rule_sats": [
            bv.model_copy(update={
                "computed_fields": bv.computed_fields[::-1],
                "columns": _rev_cols(bv.columns, {f.name for f in bv.computed_fields}),
            }) for bv in ir.business_rule_sats
        ],
    })


def _sat_hashes(
    conn: duckdb.DuckDBPyConnection, ir: CertifiedVaultIR, al: Mapping[str, str]
) -> _Snap:
    _, _, es = planned_exclusion_sets(ir)
    tgts = [
        *((s.sat_name, s.zone_id, [s.columns[0].name, *s.child_dependent_keys])
          for s in ir.satellites if s.sat_name not in es and s.sat_kind != "ESAT"),
        *((bv.sat_name, bv.zone_id, [bv.parent_hk_col]) for bv in ir.business_rule_sats),
    ]
    out: _Snap = {}
    for name, zone, keys in tgts:
        ks = ", ".join(_q(k) for k in keys)
        fq = qualify_name(zone, name, al)
        _, rs = _qrows(conn, f"SELECT {ks}, hash_diff FROM {fq} ORDER BY {ks}, load_dts")
        out[name] = [tuple(_norm(v) for v in r) for r in rs]
    return out


def _sat_err(
    conn: duckdb.DuckDBPyConnection, so: CertifiedSatelliteSpec, sp: CertifiedSatelliteSpec,
    ir: CertifiedVaultIR, al: Mapping[str, str], dhex: set[str],
) -> str | None:
    stg = next((v for v in ir.staging_views if v.source_table_id == so.source_table_id), None)
    brz = next((b for b in ir.bronze_tables if b.source_table_id == so.source_table_id), None)
    hro, hrp = so.hash_recipe, sp.hash_recipe
    if not hro or not hrp or not brz or not (cols := hro.source_columns):
        return None
    ct = {c.name: c.logical_type for c in (*brz.columns, *so.columns)}
    fq = qualify_name("Z1" if stg else "Z0", stg.view_name if stg else brz.table_name, al)
    shrs = stg.hash_recipes if stg else ()
    if (
        not hro.sort_alphabetically
        or any(r.recipe_kind == "SAT_HASH_DIFF" and not r.sort_alphabetically for r in shrs)
    ) and len(cols) >= 2:
        ts = [
            encode_token_sql(
                format_scalar_sql(_q(c), ct.get(c, "UTF8_STRING"), "duckdb"), "duckdb"
            )
            for c in cols
        ]
        h0, h1 = (sha256_binary_sql(" || '|' || ".join(x), "duckdb") for x in (ts, ts[::-1]))
        df = conn.execute(f"SELECT COUNT(*) FROM {fq} WHERE {h0} <> {h1}").fetchone()
        if df and int(df[0]) > 0:
            return "sort_alphabetically=False hash_diff drift on permutation"
    cnames, rows = _qrows(conn, f"SELECT * FROM {fq}")
    smap = stg.col_lineage_mappings if stg else {}
    for row in rows:
        raw = dict(zip(cnames, row, strict=True))
        rd = {c: raw.get(c, raw.get(smap.get(c, c))) for c in cols}
        ho, hp = (execute_hash_recipe(h, rd, column_types=ct) for h in (hro, hrp))
        if ho != hp or (dhex and ho not in dhex):
            return f"hash_diff drift ({ho[:12]} vs {hp[:12]})"
    return None


def probe_mr3_attribute_order_hash_diff_invariance(
    ir: CertifiedVaultIR, profiles: Sequence[SourceProfile] = (),
    *, source_rows_by_table: _Rows = None,
    compiled_bundle: CompiledSqlBundle | None = None,
) -> MetamorphicRelationResult:
    """MR-3: Assert reversed attribute declarations yield identical 32-byte hash_diff."""
    ip, comp = _permute_ir(ir), SqlGlotVaultCompiler("duckdb_local")
    bo, bp = (compiled_bundle or comp.compile(ir)), comp.compile(ip)
    rows = prepare_bronze_rows(ir, profiles, source_rows_by_table)
    co, cp = open_duckdb_conn(), open_duckdb_conn()
    try:
        run_vault_batch(co, ir, bo, rows, bo.dml_statements)
        run_vault_batch(cp, ip, bp, rows, bp.dml_statements)
        alo = bo.physical_aliases
        ho, hp = _sat_hashes(co, ir, alo), _sat_hashes(cp, ip, bp.physical_aliases)
        bad = {k: "orig vs permuted hash_diff mismatch" for k, v in ho.items() if v != hp.get(k)}
        ps, (_, _, es) = {s.sat_name: s for s in ip.satellites}, planned_exclusion_sets(ir)
        for so in ir.satellites:
            if so.sat_name not in es and so.sat_kind != "ESAT":
                dhex = {r[-1][1] for r in ho.get(so.sat_name, ()) if r[-1][0] == 1}
                if err := _sat_err(co, so, ps[so.sat_name], ir, alo, dhex):
                    bad.setdefault(so.sat_name, err)
    finally:
        co.close()
        cp.close()
    return _res("MR-3", bad, len(ho), "MR-3 hash_diff drift")


def run_metamorphic_suite(
    ir: CertifiedVaultIR, profiles: Sequence[SourceProfile] = (), *,
    source_rows_by_table: _Rows = None, disjoint_append_rows_by_table: _Rows = None,
    k_replays: int = 3,
) -> MetamorphicSuiteReport:
    """Run MR-1..MR-3 and return MetamorphicSuiteReport."""
    sr = source_rows_by_table
    res = {
        "MR-1": probe_mr1_permutation_and_microbatch_invariance(
            ir, profiles, source_rows_by_table=sr
        ),
        "MR-2": probe_mr2_k_step_idempotency_and_monotonic_append(
            ir, profiles, source_rows_by_table=sr,
            disjoint_append_rows_by_table=disjoint_append_rows_by_table, k_replays=k_replays,
        ),
        "MR-3": probe_mr3_attribute_order_hash_diff_invariance(
            ir, profiles, source_rows_by_table=sr
        ),
    }
    return MetamorphicSuiteReport(all_passed=all(r.passed for r in res.values()), results=res)


__all__ = [
    "open_duckdb_conn",
    "prepare_bronze_rows",
    "probe_mr1_permutation_and_microbatch_invariance",
    "probe_mr2_k_step_idempotency_and_monotonic_append",
    "probe_mr3_attribute_order_hash_diff_invariance",
    "run_metamorphic_suite",
    "run_vault_batch",
]

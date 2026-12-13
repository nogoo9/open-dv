"""Satellite DV-DYN-004 remediation probes and per-rule source-table resolution.

Strictly Layer 2a: imports only opendv.models, duckdb, ddl_builders, stdlib.
"""

from __future__ import annotations

import hashlib
import itertools
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import duckdb

from opendv.models.diagnostics import RealDataCheckStatus, RealDataRuleResult
from opendv.models.modeling_preferences import SURROGATE_BK_RE, RemediationHint
from opendv.models.pii_tokenizer import PII_TOKEN_RE
from opendv.models.sources import ColumnProfile
from opendv.models.vault_ir import ArrayType, DecimalType, MapType, PortableLogicalType, StructType
from opendv.models.vault_ir_certified import (
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    StagingViewSpec,
)
from opendv.storage.sql_compiler.ddl_builders import (
    is_pit_bridge_excluded,
    planned_exclusion_sets,
)
from opendv.storage.sql_compiler.ddl_builders import (
    quote_ident as _qi,
)

_TEMPORAL_COL_RE = re.compile(
    r"(?i)(?:^|_)(?:load_dts|applied_dts|effective_from|effective_to|"
    r"valid_from|valid_to|created_at|updated_at|modified_at|changed_at|deleted_at|"
    r"ts|dts|date|timestamp)$"
)
_EXCLUDED_TEMP = frozenset(
    {
        "load_dts",
        "etl_snapshot_ts",
        "ingested_at",
        "created_at",
        "created_dts",
        "effective_to",
        "valid_to",
        "eff_to",
        "end_date",
        "end_dts",
    }
)
_BITEMP_RANK = {
    "applied_dts": 0,
    "effective_from": 1,
    "effective_dts": 2,
    "effective_date": 3,
    "valid_from": 4,
    "valid_from_dts": 5,
    "as_of_date": 6,
    "as_of_dts": 7,
    "business_date": 8,
    "observation_date": 9,
    "changed_at": 10,
    "modified_at": 11,
    "updated_at": 12,
}
_SKIP_CDK_TYPES = ("DATE32", "TIMESTAMP_UTC_US", "FIXED_BINARY_32", "BOOLEAN", "JSON_DOCUMENT")


def _scalar_count(conn: duckdb.DuckDBPyConnection, sql: str) -> int:
    row = conn.execute(sql).fetchone()
    return int(row[0]) if row else 0


def _is_unique_with_cols(
    conn: duckdb.DuckDBPyConnection,
    table_sql: str,
    cols: Sequence[str],
    grp_sql: str,
    agg_expr: str,
) -> bool:
    for col in cols:
        if _scalar_count(conn, f"SELECT COUNT({col}) FROM {table_sql}") == 0:
            return False
    cols_sql = ", ".join(cols)
    q = (
        f"SELECT COUNT(*) FROM (SELECT 1 FROM {table_sql} "
        f"GROUP BY {grp_sql}, {cols_sql} HAVING {agg_expr} > 1)"
    )
    return _scalar_count(conn, q) == 0


def _is_unique_with_col(
    conn: duckdb.DuckDBPyConnection, table_sql: str, col: str, grp_sql: str, agg_expr: str
) -> bool:
    return _is_unique_with_cols(conn, table_sql, [col], grp_sql, agg_expr)


def probe_bitemporal_applied_dts(
    conn: duckdb.DuckDBPyConnection,
    sat: CertifiedSatelliteSpec,
    sf: str,
    g_cols: str,
    stg: StagingViewSpec | None,
    stg_ctx: tuple[str, str, str, str],
) -> tuple[str, RemediationHint] | None:
    """Probe non-bitemporal Satellite temporal columns for a unique `applied_dts_col`."""
    stg_f, stg_g, stg_w, hd_c = stg_ctx
    sat_sb = (
        next((b for b in sat.source_bindings if b.table_id == stg.source_table_id), None)
        if stg
        else None
    )
    cmaps = sat_sb.col_mappings if sat_sb else {}
    sat_col_types = {c.name: c.logical_type for c in sat.columns}
    attr_types = {a.name: a.logical_type for a in sat.attributes}
    stg_field_types = {f.name: f.logical_type for f in stg.projected_fields} if stg else {}
    stg_names = (
        set(stg_field_types)
        | set(stg.col_lineage_mappings)
        | {r.target_col for r in stg.hash_recipes}
        if stg
        else set()
    )
    p_hk = sat.columns[0].name
    sys_cols = {p_hk, "rec_src", "hash_diff", hd_c}

    raw_names = [a.name for a in sat.attributes] + [c.name for c in sat.columns]
    if stg is not None:
        raw_names.extend(f.name for f in stg.projected_fields)
        raw_names.extend(stg.col_lineage_mappings.keys())

    candidates: list[str] = []
    for name in dict.fromkeys(raw_names):
        if name in sys_cols or name.lower() in _EXCLUDED_TEMP:
            continue
        ltype = attr_types.get(name) or sat_col_types.get(name) or stg_field_types.get(name)
        if not (_TEMPORAL_COL_RE.search(name) or ltype in ("TIMESTAMP_UTC_US", "DATE32")):
            continue
        candidates.append(name)

    candidates.sort(key=lambda c: (_BITEMP_RANK.get(c.lower(), len(_BITEMP_RANK)), c.lower(), c))
    sat_cols = set(sat_col_types)
    for col in candidates:
        sc = col if col in stg_names else cmaps.get(col, col)
        in_stg = stg is not None and (sc in stg_names or sc in cmaps.values())
        in_sat = col in sat_cols
        if stg is not None:
            if not in_stg:
                continue
            stg_agg = (
                f"COUNT(DISTINCT src.{_qi(hd_c)})"
                if (sat.hash_recipe is not None or hd_c in stg_names)
                else "COUNT(*)"
            )
            if not _is_unique_with_col(
                conn,
                f"{stg_f} AS src WHERE {stg_w}",
                f"src.{_qi(sc)}",
                stg_g,
                stg_agg,
            ):
                continue
        elif not in_sat:
            continue
        if in_sat and not _is_unique_with_col(conn, sf, _qi(col), g_cols, "COUNT(*)"):
            continue
        return col, RemediationHint(
            gate="V6",
            rule_id="DV-DYN-004",
            entity_name=sat.sat_name,
            waivable=False,
            suggested_fix=(
                f"Configure {sat.sat_name} with is_bitemporal=True, "
                f"applied_dts_col='{col}' (restores uniqueness per {p_hk})."
            ),
        )
    return None


def find_candidate_cdk(
    conn: duckdb.DuckDBPyConnection,
    sat: CertifiedSatelliteSpec,
    sf: str,
    g_cols: str,
    stg: StagingViewSpec | None,
    stg_ctx: tuple[str, str, str, str],
    dup_flags: tuple[bool, bool],
    col_profs: Mapping[str, ColumnProfile],
) -> list[str] | None:
    """Find 1..3 non-temporal, non-surrogate columns restoring Satellite uniqueness."""
    stg_f, stg_g, stg_w, hd_c = stg_ctx
    sat_dup, stg_dup = dup_flags
    sat_sb = (
        next((b for b in sat.source_bindings if b.table_id == stg.source_table_id), None)
        if stg
        else None
    )
    cmaps = sat_sb.col_mappings if sat_sb else {}
    stg_names = (
        {f.name for f in stg.projected_fields}
        | set(stg.col_lineage_mappings)
        | {r.target_col for r in stg.hash_recipes}
        if stg
        else set()
    )
    sys_cols = {sat.columns[0].name, "load_dts", "rec_src", "hash_diff"} | (
        {sat.applied_dts_col} if sat.applied_dts_col else set()
    )
    sat_cols = {c.name for c in sat.columns}
    eligible: list[tuple[str, str]] = []
    for a in sat.attributes:
        if (
            a.name in sys_cols
            or _TEMPORAL_COL_RE.search(a.name)
            or a.logical_type in _SKIP_CDK_TYPES
            or isinstance(a.logical_type, (ArrayType, MapType, StructType))
            or SURROGATE_BK_RE.match(a.name)
            or ((cp := col_profs.get(a.name)) is not None and cp.surrogate_score >= 0.75)
        ):
            continue
        sc = a.name if a.name in stg_names else cmaps.get(a.name, a.name)
        if stg_dup and stg is not None and sc not in stg_names and sc not in cmaps.values():
            continue
        if sat_dup and a.name not in sat_cols:
            continue
        eligible.append((a.name, sc))
        if len(eligible) >= 12:
            break

    for k in (1, 2, 3):
        if k > len(eligible):
            break
        for combo in itertools.combinations(eligible, k):
            attr_names = [name for name, _ in combo]
            if stg_dup and stg is not None:
                stg_cols = [f"src.{_qi(sc)}" for _, sc in combo]
                if not _is_unique_with_cols(
                    conn,
                    f"{stg_f} AS src WHERE {stg_w}",
                    stg_cols,
                    stg_g,
                    f"COUNT(DISTINCT src.{_qi(hd_c)})",
                ):
                    continue
            if sat_dup:
                sat_c = [_qi(name) for name in attr_names]
                if not _is_unique_with_cols(conn, sf, sat_c, g_cols, "COUNT(*)"):
                    continue
            return attr_names
    return None


def collect_rule_source_table_ids(ir: CertifiedVaultIR) -> dict[str, list[str]]:
    """Map each DV-DYN rule ID to the source table IDs its evaluation depends on."""
    planned_hubs, excluded_links, excluded_sats = planned_exclusion_sets(ir)
    hubs = [h for h in ir.hubs if h.hub_name not in planned_hubs]
    links = [lk for lk in ir.links if lk.link_name not in excluded_links]
    sats = [s for s in ir.satellites if s.sat_name not in excluded_sats]

    ent_tids: dict[str, list[str]] = {}
    for h in hubs:
        ent_tids[h.hub_name] = [sb.table_id for sb in h.source_bindings]
    for lk in links:
        ent_tids[lk.link_name] = [sb.table_id for sb in lk.source_bindings]
    for s in sats:
        tids = [sb.table_id for sb in s.source_bindings]
        if s.source_table_id:
            tids.append(s.source_table_id)
        ent_tids[s.sat_name] = list(dict.fromkeys(tids))

    hub_tids = [t for h in hubs for t in ent_tids[h.hub_name]]
    lnk_tids = [t for lk in links for t in ent_tids[lk.link_name]]
    sat_tids = [t for s in sats for t in ent_tids[s.sat_name]]
    non_mas_tids = [
        t
        for s in sats
        if s.sat_kind in ("STANDARD", "PII", "EXT") and not s.child_dependent_keys
        for t in ent_tids[s.sat_name]
    ]
    mas_tids = [
        t
        for s in sats
        if s.sat_kind == "MAS" or bool(s.child_dependent_keys)
        for t in ent_tids[s.sat_name]
    ]
    sat_hd_tids = [
        t
        for s in sats
        if s.sat_kind != "ESAT" and s.hash_recipe is not None
        for t in ent_tids[s.sat_name]
    ]
    non_sal_lnk_tids = [
        t for lk in links if lk.link_kind != "SAME_AS" for t in ent_tids[lk.link_name]
    ]
    bronze_tids = [b.source_table_id for b in ir.bronze_tables]
    esat_tids = [t for s in sats if s.sat_kind == "ESAT" for t in ent_tids[s.sat_name]]

    excluded_roots = planned_hubs | excluded_links | excluded_sats
    d14_tids: list[str] = []
    for pb in ir.pit_bridges:
        if not is_pit_bridge_excluded(pb, planned_hubs, excluded_links):
            for name in (
                pb.root_hub,
                *pb.target_satellites_or_links,
                *(h.link_name for h in pb.hops),
            ):
                d14_tids.extend(ent_tids.get(name, ()))
    for mart in ir.information_marts:
        if mart.root_entity not in excluded_roots:
            for name in (mart.root_entity, *mart.joined_entities):
                d14_tids.extend(ent_tids.get(name, ()))

    pits = [
        pb
        for pb in ir.pit_bridges
        if not is_pit_bridge_excluded(pb, planned_hubs, excluded_links)
        and pb.object_kind == "PIT"
    ]
    if pits:
        d15_tids = [
            t
            for pb in pits
            for name in (pb.root_hub, *pb.target_satellites_or_links)
            for t in ent_tids.get(name, ())
        ]
    elif any(s.is_bitemporal for s in sats):
        d15_tids = bronze_tids
    else:
        d15_tids = []

    return {
        "DV-DYN-001": hub_tids,
        "DV-DYN-002": [*hub_tids, *lnk_tids],
        "DV-DYN-003": lnk_tids,
        "DV-DYN-004": non_mas_tids,
        "DV-DYN-005": mas_tids,
        "DV-DYN-008": sat_hd_tids,
        "DV-DYN-009": [*hub_tids, *lnk_tids, *sat_tids],
        "DV-DYN-010": [*hub_tids, *non_sal_lnk_tids],
        "DV-DYN-011": sat_hd_tids,
        "DV-DYN-012": bronze_tids,
        "DV-DYN-013": esat_tids,
        "DV-DYN-014": d14_tids,
        "DV-DYN-015": d15_tids,
    }


def project_pii_token_for_type(val: Any, ltype: PortableLogicalType | str) -> Any:
    """Map `<PII:16hex>` deterministically to a valid scalar matching unmodified IR type."""
    if not isinstance(val, str) or not PII_TOKEN_RE.fullmatch(val):
        return val
    h = int.from_bytes(bytes.fromhex(val[5:21]), "big")
    if ltype == "UTF8_STRING":
        return val
    if ltype == "INT32":
        return 100_000 + (h % 2_000_000_000)
    if ltype == "INT64":
        return 100_000_000 + (h % 9_000_000_000_000)
    if isinstance(ltype, DecimalType):
        return Decimal(h % (10 ** min(ltype.precision, 12))).scaleb(-ltype.scale)
    if ltype == "FLOAT64":
        return float((h % 100_000) / 100.0)
    if ltype == "DATE32":
        return date(1970, 1, 1) + timedelta(days=h % 20_000)
    if ltype == "TIMESTAMP_UTC_US":
        return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=h % 1_700_000_000)
    if ltype == "BOOLEAN":
        return bool(h & 1)
    if ltype == "JSON_DOCUMENT":
        return f'"{val}"'
    if ltype == "FIXED_BINARY_32":
        return hashlib.sha256(val.encode("utf-8")).digest()
    if isinstance(ltype, ArrayType):
        return [project_pii_token_for_type(val, ltype.element_type)]
    if isinstance(ltype, MapType):
        return {
            project_pii_token_for_type(val, ltype.key_type): project_pii_token_for_type(
                val, ltype.value_type
            )
        }
    if isinstance(ltype, StructType):
        return {sf.name: project_pii_token_for_type(val, sf.field_type) for sf in ltype.fields}
    return val


def suggest_sat_004_remediation(
    conn: duckdb.DuckDBPyConnection,
    sat: CertifiedSatelliteSpec,
    sf: str,
    g_cols: str,
    stg: StagingViewSpec | None,
    stg_ctx: tuple[str, str, str, str],
    dup_flags: tuple[bool, bool],
    col_profs: Mapping[str, ColumnProfile],
) -> tuple[str | None, dict[str, str | int | float | None] | None]:
    """Probe bitemporal `applied_dts_col` first, then fall back to MAS `child_dependent_keys`."""
    if not sat.is_bitemporal:
        bitemp_hit = probe_bitemporal_applied_dts(conn, sat, sf, g_cols, stg, stg_ctx)
        if bitemp_hit is not None:
            col, hint = bitemp_hit
            return hint.suggested_fix, {
                "rule_id": "DV-DYN-004",
                "entity_name": sat.sat_name,
                "candidate_applied_dts_col": col,
                "remediation_hint": hint.suggested_fix,
            }
    cdk_cols = find_candidate_cdk(conn, sat, sf, g_cols, stg, stg_ctx, dup_flags, col_profs)
    if cdk_cols is not None:
        p_hk = sat.columns[0].name
        cols_repr = "[" + ", ".join(f"'{c}'" for c in cdk_cols) + "]"
        hint = RemediationHint(
            gate="V6",
            rule_id="DV-DYN-004",
            entity_name=sat.sat_name,
            waivable=False,
            suggested_fix=(
                f"Promote {sat.sat_name} to sat_kind='MAS' with "
                f"child_dependent_keys={cols_repr} (restores uniqueness per {p_hk})."
            ),
        )
        return hint.suggested_fix, {
            "rule_id": "DV-DYN-004",
            "entity_name": sat.sat_name,
            "candidate_cdk": ",".join(cdk_cols),
            "remediation_hint": hint.suggested_fix,
        }
    return None, None


def make_rule_result(
    status: RealDataCheckStatus,
    detail: str,
    counts: dict[str, int],
    consequence: str | None = None,
    verified_edges: Sequence[str] = (),
    skipped_edges: Sequence[str] = (),
) -> RealDataRuleResult:
    """Build a `RealDataRuleResult` with canonical verified/skipped edge lists."""
    return RealDataRuleResult(
        status=status,
        detail=detail,
        table_row_counts=counts,
        consequence=consequence,
        verified_edges=list(verified_edges),
        skipped_edges=list(skipped_edges),
    )


def build_edge_rule_result(
    ex: int,
    sk: int,
    fl: int,
    ok: bool,
    pass_st: RealDataCheckStatus,
    counts: dict[str, int],
    label: str,
    tag: str,
    conseq: str,
    verified_edges: Sequence[str] = (),
    skipped_edges: Sequence[str] = (),
) -> RealDataRuleResult:
    """Summarize per-edge RI check outcomes into a `RealDataRuleResult`."""
    if fl > 0:
        return make_rule_result(
            "FAIL",
            f"{label} failed on {fl}/{ex} edge(s) ({sk} skipped).",
            counts,
            verified_edges=verified_edges,
            skipped_edges=skipped_edges,
        )
    if sk > 0:
        return make_rule_result(
            "SKIPPED_PARTIAL_SAMPLE",
            f"{ex} edge(s) passed ({tag}), {sk} skipped.",
            counts,
            conseq,
            verified_edges=verified_edges,
            skipped_edges=skipped_edges,
        )
    st: RealDataCheckStatus = pass_st if ex == 0 else ("PASS_FULL" if ok else "PASS_SAMPLE_BOUNDED")
    return make_rule_result(
        st,
        f"All {ex} edge(s) passed ({tag}).",
        counts,
        verified_edges=verified_edges,
        skipped_edges=skipped_edges,
    )


__all__ = [
    "build_edge_rule_result",
    "collect_rule_source_table_ids",
    "find_candidate_cdk",
    "make_rule_result",
    "probe_bitemporal_applied_dts",
    "project_pii_token_for_type",
    "suggest_sat_004_remediation",
]

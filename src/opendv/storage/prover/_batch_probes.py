"""Batch-3 technical-churn DuckDB probes, counterexample PII masking, & split re-exports (`V6`).

Strictly Layer 2a: imports only opendv.models, duckdb, stdlib, and sibling prover/compiler helpers.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

import duckdb

from opendv.models.diagnostics import DiagnosticSeverity, VerifierDiagnostic
from opendv.models.pii_tokenizer import MASKED_PII_TOKEN
from opendv.models.policy import CEGAR_POLICY_SPECS, CegarPolicy
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.storage.prover._bitemporal_probes import (
    _bump_staging_clock,
    _bump_time_sql,
    _restore_staging_clock,
    _scalar_count,
    probe_batch4_bitemporal,
)
from opendv.storage.prover._dirty_probes import (
    probe_delimiter_and_utf8_parity,
    probe_dirty_bronze_canonicalization_parity,
)
from opendv.storage.sql_compiler._ddl_common import planned_exclusion_sets, qualify_name
from opendv.storage.sql_compiler._ddl_common import quote_ident as _qi
from opendv.storage.sql_compiler._federation_compiler import (
    FederationContext,
    qualify_federated_name,
    resolve_federation_context,
)
from opendv.storage.sql_compiler._sat_dml import build_sat_load_dml
from opendv.storage.sql_compiler.compiler import CompiledSqlBundle

_TECH_CHURN_RE = re.compile(
    r"(?i)(?:^|_)(?:etl_snapshot_ts|snapshot_ts|ingest_ts|ingestion_ts|load_ts|"
    r"etl_batch_id|batch_id|source_row_etag|etag|row_hash|updated_at|modified_at|created_at)$"
)


def mask_counterexamples(
    rows: Sequence[Mapping[str, Any]],
    pii_columns: set[str],
    *,
    limit: int = 5,
) -> list[dict[str, str | int | float | None]]:
    """Mask PII fields in diagnostic counterexample rows and normalize JSON types."""
    out: list[dict[str, str | int | float | None]] = []
    for row in list(rows)[:limit]:
        masked: dict[str, str | int | float | None] = {}
        for k, v in row.items():
            if k in pii_columns and v is not None:
                masked[k] = MASKED_PII_TOKEN
            elif v is None or isinstance(v, (str, int, float)):
                masked[k] = v
            elif isinstance(v, datetime):
                dt = v.replace(tzinfo=UTC) if v.tzinfo is None else v.astimezone(UTC)
                masked[k] = dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            elif isinstance(v, (bytes, bytearray, memoryview)):
                masked[k] = bytes(v).hex()
            else:
                masked[k] = str(v)
        out.append(masked)
    return out


def exec_statements(conn: duckdb.DuckDBPyConnection, stmts: Sequence[str]) -> None:
    """Execute a sequence of SQL statements against DuckDB."""
    for s in stmts:
        conn.execute(s)


def exec_bundle_ddl(conn: duckdb.DuckDBPyConnection, bundle: CompiledSqlBundle) -> None:
    """Execute optional DuckDB mounted-contract local stubs followed by bundle DDL statements."""
    if stubs_sql := bundle.files.get("00_mounted_stubs_local_only.sql"):
        conn.execute(stubs_sql)
    exec_statements(conn, bundle.ddl_statements)


def resolve_fed(ir: CertifiedVaultIR) -> FederationContext | None:
    """Return FederationContext when IR declares mounted contracts or logical ports."""
    return resolve_federation_context(ir) if (ir.mounted_contracts or ir.logical_ports) else None


def q_fed(
    zone_id: str,
    name: str,
    aliases: Mapping[str, str],
    ir: CertifiedVaultIR,
    fed: FederationContext | None,
) -> str:
    """Qualify local or mounted Hub/LogicalPort name for DuckDB proving."""
    return qualify_federated_name(zone_id, name, aliases, "duckdb", ir, fed=fed)


def detect_batch3_churn(
    conn: duckdb.DuckDBPyConnection,
    ir: CertifiedVaultIR,
    bundle: CompiledSqlBundle,
    pii_cols: set[str],
    *,
    policy: CegarPolicy = "balanced",
) -> list[VerifierDiagnostic]:
    """Batch 3 DV-AP-011 probe: advance technical columns with unchanged business attrs."""
    smells: list[VerifierDiagnostic] = []
    _, _, excluded_sats = planned_exclusion_sets(ir)
    bronze_by_tbl = {b.source_table_id: b for b in ir.bronze_tables}
    stg_by_tbl = {s.source_table_id: s for s in ir.staging_views}
    is_blocking = "DV-AP-011" in CEGAR_POLICY_SPECS[policy].blocking_v6b_rules
    churn_sev: DiagnosticSeverity = "WARN" if is_blocking else "ADVISORY"

    for sat in ir.satellites:
        if sat.sat_name in excluded_sats or sat.sat_kind == "ESAT" or sat.hash_recipe is None:
            continue
        tech_cols = [c for c in sat.hash_recipe.source_columns if _TECH_CHURN_RE.search(c)]
        if not tech_cols:
            continue
        bronze = bronze_by_tbl.get(sat.source_table_id)
        stg = stg_by_tbl.get(sat.source_table_id)
        if bronze is None or stg is None:
            continue
        b_full = qualify_name("Z0", bronze.table_name, bundle.physical_aliases)
        s_full = qualify_name(sat.zone_id, sat.sat_name, bundle.physical_aliases)

        before_cnt = _scalar_count(conn, f"SELECT COUNT(*) FROM {s_full}")
        staged_cnt = _scalar_count(conn, f"SELECT COUNT(*) FROM {b_full}")
        if staged_cnt == 0:
            continue

        for tc in tech_cols:
            fspec = next((c for c in bronze.columns if c.name == tc), None)
            if fspec is not None:
                q_tc = _qi(tc)
                expr = (
                    _bump_time_sql(
                        q_tc,
                        fspec.logical_type,
                        interval_sql="INTERVAL '1 hour'",
                        int_delta=1,
                        fallback_suffix="_v2",
                    )
                    if fspec.logical_type in ("TIMESTAMP_UTC_US", "INT32", "INT64")
                    else f"COALESCE({q_tc}, '') || '_v2'"
                )
                conn.execute(f"UPDATE {b_full} SET {q_tc} = {expr}")

        has_z0_dts = (
            any(c.name == "load_dts" for c in bronze.columns) and "load_dts" not in tech_cols
        )
        orig_sql = ""
        if has_z0_dts:
            ld_col = next(c for c in bronze.columns if c.name == "load_dts")
            ld_expr = _bump_time_sql(
                "load_dts",
                ld_col.logical_type,
                interval_sql="INTERVAL '1 hour'",
                int_delta=1,
                fallback_suffix="_v2",
            )
            conn.execute(f"UPDATE {b_full} SET load_dts = {ld_expr}")
        else:
            orig_sql = _bump_staging_clock(conn, ir, bundle.physical_aliases, sat.source_table_id)

        sat_dml = build_sat_load_dml(
            sat, stg, ir, bundle.dialect_profile, bundle.physical_aliases, bundle.stg_hd_col_map
        )
        exec_statements(conn, [sat_dml])
        _restore_staging_clock(conn, orig_sql)

        after_cnt = _scalar_count(conn, f"SELECT COUNT(*) FROM {s_full}")
        delta = max(0, after_cnt - before_cnt)
        ratio = delta / staged_cnt
        if ratio > 0.95:
            rel_s = conn.sql(f"SELECT * FROM {b_full} LIMIT 5")
            proj_s = [
                (
                    f'STRFTIME("{c}" AT TIME ZONE \'UTC\', \'%Y-%m-%dT%H:%M:%S.%fZ\') AS "{c}"'
                    if (dt_u := str(dt).upper()) in ("TIMESTAMP WITH TIME ZONE", "TIMESTAMPTZ")
                    else (
                        f'CAST("{c}" AS VARCHAR) AS "{c}"'
                        if "TIME ZONE" in dt_u or "TIMESTAMP" in dt_u
                        else f'"{c}"'
                    )
                )
                for c, dt in zip(rel_s.columns, rel_s.dtypes, strict=True)
            ]
            sample_q = conn.execute(
                f"SELECT {', '.join(proj_s)} FROM (SELECT * FROM {b_full} LIMIT 5) AS _sq"
            )
            col_names = [d[0] for d in (sample_q.description or ())]
            raw_samples = [dict(zip(col_names, r, strict=True)) for r in sample_q.fetchall()]
            smells.append(
                VerifierDiagnostic(
                    gate="V6",
                    rule_id="DV-AP-011",
                    severity=churn_sev,
                    entity_name=sat.sat_name,
                    waivable=True,
                    suggested_waiver_id=f"WAIV-AP011-{sat.sat_name}",
                    message=(
                        f"Technical churn probe on {sat.sat_name}: columns {tech_cols} caused "
                        f"{delta}/{staged_cnt} ({ratio * 100:.1f}%) spurious inserts (>95%)."
                    ),
                    counterexample_rows=mask_counterexamples(raw_samples, pii_cols),
                )
            )
    return smells


__all__ = [
    "MASKED_PII_TOKEN",
    "detect_batch3_churn",
    "exec_bundle_ddl",
    "exec_statements",
    "mask_counterexamples",
    "probe_batch4_bitemporal",
    "probe_delimiter_and_utf8_parity",
    "probe_dirty_bronze_canonicalization_parity",
    "q_fed",
    "resolve_fed",
]

"""Bounded :memory: DuckDB Z0->Z4 Sample-Row Proof trace runner (`POST .../vault/sample-proof`).

Strictly Layer 2a: imports ONLY opendv.models, opendv.storage.*, duckdb, and stdlib.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

import duckdb

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.pii_tokenizer import (
    MASKED_PII_TOKEN,
    PII_TOKEN_RE,
    detect_pii_in_column_name,
    detect_pii_in_value,
)
from opendv.models.sources import SourceProfile, TableProfile
from opendv.models.vault_ir import PortableLogicalType
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.wire_dtos_visibility import (
    SampleProofTableTrace,
    SampleRowAnnotation,
    SampleRowLineageLink,
)
from opendv.storage.prover._batch_probes import (
    exec_bundle_ddl,
    exec_statements,
    q_fed,
    resolve_fed,
)
from opendv.storage.prover._real_data_prover import project_pii_token_for_type
from opendv.storage.prover._row_insert import (
    collect_downstream_cast_types,
    insert_rows_duckdb,
    project_bronze_pii_for_downstream,
    seed_pass1_hub_rows_from_edges,
)
from opendv.storage.prover._sample_slice import (
    ZONE_ORDER,
    SampleSliceSelection,
    active_entities,
    select_dependency_closed_slice,
)
from opendv.storage.prover.duckdb_prover import open_duckdb_conn, scrub_prover_exception
from opendv.storage.prover.edge_batches import (
    _synthesize_rows_for_table,
    _table_eq_hints,
)
from opendv.storage.sql_compiler._ddl_common import qualify_name
from opendv.storage.sql_compiler.compiler import SqlGlotVaultCompiler


@dataclass(frozen=True, slots=True)
class SampleProofExecution:
    """Raw execution result from bounded DuckDB sample prover."""

    data_badge: Literal["REAL_SAMPLE", "SYNTHETIC_EDGE"]
    badge_label: str
    included_tables: list[str]
    truncated_neighbors: list[str]
    tables: list[SampleProofTableTrace]
    row_links: list[SampleRowLineageLink]
    elapsed_ms: int


def _collect_pii_columns_by_entity(
    scoped_ir: CertifiedVaultIR, profiles: Sequence[SourceProfile]
) -> dict[str, set[str]]:
    pii_by_tid: dict[str, set[str]] = {}
    for prof in profiles:
        for tbl in prof.tables:
            cols = pii_by_tid.setdefault(tbl.table_id, set())
            for cp in tbl.columns:
                if cp.pii_tags or detect_pii_in_column_name(cp.col_name):
                    cols.add(cp.col_name)

    res: dict[str, set[str]] = {}
    for b in scoped_ir.bronze_tables:
        cols = res.setdefault(b.table_name, set())
        cols.update(pii_by_tid.get(b.source_table_id, ()))
        for c in b.columns:
            if c.is_pii or detect_pii_in_column_name(c.name):
                cols.add(c.name)

    for stg in scoped_ir.staging_views:
        cols = res.setdefault(stg.view_name, set())
        src_pii = pii_by_tid.get(stg.source_table_id, set())
        for tgt_col, src_col in stg.col_lineage_mappings.items():
            if (
                src_col in src_pii
                or detect_pii_in_column_name(tgt_col)
                or detect_pii_in_column_name(src_col)
            ):
                cols.add(tgt_col)
        for pf in stg.projected_fields:
            if pf.is_pii or detect_pii_in_column_name(pf.name):
                cols.add(pf.name)

    ent_groups: list[tuple[Sequence[Any], Callable[[Any], str]]] = [
        (scoped_ir.hubs, lambda e: str(e.hub_name)),
        (scoped_ir.links, lambda e: str(e.link_name)),
        (scoped_ir.satellites, lambda e: str(e.sat_name)),
        (scoped_ir.information_marts, lambda e: str(e.view_name)),
    ]
    for entity_list, name_fn in ent_groups:
        for ent in entity_list:
            ename = name_fn(ent)
            cols = res.setdefault(ename, set())
            src_tid = getattr(ent, "source_table_id", None)
            src_pii = pii_by_tid.get(src_tid, set()) if src_tid else set()
            is_pii_sat = getattr(ent, "sat_kind", None) == "PII"
            for c in ent.columns:
                sys_col = c.name.startswith("hk_") or c.name in ("load_dts", "rec_src", "hash_diff")
                if (
                    (is_pii_sat and not sys_col)
                    or c.is_pii
                    or c.name in src_pii
                    or detect_pii_in_column_name(c.name)
                ):
                    cols.add(c.name)
            for df in getattr(ent, "attributes", ()):
                if df.is_pii:
                    cols.add(df.name)
    return res


def _json_scalar(val: Any) -> Any:
    if val is None or isinstance(val, (bool, int, str)):
        return val
    if isinstance(val, float):
        return val if val == val else None
    if isinstance(val, (Decimal, datetime, date)):
        return str(val) if isinstance(val, Decimal) else val.isoformat()
    if isinstance(val, (bytes, bytearray, memoryview)):
        return bytes(val).hex()
    if isinstance(val, list):
        return [_json_scalar(x) for x in val]
    if isinstance(val, dict):
        return {str(k): _json_scalar(v) for k, v in val.items()}
    return str(val)


def _sanitize_cell(col: str, val: Any, pii_cols: set[str]) -> tuple[Any, bool]:
    scalar = _json_scalar(val)
    is_col_pii = bool(col in pii_cols or detect_pii_in_column_name(col))
    if scalar is None:
        return None, is_col_pii
    if is_col_pii:
        return MASKED_PII_TOKEN, True
    if isinstance(scalar, str) and (
        PII_TOKEN_RE.search(scalar)
        or MASKED_PII_TOKEN in scalar
        or detect_pii_in_value(scalar)
    ):
        return MASKED_PII_TOKEN, True
    return scalar, False


def _row_annotation(row: Mapping[str, Any]) -> SampleRowAnnotation:
    rec_src = str(row.get("rec_src") or "").upper()
    load_dts = str(row.get("load_dts") or "")
    if rec_src == "SYSTEM_GHOST" or load_dts.startswith(("1900-01-01", "0001-01-01")):
        return "GHOST_RECORD"
    for k, v in row.items():
        if not k.startswith("hk_") or not isinstance(v, str):
            continue
        hv = v.lower().removeprefix("0x")
        if len(hv) >= 16 and set(hv) == {"0"}:
            return "ZERO_KEY_UNKNOWN"
        if len(hv) >= 16 and set(hv) == {"f"}:
            return "ZERO_KEY_MISSING"
    for v in row.values():
        if str(v) == "-1":
            return "ZERO_KEY_UNKNOWN"
        if str(v) == "-2":
            return "ZERO_KEY_MISSING"
    return "NORMAL"


def _compute_row_links(traces: Sequence[SampleProofTableTrace]) -> list[SampleRowLineageLink]:
    links: list[SampleRowLineageLink] = []
    for i in range(len(traces) - 1):
        src = traces[i]
        src_keys = [c for c in src.columns if c.startswith("hk_")]
        if not src_keys:
            continue
        for j in range(i + 1, len(traces)):
            dst = traces[j]
            if ZONE_ORDER[dst.zone] < ZONE_ORDER[src.zone]:
                continue
            shared_keys = [k for k in src_keys if k in dst.columns]
            if not shared_keys:
                continue
            via_key = shared_keys[0]
            for s_idx, s_row in enumerate(src.rows):
                s_val = s_row.get(via_key)
                if s_val is None or s_val == MASKED_PII_TOKEN:
                    continue
                matches = [
                    d_idx for d_idx, d_row in enumerate(dst.rows) if d_row.get(via_key) == s_val
                ]
                if matches:
                    links.append(
                        SampleRowLineageLink(
                            source_entity=src.entity_name,
                            source_row_idx=s_idx,
                            target_entity=dst.entity_name,
                            target_row_indices=matches,
                            via_key=via_key,
                        )
                    )
                    if len(links) >= 200:
                        return links
    return links


def run_entity_sample_proof(
    ir: CertifiedVaultIR,
    profiles: Sequence[SourceProfile],
    *,
    focus_entities: Sequence[str],
    source_rows_by_table: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    sample_data_mode: Literal["synthetic", "real_masked"] = "real_masked",
    max_rows_per_table: int = 15,
    max_tables: int = 20,
    timeout_seconds: float = 10.0,
) -> SampleProofExecution:
    """Execute bounded Z0->Z4 sample-row proof inside an isolated 128MB :memory: DuckDB."""
    started = time.perf_counter()
    selection = select_dependency_closed_slice(
        ir, focus_entities=focus_entities, max_tables=max_tables
    )
    scoped_ir = selection.scoped_ir
    active = active_entities(scoped_ir)
    bronze_tables = scoped_ir.bronze_tables

    use_real = (
        sample_data_mode == "real_masked"
        and source_rows_by_table is not None
        and any(bool(source_rows_by_table.get(b.source_table_id)) for b in bronze_tables)
    )
    badge: Literal["REAL_SAMPLE", "SYNTHETIC_EDGE"] = (
        "REAL_SAMPLE" if use_real else "SYNTHETIC_EDGE"
    )
    badge_label = (
        "Masked Real Source Sample"
        if use_real
        else "Synthetic Edge Data (No Local Sample Attached)"
    )

    bundle = SqlGlotVaultCompiler("duckdb_local").compile(scoped_ir)
    prof_by_tid: dict[str, TableProfile] = {
        tbl.table_id: tbl for p in profiles for tbl in p.tables
    }
    cast_targets = collect_downstream_cast_types(scoped_ir)
    eq_hints = _table_eq_hints(scoped_ir)
    pii_idx = 1
    synth_rows_by_tid: dict[str, list[dict[str, Any]]] = {}

    for b in bronze_tables:
        if use_real and source_rows_by_table is not None:
            raw_rows = list(source_rows_by_table.get(b.source_table_id, ()))[:max_rows_per_table]
            if raw_rows:
                synth_rows_by_tid[b.source_table_id] = [
                    {
                        c.name: project_pii_token_for_type(
                            project_bronze_pii_for_downstream(
                                r.get(c.name),
                                c.logical_type,
                                cast_targets.get((b.source_table_id, c.name)),
                            ),
                            c.logical_type,
                        )
                        for c in b.columns
                    }
                    for r in raw_rows
                ]
                continue
        col_defs: list[tuple[str, PortableLogicalType, bool]] = [
            (c.name, c.logical_type, c.nullable) for c in b.columns
        ]
        s_rows, pii_idx = _synthesize_rows_for_table(
            prof_by_tid.get(b.source_table_id),
            col_defs,
            pii_start_idx=pii_idx,
            eq_hints=eq_hints.get(b.source_table_id),
        )
        synth_rows_by_tid[b.source_table_id] = s_rows[: min(max_rows_per_table, 5)]

    if not use_real:
        seed_pass1_hub_rows_from_edges(scoped_ir, synth_rows_by_tid)
        for tid in list(synth_rows_by_tid):
            synth_rows_by_tid[tid] = synth_rows_by_tid[tid][:max_rows_per_table]

    conn = open_duckdb_conn(memory_limit="128MB", threads=2)
    timer = threading.Timer(timeout_seconds, conn.interrupt)
    timer.daemon = True
    timer.start()
    pii_cols_by_entity = _collect_pii_columns_by_entity(scoped_ir, profiles)
    traces: list[SampleProofTableTrace] = []
    try:
        exec_bundle_ddl(conn, bundle)
        for b in bronze_tables:
            b_rows = synth_rows_by_tid.get(b.source_table_id, ())
            if b_rows:
                b_full = qualify_name("Z0", b.table_name, bundle.physical_aliases)
                insert_rows_duckdb(conn, b_full, [c.name for c in b.columns], b_rows)
        exec_statements(conn, bundle.dml_statements)
        fed = resolve_fed(scoped_ir)

        for ename in selection.included_tables:
            zone, _, _ = active[ename]
            q_name = q_fed(zone, ename, bundle.physical_aliases, scoped_ir, fed)
            probe = conn.sql(f"SELECT * FROM {q_name} LIMIT 0")
            cols = [str(c) for c in probe.columns]
            proj: list[str] = []
            for c, t in zip(cols, probe.types, strict=True):
                q_c = '"' + c.replace('"', '""') + '"'
                proj.append(
                    f"CAST({q_c} AS TIMESTAMP) AS {q_c}" if "TIME ZONE" in str(t).upper() else q_c
                )
            select_list = ", ".join(proj) if proj else "*"
            rel = conn.sql(f"SELECT {select_list} FROM {q_name} LIMIT {int(max_rows_per_table)}")
            raw_tuples = rel.fetchall()
            ent_pii = pii_cols_by_entity.get(ename, set())
            masked_cols: set[str] = {
                c for c in cols if c in ent_pii or detect_pii_in_column_name(c)
            }
            rows_out: list[dict[str, Any]] = []
            annotations: dict[int, SampleRowAnnotation] = {}
            for r_idx, tup in enumerate(raw_tuples):
                raw_dict = dict(zip(cols, tup, strict=True))
                ann = _row_annotation(raw_dict)
                if ann != "NORMAL":
                    annotations[r_idx] = ann
                clean_row: dict[str, Any] = {}
                for c in cols:
                    sanitized, was_masked = _sanitize_cell(c, raw_dict[c], ent_pii)
                    if was_masked:
                        masked_cols.add(c)
                    clean_row[c] = sanitized
                rows_out.append(clean_row)
            traces.append(
                SampleProofTableTrace(
                    entity_name=ename,
                    zone=zone,
                    columns=cols,
                    rows=rows_out,
                    masked_cols=sorted(masked_cols),
                    row_annotations=annotations,
                )
            )
    except duckdb.Error as exc:
        raise OpenDVError(
            f"Sample-Row Proof execution failed: {scrub_prover_exception(str(exc))}",
            error_code=ErrorCode.VERIFICATION_GATE_FAILED,
        ) from exc
    finally:
        timer.cancel()
        conn.close()

    row_links = _compute_row_links(traces)
    elapsed_ms = max(0, int((time.perf_counter() - started) * 1000))
    return SampleProofExecution(
        data_badge=badge,
        badge_label=badge_label,
        included_tables=selection.included_tables,
        truncated_neighbors=selection.truncated_neighbors,
        tables=traces,
        row_links=row_links,
        elapsed_ms=elapsed_ms,
    )


__all__ = [
    "SampleProofExecution",
    "SampleSliceSelection",
    "run_entity_sample_proof",
    "select_dependency_closed_slice",
]

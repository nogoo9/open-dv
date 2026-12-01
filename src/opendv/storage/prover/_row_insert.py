"""Bulk DuckDB row insertion helpers for prover and local runner.

Strictly Layer 2a: imports duckdb, pyarrow, stdlib, and sql_compiler.ddl_builders.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import duckdb
import pyarrow as pa

from opendv.models.pii_tokenizer import MASKED_PII_TOKEN, PII_TOKEN_RE
from opendv.models.vault_ir import DecimalType, PortableLogicalType
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.storage.sql_compiler.ddl_builders import planned_exclusion_sets
from opendv.storage.sql_compiler.ddl_builders import quote_cols as _qc

_logger = logging.getLogger(__name__)


def _duckdb_sql_literal(val: Any) -> str:
    if val is None:
        return "NULL"
    if isinstance(val, bool):
        return "TRUE" if val else "FALSE"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        if val != val or val in (float("inf"), float("-inf")):
            raise ValueError(f"Non-finite float {val!r} cannot be inserted into DuckDB")
        return repr(val)
    if isinstance(val, Decimal):
        if not val.is_finite():
            raise ValueError(f"Non-finite Decimal {val!r} cannot be inserted into DuckDB")
        return format(val, "f")
    if isinstance(val, datetime):
        dt = val.replace(tzinfo=UTC) if val.tzinfo is None else val.astimezone(UTC)
        return f"TIMESTAMPTZ '{dt.isoformat()}'"
    if isinstance(val, date):
        return f"DATE '{val.isoformat()}'"
    if isinstance(val, (bytes, bytearray, memoryview)):
        return f"FROM_HEX('{bytes(val).hex()}')"
    if isinstance(val, Mapping):
        pairs = ", ".join(
            f"{_duckdb_sql_literal(k)}: {_duckdb_sql_literal(v)}" for k, v in val.items()
        )
        return f"MAP {{{pairs}}}"
    if isinstance(val, (list, tuple)):
        return f"[{', '.join(_duckdb_sql_literal(x) for x in val)}]"
    return "'" + str(val).replace("'", "''") + "'"


def _duckdb_cell_sql(val: Any, dtype_str: str) -> str:
    if val is None:
        return "NULL"
    if isinstance(val, (list, tuple, Mapping)):
        return f"CAST({_duckdb_sql_literal(val)} AS {dtype_str})"
    dt_u = dtype_str.upper()
    if isinstance(val, str) and dt_u.startswith(
        ("DECIMAL", "TIMESTAMPTZ", "TIMESTAMP WITH TIME ZONE", "DATE", "JSON", "BLOB")
    ):
        return f"CAST({_duckdb_sql_literal(val)} AS {dtype_str})"
    if isinstance(val, Decimal):
        return f"CAST({_duckdb_sql_literal(val)} AS {dtype_str})"
    return _duckdb_sql_literal(val)


def insert_rows_duckdb(
    conn: duckdb.DuckDBPyConnection,
    full_table: str,
    cols: Sequence[str],
    rows: Sequence[Mapping[str, Any]],
) -> None:
    """Insert row mappings into DuckDB using Arrow bulk load for large flat batches."""
    if not rows or not cols:
        return
    col_csv = _qc(cols)
    if any(isinstance(r.get(c), (list, tuple, Mapping)) for r in rows for c in cols):
        rel = conn.sql(f"SELECT {col_csv} FROM {full_table} LIMIT 0")
        dtypes = [str(dt) for dt in rel.dtypes]
        for start in range(0, len(rows), 200):
            chunk = rows[start : start + 200]
            tuples_sql = ", ".join(
                "("
                + ", ".join(
                    _duckdb_cell_sql(r.get(c), dt) for c, dt in zip(cols, dtypes, strict=True)
                )
                + ")"
                for r in chunk
            )
            conn.execute(f"INSERT INTO {full_table} ({col_csv}) VALUES {tuples_sql}")
        return
    if len(rows) > 100:
        tmp_name = "_odv_ins_tmp"
        cur = conn.cursor()
        try:
            tbl = pa.Table.from_pylist([{c: r.get(c) for c in cols} for r in rows])
            cur.register(tmp_name, tbl)
            cur.execute(f"INSERT INTO {full_table} ({col_csv}) SELECT {col_csv} FROM {tmp_name}")
            return
        except (
            pa.ArrowInvalid,
            pa.ArrowTypeError,
            pa.ArrowNotImplementedError,
            duckdb.Error,
        ) as exc:
            _logger.debug("Arrow bulk insert fallback for %s: %s", full_table, exc)
        finally:
            with contextlib.suppress(duckdb.Error):
                cur.unregister(tmp_name)
            with contextlib.suppress(duckdb.Error):
                cur.close()
    placeholders = ", ".join(["?"] * len(cols))
    sql = f"INSERT INTO {full_table} ({col_csv}) VALUES ({placeholders})"
    params = [[r.get(c) for c in cols] for r in rows]
    conn.executemany(sql, params)


def collect_downstream_cast_types(
    ir: CertifiedVaultIR,
) -> dict[tuple[str, str], PortableLogicalType]:
    """Map (source_table_id, src_col) to non-string downstream target types."""
    out: dict[tuple[str, str], PortableLogicalType] = {}
    for sat in ir.satellites:
        ctypes = {c.name: c.logical_type for c in sat.columns}
        for sb in sat.source_bindings:
            for canon, src in sb.col_mappings.items():
                if canon in ctypes and ctypes[canon] != "UTF8_STRING":
                    out[(sb.table_id, src)] = ctypes[canon]
    for lnk in ir.links:
        ctypes = {c.name: c.logical_type for c in lnk.columns}
        for sb in lnk.source_bindings:
            for canon, src in sb.col_mappings.items():
                if (
                    not canon.startswith("hk_")
                    and canon in ctypes
                    and ctypes[canon] != "UTF8_STRING"
                ):
                    out[(sb.table_id, src)] = ctypes[canon]
    return out


def project_bronze_pii_for_downstream(
    raw_val: Any,
    bronze_type: PortableLogicalType,
    target_type: PortableLogicalType | None,
) -> Any:
    """Coerce tokenized/masked PII in UTF8 Bronze when downstream target casts to typed scalar."""
    if (
        bronze_type != "UTF8_STRING"
        or target_type is None
        or target_type == "UTF8_STRING"
        or not isinstance(raw_val, str)
    ):
        return raw_val
    is_token = bool(PII_TOKEN_RE.fullmatch(raw_val))
    is_masked = is_token or raw_val == MASKED_PII_TOKEN or "<MASKED_PII" in raw_val
    if not is_masked:
        return raw_val
    seed_int = (
        int.from_bytes(bytes.fromhex(raw_val[5:21]), "big")
        if is_token
        else int.from_bytes(hashlib.sha256(raw_val.encode("utf-8")).digest()[:8], "big")
    )
    if target_type == "DATE32":
        return (date(1970, 1, 1) + timedelta(days=seed_int % 20_000)).isoformat()
    if target_type == "TIMESTAMP_UTC_US":
        dt = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=seed_int % 1_700_000_000)
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    if target_type == "INT32":
        return str(100_000 + (seed_int % 2_000_000_000))
    if target_type == "INT64":
        return str(100_000_000 + (seed_int % 9_000_000_000_000))
    if isinstance(target_type, DecimalType):
        scaled = Decimal(seed_int % (10 ** min(target_type.precision, 12))).scaleb(
            -target_type.scale
        )
        return str(scaled)
    if target_type == "BOOLEAN":
        return "true" if (seed_int & 1) else "false"
    return raw_val


def seed_pass1_hub_rows_from_edges(
    ir: CertifiedVaultIR,
    table_rows: dict[str, list[dict[str, Any]]],
) -> None:
    """Ensure Pass-1 synthetic Hub tables include BK tuples sampled on Link source tables."""
    planned_hubs, excluded_links, _ = planned_exclusion_sets(ir)
    hubs_by_name = {h.hub_name: h for h in ir.hubs if h.hub_name not in planned_hubs}
    stg_by_tbl = {s.source_table_id: s for s in ir.staging_views}
    bronze_by_tbl = {b.source_table_id: b for b in ir.bronze_tables}

    for lnk in ir.links:
        if lnk.link_name in excluded_links:
            continue
        hk_col = lnk.columns[0].name
        for sb in lnk.source_bindings:
            ltid = sb.table_id
            lrows = table_rows.get(ltid)
            if not lrows:
                continue
            recipe = sb.hash_recipe or lnk.hash_recipe
            if recipe is None and (lstg := stg_by_tbl.get(ltid)) is not None:
                recipe = next((r for r in lstg.hash_recipes if r.target_col == hk_col), None)
            specs_by_role = (
                {p.role_name: p for p in recipe.participant_specs if not p.is_degenerate}
                if recipe is not None
                else {}
            )
            for lp in lnk.participants:
                hub = hubs_by_name.get(lp.hub_name)
                if hub is None or not hub.source_bindings:
                    continue
                hub_tid = lp.target_hub_binding_table_id or hub.source_bindings[0].table_id
                hrows = table_rows.get(hub_tid)
                if not hrows:
                    continue
                hub_sb = next(
                    (hsb for hsb in hub.source_bindings if hsb.table_id == hub_tid),
                    hub.source_bindings[0],
                )
                hub_hk = hub.columns[0].name
                hub_recipe = hub_sb.hash_recipe or hub.hash_recipe
                if hub_recipe is None and (hstg := stg_by_tbl.get(hub_tid)) is not None:
                    hub_recipe = next(
                        (r for r in hstg.hash_recipes if r.target_col == hub_hk), None
                    )
                hub_bk_cols = (
                    list(hub_recipe.participant_specs[0].source_columns)
                    if hub_recipe is not None and hub_recipe.participant_specs
                    else []
                )
                if not hub_bk_cols:
                    hub_bk_cols = [
                        bk.col_name for bk in hub.business_keys if bk.table_id == hub_tid
                    ] or list(dict.fromkeys(hub_sb.col_mappings.values()))
                p_spec = specs_by_role.get(lp.role_name)
                lnk_src_cols = (
                    list(p_spec.source_columns)
                    if p_spec is not None and p_spec.source_columns
                    else [sb.col_mappings.get(c, c) for c in lp.source_col_names]
                )
                if not lnk_src_cols or len(lnk_src_cols) != len(hub_bk_cols):
                    continue
                hbronze = bronze_by_tbl.get(hub_tid)
                hcols_meta = {c.name: c for c in hbronze.columns} if hbronze is not None else {}
                if any(hc not in hcols_meta for hc in hub_bk_cols):
                    continue
                existing = {tuple(r.get(hc) for hc in hub_bk_cols) for r in hrows}
                for lrow in list(lrows):
                    vals = tuple(lrow.get(lc) for lc in lnk_src_cols)
                    if any(v is None for v in vals) or vals in existing:
                        continue
                    new_row = dict(hrows[0])
                    for hc, val in zip(hub_bk_cols, vals, strict=True):
                        new_row[hc] = val
                    if hub_tid == ltid:
                        for idx, lc in enumerate(lnk_src_cols):
                            if (
                                lc not in hub_bk_cols
                                and (lcol_meta := hcols_meta.get(lc)) is not None
                            ):
                                new_row[lc] = None if lcol_meta.nullable else vals[idx]
                    hrows.append(new_row)
                    existing.add(vals)


__all__ = [
    "collect_downstream_cast_types",
    "insert_rows_duckdb",
    "project_bronze_pii_for_downstream",
    "seed_pass1_hub_rows_from_edges",
]

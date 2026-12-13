"""Shared Satellite volatility and write-amplification estimation (Alg A.1 <-> V6b)."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence

from opendv.models.sources import ColumnProfile, TableProfile
from opendv.models.vault_ir import (
    ArrayType,
    DraftField,
    MapType,
    PortableLogicalType,
    StructType,
)

_HIGH_FREQ_HINT_RE_PREFIXES: tuple[str, ...] = ("daily_", "intraday_", "realtime_", "live_")
_STATIC_HINT_RE_SUFFIXES: tuple[str, ...] = ("_date", "_code")
_STATIC_HINT_SUBSTRS: tuple[str, ...] = ("_country", "_tier", "_cycle", "_family")
_BYTES_PER_MB = 1024 * 1024


def _logical_type_width(ltype: PortableLogicalType) -> float:
    """Estimate serialized byte width recursively for scalar and nested logical types."""
    if isinstance(ltype, StructType):
        return max(8.0, sum(_logical_type_width(sf.field_type) for sf in ltype.fields))
    if isinstance(ltype, ArrayType):
        return 4.0 * _logical_type_width(ltype.element_type)
    if isinstance(ltype, MapType):
        return 4.0 * (_logical_type_width(ltype.key_type) + _logical_type_width(ltype.value_type))
    if isinstance(ltype, str):
        if ltype in ("INT32", "DATE32", "BOOLEAN"):
            return 4.0
        if ltype in ("INT64", "TIMESTAMP_UTC_US"):
            return 8.0
    return 32.0


def _estimate_avg_width(field: DraftField, col_prof: ColumnProfile | None) -> float:
    """Estimate average serialized byte width of a Satellite attribute."""
    if col_prof is not None and col_prof.sample_values:
        lengths = [len(v.encode("utf-8")) for v in col_prof.sample_values if v is not None]
        if lengths:
            return max(8.0, float(sum(lengths)) / len(lengths))
    return _logical_type_width(field.logical_type)


def _infer_lambda(
    field: DraftField,
    table_id: str,
    cdc_volatility: Mapping[str, Mapping[str, float]] | None,
) -> float:
    """Infer daily change-rate lambda for a Satellite attribute."""
    if cdc_volatility and table_id in cdc_volatility:
        tmap = cdc_volatility[table_id]
        if field.name in tmap:
            return max(0.0, float(tmap[field.name]))
    if field.classification_tag:
        tag = field.classification_tag.upper()
        if tag.startswith("LAMBDA:"):
            raw = tag.split(":", 1)[1].strip()
            try:
                return max(0.0, float(raw))
            except ValueError:
                pass
        if tag == "HIGH_FREQ":
            return 0.5
        if tag == "STATIC":
            return 0.0005
    low_name = field.name.lower()
    if low_name.startswith(_HIGH_FREQ_HINT_RE_PREFIXES):
        return 0.5
    if low_name.endswith(_STATIC_HINT_RE_SUFFIXES) or any(
        sub in low_name for sub in _STATIC_HINT_SUBSTRS
    ):
        return 0.0005
    return 0.01


def estimate_sat_write_amplification(
    attributes: Sequence[DraftField],
    table_id: str,
    tbl_idx: Mapping[str, TableProfile],
    col_idx: Mapping[tuple[str, str], ColumnProfile],
    cdc_volatility: Mapping[str, Mapping[str, float]] | None,
    *,
    entity_counts: Mapping[str, int] | None = None,
    lambda_epsilon: float = 1e-6,
    high_freq_lambda: float = 0.05,
    include_high_freq: bool = False,
) -> tuple[float, float, float]:
    """Estimate (write_amp_bytes, max_lambda, log10_span) for Satellite attributes."""
    if not attributes:
        return 0.0, 0.0, 0.0
    tbl_prof = tbl_idx.get(table_id)
    n_entities = max(1, tbl_prof.row_count_est if tbl_prof else 1)
    if entity_counts and table_id in entity_counts:
        n_entities = max(n_entities, entity_counts[table_id])

    pairs = [(f, _infer_lambda(f, table_id, cdc_volatility)) for f in attributes]
    log_vals = [math.log10(lam + lambda_epsilon) for _, lam in pairs]
    log_span = (max(log_vals) - min(log_vals)) if len(log_vals) > 1 else 0.0
    max_lam = max(lam for _, lam in pairs)
    slow_bytes = sum(
        _estimate_avg_width(f, col_idx.get((table_id, f.name)))
        for f, lam in pairs
        if include_high_freq or lam <= high_freq_lambda
    )
    write_amp = float(n_entities) * max_lam * slow_bytes
    return write_amp, max_lam, log_span


__all__ = [
    "_BYTES_PER_MB",
    "_estimate_avg_width",
    "_infer_lambda",
    "_logical_type_width",
    "estimate_sat_write_amplification",
]

"""Shared Satellite volatility and write-amplification estimation (Alg A.1 <-> V6b)."""

from __future__ import annotations

from opendv.models.sat_volatility import (
    _BYTES_PER_MB,
    _estimate_avg_width,
    _infer_lambda,
    _logical_type_width,
    estimate_sat_write_amplification,
)

__all__ = [
    "_BYTES_PER_MB",
    "_estimate_avg_width",
    "_infer_lambda",
    "_logical_type_width",
    "estimate_sat_write_amplification",
]

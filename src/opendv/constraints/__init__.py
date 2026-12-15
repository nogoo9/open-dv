"""Layer-2 deterministic Data Vault Lock-In & Structural Constraints package."""

from __future__ import annotations

from opendv.constraints.engine import analyze_constraints, get_constraints_spec
from opendv.constraints.evo_guarantees import build_evo_guarantees, get_evo_catalog
from opendv.constraints.horizon_v8 import evaluate_horizon_v8
from opendv.constraints.surface import scan_fragility_surface

__all__ = [
    "analyze_constraints",
    "build_evo_guarantees",
    "evaluate_horizon_v8",
    "get_constraints_spec",
    "get_evo_catalog",
    "scan_fragility_surface",
]

"""Pinned BM25 matcher configuration models and loader for LexicalIndex (Layer-2a)."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

from pydantic import Field

from opendv.models.diagnostics import StrictModel
from opendv.models.errors import ErrorCode, OpenDVError


class LexicalWeightsConfig(StrictModel):
    """Per-field BM25 weights matching schemas/v2/bm25_fibo_v1.schema.json."""

    w_name: str
    w_syn: str
    w_def: str


class LexicalMatcherConfig(StrictModel):
    """Pinned BM25 matcher configuration loaded from schemas/v2/matchers/bm25_fibo_v1.json."""

    schema_url: str | None = Field(default=None, alias="$schema")
    matcher_id: str
    version: str
    k1: str
    b: str
    weights: LexicalWeightsConfig
    hit_gate_cap: str
    grounding_threshold: str
    conformance_hold_threshold: str = "0.8500"


def _find_default_bm25_config_path() -> Path | None:
    current: Path | None = Path(__file__).resolve().parent
    for _ in range(8):
        if current is None:
            break
        candidate = current / "schemas" / "v2" / "matchers" / "bm25_fibo_v1.json"
        if candidate.is_file():
            return candidate
        parent = current.parent
        if parent == current:
            break
        current = parent
    return None


def load_lexical_matcher_config(config_path: Path | str | None = None) -> LexicalMatcherConfig:
    """Load and validate LexicalMatcherConfig from schemas/v2/matchers/bm25_fibo_v1.json."""
    resolved = Path(config_path) if config_path is not None else _find_default_bm25_config_path()
    if resolved is not None:
        if not resolved.is_file():
            raise OpenDVError(
                f"BM25 matcher config not found: {resolved}",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        try:
            raw = json.loads(resolved.read_text(encoding="utf-8"))
            return LexicalMatcherConfig.model_validate(raw)
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            raise OpenDVError(
                f"Invalid BM25 matcher config at '{resolved}': {exc}",
                error_code=ErrorCode.INTERNAL_SERVER_ERROR,
            ) from exc

    return LexicalMatcherConfig(
        matcher_id="bm25_fibo_v1",
        version="1.0.0",
        k1="1.5",
        b="0.75",
        weights=LexicalWeightsConfig(w_name="2.5", w_syn="2.0", w_def="1.0"),
        hit_gate_cap="0.6400",
        grounding_threshold="0.6500",
        conformance_hold_threshold="0.8500",
    )


def load_conformance_hold_threshold(config_path: Path | str | None = None) -> Decimal:
    """Return pinned Enterprise Hub conformance Steward Hold cutoff from bm25_fibo_v1.json."""
    return Decimal(load_lexical_matcher_config(config_path).conformance_hold_threshold)


__all__ = [
    "LexicalMatcherConfig",
    "LexicalWeightsConfig",
    "_find_default_bm25_config_path",
    "load_conformance_hold_threshold",
    "load_lexical_matcher_config",
]

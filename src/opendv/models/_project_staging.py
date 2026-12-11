"""Pre-commit staging metadata models shared by project and visibility DTOs."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from opendv.models.diagnostics import StrictModel

ReviewFlagKind = Literal[
    "UNMATCHED_INLINE_ATTRIBUTE",
    "AMBIGUOUS_TABLE_MATCH",
    "PROSE_SCHEMA_CONTRADICTION",
]


class TentativeMatchSpec(StrictModel):
    """Non-key ambiguous (r8) column match metadata awaiting steward confirmation."""

    table_id: str
    col_name: str
    suggested_target_uri: str | None = None
    suggested_label: str
    confidence_point: float
    confidence_lower: float
    confidence_upper: float
    review_reason: str
    sample_values: list[str] = Field(default_factory=list)
    runner_ups: list[str] = Field(default_factory=list)


__all__ = [
    "ReviewFlagKind",
    "TentativeMatchSpec",
]

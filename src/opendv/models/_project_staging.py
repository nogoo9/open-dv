"""Pre-commit staging and workspace-trust metadata models shared by project DTOs."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Literal

from pydantic import Field

from opendv.models.diagnostics import StrictModel

REFERENCE_PACK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")

ReviewFlagKind = Literal[
    "UNMATCHED_INLINE_ATTRIBUTE",
    "AMBIGUOUS_TABLE_MATCH",
    "PROSE_SCHEMA_CONTRADICTION",
]


def validate_reference_pack_id(value: str | None) -> str | None:
    """Validate optional reference_pack_id slug against ^[a-z0-9][a-z0-9._-]{0,63}$."""
    if value is None:
        return None
    cleaned = value.strip()
    if not REFERENCE_PACK_ID_RE.fullmatch(cleaned) or ".." in cleaned:
        raise ValueError(
            "reference_pack_id must match ^[a-z0-9][a-z0-9._-]{0,63}$ without '..'"
        )
    return cleaned


class TrustedWorkspaceSpec(StrictModel):
    """Approved workspace override pack digest recorded in OS user-state settings."""

    workspace_root: str
    agent_pack_sha256: str
    trusted_at: str


def compute_workspace_agents_sha256(workspace_root: Path) -> str | None:
    """Compute canonical SHA-256 over .opendv/agents override SKILL.md and modeling guide."""
    override_root = workspace_root / ".opendv" / "agents"
    if not override_root.is_dir():
        return None
    candidates: list[Path] = [p for p in override_root.glob("*/SKILL.md") if p.is_file()]
    guide = override_root / "dv2-modeling-guide.md"
    if guide.is_file():
        candidates.append(guide)
    if not candidates:
        return None
    by_rel = {p.relative_to(override_root).as_posix(): p for p in candidates}
    hasher = hashlib.sha256()
    for rel in sorted(by_rel):
        text_lf = by_rel[rel].read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")
        hasher.update(rel.encode("utf-8") + b"\x00" + text_lf.encode("utf-8") + b"\x00")
    return hasher.hexdigest()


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
    "REFERENCE_PACK_ID_RE",
    "ReviewFlagKind",
    "TentativeMatchSpec",
    "TrustedWorkspaceSpec",
    "compute_workspace_agents_sha256",
    "validate_reference_pack_id",
]

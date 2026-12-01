"""Glossary term-id canonicalization and separator/case-insensitive reference resolution."""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence

from opendv.models.grounding_packets import BootstrapTermItem

_SEPARATORS = re.compile(r"[\s_\-]+")
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_REF_FIELDS = ("parent", "domain_entity", "target_entity", "identifies", "played_by")

TERM_ID_PROMPT_RULE = (
    "`term_id` values MUST be lowercase snake_case; `parent`, `domain_entity`, "
    "`target_entity`, `identifies`, `played_by` must equal another term's `term_id` exactly "
    "(keep `label` and `aliases` in their natural/physical case)."
)


def _norm(value: str) -> str:
    return _SEPARATORS.sub("", value).casefold()


def to_term_id(raw: str) -> str:
    """Canonical lowercase snake_case id (``CustomerDemographic`` -> ``customer_demographic``)."""
    return re.sub(r"[^a-z0-9]+", "_", _CAMEL_BOUNDARY.sub("_", raw.strip()).lower()).strip("_")


def resolve_term_key(key: str, term_ids: Collection[str]) -> str | None:
    """Return the canonical term id for ``key``, or ``None`` if unknown or ambiguous.

    An exact match wins. Otherwise a *unique* match ignoring letter case and
    ``_``/``-``/whitespace is accepted. Several ids that normalize identically make
    the reference ambiguous and unresolved.
    """
    if key in term_ids:
        return key
    wanted = _norm(key)
    matches = [t for t in term_ids if _norm(t) == wanted]
    return matches[0] if len(matches) == 1 else None


def canonicalize_term_items(
    items: Sequence[BootstrapTermItem], known_ids: Collection[str]
) -> list[BootstrapTermItem]:
    """Lowercase-snake_case every ``term_id`` and rewrite local refs to exact term ids.

    ``known_ids`` are ids already accepted (base + earlier shards). Refs that are external
    URIs/URNs or cannot be resolved are left untouched so validation reports them verbatim.
    Raises ``ValueError`` (repairable by the retry loop) on empty or colliding ids.
    """
    new_ids: dict[str, str] = {}
    for item in items:
        tid = to_term_id(item.term_id)
        if not tid:
            raise ValueError(f"term_id {item.term_id!r} has no alphanumeric characters.")
        if tid in new_ids.values():
            raise ValueError(
                f"Duplicate term_id after lowercase snake_case normalization: '{tid}'."
            )
        new_ids[item.term_id] = tid
    pool = {*known_ids, *new_ids.values()}
    out: list[BootstrapTermItem] = []
    for item in items:
        update: dict[str, str] = {"term_id": new_ids[item.term_id]}
        for field in _REF_FIELDS:
            ref = getattr(item, field)
            if ref is None or "://" in ref or ref.strip().startswith("urn:"):
                continue
            resolved = resolve_term_key(ref.strip(), pool)
            if resolved is not None:
                update[field] = resolved
        out.append(item.model_copy(update=update))
    return out

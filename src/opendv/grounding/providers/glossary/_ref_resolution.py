"""Glossary term-id canonicalization and separator/case-insensitive reference resolution."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Mapping, Sequence
from typing import Any

from opendv.models._ident_split import split_unicode_identifier
from opendv.models.grounding_ext import GlossaryTermSpec
from opendv.models.grounding_packets import BootstrapTermItem
from opendv.models.grounding_spi import CalibrationParams

_SEPARATORS = re.compile(r"[\s_\-]+")
_REF_FIELDS = (
    "parent",
    "domain_entity",
    "target_entity",
    "identifies",
    "played_by",
    "inverse_of",
)
_LIST_REF_FIELDS = ("parents", "disjoint_with")

TERM_ID_PROMPT_RULE = (
    "`term_id` values MUST be lowercase snake_case; `parent`, `parents`, `domain_entity`, "
    "`target_entity`, `identifies`, `played_by`, `inverse_of`, and `disjoint_with` must equal "
    "another term's `term_id` exactly (keep `label` and `aliases` in their natural/physical case)."
)


def _norm(value: str) -> str:
    return _SEPARATORS.sub("", unicodedata.normalize("NFC", value)).casefold()


def to_term_id(raw: str) -> str:
    """Canonical lowercase snake_case id (``CustomerDemographic`` -> ``customer_demographic``)."""
    return "_".join(split_unicode_identifier(raw, split_digits=False))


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
        update: dict[str, Any] = {"term_id": new_ids[item.term_id]}
        for field in _REF_FIELDS:
            ref = getattr(item, field)
            if ref is None or "://" in ref or ref.strip().startswith("urn:"):
                continue
            resolved = resolve_term_key(ref.strip(), pool)
            if resolved is not None:
                update[field] = resolved
        for list_field in _LIST_REF_FIELDS:
            refs: list[str] = getattr(item, list_field)
            if not refs:
                continue
            rewritten: list[str] = []
            changed = False
            for ref in refs:
                if "://" in ref or ref.strip().startswith("urn:"):
                    rewritten.append(ref)
                    continue
                resolved = resolve_term_key(ref.strip(), pool)
                if resolved is not None:
                    if resolved != ref:
                        changed = True
                    rewritten.append(resolved)
                else:
                    rewritten.append(ref)
            if changed:
                update[list_field] = rewritten
        out.append(item.model_copy(update=update))
    return out


def term_uri(term_id: str) -> str:
    """Return URN for term_id or pass through external URI."""
    if "://" in term_id or term_id.startswith("urn:"):
        return term_id
    return f"urn:opendv:glossary:{term_id}"


def resolve_glossary_ref(ref: str | None, all_terms: Mapping[str, GlossaryTermSpec]) -> str | None:
    """Resolve local or external glossary reference to URI."""
    if ref is None:
        return None
    key = resolve_term_key(ref, all_terms)
    return term_uri(key) if key is not None else ref


def build_glossary_calibration_params(term_count: int) -> CalibrationParams:
    """Build size-aware glossary CalibrationParams avoiding small-K CI traps."""
    c_cal = 1.25 if term_count <= 250 else min(2.20, 1.25 + 0.95 * ((term_count - 250) / 1750.0))
    return CalibrationParams(
        calibration_mode="empirical_calibrated",
        T=0.5,
        s_null_base=-1.22,
        gamma_null=0.10,
        beta_0=-1.2,
        c_cal=c_cal,
        sigma_base=0.18,
        alpha_n=0.45,
        alpha_mod=0.45,
        alpha_disagree=0.80,
        channel_weights={
            "lex": 2.2,
            "surface": 2.4,
            "shape_range": 1.8,
            "anchor": 1.1,
            "agent": 2.0,
        },
    )

"""Opacity-gated secondary BM25 recall over cleaned descriptions (Layer-2a)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal

from opendv.grounding.kernel import calibration
from opendv.grounding.kernel.lexical import STOPWORDS
from opendv.grounding.spi import KnowledgeSource
from opendv.models._ident_split import split_unicode_identifier
from opendv.models.grounding_spi import RecallHit

_PRIMARY_NAME_CUTOFF = 0.55
_OPAQUE_NAME_CUTOFF = 0.80
_RAW_DESC_MIN = 0.35
_RAW_DESC_SPAN = 0.29
_SCALED_DESC_BASE = 0.52
_SCALED_DESC_GAIN = 0.10
_MAX_DESC_QUERY_TOKENS = 12
_DEC_FOUR = Decimal("0.0001")
_ERP_MNEMONIC_RE = re.compile(
    r"(?i)^(?:(?:zz|yy)[a-z0-9]{2,6}|"
    r"(?:ebeln|ebelp|waers|erdat|aedat|laufd|laufi|augdt|augbl|shkzg|bschl|koart|blart|budat|bldat))$"
)


def _split_desc_tokens(text: str) -> list[str]:
    return split_unicode_identifier(text, split_digits=False)


def is_cryptic_or_opaque_identifier(column_name: str) -> bool:
    """Return True for synthetic col/field placeholders and cryptic ERP mnemonics."""
    s = column_name.strip()
    if calibration._OPAQUE_RE.fullmatch(s):
        return True
    if (
        2 <= len(s) <= 8
        and s.isascii()
        and s.isalnum()
        and any(c.isalpha() for c in s)
        and len(_split_desc_tokens(s)) == 1
    ):
        alpha_chars = [ch for ch in s if ch.isalpha()]
        vowel_ratio = sum(1 for ch in alpha_chars if ch in "aeiouyAEIOUY") / len(alpha_chars)
        if vowel_ratio < 0.25 or (len(s) <= 4 and s.isupper()) or _ERP_MNEMONIC_RE.fullmatch(s):
            return True
    return False


def should_run_description_recall(
    column_name: str,
    primary_top1_name_score: float,
    *,
    enable_description_recall: bool,
    cleaned_description: str | None,
) -> bool:
    """Return True only when secondary BM25 description recall is permitted and gated open."""
    if not enable_description_recall or not cleaned_description or not cleaned_description.strip():
        return False
    is_opaque = is_cryptic_or_opaque_identifier(column_name)
    return primary_top1_name_score < _PRIMARY_NAME_CUTOFF or (
        is_opaque and primary_top1_name_score < _OPAQUE_NAME_CUTOFF
    )


def build_description_query(cleaned_description: str) -> str:
    """Build stopword-filtered query of up to 12 first-appearance tokens."""
    toks = [t for t in _split_desc_tokens(cleaned_description) if t not in STOPWORDS]
    return " ".join(list(dict.fromkeys(toks))[:_MAX_DESC_QUERY_TOKENS])


def scale_description_score(raw_desc_score: float) -> float | None:
    """Monotonically scale qualifying raw_desc_score >= 0.35 into [0.52, 0.62]."""
    if raw_desc_score < _RAW_DESC_MIN:
        return None
    t = min(1.0, (raw_desc_score - _RAW_DESC_MIN) / _RAW_DESC_SPAN)
    return round(_SCALED_DESC_BASE + _SCALED_DESC_GAIN * t, 6)


@dataclass(frozen=True, slots=True)
class DescriptionRecallMatch:
    """Qualified secondary description BM25 hit with scaled score and provenance detail."""

    hit: RecallHit
    raw_desc_score: float
    scaled_score: float
    detail: str


def recall_by_description(
    source: KnowledgeSource,
    column_name: str,
    cleaned_description: str,
    *,
    desc_origin: str = "catalog",
    top_k: int = 25,
) -> list[DescriptionRecallMatch]:
    """Run secondary BM25 recall on cleaned description and scale qualifying scores."""
    _ = column_name
    desc_query = build_description_query(cleaned_description)
    if not desc_query:
        return []
    hits = source.recall_by_text(desc_query, top_k=top_k)
    matches: list[DescriptionRecallMatch] = []
    for hit in hits:
        raw_val = float(hit.raw_score)
        scaled = scale_description_score(raw_val)
        if scaled is None:
            continue
        scaled_dec = Decimal(f"{scaled:.4f}").quantize(_DEC_FOUR, rounding=ROUND_HALF_EVEN)
        updated_hit = hit.model_copy(update={"raw_score": scaled_dec})
        detail = f"desc_lexical_score={scaled:.3f}(raw={raw_val:.3f},origin={desc_origin})"
        matches.append(
            DescriptionRecallMatch(
                hit=updated_hit,
                raw_desc_score=raw_val,
                scaled_score=scaled,
                detail=detail,
            )
        )
    return matches


__all__ = [
    "DescriptionRecallMatch",
    "build_description_query",
    "is_cryptic_or_opaque_identifier",
    "recall_by_description",
    "scale_description_score",
    "should_run_description_recall",
]

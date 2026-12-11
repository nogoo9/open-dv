"""Layer-2a pure noise filtering, topical windowing, abbreviation mining & 1-char code indexing."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Final

from opendv.grounding.kernel.pii_core import find_pii_spans
from opendv.models.document_ir import DocumentBlock
from opendv.models.pii_tokenizer import DDL_STOPWORDS, split_identifier_tokens

_PAREN_ABBR_RE: Final[re.Pattern[str]] = re.compile(
    r"\b([A-Za-z][A-Za-z0-9 /&\-]{2,55}?)\s*\(([A-Za-z][A-Za-z0-9_]{1,15})\)"
)
_INLINE_ABBR_RE: Final[re.Pattern[str]] = re.compile(
    r"\b([A-Z][A-Z0-9_]{1,11})\s+(?:means|stands\s+for|refers\s+to|is\s+short\s+for)\s+"
    r"([A-Za-z][A-Za-z0-9 ,/\-]{2,60}?)(?=[.;,\n]|$)"
)
_KV_DEF_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:[A-Za-z0-9_'\"]+\s*=\s*\S|\b[A-Za-z0-9_]+\s*:\s*\S)"
)
_CODE_PAREN_BEFORE_RE: Final[re.Pattern[str]] = re.compile(
    r"\b([A-Za-z][A-Za-z0-9\-/]*(?:\s+[A-Za-z0-9\-/]+){0,3})\s*\(([A-Za-z0-9])\)"
)
_CODE_PAREN_AFTER_RE: Final[re.Pattern[str]] = re.compile(
    r"\(([A-Za-z0-9])\)\s*[:=\-]?\s*([A-Za-z][A-Za-z0-9 /\-]{1,40})(?=[,.;)\n]|$)"
)
_CODE_ASSIGN_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:^|[\s,;(\[])(?:code\s+)?['\"]?([A-Za-z0-9])['\"]?\s*(?:=|:|->)\s*"
    r"([A-Za-z][A-Za-z0-9 /\-]{1,40})(?=[,.;)\]\n]|$)"
)
_SPEAKER_OR_DATE_START_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:(?:From|To|Cc|Author|Owner)\s*:|@\w+|\d{4}-\d{2}-\d{2}\b)"
)

_ABBR_SKIP: Final[frozenset[str]] = frozenset(
    {"eg", "ie", "etc", "tbd", "na", "vs", "am", "pm", "fig", "ref", "id", "no", "ok"}
)
_PROSE_STOPWORDS: Final[frozenset[str]] = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "into", "when", "where",
        "are", "was", "were", "have", "has", "been", "not", "all", "any", "or", "in", "on", "of",
        "to", "by", "as", "is", "it", "an", "a",
    }
)


def _norm_boilerplate_key(text: str) -> str:
    return " ".join(re.sub(r"\d+", "#", text.lower()).split())


def detect_boilerplate_block_ids(
    blocks: Sequence[DocumentBlock],
    *,
    page_count: int,
) -> set[str]:
    """Identify repeating PDF running headers/footers with all five safety guards."""
    if page_count < 3 or not blocks:
        return set()
    threshold = max(3, int(0.5 * page_count))
    pages_by_key: dict[str, set[int]] = {}
    candidates: list[tuple[str, str]] = []

    for blk in blocks:
        if blk.kind in ("table", "heading") or not blk.spans:
            continue
        span = blk.spans[0]
        if span.bbox is None or not (span.bbox.y0 <= 0.12 or span.bbox.y1 >= 0.88):
            continue
        stripped = blk.text.strip()
        if not stripped or "\n" in stripped or len(stripped) > 120:
            continue
        if _KV_DEF_RE.search(stripped) or _PAREN_ABBR_RE.search(stripped):
            continue
        key = _norm_boilerplate_key(stripped)
        if not key:
            continue
        pages_by_key.setdefault(key, set()).add(span.page_number)
        candidates.append((blk.block_id, key))

    return {bid for bid, key in candidates if len(pages_by_key.get(key, ())) >= threshold}


def _tok_set(text: str) -> set[str]:
    return {
        tok
        for tok in split_identifier_tokens(text, drop_stopwords=True, stopwords=DDL_STOPWORDS)
        if len(tok) >= 2 and tok not in _PROSE_STOPWORDS
    }


def _jaccard(a: AbstractSet[str], b: AbstractSet[str]) -> float:
    if not a or not b:
        return 0.0
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def build_topical_windows(
    entries: Sequence[tuple[int, DocumentBlock, tuple[str, ...]]],
    *,
    doc_id: str,
    min_chars: int = 800,
    max_chars: int = 1_500,
    max_blocks: int = 10,
) -> tuple[dict[str, str], int]:
    """Coalesce heading-less blocks into bounded topical windows preserving real block_ids."""
    win_by_block: dict[str, str] = {}
    win_idx = 0
    win_blocks: list[DocumentBlock] = []
    win_start_page = 1
    win_chars = 0
    win_tokens: set[str] = set()
    prev_kind = ""

    def _flush() -> None:
        nonlocal win_idx, win_blocks, win_chars, prev_kind
        if not win_blocks:
            return
        win_idx += 1
        key = f"{doc_id}:p{win_start_page}:win_{win_idx:03d}"
        for blk in win_blocks:
            win_by_block[blk.block_id] = key
        win_blocks = []
        win_chars = 0
        win_tokens.clear()
        prev_kind = ""

    for page_no, blk, heading_path in entries:
        if heading_path:
            _flush()
            continue
        txt = blk.text.strip()
        blk_len = len(txt)
        blk_tokens = _tok_set(txt)
        should_split = bool(win_blocks) and (
            (win_chars + blk_len > max_chars)
            or (len(win_blocks) >= max_blocks)
            or (
                win_chars >= min_chars
                and (
                    _jaccard(win_tokens, blk_tokens) < 0.05
                    or prev_kind == "table"
                    or blk.kind == "table"
                    or bool(_SPEAKER_OR_DATE_START_RE.match(txt))
                )
            )
        )
        if should_split:
            _flush()
        if not win_blocks:
            win_start_page = page_no
        win_blocks.append(blk)
        win_chars += blk_len
        win_tokens.update(blk_tokens)
        prev_kind = blk.kind

    _flush()
    return win_by_block, win_idx


def _is_valid_expansion_phrase(phrase: str) -> bool:
    clean = " ".join(phrase.split()).strip(" .,:;-")
    if not (3 <= len(clean) <= 60):
        return False
    words = [w.lower() for w in re.findall(r"[A-Za-z0-9]+", clean)]
    if not words or all(w in _PROSE_STOPWORDS or w.isdigit() for w in words):
        return False
    return not find_pii_spans(clean, include_redacted_leaks=True)


def mine_corpus_abbreviations(
    doc_texts: Sequence[tuple[str, str]],
    *,
    max_per_abbr: int = 3,
) -> tuple[dict[str, list[tuple[str, str]]], int]:
    """Mine capped Full Term (ABBR) and 'ABBR means ...' expansions without PII."""
    by_abbr: dict[str, list[tuple[str, str]]] = {}
    seen_pairs: set[tuple[str, str]] = set()

    def _add(doc_id: str, abbr: str, phrase: str) -> None:
        key = abbr.strip().lower()
        norm_key = key.replace(".", "")
        if len(norm_key) < 2 or norm_key in _ABBR_SKIP or norm_key.isdigit():
            return
        if not _is_valid_expansion_phrase(phrase):
            return
        clean = " ".join(phrase.split()).strip(" .,:;-")
        low_clean = clean.lower()
        if low_clean == key or (norm_key, low_clean) in seen_pairs:
            return
        bucket = by_abbr.setdefault(norm_key, [])
        if len(bucket) >= max_per_abbr:
            return
        seen_pairs.add((norm_key, low_clean))
        bucket.append((doc_id, clean))

    for doc_id, text in doc_texts:
        if not text:
            continue
        for match in _PAREN_ABBR_RE.finditer(text):
            _add(doc_id, match.group(2), match.group(1))
        for match in _INLINE_ABBR_RE.finditer(text):
            _add(doc_id, match.group(1), match.group(2))

    return by_abbr, len(seen_pairs)


def get_mined_expansions(
    token: str,
    mined: Mapping[str, Sequence[tuple[str, str]]],
    *,
    doc_ids: Iterable[str] | None = None,
) -> list[str]:
    """Return mined expansions prioritizing same-document matches."""
    rows = mined.get(token.lower())
    if not rows:
        return []
    if doc_ids is None:
        return [phrase for _, phrase in rows]
    preferred = set(doc_ids)
    same_doc = [phrase for did, phrase in rows if did in preferred]
    other_doc = [phrase for did, phrase in rows if did not in preferred]
    return [*same_doc, *other_doc]


def extract_structured_one_char_codes(block: DocumentBlock) -> tuple[tuple[str, str], ...]:
    """Extract (code, label) 1-char enum definitions strictly from tables or code grammar."""
    pairs: dict[tuple[str, str], None] = {}

    def _record(code: str, label: str) -> None:
        c_up = code.strip().upper()
        lbl = " ".join(label.split()).strip(" .,:;-'\"")
        if len(c_up) != 1 or not c_up.isalnum():
            return
        if not _is_valid_expansion_phrase(lbl):
            return
        pairs.setdefault((c_up, lbl.lower()), None)

    for row in block.table_rows or ():
        for idx, cell in enumerate(row):
            token = cell.strip().strip("'\"")
            if len(token) == 1 and token.isalnum():
                for neighbor in (
                    row[idx + 1] if idx + 1 < len(row) else "",
                    row[idx - 1] if idx > 0 else "",
                ):
                    if neighbor.strip() and len(neighbor.strip()) > 1:
                        _record(token, neighbor)

    text = block.text or ""
    if text:
        for m in _CODE_PAREN_BEFORE_RE.finditer(text):
            _record(m.group(2), m.group(1))
        for m in _CODE_PAREN_AFTER_RE.finditer(text):
            _record(m.group(1), m.group(2))
        for m in _CODE_ASSIGN_RE.finditer(text):
            _record(m.group(1), m.group(2))

    return tuple(pairs)


__all__ = [
    "build_topical_windows",
    "detect_boilerplate_block_ids",
    "extract_structured_one_char_codes",
    "get_mined_expansions",
    "mine_corpus_abbreviations",
]

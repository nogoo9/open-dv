"""Layer-2a casual-prose PII segmentation, egress scrubbing, and memoized span scan."""

from __future__ import annotations

import re
from collections.abc import MutableMapping, Sequence
from dataclasses import dataclass
from typing import Final

from opendv.grounding.kernel.pii_core import (
    REDACTED_LEAK_RE,
    find_pii_spans,
    sanitize_untrusted_text_detailed,
)
from opendv.grounding.unstructured._anchors import _extract_subtokens
from opendv.models.document_ir import DocumentBlock, normalize_page_text

_MIN_PROSE_QUOTE_LEN: Final[int] = 12
_CLAUSE_JOINER: Final[str] = " [...] "
_SENTENCE_SPLIT_RE: Final[re.Pattern[str]] = re.compile(r"(?<=[.!?])\s+")
_ATTR_PREFIX_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:(?:From|To|Cc|Bcc|Sent\s+by|Author|Owner|Contact)\s*:\s*[^.\n!?]{1,140}?"
    r"(?:\s+[-\u2014\u2013:]+\s+|\s*$)|@[A-Za-z0-9_]{2,32}\s*(?:[-\u2014\u2013:]+\s*|$))",
    re.IGNORECASE,
)
_INLINE_ATTR_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:\b[A-Za-z][A-Za-z .'-]{0,40}\s*(?:<[^>\s]+@[^>\s]+>|\([^)\s]+@[^)\s]+\))"
    r"|(?<![A-Za-z0-9._%+-])@[A-Za-z0-9_]{2,32}\b)"
)


@dataclass(frozen=True, slots=True)
class BlockEgressOutcome:
    """Result of sanitizing a document block (or reporting a closed PII drop)."""

    accepted: bool
    text_sanitized: str = ""
    heading_path: tuple[str, ...] = ()
    raw_char_start: int | None = None
    raw_char_end: int | None = None
    span_modified_by_pii_shrink: bool = False
    shrunk_pii: bool = False
    control_chars_scrubbed: int = 0


def has_pii_or_leak(text: str) -> bool:
    """Return True if text contains PII or redaction placeholder tokens."""
    return bool(find_pii_spans(text, include_redacted_leaks=True) or REDACTED_LEAK_RE.search(text))


def get_block_pii_spans(
    cache_key: str,
    raw_text: str,
    *,
    cache: MutableMapping[str, tuple[tuple[int, int], ...]] | None = None,
) -> tuple[tuple[int, int], ...]:
    """Lazily compute and memoize PII spans per block entry."""
    if cache is not None and cache_key in cache:
        return cache[cache_key]
    spans = tuple(find_pii_spans(raw_text, include_redacted_leaks=True))
    if cache is not None:
        cache[cache_key] = spans
    return spans


def render_block_raw_text(block: DocumentBlock) -> tuple[str, bool]:
    """Render block text plus sanitized table/caption fields; flag formatted table deviation."""
    base_text = normalize_page_text(block.text)
    has_struct = bool(block.caption or block.table_headers or block.table_rows)
    if not has_struct:
        return base_text, False
    lines: list[str] = []
    if block.caption:
        lines.append(normalize_page_text(block.caption))
    if base_text.strip() and block.kind != "table":
        lines.append(base_text)
    if block.table_headers:
        hdr = " | ".join(normalize_page_text(h).strip() for h in block.table_headers if h.strip())
        if hdr:
            lines.append(hdr)
    if block.table_rows:
        for row in block.table_rows:
            rtxt = " | ".join(normalize_page_text(cell).strip() for cell in row if cell.strip())
            if rtxt:
                lines.append(rtxt)
    elif base_text.strip() and block.kind == "table":
        lines.append(base_text)
    return "\n".join(line for line in lines if line), True


def _overlaps(spans: Sequence[tuple[int, int]], start: int, end: int) -> bool:
    return any(ps < end and start < pe for ps, pe in spans)


def _segment_has_anchor(seg: str, anchors: Sequence[str]) -> bool:
    if not anchors:
        return True
    seg_low = seg.lower()
    seg_sub = set(_extract_subtokens(seg))
    for anc in anchors:
        if anc == "sibling_expansion":
            continue
        low = anc.lower()
        if low in seg_low:
            return True
        sub = set(_extract_subtokens(anc))
        if sub and sub.issubset(seg_sub):
            return True
    return False


def _coalesce_line_clauses(
    line: str,
    line_start: int,
    pii_spans: Sequence[tuple[int, int]],
    out: list[str],
    *,
    is_struct: bool,
) -> bool:
    """Extract clean attribution-stripped/clause-split substrings; return True if modified."""
    work = line
    line_offset = line_start
    modified = False
    if attr_m := _ATTR_PREFIX_RE.match(work):
        advance = attr_m.end()
        work = work[advance:]
        line_offset += advance
        modified = True

    if not work.strip():
        return True
    line_end = line_offset + len(work)
    has_inline = bool(
        _overlaps(pii_spans, line_offset, line_end)
        or REDACTED_LEAK_RE.search(work)
        or _INLINE_ATTR_RE.search(work)
    )
    if not has_inline:
        stripped = work.strip()
        if len(stripped) >= (_MIN_PROSE_QUOTE_LEN if (modified and not is_struct) else 1):
            out.append(stripped)
        return modified

    modified = True
    s_pos = 0
    sent_slices = [(m.start(), m.end()) for m in _SENTENCE_SPLIT_RE.finditer(work)]
    for seg_end, next_pos in [*sent_slices, (len(work), len(work))]:
        sentence = work[s_pos:seg_end]
        abs_sent_start = line_offset + s_pos
        if not _overlaps(pii_spans, abs_sent_start, line_offset + seg_end) and not (
            REDACTED_LEAK_RE.search(sentence) or _INLINE_ATTR_RE.search(sentence)
        ):
            clean = sentence.strip()
            if len(clean) >= (2 if is_struct else _MIN_PROSE_QUOTE_LEN):
                out.append(clean)
        else:
            # Split around redaction tokens (<MASKED_PII>) and inline attribution,
            # never emitting mid-sentence PII.
            sep_spans: list[tuple[int, int]] = [
                *((m.start(), m.end()) for m in REDACTED_LEAK_RE.finditer(sentence)),
                *((m.start(), m.end()) for m in _INLINE_ATTR_RE.finditer(sentence)),
            ]
            if sep_spans:
                sep_spans.sort()
                c_pos = 0
                for sp_s, sp_e in [*sep_spans, (len(sentence), len(sentence))]:
                    sub = sentence[c_pos:sp_s].strip(" \t\r\n-\u2014\u2013;")
                    if (
                        len(sub) >= (2 if is_struct else _MIN_PROSE_QUOTE_LEN)
                        and not has_pii_or_leak(sub)
                        and not _ATTR_PREFIX_RE.match(sub)
                    ):
                        out.append(sub)
                    c_pos = sp_e
        s_pos = next_pos
    return modified


def sanitize_heading_path(heading_path: Sequence[str]) -> tuple[str, ...]:
    """Sanitize heading path strings via sanitize_untrusted_text_detailed()."""
    clean_headings: list[str] = []
    for hp in heading_path:
        if has_pii_or_leak(hp):
            continue
        scrubbed, n_pii, _ = sanitize_untrusted_text_detailed(hp, max_len=200)
        if scrubbed and n_pii == 0 and not has_pii_or_leak(scrubbed):
            clean_headings.append(scrubbed)
    return tuple(clean_headings)


def sanitize_block_for_egress(
    block: DocumentBlock,
    norm_page: str,
    page_number: int,
    heading_path: Sequence[str],
    anchors: Sequence[str] = (),
    *,
    cache_key: str = "",
    pii_cache: MutableMapping[str, tuple[tuple[int, int], ...]] | None = None,
    max_chars_per_block: int = 1_200,
) -> BlockEgressOutcome:
    """Apply attribution/PII clause splitting, table rendering, control scrubbing & span checks."""
    raw_text, is_formatted_table = render_block_raw_text(block)
    if not raw_text.strip():
        return BlockEgressOutcome(accepted=False)

    pii_spans = get_block_pii_spans(cache_key or block.block_id, raw_text, cache=pii_cache)
    had_pii_or_leak = bool(pii_spans or REDACTED_LEAK_RE.search(raw_text))
    had_attr = bool(
        _INLINE_ATTR_RE.search(raw_text)
        or any(_ATTR_PREFIX_RE.match(ln) for ln in raw_text.splitlines())
    )

    clean_segments: list[str] = []
    modified_by_shrink = False
    if had_pii_or_leak or had_attr:
        pos = 0
        for line in raw_text.splitlines(keepends=True):
            line_stripped = line.rstrip("\r\n")
            if _coalesce_line_clauses(
                line_stripped,
                pos,
                pii_spans,
                clean_segments,
                is_struct=is_formatted_table,
            ):
                modified_by_shrink = True
            pos += len(line)
        kept_text = (
            clean_segments[0]
            if len(clean_segments) == 1
            else _CLAUSE_JOINER.join(clean_segments)
        )
        if not clean_segments or (anchors and not _segment_has_anchor(kept_text, anchors)):
            return BlockEgressOutcome(accepted=False)
    else:
        kept_text = raw_text

    sanitized, n_pii_scrub, n_ctrl = sanitize_untrusted_text_detailed(
        kept_text, max_len=max_chars_per_block
    )
    if not sanitized or (not modified_by_shrink and n_pii_scrub > 0) or has_pii_or_leak(sanitized):
        return BlockEgressOutcome(accepted=False, control_chars_scrubbed=n_ctrl)

    char_start: int | None = None
    char_end: int | None = None
    span = next((s for s in block.spans if s.page_number == page_number), None)
    if not is_formatted_table and span is not None:
        if not modified_by_shrink:
            if (
                span.char_start is not None
                and span.char_end is not None
                and 0 <= span.char_start <= span.char_end <= len(norm_page)
            ):
                char_start, char_end = span.char_start, span.char_end
        elif len(clean_segments) == 1:
            lo = span.char_start if span.char_start is not None else 0
            hi = span.char_end if span.char_end is not None else len(norm_page)
            pos = norm_page.find(sanitized, lo, hi)
            if pos != -1 and norm_page[pos : pos + len(sanitized)] == sanitized:
                char_start, char_end = pos, pos + len(sanitized)

    return BlockEgressOutcome(
        accepted=True,
        text_sanitized=sanitized,
        heading_path=sanitize_heading_path(heading_path),
        raw_char_start=char_start,
        raw_char_end=char_end,
        span_modified_by_pii_shrink=modified_by_shrink,
        shrunk_pii=modified_by_shrink,
        control_chars_scrubbed=n_ctrl,
    )


__all__ = [
    "BlockEgressOutcome",
    "get_block_pii_spans",
    "has_pii_or_leak",
    "render_block_raw_text",
    "sanitize_block_for_egress",
    "sanitize_heading_path",
]

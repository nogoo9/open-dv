"""Linear-time newline/hyphen wrap folding and nth-occurrence lookup for Gate V4 citations."""

from __future__ import annotations

import re

_MAX_MIXED_WRAP_REGEX_LEN = 500


def find_nth_occurrence(haystack: str, needle: str, occurrence: int) -> int | None:
    """Return start index of 1-based non-overlapping occurrence of needle in haystack."""
    if not needle or occurrence < 1:
        return None
    start = 0
    for idx in range(1, occurrence + 1):
        pos = haystack.find(needle, start)
        if pos == -1:
            return None
        if idx == occurrence:
            return pos
        start = pos + len(needle)
    return None


def _match_hyphen_wrap_end(text: str, start: int) -> int | None:
    """Return end index after `-<spaces/tabs>\\n<spaces/tabs/newlines>`, or None."""
    n = len(text)
    j = start + 1
    while j < n and text[j] in (" ", "\t"):
        j += 1
    if j >= n or text[j] != "\n":
        return None
    j += 1
    while j < n and text[j] in (" ", "\t", "\n"):
        j += 1
    return j


def _scan_ws_run(text: str, start: int) -> tuple[int, bool]:
    """Advance across contiguous space/tab/newline run and report whether newline appeared."""
    n, j, saw_nl = len(text), start, False
    while j < n and text[j] in (" ", "\t", "\n"):
        if text[j] == "\n":
            saw_nl = True
        j += 1
    return j, saw_nl


def fold_newline_wraps(text: str) -> str:
    """Collapse any run of spaces/tabs/newlines containing at least one newline to ' '."""
    out: list[str] = []
    n, i = len(text), 0
    while i < n:
        if text[i] in (" ", "\t", "\n"):
            j, saw_nl = _scan_ws_run(text, i)
            out.append(" " if saw_nl else text[i:j])
            i = j
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def build_folded_index_map(
    text: str, *, keep_wrap_hyphen: bool
) -> tuple[str, list[int], list[int]]:
    """Fold line-wrap newlines/hyphens while preserving 1-to-1 raw slice indices."""
    folded_chars: list[str] = []
    orig_starts: list[int] = []
    orig_ends: list[int] = []
    n, i = len(text), 0
    while i < n:
        if text[i] == "-" and i > 0 and text[i - 1].isalnum():
            hyph_end = _match_hyphen_wrap_end(text, i)
            if hyph_end is not None:
                if keep_wrap_hyphen:
                    folded_chars.append("-")
                    orig_starts.append(i)
                    orig_ends.append(i + 1)
                i = hyph_end
                continue
        if text[i] in (" ", "\t", "\n"):
            j, saw_nl = _scan_ws_run(text, i)
            if saw_nl:
                folded_chars.append(" ")
                orig_starts.append(i)
                orig_ends.append(j)
            else:
                for k in range(i, j):
                    folded_chars.append(text[k])
                    orig_starts.append(k)
                    orig_ends.append(k + 1)
            i = j
            continue
        folded_chars.append(text[i])
        orig_starts.append(i)
        orig_ends.append(i + 1)
        i += 1
    return "".join(folded_chars), orig_starts, orig_ends


def find_folded_nth_span(
    haystack: str, norm_quote: str, occurrence: int, *, keep_wrap_hyphen: bool
) -> tuple[int, int] | None:
    """Resolve occurrence of quote in haystack under folded newline/hyphen normalization."""
    folded_haystack, orig_starts, orig_ends = build_folded_index_map(
        haystack, keep_wrap_hyphen=keep_wrap_hyphen
    )
    folded_quote, _, _ = build_folded_index_map(norm_quote, keep_wrap_hyphen=keep_wrap_hyphen)
    pos = find_nth_occurrence(folded_haystack, folded_quote, occurrence)
    if pos is None or not folded_quote:
        return None
    return orig_starts[pos], orig_ends[pos + len(folded_quote) - 1]


def find_mixed_wrap_nth_span(
    haystack: str, norm_quote: str, occurrence: int
) -> tuple[int, int] | None:
    """Fallback for quotes spanning both dropped soft-hyphens and kept hyphen wraps."""
    folded_q = fold_newline_wraps(norm_quote)
    if not folded_q or len(folded_q) > _MAX_MIXED_WRAP_REGEX_LEN:
        return None
    parts: list[str] = []
    for idx, ch in enumerate(folded_q):
        if ch == " ":
            parts.append(r"[ \t\n]+")
        elif ch == "-":
            parts.append(r"-(?:[ \t]*\n[ \t\n]*)?")
        else:
            if idx > 0 and folded_q[idx - 1].isalnum():
                parts.append(r"(?:-[ \t]*\n[ \t\n]*)?")
            parts.append(re.escape(ch))
    pattern = re.compile("".join(parts))
    for match_idx, match in enumerate(pattern.finditer(haystack), start=1):
        if match_idx == occurrence:
            return match.start(), match.end()
    return None

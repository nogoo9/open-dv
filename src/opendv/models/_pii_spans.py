"""Layer-1 pure PII character-span finder shared by parsing/redaction and grounding kernel."""

from __future__ import annotations

import re

from opendv.models.pii_tokenizer import (
    RE_ABA_CONTEXT,
    RE_ABA_DIGITS,
    RE_CC_PAN,
    RE_EIN,
    RE_EMAIL,
    RE_HEX_64,
    RE_IBAN,
    RE_PHONE,
    RE_SSN,
    REDACTED_LEAK_RE,
    find_high_entropy_tokens,
    find_pipe_table_aba_spans,
    is_non_credential_digest_column,
    is_valid_aba_routing,
    is_valid_luhn,
)

_TOKEN_STRIP_CHARS = ",;()[]{}'\"<>"


def _merge_spans(raw_spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Sort and merge overlapping or adjacent [start, end) character spans."""
    if not raw_spans:
        return []
    raw_spans.sort()
    merged: list[tuple[int, int]] = [raw_spans[0]]
    for start, end in raw_spans[1:]:
        prev_s, prev_e = merged[-1]
        if start <= prev_e:
            merged[-1] = (prev_s, max(prev_e, end))
        else:
            merged.append((start, end))
    return merged


def find_pii_spans(
    text: str,
    *,
    col_name: str | None = None,
    exempt_high_entropy: bool = False,
    include_redacted_leaks: bool = False,
) -> list[tuple[int, int]]:
    """Return sorted, merged [start, end) character spans of PII/secrets in text."""
    if not text:
        return []
    raw_spans: list[tuple[int, int]] = []

    for match in RE_ABA_DIGITS.finditer(text):
        if is_valid_aba_routing(match.group(0)):
            ctx_start = max(0, match.start() - 32)
            ctx_end = min(len(text), match.end() + 32)
            if RE_ABA_CONTEXT.search(text[ctx_start:ctx_end]):
                raw_spans.append((match.start(), match.end()))
    raw_spans.extend(find_pipe_table_aba_spans(text))

    for pattern in (RE_SSN, RE_EIN, RE_EMAIL, RE_PHONE, RE_IBAN):
        for match in pattern.finditer(text):
            raw_spans.append((match.start(), match.end()))

    for match in RE_CC_PAN.finditer(text):
        if is_valid_luhn(match.group(0)):
            raw_spans.append((match.start(), match.end()))

    if not exempt_high_entropy and not is_non_credential_digest_column(col_name):
        for match in RE_HEX_64.finditer(text):
            raw_spans.append((match.start(), match.end()))
        secret_tokens = set(find_high_entropy_tokens(text))
        if secret_tokens:
            for match in re.finditer(r"\S+", text):
                raw_tok = match.group(0)
                stripped = raw_tok.strip(_TOKEN_STRIP_CHARS)
                if stripped in secret_tokens:
                    lead = len(raw_tok) - len(raw_tok.lstrip(_TOKEN_STRIP_CHARS))
                    s_idx = match.start() + lead
                    raw_spans.append((s_idx, s_idx + len(stripped)))

    if include_redacted_leaks:
        for match in REDACTED_LEAK_RE.finditer(text):
            raw_spans.append((match.start(), match.end()))

    return _merge_spans(raw_spans)


__all__ = ["_TOKEN_STRIP_CHARS", "_merge_spans", "find_pii_spans"]

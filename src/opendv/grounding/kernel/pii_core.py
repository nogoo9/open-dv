"""Grounding kernel PII scanner/masker and placeholder stripping re-exports."""

from __future__ import annotations

import html
import re
from typing import Final

from opendv.models._pii_spans import find_pii_spans
from opendv.models.pii_tokenizer import (
    MASKED_PII_TOKEN,
    PII_TOKEN_RE,
    RE_ABA_CONTEXT,
    RE_ABA_DIGITS,
    RE_CC_PAN,
    RE_EIN,
    RE_EMAIL,
    RE_HEX_64,
    RE_IBAN,
    RE_PHONE,
    RE_PII_COLUMN,
    RE_SSN,
    REDACTED_LEAK_RE,
    compute_salt_digest,
    compute_shannon_entropy,
    detect_pii_in_column_name,
    detect_pii_in_value,
    ensure_no_redacted_placeholder,
    find_high_entropy_tokens,
    find_pipe_table_aba_spans,
    has_redacted_placeholder,
    is_non_credential_digest_column,
    is_valid_aba_routing,
    is_valid_luhn,
    mask_cell_value,
    mask_pii_text,
    redact_pii_value_frequencies,
    strip_pii_spans,
    tokenize_pii_scalar,
    tokenize_row_pii,
)

_MASKED_PII_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"<MASKED_PII>", re.IGNORECASE)
_REDACTED_ANGLE_RE: Final[re.Pattern[str]] = re.compile(r"<REDACTED_[^<>]*>", re.IGNORECASE)
_REDACTED_PREFIX: Final[str] = "[redacted_"
_ZERO_WIDTH_BIDI_RE: Final[re.Pattern[str]] = re.compile(
    r"[\u200b-\u200f\u202a-\u202e\u2060\u2066-\u2069\ufeff\u180e\u00ad\u061c]"
)
_CTRL_CHARS_RE: Final[re.Pattern[str]] = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_HTML_BLOCK_TAGS: Final[str] = (
    r"br|p|div|li|ul|ol|tr|td|th|h[1-6]|hr|section|article|header|footer|table|thead|tbody"
)
_HTML_ATTRS: Final[str] = (
    r"(?:\s+(?!(?:and|or|not|is|in|like|between|xor|then|else|when|where|as|"
    r"case|end|on|having|select|from|join|set|values)\b)"
    r"[A-Za-z_:][A-Za-z0-9._:-]*"
    r"(?:\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s\"'=<>`]+))?)*\s*/?>"
)
_HTML_BLOCK_TAG_RE: Final[re.Pattern[str]] = re.compile(
    rf"</?(?:{_HTML_BLOCK_TAGS})(?:\s*/?>|(?=\s){_HTML_ATTRS})",
    re.IGNORECASE,
)
_HTML_INLINE_TAG_RE: Final[re.Pattern[str]] = re.compile(
    rf"</?(?!MASKED_|REDACTED_)[A-Za-z][A-Za-z0-9:-]*(?:\s*/?>|(?=\s){_HTML_ATTRS})",
    re.IGNORECASE,
)
_URI_RE: Final[re.Pattern[str]] = re.compile(r"(?:https?://|urn:)[^\s,;)\]>\"']+")


def _replace_pii_spans_with_count(
    text: str, token: str, *, col_name: str | None = None
) -> tuple[str, int]:
    """Replace detected PII/secret spans in text with `token` and return replacement count."""
    if not text:
        return text, 0
    spans = find_pii_spans(text, col_name=col_name, include_redacted_leaks=False)
    if not spans:
        return text, 0
    out: list[str] = []
    pos = 0
    for start, end in spans:
        out.extend((text[pos:start], token))
        pos = end
    out.append(text[pos:])
    return "".join(out), len(spans)


def _strip_redacted_brackets_once(text: str) -> str:
    """Linear O(n) pass stripping closed [REDACTED_...] or unclosed [REDACTED_ tokens."""
    low = text.lower()
    if _REDACTED_PREFIX not in low:
        return text
    has_close = "]" in text
    out: list[str] = []
    pos = 0
    prefix_len = len(_REDACTED_PREFIX)
    n = len(text)
    while pos < n:
        start = low.find(_REDACTED_PREFIX, pos)
        if start == -1:
            out.append(text[pos:])
            break
        if has_close:
            close_idx = text.find("]", start + prefix_len)
            if close_idx != -1:
                next_open = low.find(_REDACTED_PREFIX, start + prefix_len, close_idx)
                if next_open != -1:
                    out.append(text[pos:next_open])
                    pos = next_open
                    continue
                out.append(text[pos:start])
                pos = close_idx + 1
                continue
        out.append(text[pos:start])
        end = start + prefix_len
        while end < n and not text[end].isspace() and text[end] != "]":
            end += 1
        pos = end
    return "".join(out)


def _strip_redaction_placeholders_with_count(text: str) -> tuple[str, int]:
    cleaned = text
    total = 0
    for _ in range(len(text) + 1):
        next_val, n_masked = _MASKED_PII_TOKEN_RE.subn("", cleaned)
        before_len = len(next_val)
        next_val = _strip_redacted_brackets_once(next_val)
        n_brackets = 1 if len(next_val) < before_len else 0
        total += n_masked + n_brackets
        if next_val == cleaned:
            break
        cleaned = next_val
    return cleaned, total


def _strip_html_comments(text: str) -> str:
    """Linear O(N) HTML comment stripper avoiding regex backtracking on unclosed '<!--'."""
    if "<!--" not in text:
        return text
    out: list[str] = []
    pos = 0
    n = len(text)
    while pos < n:
        start = text.find("<!--", pos)
        if start == -1:
            out.append(text[pos:])
            break
        end = text.find("-->", start + 4)
        if end == -1:
            out.append(text[pos:])
            break
        out.extend((text[pos:start], " "))
        pos = end + 3
    return "".join(out)


def _normalize_lines(text: str) -> str:
    lines = [re.sub(r"[ \t]{2,}", " ", line).strip() for line in text.splitlines()]
    if len(lines) > 1:
        return "\n".join(line for line in lines if line)
    return lines[0] if lines else ""


def sanitize_untrusted_text_detailed(
    text: str | None,
    *,
    col_name: str | None = None,
    max_len: int | None = None,
    strip_uris: bool = False,
    context: str = "Description",
) -> tuple[str, int, int]:
    """Normalize entities/controls/HTML and strip PII/placeholders."""
    if not text:
        return "", 0, 0

    cleaned = html.unescape(text).replace("\u00a0", " ")
    cleaned, n_zw = _ZERO_WIDTH_BIDI_RE.subn("", cleaned)
    cleaned, n_ctl = _CTRL_CHARS_RE.subn("", cleaned)
    cleaned = _strip_html_comments(cleaned)
    cleaned = _HTML_BLOCK_TAG_RE.sub(" ", cleaned)
    cleaned = _HTML_INLINE_TAG_RE.sub("", cleaned)
    if strip_uris:
        cleaned = _URI_RE.sub("", cleaned)

    cleaned, n_angle_redacted = _REDACTED_ANGLE_RE.subn("", cleaned)
    cleaned, n_ph1 = _strip_redaction_placeholders_with_count(cleaned)
    cleaned, n_pii = _replace_pii_spans_with_count(cleaned, "", col_name=col_name)
    cleaned, n_ph2 = _strip_redaction_placeholders_with_count(cleaned)
    cleaned = _normalize_lines(cleaned)

    ensure_no_redacted_placeholder(cleaned, context=context)
    if max_len is not None and max_len >= 0 and len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip()
        ensure_no_redacted_placeholder(cleaned, context=context)

    return cleaned, (n_angle_redacted + n_ph1 + n_pii + n_ph2), (n_zw + n_ctl)


def sanitize_untrusted_text_with_count(
    text: str | None,
    *,
    col_name: str | None = None,
    max_len: int | None = None,
    strip_uris: bool = False,
    context: str = "Description",
) -> tuple[str, int]:
    """Normalize entities/controls/HTML, strip PII & placeholders, verify, and truncate."""
    cleaned, n_pii, _ = sanitize_untrusted_text_detailed(
        text,
        col_name=col_name,
        max_len=max_len,
        strip_uris=strip_uris,
        context=context,
    )
    return cleaned, n_pii


def sanitize_untrusted_text(
    text: str | None,
    *,
    col_name: str | None = None,
    max_len: int | None = None,
    strip_uris: bool = False,
    context: str = "Description",
) -> str:
    """Sanitize untrusted text (HTML, controls, PII, placeholders) before truncation."""
    cleaned, _ = sanitize_untrusted_text_with_count(
        text,
        col_name=col_name,
        max_len=max_len,
        strip_uris=strip_uris,
        context=context,
    )
    return cleaned


def format_untrusted_document_evidence(
    doc_id: str,
    page_number: int,
    block_id: str,
    text_sanitized: str,
) -> str:
    """Wrap sanitized document block text inside untrusted-evidence XML delimiters."""
    doc_attr = html.escape(doc_id, quote=True)
    blk_attr = html.escape(block_id, quote=True)
    safe_body = sanitize_untrusted_text(text_sanitized, context="enrichment_evidence")
    escaped_body = html.escape(safe_body, quote=False)
    return (
        f'<untrusted_document_evidence doc_id="{doc_attr}" '
        f'page="{page_number}" block_id="{blk_attr}">\n'
        f"{escaped_body}\n"
        "</untrusted_document_evidence>"
    )


__all__ = [
    "MASKED_PII_TOKEN", "PII_TOKEN_RE", "REDACTED_LEAK_RE",
    "RE_ABA_CONTEXT", "RE_ABA_DIGITS", "RE_CC_PAN", "RE_EIN", "RE_EMAIL",
    "RE_HEX_64", "RE_IBAN", "RE_PHONE", "RE_PII_COLUMN", "RE_SSN",
    "compute_salt_digest", "compute_shannon_entropy", "detect_pii_in_column_name",
    "detect_pii_in_value", "ensure_no_redacted_placeholder", "find_high_entropy_tokens",
    "find_pii_spans", "find_pipe_table_aba_spans", "format_untrusted_document_evidence",
    "has_redacted_placeholder",
    "is_non_credential_digest_column", "is_valid_aba_routing", "is_valid_luhn",
    "mask_cell_value", "mask_pii_text", "redact_pii_value_frequencies",
    "sanitize_untrusted_text", "sanitize_untrusted_text_detailed",
    "sanitize_untrusted_text_with_count",
    "strip_pii_spans", "tokenize_pii_scalar", "tokenize_row_pii",
]

"""Layer-1 pure-stdlib PII/secret detection, masking, and HMAC-SHA256 tokenization."""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Mapping, Sequence
from typing import Any

from opendv.models._pii_spans import (
    _MASKED_PII_TOKEN_RE,
    _REDACTED_PREFIX,
    DDL_STOPWORDS,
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
    compute_shannon_entropy,
    detect_pii_spans_with_tags,
    find_high_entropy_tokens,
    find_pii_spans,
    find_pipe_table_aba_spans,
    is_non_credential_digest_column,
    is_valid_aba_routing,
    is_valid_iban,
    is_valid_luhn,
    split_identifier_tokens,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.modeling_preferences import ValueFreqItem


def table_has_aba_context(
    table_headers: Sequence[str] | None,
    table_rows: Sequence[Sequence[str]] | None,
) -> bool:
    """Return True if table headers (or row 0 when headerless) match RE_ABA_CONTEXT."""
    eff = (
        table_headers
        if (table_headers and any(h.strip() for h in table_headers))
        else (table_rows[0] if table_rows else None)
    )
    return bool(eff and RE_ABA_CONTEXT.search(" ".join(eff)))


def mask_pipe_tables_in_text(text: str) -> str:
    """Mask ABA digits inside pipe tables when header or row has ABA context."""
    spans = find_pipe_table_aba_spans(text)
    if not spans:
        return text
    out: list[str] = []
    pos = 0
    for s, e in spans:
        if s >= pos:
            out.extend((text[pos:s], MASKED_PII_TOKEN))
            pos = e
    out.append(text[pos:])
    return "".join(out)


def detect_pii_in_column_name(col_name: str) -> list[str]:
    """Return PII tags matched by column name."""
    if not col_name:
        return []
    match = RE_PII_COLUMN.search(col_name)
    if not match:
        return []
    return [f"PII_COLUMN:{match.group(1).upper()}"]


_TAG_ORDER: tuple[str, ...] = (
    "SSN",
    "EIN",
    "ABA_ROUTING",
    "EMAIL",
    "PHONE",
    "IBAN",
    "CC_PAN",
    "HEX_64",
    "HIGH_ENTROPY_SECRET",
)


def detect_pii_in_value(
    value: str,
    *,
    col_name: str | None = None,
    exempt_high_entropy: bool = False,
) -> list[str]:
    """Detect PII, routing numbers, PANs, raw 64-hex, or high-entropy secrets in text."""
    if not value or len(value) < 6 or (len(value) < 9 and "@" not in value):
        return []
    matched = {
        tag
        for _, _, tag in detect_pii_spans_with_tags(
            value,
            col_name=col_name,
            exempt_high_entropy=exempt_high_entropy,
            include_redacted_leaks=False,
        )
    }
    return [tag for tag in _TAG_ORDER if tag in matched]


def _replace_pii_spans(text: str, token: str, *, col_name: str | None = None) -> str:
    """Replace detected PII/secret spans in text with `token`."""
    if not text:
        return text
    spans = find_pii_spans(text, col_name=col_name, include_redacted_leaks=False)
    if not spans:
        return text
    out: list[str] = []
    pos = 0
    for s, e in spans:
        out.extend((text[pos:s], token))
        pos = e
    out.append(text[pos:])
    return "".join(out)


def mask_pii_text(text: str, *, col_name: str | None = None) -> str:
    """Replace detected PII/secret substrings in text with '<MASKED_PII>'."""
    return _replace_pii_spans(text, MASKED_PII_TOKEN, col_name=col_name)


def truncate_preserving_masked_pii(text: str, limit: int) -> str:
    """Truncate text to <= limit chars without bisecting a <MASKED_PII> token."""
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    tok_len = len(MASKED_PII_TOKEN)
    idx = text.rfind(
        MASKED_PII_TOKEN, max(0, limit - tok_len + 1), min(len(text), limit + tok_len - 1)
    )
    if idx != -1 and idx < limit < idx + tok_len:
        return text[:idx].rstrip()
    return text[:limit]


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


def _strip_redaction_placeholders(text: str) -> str:
    cleaned = text
    for _ in range(len(text) + 1):
        next_val = _MASKED_PII_TOKEN_RE.sub("", cleaned)
        next_val = _strip_redacted_brackets_once(next_val)
        if next_val == cleaned:
            break
        cleaned = next_val
    return cleaned


def strip_pii_spans(
    text: str,
    *,
    col_name: str | None = None,
    strip_placeholders: bool = True,
) -> str:
    """Strip raw PII spans (and optional placeholders) without emitting [REDACTED_PII]."""
    if not text:
        return text
    cleaned = _strip_redaction_placeholders(text) if strip_placeholders else text
    cleaned = _replace_pii_spans(cleaned, "", col_name=col_name)
    if strip_placeholders:
        cleaned = _strip_redaction_placeholders(cleaned)
    lines = [re.sub(r"[ \t]{2,}", " ", line).strip() for line in cleaned.splitlines()]
    if len(lines) > 1:
        return "\n".join(line for line in lines if line)
    return lines[0] if lines else ""


def has_redacted_placeholder(text: str) -> bool:
    """Return True if text contains '<MASKED_PII>' or '[REDACTED_*' placeholders."""
    return bool(REDACTED_LEAK_RE.search(text))


def ensure_no_redacted_placeholder(text: str, *, context: str = "Payload") -> None:
    """Raise REDACTED_PLACEHOLDER_LEAK if text contains forbidden redaction placeholders."""
    if has_redacted_placeholder(text):
        raise OpenDVError(
            f"{context} contains forbidden redaction placeholder (<MASKED_PII> or [REDACTED_*]).",
            error_code=ErrorCode.REDACTED_PLACEHOLDER_LEAK,
        )


def mask_cell_value(
    value: str | None,
    *,
    col_name: str | None = None,
    column_pii_tags: Sequence[str] = (),
) -> str | None:
    """Mask a cell value to '<MASKED_PII>' if column or value triggers PII rules."""
    if value is None:
        return None
    if column_pii_tags:
        return MASKED_PII_TOKEN
    if detect_pii_in_value(value, col_name=col_name):
        return MASKED_PII_TOKEN
    return value


def _normalize_salt(salt: bytes | str) -> bytes:
    return salt.encode("utf-8") if isinstance(salt, str) else salt


def compute_salt_digest(salt: bytes | str) -> str:
    """Return 16-hex HMAC-SHA256 prefix identifying a PII tokenization salt."""
    return hmac.new(
        _normalize_salt(salt), b"opendv-proving-salt-id-v1", hashlib.sha256
    ).hexdigest()[:16]


def tokenize_pii_scalar(value: Any, *, salt: bytes | str) -> str | None:
    """Deterministically and idempotently tokenize a non-null scalar via HMAC-SHA256."""
    if value is None:
        return None
    text = str(value)
    if PII_TOKEN_RE.fullmatch(text):
        return text
    digest = hmac.new(_normalize_salt(salt), text.encode("utf-8"), hashlib.sha256).hexdigest()[:16]
    return f"<PII:{digest}>"


def tokenize_row_pii(
    row: Mapping[str, Any],
    *,
    pii_columns: set[str] | frozenset[str],
    salt: bytes | str,
) -> dict[str, Any]:
    """Tokenize PII columns and inline PII-detected string cells across a row dict."""
    tokenized: dict[str, Any] = {}
    for key, val in row.items():
        if val is None:
            tokenized[key] = None
        elif key in pii_columns or (
            isinstance(val, str) and bool(detect_pii_in_value(val, col_name=key))
        ):
            tokenized[key] = tokenize_pii_scalar(val, salt=salt)
        else:
            tokenized[key] = val
    return tokenized


def redact_pii_value_frequencies(
    items: Sequence[ValueFreqItem],
    *,
    is_pii_col: bool,
    col_name: str | None = None,
) -> list[ValueFreqItem]:
    """Redact PII values in ColumnProfile top_value_frequencies while preserving counts."""
    redacted: list[ValueFreqItem] = []
    for idx, item in enumerate(items):
        if is_pii_col or detect_pii_in_value(item.value, col_name=col_name):
            redacted.append(ValueFreqItem(value=f"<MASKED_PII_{idx}>", count=item.count))
        else:
            redacted.append(item)
    return redacted


__all__ = [
    "DDL_STOPWORDS",
    "MASKED_PII_TOKEN",
    "PII_TOKEN_RE",
    "REDACTED_LEAK_RE",
    "RE_ABA_CONTEXT",
    "RE_ABA_DIGITS",
    "RE_CC_PAN",
    "RE_EIN",
    "RE_EMAIL",
    "RE_HEX_64",
    "RE_IBAN",
    "RE_PHONE",
    "RE_PII_COLUMN",
    "RE_SSN",
    "compute_salt_digest",
    "compute_shannon_entropy",
    "detect_pii_in_column_name",
    "detect_pii_in_value",
    "ensure_no_redacted_placeholder",
    "find_high_entropy_tokens",
    "find_pii_spans",
    "find_pipe_table_aba_spans",
    "has_redacted_placeholder",
    "is_non_credential_digest_column",
    "is_valid_aba_routing",
    "is_valid_iban",
    "is_valid_luhn",
    "mask_cell_value",
    "mask_pii_text",
    "mask_pipe_tables_in_text",
    "redact_pii_value_frequencies",
    "split_identifier_tokens",
    "strip_pii_spans",
    "table_has_aba_context",
    "tokenize_pii_scalar",
    "tokenize_row_pii",
    "truncate_preserving_masked_pii",
]

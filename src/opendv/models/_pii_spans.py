"""Layer-1 pure PII character-span finder & identifier tokenizer shared across layers."""

from __future__ import annotations

import collections
import math
import re
from collections.abc import Set as AbstractSet
from typing import Final

MASKED_PII_TOKEN: Final[str] = "<MASKED_PII>"
REDACTED_LEAK_RE: Final[re.Pattern[str]] = re.compile(r"(?:<MASKED_PII>|\[REDACTED_)")
_MASKED_PII_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"<MASKED_PII>", re.IGNORECASE)
_REDACTED_PREFIX: Final[str] = "[redacted_"

RE_SSN: Final[re.Pattern[str]] = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
RE_EIN: Final[re.Pattern[str]] = re.compile(r"\b\d{2}-\d{7}\b")
RE_ABA_DIGITS: Final[re.Pattern[str]] = re.compile(r"\b\d{9}\b")
RE_ABA_CONTEXT: Final[re.Pattern[str]] = re.compile(r"(?i)\b(aba|routing|rtn)\b")
RE_EMAIL: Final[re.Pattern[str]] = re.compile(
    r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"
)
RE_PHONE: Final[re.Pattern[str]] = re.compile(
    r"(?<!\d)(?:\+?1[-.\s]?)?(?:\(\d{3}\)|\d{3})[-.\s]\d{3}[-.\s]\d{4}(?!\d)"
)
RE_IBAN: Final[re.Pattern[str]] = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b")
RE_CC_PAN: Final[re.Pattern[str]] = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
RE_HEX_64: Final[re.Pattern[str]] = re.compile(r"\b[0-9a-fA-F]{64}\b")

RE_PII_COLUMN: Final[re.Pattern[str]] = re.compile(
    r"("
    r"(?:(?<![A-Za-z0-9])|(?<=[a-z0-9])(?=[A-Z]))"
    r"(?i:ssn|tin|ein|dob|zip|aba|"
    r"tax_?id|acct_?num|account_?number|holder_?name|credit_?card|card_?number)"
    r"(?:(?![A-Za-z0-9])|(?=[A-Z]))"
    r"|(?i:passport|birth|email|phone|mobile|"
    r"address|street|postal|salary|wage|iban|"
    r"beneficiary|routing)"
    r")"
)
PII_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"^<PII:[0-9a-f]{16}>$")

_SNAKE_CASE_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)+$")
_UPPER_SNAKE_CASE_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+$")
_CAMEL_CASE_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:[A-Z][a-z]+){2,}$|^[a-z]+(?:[A-Z][a-z]+)+$"
)
_EXEMPT_HEX_COL_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)^(?:hk_|hash_diff)|(?:_hk|_sha256|_digest|_fingerprint|_hash_diff|_hashdiff)$"
)
_PIPE_SEP_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?|\|(?:\s*:?-{3,}:?\s*\|)+)$"
)
_SYNTHETIC_ABA_PREFIXES: Final[tuple[str, ...]] = ("1900", "2026", "0000")
_MIN_TOKEN_ENTROPY: Final[float] = 4.2
_ENTROPY_MIN_LEN: Final[int] = 24
_TOKEN_STRIP_CHARS = ",;()[]{}'\"<>"

_EXEMPT_DOMAIN_CODE_CONTEXT_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b(?:icd[- ]?(?:9|10)(?:\s*cm)?|cpt|ndc|npi|loinc|rxnorm|hcpcs|drg|"
    r"tracking(?:\s*(?:id|no|nbr|number|#))?|waybill|awb|"
    r"shipment(?:\s*(?:id|no|nbr|#))?|parcel)\b"
)
_EXPLICIT_PII_LABEL_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b(?:ssn|social\s+security|ein|tax[- ]?id|aba|routing|rtn"
    r"|card|pan|visa|mastercard|amex)\b"
)
_ZERO_WIDTH_RE: Final[re.Pattern[str]] = re.compile(r"[\u200b-\u200f\u2060\ufeff\u00ad]")
_IDENT_CAMEL_SPLIT_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])|(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])"
)

DDL_STOPWORDS: Final[frozenset[str]] = frozenset({
    "id", "cd", "flg", "ind", "sts", "nbr", "num",
    "dt", "ts", "dts", "tms", "key", "pk", "fk", "bk", "hk", "sk",
    "tbl", "col", "fld", "hdr", "dtl", "mstr", "rec", "row", "val",
    "src", "tgt", "sys", "vw", "tmp", "stg",
})

_IBAN_COUNTRY_LENGTHS: Final[dict[str, int]] = {
    "AL": 28, "AD": 24, "AT": 20, "AZ": 28, "BH": 22, "BY": 28, "BE": 16, "BA": 20,
    "BR": 29, "BG": 22, "CR": 22, "HR": 21, "CY": 28, "CZ": 24, "DK": 18, "DO": 28,
    "TL": 23, "EE": 20, "FO": 18, "FI": 18, "FR": 27, "GE": 22, "DE": 22, "GI": 23,
    "GR": 27, "GL": 18, "GT": 28, "HU": 28, "IS": 26, "IQ": 23, "IE": 22, "IL": 23,
    "IT": 27, "JO": 30, "KZ": 20, "XK": 20, "KW": 30, "LV": 21, "LB": 28, "LI": 21,
    "LT": 20, "LU": 20, "MK": 19, "MT": 31, "MR": 27, "MU": 30, "MC": 27, "MD": 24,
    "ME": 22, "NL": 18, "NO": 15, "PK": 24, "PS": 29, "PL": 28, "PT": 25, "QA": 29,
    "RO": 24, "LC": 32, "SM": 27, "ST": 25, "SA": 24, "RS": 22, "SC": 31, "SK": 24,
    "SI": 20, "ES": 24, "SE": 24, "CH": 21, "TN": 24, "TR": 26, "UA": 29, "AE": 23,
    "GB": 22, "VA": 22, "VG": 24,
}


def split_identifier_tokens(
    identifier: str,
    *,
    drop_stopwords: bool = False,
    stopwords: AbstractSet[str] = DDL_STOPWORDS,
) -> list[str]:
    """Split camelCase, PascalCase, snake_case, kebab-case, spaced, and dotted identifiers."""
    if not identifier:
        return []
    tokens: list[str] = []
    for chunk in re.split(r"[^A-Za-z0-9]+", identifier):
        if not chunk:
            continue
        for sub in _IDENT_CAMEL_SPLIT_RE.split(chunk):
            low = sub.lower()
            if not low:
                continue
            if drop_stopwords and low in stopwords:
                continue
            tokens.append(low)
    return tokens


def compute_shannon_entropy(text: str) -> float:
    """Compute Shannon entropy in bits per character."""
    if not text:
        return 0.0
    n = len(text)
    counts = collections.Counter(text)
    return -sum((count / n) * math.log2(count / n) for count in counts.values())


def is_valid_aba_routing(digits: str) -> bool:
    """Validate 9-digit US ABA routing number via [3,7,1] Mod-10 checksum."""
    if len(digits) != 9 or not digits.isdigit() or digits.startswith(_SYNTHETIC_ABA_PREFIXES):
        return False
    d = [int(ch) for ch in digits]
    checksum = 3 * (d[0] + d[3] + d[6]) + 7 * (d[1] + d[4] + d[7]) + (d[2] + d[5] + d[8])
    return checksum % 10 == 0


def is_valid_luhn(pan: str) -> bool:
    """Validate payment card PAN via Luhn Mod-10 checksum."""
    digits = [int(ch) for ch in pan if ch.isdigit()]
    if not (13 <= len(digits) <= 19):
        return False
    total = 0
    for idx, val in enumerate(reversed(digits)):
        total += (val * 2 - 9 if val * 2 > 9 else val * 2) if idx % 2 == 1 else val
    return total % 10 == 0


def is_valid_iban(iban: str) -> bool:
    """Validate IBAN using ISO-13616 country length table and ISO-7064 Mod-97 checksum."""
    compact = re.sub(r"[\s-]+", "", iban).upper()
    expected_len = _IBAN_COUNTRY_LENGTHS.get(compact[:2])
    if expected_len is None or len(compact) != expected_len:
        return False
    if not compact[2:4].isdigit() or not compact.isalnum():
        return False
    rearranged = compact[4:] + compact[:4]
    numeric = "".join(str(ord(ch) - 55) if ch.isalpha() else ch for ch in rearranged)
    return int(numeric) % 97 == 1


def is_non_credential_digest_column(col_name: str | None) -> bool:
    """Return True if column name represents a non-credential Open-DV HK/digest column."""
    return bool(col_name and _EXEMPT_HEX_COL_RE.search(col_name.strip()))


def _is_exempt_entropy_token(token: str) -> bool:
    if MASKED_PII_TOKEN in token or "[REDACTED" in token:
        return True
    lower = token.lower()
    if lower.startswith(("urn:", "http://", "https://")):
        return True
    if _SNAKE_CASE_RE.fullmatch(token) or _UPPER_SNAKE_CASE_RE.fullmatch(token):
        return True
    return bool(_CAMEL_CASE_RE.fullmatch(token))


def find_high_entropy_tokens(text: str) -> list[str]:
    """Return high-entropy secret-like tokens (>= 24 chars, H >= 4.2 bits/char)."""
    hits: list[str] = []
    for raw_tok in text.split():
        tok = raw_tok.strip(_TOKEN_STRIP_CHARS)
        if (
            len(tok) >= _ENTROPY_MIN_LEN
            and not _is_exempt_entropy_token(tok)
            and compute_shannon_entropy(tok) >= _MIN_TOKEN_ENTROPY
        ):
            hits.append(tok)
    return hits


def _split_pipe_cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def find_pipe_table_aba_spans(text: str) -> list[tuple[int, int]]:
    """Find [start, end) spans of ABA digits in pipe tables with ABA context."""
    if not text or "|" not in text:
        return []
    lines = text.splitlines(keepends=True)
    offsets: list[int] = []
    pos = 0
    for ln in lines:
        offsets.append(pos)
        pos += len(ln)
    spans: list[tuple[int, int]] = []

    def _scan_row(row_idx: int, ln: str, *, force: bool = False) -> None:
        if force or RE_ABA_CONTEXT.search(" ".join(_split_pipe_cells(ln))):
            base = offsets[row_idx]
            for m in RE_ABA_DIGITS.finditer(ln):
                if is_valid_aba_routing(m.group(0)):
                    spans.append((base + m.start(), base + m.end()))

    idx, n = 0, len(lines)
    while idx < n:
        stripped = lines[idx].strip()
        if "|" in stripped and idx + 1 < n and _PIPE_SEP_RE.match(lines[idx + 1].strip()):
            end_idx = idx + 2
            while end_idx < n and "|" in lines[end_idx] and lines[end_idx].strip():
                end_idx += 1
            hdr_cells = _split_pipe_cells(lines[idx])
            eff_cells = (
                hdr_cells
                if any(hdr_cells)
                else (_split_pipe_cells(lines[idx + 2]) if idx + 2 < end_idx else [])
            )
            hdr_aba = bool(RE_ABA_CONTEXT.search(" ".join(eff_cells)))
            for r_idx in (idx, *range(idx + 2, end_idx)):
                _scan_row(r_idx, lines[r_idx], force=hdr_aba)
            idx = end_idx
            continue
        if "|" in stripped and (stripped.startswith("|") or stripped.count("|") >= 2):
            _scan_row(idx, lines[idx])
        idx += 1
    return spans


def _is_domain_code_exempt(text: str, start: int, end: int) -> bool:
    """Return True if a +-32-char window indicates a medical/tracking ID without PII labels."""
    ctx = text[max(0, start - 32) : min(len(text), end + 32)]
    return bool(_EXEMPT_DOMAIN_CODE_CONTEXT_RE.search(ctx)) and not bool(
        _EXPLICIT_PII_LABEL_RE.search(ctx)
    )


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


def _scan_tagged_spans(
    text: str,
    *,
    col_name: str | None = None,
    exempt_high_entropy: bool = False,
    include_redacted_leaks: bool = False,
) -> list[tuple[int, int, str]]:
    tagged: list[tuple[int, int, str]] = []
    for m in RE_ABA_DIGITS.finditer(text):
        if is_valid_aba_routing(m.group(0)):
            ctx = text[max(0, m.start() - 32) : min(len(text), m.end() + 32)]
            if RE_ABA_CONTEXT.search(ctx) and not _is_domain_code_exempt(text, m.start(), m.end()):
                tagged.append((m.start(), m.end(), "ABA_ROUTING"))
    for s, e in find_pipe_table_aba_spans(text):
        tagged.append((s, e, "ABA_ROUTING"))
    for m in RE_SSN.finditer(text):
        if not _is_domain_code_exempt(text, m.start(), m.end()):
            tagged.append((m.start(), m.end(), "SSN"))
    for m in RE_EIN.finditer(text):
        if not _is_domain_code_exempt(text, m.start(), m.end()):
            tagged.append((m.start(), m.end(), "EIN"))
    for m in RE_EMAIL.finditer(text):
        tagged.append((m.start(), m.end(), "EMAIL"))
    for m in RE_PHONE.finditer(text):
        if not _is_domain_code_exempt(text, m.start(), m.end()):
            tagged.append((m.start(), m.end(), "PHONE"))
    for m in RE_IBAN.finditer(text):
        if is_valid_iban(m.group(0)):
            tagged.append((m.start(), m.end(), "IBAN"))
    for m in RE_CC_PAN.finditer(text):
        if is_valid_luhn(m.group(0)) and not _is_domain_code_exempt(text, m.start(), m.end()):
            tagged.append((m.start(), m.end(), "CC_PAN"))
    if not exempt_high_entropy and not is_non_credential_digest_column(col_name):
        for m in RE_HEX_64.finditer(text):
            if not _is_domain_code_exempt(text, m.start(), m.end()):
                tagged.append((m.start(), m.end(), "HEX_64"))
        secret_tokens = set(find_high_entropy_tokens(text))
        if secret_tokens:
            for m in re.finditer(r"\S+", text):
                raw_tok = m.group(0)
                stripped = raw_tok.strip(_TOKEN_STRIP_CHARS)
                if stripped in secret_tokens:
                    lead = len(raw_tok) - len(raw_tok.lstrip(_TOKEN_STRIP_CHARS))
                    s_idx = m.start() + lead
                    e_idx = s_idx + len(stripped)
                    if not _is_domain_code_exempt(text, s_idx, e_idx):
                        tagged.append((s_idx, e_idx, "HIGH_ENTROPY_SECRET"))
    if include_redacted_leaks:
        for m in REDACTED_LEAK_RE.finditer(text):
            tagged.append((m.start(), m.end(), "REDACTED_LEAK"))
    return tagged


def detect_pii_spans_with_tags(
    text: str,
    *,
    col_name: str | None = None,
    exempt_high_entropy: bool = False,
    include_redacted_leaks: bool = False,
) -> list[tuple[int, int, str]]:
    """Detect tagged [start, end, tag) PII spans including zero-width-obfuscated tokens."""
    if not text:
        return []
    hits = _scan_tagged_spans(
        text,
        col_name=col_name,
        exempt_high_entropy=exempt_high_entropy,
        include_redacted_leaks=include_redacted_leaks,
    )
    if _ZERO_WIDTH_RE.search(text):
        orig_indices: list[int] = []
        stripped_chars: list[str] = []
        for idx, ch in enumerate(text):
            if _ZERO_WIDTH_RE.match(ch):
                continue
            orig_indices.append(idx)
            stripped_chars.append(ch)
        stripped_text = "".join(stripped_chars)
        for s, e, tag in _scan_tagged_spans(
            stripped_text,
            col_name=col_name,
            exempt_high_entropy=exempt_high_entropy,
            include_redacted_leaks=include_redacted_leaks,
        ):
            if s < e <= len(orig_indices):
                hits.append((orig_indices[s], orig_indices[e - 1] + 1, tag))
    return hits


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
    tagged = detect_pii_spans_with_tags(
        text,
        col_name=col_name,
        exempt_high_entropy=exempt_high_entropy,
        include_redacted_leaks=include_redacted_leaks,
    )
    return _merge_spans([(s, e) for s, e, _ in tagged])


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
    "_MASKED_PII_TOKEN_RE",
    "_REDACTED_PREFIX",
    "_TOKEN_STRIP_CHARS",
    "_merge_spans",
    "compute_shannon_entropy",
    "detect_pii_spans_with_tags",
    "find_high_entropy_tokens",
    "find_pii_spans",
    "find_pipe_table_aba_spans",
    "is_non_credential_digest_column",
    "is_valid_aba_routing",
    "is_valid_iban",
    "is_valid_luhn",
    "split_identifier_tokens",
]

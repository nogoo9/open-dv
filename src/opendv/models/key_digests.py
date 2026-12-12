"""Layer-1 shared key canonicalization, salted uint64 digests, and keyspace shape inference.

Pure stdlib + sibling opendv.models.* ONLY (never re-exported from opendv.models.__init__).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
import secrets
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from typing import Any, Final

from opendv.models.pii_tokenizer import MASKED_PII_TOKEN
from opendv.models.vault_ir import DecimalType, map_sql_to_portable_type

MAX_DIGESTS_PER_KEY: Final[int] = 10_000

_UUID_RE: Final[re.Pattern[str]] = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_INT_RE: Final[re.Pattern[str]] = re.compile(r"^-?\d+$")
_CODE_UPPER_RE: Final[re.Pattern[str]] = re.compile(r"^(?=.*[A-Z])[A-Z0-9][A-Z0-9_/-]{0,31}$")
_SENTINEL_TEXTS: Final[frozenset[str]] = frozenset(
    {"N/A", "NA", "NONE", "NULL", "UNKNOWN", "TBD", "<NULL>"}
)
_SENTINEL_NUMS: Final[frozenset[str]] = frozenset({"0", "-1", "-2"})
_CONCRETE_KEYSPACE_SHAPES: Final[frozenset[str]] = frozenset(
    {"UUID", "INT_SEQ", "CODE_UPPER", "EMAIL", "DECIMAL"}
)


def normalize_salt(salt: bytes | str | None) -> bytes:
    """Normalize optional HMAC salt to raw bytes (generating 16 random bytes when None)."""
    if salt is None:
        return secrets.token_bytes(16)
    return salt.encode("utf-8") if isinstance(salt, str) else salt


def canonicalize_key_value(
    val: Any,
    *,
    sql_type: str,
    format_shape: str,
    is_pk: bool,
    is_decimal_type: bool | None = None,
) -> str | None:
    """Canonicalize a scalar key, skipping nulls, masked placeholders, and non-PK sentinels."""
    if val is None:
        return None
    text = val.strip() if isinstance(val, str) else str(val).strip()
    if not text or text == MASKED_PII_TOKEN:
        return None
    if not is_pk and (text.upper() in _SENTINEL_TEXTS or text in _SENTINEL_NUMS):
        return None

    if is_decimal_type is None:
        is_decimal_type = isinstance(map_sql_to_portable_type(sql_type), DecimalType)
    if isinstance(val, float) or is_decimal_type:
        try:
            dec = Decimal(text)
        except InvalidOperation:
            dec = None
        if dec is not None and dec.is_finite() and dec == dec.to_integral_value():
            text = str(int(dec))
            if not is_pk and text in _SENTINEL_NUMS:
                return None

    if format_shape == "UUID" or _UUID_RE.fullmatch(text):
        text = text.casefold()
    return text


def digest_scalar(text: str, *, salt_bytes: bytes) -> int:
    """Compute unsigned 64-bit HMAC-SHA256 digest for a canonical scalar key."""
    digest = hmac.new(salt_bytes, text.encode("utf-8"), hashlib.sha256).digest()
    return int.from_bytes(digest[:8], "big")


def digest_tuple(texts: Sequence[str], *, salt_bytes: bytes) -> int:
    """Compute unsigned 64-bit HMAC-SHA256 digest for an ordered composite key tuple."""
    payload = json.dumps(list(texts), separators=(",", ":"), ensure_ascii=False)
    return digest_scalar(payload, salt_bytes=salt_bytes)


def infer_keyspace_shape(
    format_shape: str,
    sample_values: Sequence[str | None] = (),
) -> str:
    """Return concrete keyspace shape from `format_shape` or >=80% sample-value match.

    Returns `format_shape` unchanged if already in
    {"UUID", "INT_SEQ", "CODE_UPPER", "EMAIL", "DECIMAL"}.
    Otherwise inspects non-null, non-<MASKED_PII values in `sample_values`:
    >=80% _UUID_RE -> "UUID", _INT_RE -> "INT_SEQ", _CODE_UPPER_RE -> "CODE_UPPER", else "MIXED".
    """
    if format_shape in _CONCRETE_KEYSPACE_SHAPES:
        return format_shape
    vals = [
        stripped
        for v in sample_values
        if v is not None and (stripped := v.strip()) and not stripped.startswith("<MASKED_PII")
    ]
    if not vals:
        return "MIXED"
    min_match = math.ceil(0.8 * len(vals))
    if sum(1 for v in vals if _UUID_RE.fullmatch(v)) >= min_match:
        return "UUID"
    if sum(1 for v in vals if _INT_RE.fullmatch(v)) >= min_match:
        return "INT_SEQ"
    if sum(1 for v in vals if _CODE_UPPER_RE.fullmatch(v)) >= min_match:
        return "CODE_UPPER"
    return "MIXED"


__all__ = [
    "MAX_DIGESTS_PER_KEY",
    "canonicalize_key_value",
    "digest_scalar",
    "digest_tuple",
    "infer_keyspace_shape",
    "normalize_salt",
]

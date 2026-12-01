"""Canonicalization, hashing, stem matching, & composite FK helpers for containment.py."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from typing import Any, Final, Literal

from opendv.models.modeling_preferences import SURROGATE_BK_RE, PkContainmentOverlap
from opendv.models.pii_tokenizer import MASKED_PII_TOKEN
from opendv.models.sources import ColumnProfile, TableProfile
from opendv.models.vault_ir import DecimalType, map_sql_to_portable_type

_COL_SUFFIX_RE: Final[re.Pattern[str]] = re.compile(r"(?:_id|_key|_code|_pk|_num|_no|_sk|id)$")
_UUID_RE: Final[re.Pattern[str]] = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_SENTINEL_TEXTS: Final[frozenset[str]] = frozenset(
    {"N/A", "NA", "NONE", "NULL", "UNKNOWN", "TBD", "<NULL>"}
)
_SENTINEL_NUMS: Final[frozenset[str]] = frozenset({"0", "-1", "-2"})
_SKIP_SHAPES: Final[frozenset[str]] = frozenset({"ISO_DATE", "ISO_TIMESTAMP", "FREE_TEXT"})
_SKIP_PORTABLE: Final[frozenset[str]] = frozenset(
    {"BOOLEAN", "DATE32", "TIMESTAMP_UTC_US", "JSON_DOCUMENT"}
)
_FK_SUFFIXES: Final[tuple[str, ...]] = ("_id", "_key", "_code", "_pk", "_num", "_no", "_sk")
_TOK_RE: Final[re.Pattern[str]] = re.compile(r"[^a-z0-9]+")
_CAMEL_RE: Final[re.Pattern[str]] = re.compile(r"([a-z0-9])([A-Z])")
_SELF_HIERARCHY_NAME_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:reports_?to|supervisor|manager|mgr|parent|superior|ancestor|boss|"
    r"mentor|sponsor|referrer|approver|managed_by|owned_by|referred_by|"
    r"replaced_by|superseded_by|(?:^|_)(?:super|head|lead|root|prev|prior)(?:_|$))",
    re.IGNORECASE,
)
_INT_MEASURE_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:qty|quantity|rating|tier|version|ver|level|lvl|rank|count|cnt|amt|amount|score|pct|"
    r"num|seq|priority|size|age|year|month|day|days|units?|total|weight|index)$"
)


@dataclass
class ColEntry:
    """Indexed column representation for inverted containment matching."""

    source_id: str
    table: TableProfile
    col: ColumnProfile
    digests: set[int]
    raw_texts: list[str]
    is_complete: bool
    is_target: bool
    type_family: str


def normalize_salt(salt: bytes | str | None) -> bytes:
    """Normalize optional HMAC salt to raw bytes."""
    if salt is None:
        return secrets.token_bytes(16)
    return salt.encode("utf-8") if isinstance(salt, str) else salt


@lru_cache(maxsize=4096)
def _table_stems(table_name: str) -> tuple[str, ...]:
    stems: set[str] = set()
    for tok in _TOK_RE.split(table_name.lower()):
        if not tok:
            continue
        stems.add(tok)
        if tok.endswith("ies") and len(tok) > 3:
            stems.add(tok[:-3] + "y")
        elif tok.endswith("s") and len(tok) > 2:
            stems.add(tok[:-1])
    return tuple(stems)


@lru_cache(maxsize=4096)
def _col_stem_candidates(col_name: str) -> tuple[str, ...]:
    col_stem = _COL_SUFFIX_RE.sub("", col_name.strip().lower())
    if len(col_stem) < 2:
        return ()
    return (col_stem, *(t for t in _TOK_RE.split(col_stem) if len(t) >= 3))


@lru_cache(maxsize=65536)
def matches_table_stem(table_name: str, col_name: str) -> bool:
    """Return True if column stem or token matches a table-name stem."""
    col_cands = _col_stem_candidates(col_name)
    if not col_cands:
        return False
    for s in _table_stems(table_name):
        for c in col_cands:
            if (
                s == c
                or (len(c) >= 3 and s.startswith(c))
                or (len(c) >= 4 and len(s) >= 4 and c[:4] == s[:4])
            ):
                return True
    return False


@lru_cache(maxsize=8192)
def has_fk_suffix(col_name: str) -> bool:
    """Return True if column name carries a standard FK identifier suffix."""
    low = col_name.strip().lower()
    return low.endswith(_FK_SUFFIXES) or (len(low) > 2 and low.endswith("id"))


def type_family(col: ColumnProfile) -> str:
    """Map column SQL type to coarse portable compatibility family."""
    ptype = map_sql_to_portable_type(col.sql_type)
    if ptype in ("INT32", "INT64") or isinstance(ptype, DecimalType):
        return "NUMERIC"
    if ptype == "FIXED_BINARY_32":
        return "BINARY"
    return "STRING"


def should_skip_column(col: ColumnProfile) -> bool:
    """Return True for non-key column shapes and types (BOOLEAN/DATE/TIMESTAMP/FREE_TEXT)."""
    if col.format_shape in _SKIP_SHAPES:
        return True
    ptype = map_sql_to_portable_type(col.sql_type)
    return isinstance(ptype, str) and ptype in _SKIP_PORTABLE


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


def is_target_col(tbl: TableProfile, col: ColumnProfile) -> bool:
    """Return True if column is a valid single-col PK, natural BK, or >= 95% unique non-trap."""
    uniqueness_ratio = col.distinct_count_est / max(1, tbl.row_count_est)
    pk_count = sum(1 for c in tbl.columns if c.is_pk)
    if col.is_pk:
        return pk_count <= 1 or uniqueness_ratio >= 0.95
    if col.format_shape == "INT_SEQ":
        return uniqueness_ratio >= 0.95 and (
            bool(SURROGATE_BK_RE.fullmatch(col.col_name.strip()))
            or matches_table_stem(tbl.table_name, col.col_name)
        )
    return uniqueness_ratio >= 0.95 or col.col_name == tbl.best_non_surrogate_bk_candidate_col


def right_rank(
    tbl: TableProfile,
    col: ColumnProfile,
    digest_count: int,
    overlap_into: float,
) -> tuple[int, int, int, float, int, int, str, str]:
    """Deterministic preference rank when deduplicating 1:1 bidirectional overlaps."""
    return (
        1 if col.is_pk else 0,
        1 if col.col_name == tbl.best_non_surrogate_bk_candidate_col else 0,
        1 if matches_table_stem(tbl.table_name, col.col_name) else 0,
        round(overlap_into, 6),
        digest_count,
        0 if col.surrogate_score >= 0.75 else 1,
        tbl.table_id,
        col.col_name,
    )


def to_overlap_dto(
    left_source_id: str,
    left_table_id: str,
    left_cols: Sequence[str],
    right_source_id: str,
    right_table_id: str,
    right_cols: Sequence[str],
    *,
    overlap_ratio: float,
    compared_hashes: int,
    reverse_overlap: float | None,
    right_distinct: int | None,
    left_is_complete: bool,
    right_is_complete: bool,
    edge_kind: Literal["foreign_key", "self_table_hierarchy", "composite_fk", "lookup"],
    confidence_tier: Literal["HIGH", "MEDIUM", "LOW_SUPPRESSED"],
    suppression_reasons: Sequence[str] = (),
) -> PkContainmentOverlap:
    """Build a populated PkContainmentOverlap DTO."""
    scope: Literal["intra_source", "cross_source"] = (
        "intra_source" if left_source_id == right_source_id else "cross_source"
    )
    return PkContainmentOverlap(
        left_source_id=left_source_id,
        left_table_id=left_table_id,
        left_col=left_cols[-1],
        right_source_id=right_source_id,
        right_table_id=right_table_id,
        right_col=right_cols[-1],
        overlap_ratio=round(min(1.0, max(0.0, overlap_ratio)), 6),
        compared_hashes=max(1, compared_hashes),
        edge_scope=scope,
        edge_kind=edge_kind,
        left_cols=list(left_cols),
        right_cols=list(right_cols),
        reverse_overlap_ratio=(
            round(min(1.0, max(0.0, reverse_overlap)), 6) if reverse_overlap is not None else None
        ),
        right_distinct=right_distinct,
        left_is_complete=left_is_complete,
        right_is_complete=right_is_complete,
        confidence_tier=confidence_tier,
        suppression_reasons=list(suppression_reasons),
    )


def _is_non_fk_measure_int(col_name: str, format_shape: str | None) -> bool:
    if format_shape != "INT_SEQ" or has_fk_suffix(col_name):
        return False
    snake = _CAMEL_RE.sub(r"\1_\2", col_name.strip()).lower()
    return any(_INT_MEASURE_RE.match(t) for t in _TOK_RE.split(snake) if t)


def is_int_seq_coincidence(left: ColEntry, right: ColEntry, reverse_overlap: float) -> bool:
    """Return True if an INT_SEQ overlap is an integer coincidence trap."""
    lc, rc = left.col, right.col
    if lc.format_shape != "INT_SEQ":
        return False
    ln, rn = lc.col_name.strip(), rc.col_name.strip()
    if lc.fk_ref == f"{right.table.table_name}.{rc.col_name}":
        return False
    if left.table.table_id == right.table.table_id:
        return not _SELF_HIERARCHY_NAME_RE.search(lc.col_name)
    if not (rc.is_pk or rc.surrogate_score >= 0.75 or rc.format_shape == "INT_SEQ"):
        return False
    if _is_non_fk_measure_int(lc.col_name, lc.format_shape):
        return True
    has_fk = has_fk_suffix(lc.col_name)
    if matches_table_stem(right.table.table_name, lc.col_name):
        return False

    if lc.shape_stats is not None:
        left_distinct_ratio = lc.shape_stats.distinct_ratio
    elif left.raw_texts:
        left_distinct_ratio = len(left.digests) / len(left.raw_texts)
    else:
        left_distinct_ratio = lc.distinct_count_est / max(1, left.table.row_count_est)

    same_non_surr_name = ln.lower() == rn.lower() and not SURROGATE_BK_RE.fullmatch(ln)
    if left_distinct_ratio >= 0.95 and not same_non_surr_name:
        return True
    if len(left.digests) <= 10:
        if (
            SURROGATE_BK_RE.fullmatch(rn)
            or rc.surrogate_score >= 0.75
            or not has_fk
            or (len(left.digests) <= 4 and not same_non_surr_name)
        ):
            return True
        if (
            not same_non_surr_name
            and rc.format_shape == "INT_SEQ"
            and left.raw_texts
            and all(t.isdigit() and 1 <= int(t) <= 10 for t in left.raw_texts)
        ):
            return True
    return False


def _canon(row: Mapping[str, Any], c: ColumnProfile, is_pk: bool | None = None) -> str | None:
    return canonicalize_key_value(
        row.get(c.col_name),
        sql_type=c.sql_type,
        format_shape=c.format_shape,
        is_pk=c.is_pk if is_pk is None else is_pk,
    )


def self_hierarchy_valid(
    left: ColEntry,
    right: ColEntry,
    rows: Sequence[Mapping[str, Any]],
) -> bool:
    """Return True when same-table FK shows non-self references or strict subset cardinality."""
    comparable = 0
    non_self = 0
    for row in rows:
        lv = _canon(row, left.col)
        rv = _canon(row, right.col)
        if lv is None or rv is None:
            continue
        comparable += 1
        if lv != rv:
            non_self += 1
    non_self_ratio = (non_self / comparable) if comparable > 0 else 0.0
    return non_self_ratio >= 0.25 or len(left.digests) <= 0.85 * len(right.digests)


__all__ = [
    "_TOK_RE",
    "ColEntry",
    "_canon",
    "_is_non_fk_measure_int",
    "canonicalize_key_value",
    "digest_scalar",
    "digest_tuple",
    "has_fk_suffix",
    "is_int_seq_coincidence",
    "is_target_col",
    "matches_table_stem",
    "normalize_salt",
    "right_rank",
    "self_hierarchy_valid",
    "should_skip_column",
    "to_overlap_dto",
    "type_family",
]

"""Canonicalization, hashing, stem matching, & composite FK helpers for containment.py."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from typing import Any, Final, Literal

from opendv.models._ident_split import split_unicode_identifier
from opendv.models.key_digests import (
    canonicalize_key_value as _base_canonicalize_key_value,
)
from opendv.models.key_digests import (
    digest_scalar,
    digest_tuple,
    normalize_salt,
)
from opendv.models.modeling_preferences import (
    SURROGATE_BK_RE,
    InferredCardinality,
    PkContainmentOverlap,
)
from opendv.models.pii_tokenizer import MASKED_PII_TOKEN
from opendv.models.sources import ColumnProfile, TableProfile
from opendv.models.vault_ir import DecimalType, map_sql_to_portable_type

_COL_SUFFIX_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:_id|_key|_code|_pk|_num|_no|_sk|id)$", re.IGNORECASE
)
_SKIP_SHAPES: Final[frozenset[str]] = frozenset({"ISO_DATE", "ISO_TIMESTAMP", "FREE_TEXT"})
_SKIP_PORTABLE: Final[frozenset[str]] = frozenset(
    {"BOOLEAN", "DATE32", "TIMESTAMP_UTC_US", "JSON_DOCUMENT"}
)
_FK_SUFFIXES: Final[tuple[str, ...]] = ("_id", "_key", "_code", "_pk", "_num", "_no", "_sk")
_TOK_RE: Final[re.Pattern[str]] = re.compile(r"[^a-z0-9]+")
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
_SENTINEL_TEXTS: Final[frozenset[str]] = frozenset(
    {"N/A", "NA", "NONE", "NULL", "UNKNOWN", "UNK", "UNKN", "TBD", "MISSING", "NIL", "<NULL>", "-"}
)
_SENTINEL_NUMS: Final[frozenset[str]] = frozenset({"0", "-1", "-2", "-99", "-999", "-9999"})
_SENTINEL_INTS: Final[frozenset[int]] = frozenset({0, -1, -2, -99, -999, -9999})
_UNIQUE_RATIO_FLOOR: Final[float] = 0.98


@lru_cache(maxsize=1024)
def cached_portable_type(sql_type: str) -> Any:
    """Memoize map_sql_to_portable_type for hot 100k-column containment loops."""
    return map_sql_to_portable_type(sql_type)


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
    numeric_norm_digests: set[int] = field(default_factory=set)
    has_zero_padded_digits: bool = False
    valid_row_count: int = 0
    sentinel_filtered_count: int = 0


def is_fk_sentinel_value(
    val: Any,
    col: ColumnProfile | None = None,
    *,
    detected_sentinels: frozenset[str] | None = None,
) -> bool:
    """Return True if val is a legacy non-null FK sentinel (not None, blank, or MASKED_PII)."""
    if val is None or isinstance(val, bool):
        return False
    if detected_sentinels is None and col is not None and col.shape_stats is not None:
        detected = (
            frozenset(s.upper() for s in col.shape_stats.detected_sentinels if s)
            if col.shape_stats.detected_sentinels
            else frozenset()
        )
    else:
        detected = detected_sentinels or frozenset()
    if type(val) is int:
        if val in _SENTINEL_INTS:
            return True
        if not detected and -9999 < val < 999999:
            return False
        text = str(val)
    elif type(val) is str:
        text = val.strip() if (val and (val[0].isspace() or val[-1].isspace())) else val
        if not text or text == MASKED_PII_TOKEN:
            return False
    else:
        text = str(val).strip()
        if not text or text == MASKED_PII_TOKEN:
            return False
    if text in _SENTINEL_NUMS:
        return True
    upper = text.upper()
    if upper in _SENTINEL_TEXTS or (detected and upper in detected):
        return True
    if (
        text[0].isdigit()
        and text.isascii()
        and text.isdigit()
        and ((len(text) >= 2 and set(text) == {"0"}) or (len(text) >= 6 and set(text) == {"9"}))
    ):
        return True
    if isinstance(val, float) or "." in text or "e" in text or "E" in text:
        try:
            dec = Decimal(text)
        except InvalidOperation:
            return False
        if dec.is_finite() and dec == dec.to_integral_value():
            norm_int = str(int(dec))
            if norm_int in _SENTINEL_NUMS or (detected and norm_int.upper() in detected):
                return True
            if (
                len(norm_int) >= 6
                and norm_int.isascii()
                and norm_int.isdigit()
                and set(norm_int) == {"9"}
            ):
                return True
    return False


def canonicalize_key_value(
    val: Any,
    *,
    sql_type: str,
    format_shape: str,
    is_pk: bool,
    is_decimal_type: bool | None = None,
    col: ColumnProfile | None = None,
) -> str | None:
    """Canonicalize a scalar key, rejecting nulls, masked placeholders, and non-PK sentinels."""
    if not is_pk and is_fk_sentinel_value(val, col=col):
        return None
    return _base_canonicalize_key_value(
        val,
        sql_type=sql_type,
        format_shape=format_shape,
        is_pk=is_pk,
        is_decimal_type=is_decimal_type,
    )


def infer_edge_cardinality(
    *,
    left_distinct: int,
    left_valid_rows: int,
    left_is_sole_pk: bool,
    right_distinct: int,
    right_valid_rows: int,
    right_is_full_pk: bool,
    right_pk_uniqueness: float | None = None,
) -> InferredCardinality:
    """Infer empirical ONE_TO_ONE / MANY_TO_ONE / ONE_TO_MANY / MANY_TO_MANY cardinality."""
    u_left = 1.0 if left_is_sole_pk else (left_distinct / max(1, left_valid_rows))
    u_right = (
        (right_pk_uniqueness if right_pk_uniqueness is not None else 1.0)
        if right_is_full_pk
        else (right_distinct / max(1, right_valid_rows))
    )
    l_uniq = u_left >= _UNIQUE_RATIO_FLOOR
    r_uniq = u_right >= _UNIQUE_RATIO_FLOOR
    if l_uniq and r_uniq:
        return "ONE_TO_ONE"
    if not l_uniq and r_uniq:
        return "MANY_TO_ONE"
    if l_uniq and not r_uniq:
        return "ONE_TO_MANY"
    return "MANY_TO_MANY"


def normalize_zero_padded_int_text(canon: str, *, is_pk: bool) -> str | None:
    """Normalize zero-padded ASCII digit string for numeric bridge containment."""
    if not canon or not canon.isascii() or not canon.isdigit() or len(canon) > 38:
        return None
    norm = canon.lstrip("0") or "0"
    if not is_pk and norm == "0":
        return None
    return norm


@lru_cache(maxsize=4096)
def _table_stems(table_name: str) -> tuple[str, ...]:
    norm = unicodedata.normalize("NFC", table_name)
    stems: set[str] = set()
    for tok in split_unicode_identifier(norm, split_digits=False):
        if not tok:
            continue
        stems.add(tok)
        if tok.isascii() and tok.endswith("ies") and len(tok) > 3:
            stems.add(tok[:-3] + "y")
        elif tok.isascii() and tok.endswith("s") and len(tok) > 2:
            stems.add(tok[:-1])
    return tuple(stems)


@lru_cache(maxsize=4096)
def _col_stem_candidates(col_name: str) -> tuple[str, ...]:
    norm = unicodedata.normalize("NFC", col_name.strip())
    stripped = _COL_SUFFIX_RE.sub("", norm)
    col_stem = stripped.lower()
    if len(col_stem) < 2:
        return ()
    sub_toks = tuple(
        t
        for t in split_unicode_identifier(stripped, split_digits=False)
        if len(t) >= 3 or (len(t) >= 2 and not t.isascii())
    )
    return tuple(dict.fromkeys((col_stem, *sub_toks)))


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
    ptype = cached_portable_type(col.sql_type)
    if ptype in ("INT32", "INT64") or isinstance(ptype, DecimalType):
        return "NUMERIC"
    if ptype == "FIXED_BINARY_32":
        return "BINARY"
    return "STRING"


def should_skip_column(col: ColumnProfile) -> bool:
    """Return True for non-key column shapes and types (BOOLEAN/DATE/TIMESTAMP/FREE_TEXT)."""
    if col.format_shape in _SKIP_SHAPES:
        return True
    ptype = cached_portable_type(col.sql_type)
    return isinstance(ptype, str) and ptype in _SKIP_PORTABLE


def is_target_col(
    tbl: TableProfile,
    col: ColumnProfile,
    *,
    pk_count: int | None = None,
) -> bool:
    """Return True if column is a valid single-col PK, natural BK, or >= 95% unique non-trap."""
    uniqueness_ratio = col.distinct_count_est / max(1, tbl.row_count_est)
    if pk_count is None:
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
    sentinel_filtered_count: int = 0,
    inferred_cardinality: InferredCardinality | None = None,
) -> PkContainmentOverlap:
    """Build a populated PkContainmentOverlap DTO."""
    scope: Literal["intra_source", "cross_source"] = (
        "intra_source" if left_source_id == right_source_id else "cross_source"
    )
    clamped_overlap = round(min(1.0, max(0.0, overlap_ratio)), 6)
    orphan_ratio = (
        0.0
        if clamped_overlap >= 1.0
        else round(min(1.0, max(0.0, 1.0 - clamped_overlap)), 6)
    )
    return PkContainmentOverlap(
        left_source_id=left_source_id,
        left_table_id=left_table_id,
        left_col=left_cols[-1],
        right_source_id=right_source_id,
        right_table_id=right_table_id,
        right_col=right_cols[-1],
        overlap_ratio=clamped_overlap,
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
        sentinel_filtered_count=sentinel_filtered_count,
        orphan_ratio=orphan_ratio,
        inferred_cardinality=inferred_cardinality,
    )


def _is_non_fk_measure_int(col_name: str, format_shape: str | None) -> bool:
    if format_shape != "INT_SEQ" or has_fk_suffix(col_name):
        return False
    norm = unicodedata.normalize("NFC", col_name.strip())
    return any(_INT_MEASURE_RE.match(t) for t in split_unicode_identifier(norm, split_digits=False))


def is_int_seq_coincidence(
    left: ColEntry,
    right: ColEntry,
    reverse_overlap: float,
    *,
    via_numeric_norm: bool = False,
) -> bool:
    """Return True if an INT_SEQ or zero-padded overlap is an integer coincidence trap."""
    _ = reverse_overlap
    lc, rc = left.col, right.col
    if not (lc.format_shape == "INT_SEQ" or left.has_zero_padded_digits or via_numeric_norm):
        return False
    ln = unicodedata.normalize("NFC", lc.col_name.strip())
    rn = unicodedata.normalize("NFC", rc.col_name.strip())
    if lc.fk_ref == f"{right.table.table_name}.{rc.col_name}":
        return False
    if left.table.table_id == right.table.table_id:
        return not _SELF_HIERARCHY_NAME_RE.search(lc.col_name)
    if not (
        rc.is_pk
        or rc.surrogate_score >= 0.75
        or rc.format_shape == "INT_SEQ"
        or right.has_zero_padded_digits
    ):
        return False
    if _is_non_fk_measure_int(lc.col_name, lc.format_shape):
        return True
    has_fk = has_fk_suffix(lc.col_name)
    if matches_table_stem(right.table.table_name, lc.col_name):
        return False

    l_digests = left.numeric_norm_digests or left.digests
    if lc.shape_stats is not None:
        left_distinct_ratio = lc.shape_stats.distinct_ratio
    elif left.raw_texts:
        left_distinct_ratio = len(l_digests) / len(left.raw_texts)
    else:
        left_distinct_ratio = lc.distinct_count_est / max(1, left.table.row_count_est)

    same_non_surr_name = ln.lower() == rn.lower() and not SURROGATE_BK_RE.fullmatch(ln)
    if left_distinct_ratio >= 0.95 and not same_non_surr_name:
        return _is_small_seq_domain(left, right, l_digests)
    if len(l_digests) <= 10:
        if (
            SURROGATE_BK_RE.fullmatch(rn)
            or rc.surrogate_score >= 0.75
            or not has_fk
            or (len(l_digests) <= 4 and not same_non_surr_name)
        ):
            return True
        if (
            not same_non_surr_name
            and (rc.format_shape == "INT_SEQ" or right.has_zero_padded_digits or via_numeric_norm)
            and left.raw_texts
            and all(t.isascii() and t.isdigit() and 1 <= int(t) <= 10 for t in left.raw_texts)
        ):
            return True
    return False


def _is_small_seq_domain(left: ColEntry, right: ColEntry, l_digests: set[int]) -> bool:
    if len(l_digests) < 10 or not left.raw_texts:
        return True
    ints: list[int] = []
    for txt in left.raw_texts:
        stripped = txt.strip()
        body = stripped[1:] if stripped.startswith("-") else stripped
        if not (body and body.isascii() and body.isdigit()):
            return True
        ints.append(int(stripped))
    if not ints:
        return True
    min_int, max_int = min(ints), max(ints)
    span = max(len(left.digests), len(right.digests))
    return 0 <= min_int <= max(10, len(left.digests)) and max_int <= 3 * span


def _canon(row: Mapping[str, Any], c: ColumnProfile, is_pk: bool | None = None) -> str | None:
    return canonicalize_key_value(
        row.get(c.col_name),
        sql_type=c.sql_type,
        format_shape=c.format_shape,
        is_pk=c.is_pk if is_pk is None else is_pk,
        col=c,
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
    "cached_portable_type",
    "canonicalize_key_value",
    "digest_scalar",
    "digest_tuple",
    "has_fk_suffix",
    "infer_edge_cardinality",
    "is_fk_sentinel_value",
    "is_int_seq_coincidence",
    "is_target_col",
    "matches_table_stem",
    "normalize_salt",
    "normalize_zero_padded_int_text",
    "right_rank",
    "self_hierarchy_valid",
    "should_skip_column",
    "to_overlap_dto",
    "type_family",
]

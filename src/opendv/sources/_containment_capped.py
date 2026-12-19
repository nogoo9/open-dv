"""Capped-table fallback index, lazy row fallback mapping, & digest extraction helpers."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal

from opendv.models._ident_split import split_unicode_identifier
from opendv.models.key_digests import (
    canonicalize_key_value as _base_canonicalize_key_value,
)
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.pii_tokenizer import tokenize_pii_scalar
from opendv.models.sources import ColumnProfile
from opendv.models.vault_ir import DecimalType
from opendv.sources._containment_helpers import (
    ColEntry,
    cached_portable_type,
    digest_scalar,
    infer_edge_cardinality,
    is_fk_sentinel_value,
    matches_table_stem,
    right_rank,
    to_overlap_dto,
)

CAPPED_POSTING_LIST_LIMIT: Final[int] = 100
MAX_DIGEST_POSTING_LIST: Final[int] = 100
_KEY_STEM_SUFFIX_RE: Final[re.Pattern[str]] = re.compile(r"(?:_id|_key|_cd|_code|_num)$")


class FallbackRowMapping(Mapping[str, Sequence[Mapping[str, Any]]]):
    """Read-only view preferring explicit in-memory rows over a lazy ProvingRowStoreMapping."""

    def __init__(
        self,
        primary: Mapping[str, Sequence[Mapping[str, Any]]],
        fallback: Mapping[str, Sequence[Mapping[str, Any]]],
    ) -> None:
        self._primary = primary
        self._fallback = fallback

    def __getitem__(self, key: str) -> Sequence[Mapping[str, Any]]:
        if key in self._primary:
            return self._primary[key]
        return self._fallback[key]

    def __iter__(self) -> Iterator[str]:
        seen = set(self._primary)
        yield from self._primary
        for key in self._fallback:
            if key not in seen:
                yield key

    def __len__(self) -> int:
        return len(set(self._primary) | set(self._fallback))


def normalized_key_stem(name: str) -> str:
    """Lowercase snake_case stem stripping trailing _id/_key/_cd/_code/_num suffixes."""
    toks = split_unicode_identifier(name.strip(), split_digits=False)
    snake = (
        "_".join(toks) if toks else re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_")
    )
    stripped = _KEY_STEM_SUFFIX_RE.sub("", snake)
    return stripped or snake


def portable_type_bucket(sql_type: str) -> str:
    """Map SQL type via PortableLogicalType to coarse containment fallback bucket."""
    ptype = cached_portable_type(sql_type)
    if ptype in ("INT32", "INT64"):
        return "INT"
    if isinstance(ptype, DecimalType):
        return "DECIMAL"
    if ptype == "UTF8_STRING":
        return "STRING"
    if ptype == "DATE32":
        return "DATE"
    if ptype == "TIMESTAMP_UTC_US":
        return "TIMESTAMP"
    if ptype == "BOOLEAN":
        return "BOOL"
    if ptype == "FIXED_BINARY_32":
        return "BINARY"
    return "COMPLEX"


def cardinality_band(distinct_count: int) -> int:
    """Logarithmic cardinality band 0..6 via floor(log10(max(1, distinct_count)))."""
    return min(6, max(0, math.floor(math.log10(max(1, distinct_count)))))


def _table_stem_keys(table_name: str) -> tuple[str, ...]:
    base = normalized_key_stem(table_name.rsplit(".", 1)[-1])
    keys = [base]
    if base.isascii() and base.endswith("ies") and len(base) > 3:
        keys.append(base[:-3] + "y")
    elif base.isascii() and base.endswith("s") and len(base) > 2:
        keys.append(base[:-1])
    return tuple(dict.fromkeys(keys))


def extract_col_digests(
    rows: Sequence[Mapping[str, Any]],
    col: ColumnProfile,
    *,
    salt_bytes: bytes,
    digest_cache: dict[str, int] | None = None,
) -> tuple[set[int], list[str], int, int]:
    """Extract canonicalized scalar digests, raw texts, valid count, and sentinel count."""
    digests: set[int] = set()
    raw_texts: list[str] = []
    valid_row_count = 0
    sentinel_filtered_count = 0
    col_name = col.col_name
    sql_type = col.sql_type
    format_shape = col.format_shape
    is_pk = col.is_pk
    is_dec = isinstance(cached_portable_type(sql_type), DecimalType)
    detected = (
        frozenset(s.upper() for s in col.shape_stats.detected_sentinels if s)
        if col.shape_stats is not None and col.shape_stats.detected_sentinels
        else frozenset()
    )
    digests_add = digests.add
    raw_append = raw_texts.append
    cache_get = digest_cache.get if digest_cache is not None else None
    for row in rows:
        raw_val = row.get(col_name)
        if not is_pk and is_fk_sentinel_value(raw_val, detected_sentinels=detected):
            sentinel_filtered_count += 1
            continue
        canon = _base_canonicalize_key_value(
            raw_val,
            sql_type=sql_type,
            format_shape=format_shape,
            is_pk=is_pk,
            is_decimal_type=is_dec,
        )
        if canon is None:
            continue
        valid_row_count += 1
        raw_append(canon)
        if cache_get is not None and digest_cache is not None:
            d = cache_get(canon)
            if d is None:
                d = digest_scalar(canon, salt_bytes=salt_bytes)
                digest_cache[canon] = d
            digests_add(d)
        else:
            digests_add(digest_scalar(canon, salt_bytes=salt_bytes))
    return digests, raw_texts, valid_row_count, sentinel_filtered_count


def _append_capped(
    index: dict[int, list[int]],
    overflow: set[int],
    key: int,
    t_idx: int,
) -> None:
    if key in overflow:
        return
    bucket = index.get(key)
    if bucket is None:
        index[key] = [t_idx]
    elif len(bucket) >= MAX_DIGEST_POSTING_LIST:
        del index[key]
        overflow.add(key)
    else:
        bucket.append(t_idx)


def build_digest_indexes(
    target_list: Sequence[ColEntry],
    *,
    has_pii_lefts: bool,
    salt_bytes: bytes,
) -> tuple[
    dict[int, list[int]],
    dict[int, list[int]],
    dict[int, list[int]],
    dict[int, list[int]],
]:
    """Build capped PK, non-PK, numeric-norm, and PII target inverted indexes."""
    pk_idx: dict[int, list[int]] = {}
    nonpk_idx: dict[int, list[int]] = {}
    norm_idx: dict[int, list[int]] = {}
    pii_idx: dict[int, list[int]] = {}
    ov_pk: set[int] = set()
    ov_nonpk: set[int] = set()
    ov_norm: set[int] = set()
    ov_pii: set[int] = set()
    for t_idx, tgt in enumerate(target_list):
        idx_map = pk_idx if tgt.col.is_pk else nonpk_idx
        ov_set = ov_pk if tgt.col.is_pk else ov_nonpk
        for d in tgt.digests:
            _append_capped(idx_map, ov_set, d, t_idx)
        for nd in tgt.numeric_norm_digests:
            _append_capped(norm_idx, ov_norm, nd, t_idx)
        if has_pii_lefts and not tgt.col.pii_tags and tgt.raw_texts:
            tok_digests = {
                digest_scalar(tok, salt_bytes=salt_bytes)
                for txt in tgt.raw_texts
                if (tok := tokenize_pii_scalar(txt, salt=salt_bytes)) is not None
            }
            for td in tok_digests:
                _append_capped(pii_idx, ov_pii, td, t_idx)
    return pk_idx, nonpk_idx, norm_idx, pii_idx


def build_capped_fallback_indexes(
    target_list: Sequence[ColEntry],
    capped_set: set[str],
) -> tuple[dict[tuple[str, str, int], list[int]], dict[str, list[int]]]:
    """Build low-entropy-capped (stem, type_bucket, cardinality_band) & declared FK indexes."""
    raw_buckets: dict[tuple[str, str, int], dict[tuple[str, str], int]] = defaultdict(dict)
    declared_idx: dict[str, list[int]] = defaultdict(list)
    if not capped_set:
        return {}, {}
    for t_idx, tgt in enumerate(target_list):
        if tgt.is_complete or tgt.table.table_id not in capped_set:
            continue
        declared_idx[f"{tgt.table.table_name}.{tgt.col.col_name}"].append(t_idx)
        t_bucket = portable_type_bucket(tgt.col.sql_type)
        c_band = cardinality_band(max(tgt.col.distinct_count_est, len(tgt.digests)))
        col_pair = (tgt.table.table_id, tgt.col.col_name)
        stems = {normalized_key_stem(tgt.col.col_name)}
        if tgt.col.is_pk:
            stems.update(_table_stem_keys(tgt.table.table_name))
        for stem in stems:
            raw_buckets[(stem, t_bucket, c_band)][col_pair] = t_idx

    fallback_idx = {
        bkey: [col_map[k] for k in sorted(col_map)]
        for bkey, col_map in raw_buckets.items()
        if len(col_map) <= CAPPED_POSTING_LIST_LIMIT
    }
    return fallback_idx, declared_idx


def probe_capped_fallback_targets(
    left: ColEntry,
    target_list: Sequence[ColEntry],
    capped_fallback_index: Mapping[tuple[str, str, int], list[int]],
    capped_declared_index: Mapping[str, list[int]],
    probed_targets: set[int],
) -> None:
    """Populate probed_targets for incomplete capped_set targets matching stem or declared FK."""
    fallback_cands: set[int] = set()
    if left.col.fk_ref and (decl_hits := capped_declared_index.get(left.col.fk_ref)):
        fallback_cands.update(decl_hits)
    if capped_fallback_index:
        l_stem = normalized_key_stem(left.col.col_name)
        l_bucket = portable_type_bucket(left.col.sql_type)
        l_band = cardinality_band(max(left.col.distinct_count_est, len(left.digests)))
        for band in range(l_band, 7):
            if b_hits := capped_fallback_index.get((l_stem, l_bucket, band)):
                fallback_cands.update(b_hits)
    for t_idx in sorted(fallback_cands):
        if t_idx in probed_targets:
            continue
        right = target_list[t_idx]
        if left.table.table_id == right.table.table_id:
            continue
        if (
            matches_table_stem(right.table.table_name, left.col.col_name)
            or left.col.fk_ref == f"{right.table.table_name}.{right.col.col_name}"
        ):
            probed_targets.add(t_idx)


@dataclass
class EvalCandidate:
    """Intermediate validated unary containment pair prior to 1:1 reverse deduplication."""

    left: ColEntry
    right: ColEntry
    overlap_ratio: float
    reverse_overlap: float
    is_declared_fk: bool
    edge_kind: Literal["foreign_key", "self_table_hierarchy", "composite_fk", "lookup"]
    confidence_tier: Literal["HIGH", "MEDIUM", "LOW_SUPPRESSED"]
    compared_hashes: int
    right_distinct: int


def finalize_single_overlaps(
    valid_pairs: Mapping[tuple[str, str, str, str], EvalCandidate],
) -> list[PkContainmentOverlap]:
    """Deduplicate bidirectional 1:1 pairs deterministically and emit PkContainmentOverlap DTOs."""
    final_single: list[PkContainmentOverlap] = []
    consumed_reverse: set[tuple[str, str, str, str]] = set()
    for key in sorted(valid_pairs):
        if key in consumed_reverse:
            continue
        cand = valid_pairs[key]
        rev_key = (key[2], key[3], key[0], key[1])
        rev = valid_pairs.get(rev_key)
        chosen = cand
        if rev is not None:
            consumed_reverse.add(rev_key)
            r_fwd = right_rank(
                cand.right.table, cand.right.col, cand.right_distinct, cand.overlap_ratio
            )
            r_rev = right_rank(
                rev.right.table, rev.right.col, rev.right_distinct, rev.overlap_ratio
            )
            if r_rev > r_fwd:
                chosen = rev
        l_sole_pk = chosen.left.col.is_pk and sum(
            1 for c in chosen.left.table.columns if c.is_pk
        ) == 1
        r_full_pk = chosen.right.col.is_pk and sum(
            1 for c in chosen.right.table.columns if c.is_pk
        ) == 1
        card = infer_edge_cardinality(
            left_distinct=chosen.compared_hashes,
            left_valid_rows=chosen.left.valid_row_count,
            left_is_sole_pk=l_sole_pk,
            right_distinct=chosen.right_distinct,
            right_valid_rows=chosen.right.valid_row_count,
            right_is_full_pk=r_full_pk,
            right_pk_uniqueness=chosen.right.table.pk_uniqueness_ratio,
        )
        final_single.append(
            to_overlap_dto(
                chosen.left.source_id,
                chosen.left.table.table_id,
                [chosen.left.col.col_name],
                chosen.right.source_id,
                chosen.right.table.table_id,
                [chosen.right.col.col_name],
                overlap_ratio=chosen.overlap_ratio,
                compared_hashes=chosen.compared_hashes,
                reverse_overlap=chosen.reverse_overlap,
                right_distinct=chosen.right_distinct,
                left_is_complete=chosen.left.is_complete,
                right_is_complete=chosen.right.is_complete,
                edge_kind=chosen.edge_kind,
                confidence_tier=chosen.confidence_tier,
                sentinel_filtered_count=chosen.left.sentinel_filtered_count,
                inferred_cardinality=card,
            )
        )
    return final_single


__all__ = [
    "CAPPED_POSTING_LIST_LIMIT",
    "MAX_DIGEST_POSTING_LIST",
    "EvalCandidate",
    "FallbackRowMapping",
    "build_capped_fallback_indexes",
    "build_digest_indexes",
    "cardinality_band",
    "extract_col_digests",
    "finalize_single_overlaps",
    "normalized_key_stem",
    "portable_type_bucket",
    "probe_capped_fallback_targets",
]

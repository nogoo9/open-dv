"""Pure-Python stripped-partition FastRFD approximate functional dependency discovery.

Zero numpy/scipy, zero sqlglot, zero LLM calls. Discovers unary (|X|=1) and wide-table
minimal binary (|X|=2) sub-entity determinants X -> {Y_1, ..., Y_k} satisfying Kivinen-Mannila
g3 error e(X -> Y) <= epsilon over bounded row-aligned samples.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Final

from opendv.models.pii_tokenizer import MASKED_PII_TOKEN
from opendv.models.sources import ApproximateFdCluster, ColumnProfile

DEFAULT_G3_EPSILON: Final[float] = 0.02
MAX_RFD_SAMPLE_ROWS: Final[int] = 2000
MIN_RFD_SAMPLE_ROWS: Final[int] = 20

_RFD_SENTINELS: Final[frozenset[str]] = frozenset(
    {"N/A", "NA", "NONE", "NULL", "UNKNOWN", "UNK", "TBD", "-1", "-2", "00000000", "99999999"}
)
_FLOAT_SQL_BASES: Final[frozenset[str]] = frozenset(
    {"FLOAT", "FLOAT4", "FLOAT8", "FLOAT32", "FLOAT64", "DOUBLE", "REAL"}
)
_DECIMAL_SQL_BASES: Final[frozenset[str]] = frozenset({"DECIMAL", "NUMERIC", "NUMBER"})
_BOOL_SQL_BASES: Final[frozenset[str]] = frozenset({"BOOL", "BOOLEAN"})
_CODE_SHAPES: Final[frozenset[str]] = frozenset({"CODE_UPPER", "INT_SEQ"})
_SKIP_DET_SHAPES: Final[frozenset[str]] = frozenset({"FREE_TEXT", "ISO_DATE", "ISO_TIMESTAMP"})


@dataclass
class _EncodedCol:
    col_idx: int
    col: ColumnProfile
    codes: list[int]
    distinct_valid: int
    valid_count: int
    max_bucket_freq: int
    has_nonzero_frac: bool
    sampled_max_len: int


def _has_nonzero_fraction(text: str) -> bool:
    if "." not in text and "e" not in text.lower():
        return False
    try:
        dec = Decimal(text)
    except InvalidOperation:
        return False
    return dec.is_finite() and dec != dec.to_integral_value()


def _encode_columns(
    columns: Sequence[ColumnProfile],
    sampled: Sequence[Sequence[Any] | Mapping[str, Any]],
) -> list[_EncodedCol]:
    n_cols = len(columns)
    dict_maps: list[dict[str, int]] = [{} for _ in range(n_cols)]
    codes_by_col: list[list[int]] = [[] for _ in range(n_cols)]
    counts_by_col: list[Counter[int]] = [Counter() for _ in range(n_cols)]
    valid_counts: list[int] = [0] * n_cols
    has_frac: list[bool] = [False] * n_cols
    max_lens: list[int] = [0] * n_cols

    for row in sampled:
        for c_idx, col in enumerate(columns):
            if isinstance(row, Mapping):
                raw = row.get(col.col_name)
            else:
                raw = row[c_idx] if c_idx < len(row) else None
            if raw is None:
                code = 0
            else:
                text = raw.strip() if isinstance(raw, str) else str(raw).strip()
                if not text or text == MASKED_PII_TOKEN or text.upper() in _RFD_SENTINELS:
                    code = 0
                else:
                    if len(text) > max_lens[c_idx]:
                        max_lens[c_idx] = len(text)
                    if not has_frac[c_idx] and _has_nonzero_fraction(text):
                        has_frac[c_idx] = True
                    cmap = dict_maps[c_idx]
                    code = cmap.get(text, 0)
                    if code == 0:
                        code = len(cmap) + 1
                        cmap[text] = code
                    valid_counts[c_idx] += 1
            codes_by_col[c_idx].append(code)
            counts_by_col[c_idx][code] += 1

    encoded: list[_EncodedCol] = []
    for c_idx, col in enumerate(columns):
        cnt = counts_by_col[c_idx]
        max_freq = max(cnt.values()) if cnt else 0
        encoded.append(
            _EncodedCol(
                col_idx=c_idx,
                col=col,
                codes=codes_by_col[c_idx],
                distinct_valid=len(dict_maps[c_idx]),
                valid_count=valid_counts[c_idx],
                max_bucket_freq=max_freq,
                has_nonzero_frac=has_frac[c_idx],
                sampled_max_len=max_lens[c_idx],
            )
        )
    return encoded


def _is_base_det_eligible(enc: _EncodedCol, min_support: int) -> bool:
    col = enc.col
    if col.pii_tags or col.format_shape in _SKIP_DET_SHAPES or enc.sampled_max_len > 64:
        return False
    if col.shape_stats and (
        col.shape_stats.pii_suppressed
        or (col.shape_stats.length_max and col.shape_stats.length_max > 64)
    ):
        return False
    base_type = col.sql_type.strip().upper().split("(", 1)[0].strip()
    if base_type in _FLOAT_SQL_BASES or base_type in _BOOL_SQL_BASES:
        return False
    if (base_type in _DECIMAL_SQL_BASES or col.format_shape == "DECIMAL") and enc.has_nonzero_frac:
        return False
    return enc.valid_count >= min_support


def _stripped_g3_errors(
    groups: Mapping[Any, list[int]],
    n_x: int,
    det_indices: set[int],
    eligible_y_indices: Sequence[int],
    encoded_cols: Sequence[_EncodedCol],
) -> dict[int, float]:
    stripped = [cls_rows for cls_rows in groups.values() if len(cls_rows) >= 2]
    singleton_count = n_x - sum(len(cls_rows) for cls_rows in stripped)
    errors: dict[int, float] = {}
    for y_idx in eligible_y_indices:
        if y_idx in det_indices:
            continue
        y_codes = encoded_cols[y_idx].codes
        hit_sum = singleton_count
        for cls_rows in stripped:
            counts: dict[int, int] = {}
            best = 0
            for r_idx in cls_rows:
                yv = y_codes[r_idx]
                c = counts.get(yv, 0) + 1
                counts[yv] = c
                if c > best:
                    best = c
            hit_sum += best
        err = round(1.0 - (hit_sum / n_x), 6)
        errors[y_idx] = max(0.0, min(1.0, err))
    return errors


def _build_unary_groups(codes: Sequence[int]) -> tuple[dict[int, list[int]], int]:
    groups: dict[int, list[int]] = defaultdict(list)
    n_x = 0
    for r_idx, code in enumerate(codes):
        if code > 0:
            groups[code].append(r_idx)
            n_x += 1
    return groups, n_x


def _build_binary_groups(
    codes_a: Sequence[int],
    codes_b: Sequence[int],
) -> tuple[dict[tuple[int, int], list[int]], int]:
    groups: dict[tuple[int, int], list[int]] = defaultdict(list)
    n_x = 0
    for r_idx, (ca, cb) in enumerate(zip(codes_a, codes_b, strict=True)):
        if ca > 0 and cb > 0:
            groups[(ca, cb)].append(r_idx)
            n_x += 1
    return groups, n_x


def _passes_repetition_guard(n_x: int, distinct_x: int, min_support: int) -> bool:
    if n_x < min_support:
        return False
    if distinct_x < 2 or distinct_x > int(0.85 * n_x):
        return False
    return (n_x - distinct_x) >= max(3, int(0.15 * n_x))


def discover_approximate_fds(
    columns: Sequence[ColumnProfile],
    rows: Sequence[Sequence[Any] | Mapping[str, Any]],
    *,
    table_id: str | None = None,
    epsilon: float = DEFAULT_G3_EPSILON,
    max_rows: int = MAX_RFD_SAMPLE_ROWS,
    min_rows: int = MIN_RFD_SAMPLE_ROWS,
    min_dependents: int = 2,
    max_clusters: int = 12,
) -> list[ApproximateFdCluster]:
    """Discover unary and minimal binary approximate FD clusters (g3 <= epsilon)."""
    if max_rows <= 0 or max_clusters <= 0 or len(columns) < 4:
        return []
    sampled = rows[:max_rows]
    n_rows = len(sampled)
    if n_rows < min_rows:
        return []

    eff_min_deps = max(2, min_dependents)
    min_support = max(min_rows, int(0.80 * n_rows))
    encoded = _encode_columns(columns, sampled)
    pk_col_names = {c.col_name for c in columns if c.is_pk}

    entropy_ceiling = 1.0 - epsilon - 0.05
    eligible_y = [
        e.col_idx
        for e in encoded
        if not e.col.is_pk
        and e.distinct_valid >= 2
        and (e.max_bucket_freq / n_rows) < entropy_ceiling
    ]
    if len(eligible_y) < eff_min_deps:
        return []

    unary_cache: dict[int, tuple[dict[int, float], int, int]] = {}

    def _get_unary_errors(c_idx: int) -> tuple[dict[int, float], int, int] | None:
        if c_idx in unary_cache:
            return unary_cache[c_idx]
        groups, n_x = _build_unary_groups(encoded[c_idx].codes)
        distinct_x = len(groups)
        if n_x < min_support or distinct_x < 2:
            return None
        errs = _stripped_g3_errors(groups, n_x, {c_idx}, eligible_y, encoded)
        unary_cache[c_idx] = (errs, n_x, distinct_x)
        return unary_cache[c_idx]

    # Phase 1: Unary (|X|=1) candidates (non-PK determinants passing repetition guard)
    unary_cands: dict[int, dict[int, float]] = {}
    unary_stats: dict[int, tuple[int, int]] = {}
    for enc in encoded:
        if enc.col.is_pk or not _is_base_det_eligible(enc, min_support):
            continue
        if not _passes_repetition_guard(enc.valid_count, enc.distinct_valid, min_support):
            continue
        res = _get_unary_errors(enc.col_idx)
        if res is None:
            continue
        all_errs, n_x, distinct_x = res
        dep_errs = {y_idx: err for y_idx, err in all_errs.items() if err <= epsilon}
        if len(dep_errs) >= eff_min_deps:
            unary_cands[enc.col_idx] = dep_errs
            unary_stats[enc.col_idx] = (n_x, distinct_x)

    # Bijective nucleus merge (A <-> B)
    def _unary_rank(c_idx: int) -> tuple[int, float, int, float, float, int, int]:
        deps = unary_cands[c_idx]
        n_x, _ = unary_stats[c_idx]
        mean_g3 = round(sum(deps.values()) / len(deps), 6) if deps else 0.0
        exact_deps = sum(1 for v in deps.values() if v == 0.0)
        max_g3 = max(deps.values()) if deps else 0.0
        supp = n_x / n_rows
        shape_bonus = 1 if encoded[c_idx].col.format_shape in _CODE_SHAPES else 0
        return (len(deps), -mean_g3, exact_deps, -max_g3, supp, shape_bonus, -c_idx)

    ordered_unary = sorted(unary_cands, key=_unary_rank, reverse=True)
    absorbed: set[int] = set()
    surviving_unary: list[int] = []
    for a_idx in ordered_unary:
        if a_idx in absorbed:
            continue
        surviving_unary.append(a_idx)
        a_deps = unary_cands[a_idx]
        for b_idx in ordered_unary:
            if b_idx == a_idx or b_idx in absorbed:
                continue
            b_deps = unary_cands[b_idx]
            if b_idx in a_deps and a_idx in b_deps:
                absorbed.add(b_idx)

    # Transitive hierarchy separation (A -> B -> C)
    orig_unary_deps = {u_idx: set(unary_cands[u_idx]) for u_idx in surviving_unary}
    reduced_deps: dict[int, dict[int, float]] = {
        u_idx: dict(unary_cands[u_idx]) for u_idx in surviving_unary
    }
    for a_idx in surviving_unary:
        a_orig = orig_unary_deps[a_idx]
        for b_idx in surviving_unary:
            if b_idx == a_idx or b_idx not in a_orig:
                continue
            b_orig = orig_unary_deps[b_idx]
            if len(a_orig) > len(b_orig):
                remaining = {
                    y_idx: err for y_idx, err in reduced_deps[a_idx].items() if y_idx not in b_orig
                }
                if len(remaining) >= eff_min_deps:
                    reduced_deps[a_idx] = remaining

    clusters: list[ApproximateFdCluster] = []
    for u_idx in surviving_unary:
        deps = reduced_deps[u_idx]
        if len(deps) < eff_min_deps:
            continue
        n_x, distinct_x = unary_stats[u_idx]
        dep_indices = sorted(deps)
        clusters.append(
            ApproximateFdCluster(
                table_id=table_id,
                determinant_cols=[encoded[u_idx].col.col_name],
                dependent_cols=[encoded[y].col.col_name for y in dep_indices],
                max_g3_error=max(deps.values()),
                g3_error_by_col={encoded[y].col.col_name: deps[y] for y in dep_indices},
                distinct_determinant_count=distinct_x,
                sampled_row_count=n_rows,
                support_ratio=round(min(1.0, n_x / n_rows), 6),
            )
        )

    # Phase 2: Wide-table binary (|X|=2) discovery
    unary_clusters_info = [
        (u_idx, unary_stats[u_idx][1], {u_idx} | set(reduced_deps[u_idx]))
        for u_idx in surviving_unary
        if len(reduced_deps[u_idx]) >= eff_min_deps
    ]
    if len(columns) >= 8:
        max_prefix_dist = min(50, n_rows // 4)
        prefix_a_set = {
            e.col_idx
            for e in encoded
            if _is_base_det_eligible(e, min_support)
            and 2 <= e.distinct_valid <= max_prefix_dist
            and (not e.col.is_pk or len(pk_col_names) >= 2)
        }
        second_b_cands = sorted(
            (
                e.col_idx
                for e in encoded
                if not e.col.is_pk
                and _is_base_det_eligible(e, min_support)
                and 2 <= e.distinct_valid <= int(0.85 * n_rows)
            ),
            key=lambda idx: (encoded[idx].distinct_valid, idx),
        )[:24]
        second_b_set = set(second_b_cands)

        seen_pairs: set[tuple[int, int]] = set()
        for a_raw in sorted(prefix_a_set):
            for b_raw in second_b_cands:
                if a_raw == b_raw:
                    continue
                pair_ordered = sorted(
                    (a_raw, b_raw),
                    key=lambda idx: (
                        0 if encoded[idx].col.is_pk else 1,
                        encoded[idx].distinct_valid,
                        idx,
                    ),
                )
                a_idx, b_idx = pair_ordered[0], pair_ordered[1]
                if (a_idx, b_idx) in seen_pairs:
                    continue
                if a_idx not in prefix_a_set or b_idx not in second_b_set:
                    continue
                seen_pairs.add((a_idx, b_idx))

                pair_names = {encoded[a_idx].col.col_name, encoded[b_idx].col.col_name}
                if pk_col_names and pk_col_names.issubset(pair_names):
                    continue

                a_unary = _get_unary_errors(a_idx)
                b_unary = _get_unary_errors(b_idx)
                if a_unary is None or b_unary is None:
                    continue
                a_errs, _, _ = a_unary
                b_errs, _, _ = b_unary

                groups_ab, n_ab = _build_binary_groups(encoded[a_idx].codes, encoded[b_idx].codes)
                distinct_ab = len(groups_ab)
                if not _passes_repetition_guard(n_ab, distinct_ab, min_support):
                    continue

                ab_errs = _stripped_g3_errors(
                    groups_ab, n_ab, {a_idx, b_idx}, eligible_y, encoded
                )
                minimal_deps = {
                    y_idx: err
                    for y_idx, err in ab_errs.items()
                    if err <= epsilon
                    and a_errs.get(y_idx, 1.0) > epsilon
                    and b_errs.get(y_idx, 1.0) > epsilon
                }
                if len(minimal_deps) < eff_min_deps:
                    continue
                if not encoded[a_idx].col.is_pk and not encoded[b_idx].col.is_pk:
                    min_dep_set = set(minimal_deps)
                    if any(
                        min_dep_set.issubset(u_members)
                        and (a_idx in u_members or b_idx in u_members)
                        and distinct_ab > u_dist
                        for _, u_dist, u_members in unary_clusters_info
                    ):
                        continue
                dep_indices = sorted(minimal_deps)
                clusters.append(
                    ApproximateFdCluster(
                        table_id=table_id,
                        determinant_cols=[
                            encoded[a_idx].col.col_name,
                            encoded[b_idx].col.col_name,
                        ],
                        dependent_cols=[encoded[y].col.col_name for y in dep_indices],
                        max_g3_error=max(minimal_deps.values()),
                        g3_error_by_col={
                            encoded[y].col.col_name: minimal_deps[y] for y in dep_indices
                        },
                        distinct_determinant_count=distinct_ab,
                        sampled_row_count=n_rows,
                        support_ratio=round(min(1.0, n_ab / n_rows), 6),
                    )
                )

    clusters.sort(
        key=lambda cl: (-len(cl.dependent_cols), round(cl.max_g3_error, 6), cl.determinant_cols)
    )
    return clusters[:max_clusters]


__all__ = [
    "DEFAULT_G3_EPSILON",
    "MAX_RFD_SAMPLE_ROWS",
    "MIN_RFD_SAMPLE_ROWS",
    "discover_approximate_fds",
]

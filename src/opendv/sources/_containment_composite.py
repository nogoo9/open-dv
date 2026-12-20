"""Composite FK (arity 2..4) containment evaluation helpers for containment.py."""

from __future__ import annotations

import itertools
import unicodedata
from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from functools import lru_cache
from typing import Any, Final, Literal

from opendv.models._ident_split import split_unicode_identifier
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.pii_tokenizer import MASKED_PII_TOKEN
from opendv.models.sources import ColumnProfile, TableProfile
from opendv.sources._containment_helpers import (
    ColEntry,
    _is_non_fk_measure_int,
    canonicalize_key_value,
    digest_tuple,
    has_fk_suffix,
    infer_edge_cardinality,
    is_fk_sentinel_value,
    matches_table_stem,
    normalize_zero_padded_int_text,
    should_skip_column,
    to_overlap_dto,
)

_COMPOSITE_GENERIC_TOKS: Final[frozenset[str]] = frozenset(
    {"id", "sk", "pk", "fk", "key", "code", "no", "num"}
)
_MAX_COMPOSITE_TUPLES: Final[int] = 16
_MIN_POS_CONTAINMENT: Final[float] = 0.65
_MAX_COMP_POSTING_LIST: Final[int] = 100


@lru_cache(maxsize=8192)
def _comp_toks(name: str) -> frozenset[str]:
    norm = unicodedata.normalize("NFC", name)
    return frozenset(
        t
        for t in split_unicode_identifier(norm, split_digits=False)
        if (len(t) >= 2 or not t.isascii()) and t not in _COMPOSITE_GENERIC_TOKS
    )


def _compatible_col_entries(l_entry: ColEntry, r_entry: ColEntry) -> tuple[bool, bool]:
    """Return (is_compatible, uses_numeric_norm) for a candidate composite FK slot."""
    if l_entry.type_family == r_entry.type_family:
        return True, (l_entry.has_zero_padded_digits and r_entry.has_zero_padded_digits)
    if (
        l_entry.has_zero_padded_digits
        and r_entry.type_family == "NUMERIC"
        and bool(r_entry.numeric_norm_digests)
    ) or (
        l_entry.type_family == "NUMERIC"
        and bool(l_entry.numeric_norm_digests)
        and r_entry.has_zero_padded_digits
    ):
        return True, True
    return False, False


def _tuple_digests(
    rows: Sequence[Mapping[str, Any]],
    cols: Sequence[ColumnProfile],
    salt_bytes: bytes,
    is_pk: bool | None = None,
    norm_slots: Sequence[bool] | None = None,
) -> tuple[set[int], int, int]:
    digests: set[int] = set()
    valid_rows = 0
    sentinel_rows = 0
    for row in rows:
        parts: list[str] = []
        has_null_or_masked = False
        has_sentinel = False
        for idx, c in enumerate(cols):
            raw_val = row.get(c.col_name)
            eff_pk = c.is_pk if is_pk is None else is_pk
            if raw_val is None:
                has_null_or_masked = True
                break
            txt = raw_val.strip() if isinstance(raw_val, str) else str(raw_val).strip()
            if not txt or txt == MASKED_PII_TOKEN:
                has_null_or_masked = True
                break
            if not eff_pk and is_fk_sentinel_value(raw_val, c):
                has_sentinel = True
                continue
            canon = canonicalize_key_value(
                raw_val,
                sql_type=c.sql_type,
                format_shape=c.format_shape,
                is_pk=eff_pk,
                col=c,
            )
            if canon is None:
                has_null_or_masked = True
                break
            if norm_slots is not None and norm_slots[idx]:
                nv = normalize_zero_padded_int_text(canon, is_pk=eff_pk)
                if nv is None:
                    has_sentinel = True
                    continue
                parts.append(nv)
            else:
                parts.append(canon)
        if has_null_or_masked:
            continue
        if has_sentinel:
            sentinel_rows += 1
            continue
        valid_rows += 1
        digests.add(digest_tuple(parts, salt_bytes=salt_bytes))
    return digests, valid_rows, sentinel_rows


def _is_offset_domain_int(entry: ColEntry) -> bool:
    if not entry.raw_texts:
        return False
    ints: list[int] = []
    for txt in entry.raw_texts:
        s = txt.strip()
        body = s[1:] if s.startswith("-") else s
        if not (body and body.isascii() and body.isdigit()):
            return False
        ints.append(int(s))
    return bool(ints) and min(ints) >= 100


def evaluate_composite_fks(
    table_entries: Sequence[tuple[str, TableProfile, bool]],
    col_by_tbl: Mapping[str, dict[str, ColEntry]],
    rows_by_table: Mapping[str, Sequence[Mapping[str, Any]]],
    target_digests_map: Mapping[str, Mapping[str, Sequence[int]]],
    single_valid_pairs: set[tuple[str, str, str, str]],
    *,
    salt_bytes: bytes,
    composite_candidate_pairs: Collection[tuple[str, str]] | None = None,
) -> list[PkContainmentOverlap]:
    """Evaluate arity 2..4 composite FK->PK containment using top-K candidate tuples."""
    targets: list[tuple[str, TableProfile, bool, tuple[str, ...], set[int], int]] = []
    for src_id, tbl, is_complete in table_entries:
        pk_cols = sorted(
            (c for c in tbl.columns if c.is_pk),
            key=lambda c: (c.pk_ord or 999, c.col_name),
        )
        if not (2 <= len(pk_cols) <= 4) or any(should_skip_column(c) for c in pk_cols):
            continue
        pk_names = tuple(c.col_name for c in pk_cols)
        pre_digests = target_digests_map.get(tbl.table_id, {}).get(",".join(pk_names))
        if not is_complete and pre_digests:
            tgt_digests = {int(d) for d in pre_digests}
            tgt_valid_rows = tbl.row_count_est
        else:
            tgt_digests, tgt_valid_rows, _ = _tuple_digests(
                rows_by_table.get(tbl.table_id, ()), pk_cols, salt_bytes, True
            )
        if tgt_digests:
            targets.append((src_id, tbl, is_complete, pk_names, tgt_digests, tgt_valid_rows))

    if not targets:
        return []

    target_idx_by_id = {r_tbl.table_id: idx for idx, (_, r_tbl, _, _, _, _) in enumerate(targets)}
    single_targets_by_left: dict[str, set[int]] = defaultdict(set)
    for lt_id, _lc, rt_id, _rc in single_valid_pairs:
        if (t_idx := target_idx_by_id.get(rt_id)) is not None:
            single_targets_by_left[lt_id].add(t_idx)
    if composite_candidate_pairs:
        for lt_id, rt_id in composite_candidate_pairs:
            if (t_idx := target_idx_by_id.get(rt_id)) is not None:
                single_targets_by_left[lt_id].add(t_idx)

    declared_targets_by_ref: dict[str, set[int]] = defaultdict(set)
    comp_digest_idx: dict[int, list[int]] = defaultdict(list)
    comp_norm_idx: dict[int, list[int]] = defaultdict(list)
    overflow_digests: set[int] = set()
    overflow_norm: set[int] = set()
    for t_idx, (_, r_tbl, _, r_pk_names, _, _) in enumerate(targets):
        r_cols_map = col_by_tbl.get(r_tbl.table_id, {})
        r_entries = [r_cols_map[rn] for rn in r_pk_names if rn in r_cols_map]
        if len(r_entries) != len(r_pk_names):
            continue
        for rn in r_pk_names:
            declared_targets_by_ref[f"{r_tbl.table_name}.{rn}"].add(t_idx)
        # Composite PKs lacking any unary target column never appear in single_valid_pairs.
        if not any(re_entry.is_target for re_entry in r_entries):
            best_pk = max(r_entries, key=lambda e: (len(e.digests), e.col.col_name))
            for d in best_pk.digests:
                if d in overflow_digests:
                    continue
                bucket = comp_digest_idx[d]
                bucket.append(t_idx)
                if len(bucket) > _MAX_COMP_POSTING_LIST:
                    del comp_digest_idx[d]
                    overflow_digests.add(d)
            for nd in best_pk.numeric_norm_digests:
                if nd in overflow_norm:
                    continue
                nbucket = comp_norm_idx[nd]
                nbucket.append(t_idx)
                if len(nbucket) > _MAX_COMP_POSTING_LIST:
                    del comp_norm_idx[nd]
                    overflow_norm.add(nd)

    out: list[PkContainmentOverlap] = []
    for l_src, l_tbl, l_comp in table_entries:
        l_cols_map = col_by_tbl.get(l_tbl.table_id, {})
        usable_cols = [
            c for c in l_tbl.columns if not should_skip_column(c) and c.col_name in l_cols_map
        ]
        cand_idxs: set[int] = set(single_targets_by_left.get(l_tbl.table_id, ()))
        for lc in usable_cols:
            if lc.fk_ref and (decl_idxs := declared_targets_by_ref.get(lc.fk_ref)):
                cand_idxs.update(decl_idxs)
            l_entry = l_cols_map[lc.col_name]
            for d in l_entry.digests:
                if hits := comp_digest_idx.get(d):
                    cand_idxs.update(hits)
            if l_entry.has_zero_padded_digits or l_entry.type_family == "NUMERIC":
                for nd in l_entry.numeric_norm_digests:
                    if nhits := comp_norm_idx.get(nd):
                        cand_idxs.update(nhits)
        cand_idxs.discard(target_idx_by_id.get(l_tbl.table_id, -1))
        if not cand_idxs:
            continue
        l_rows = rows_by_table.get(l_tbl.table_id, ())
        if not l_rows:
            continue
        for t_idx in sorted(cand_idxs):
            r_src, r_tbl, r_comp, r_pk_names, r_digests, r_valid_rows = targets[t_idx]
            if l_tbl.table_id == r_tbl.table_id:
                continue
            r_cols_map = col_by_tbl.get(r_tbl.table_id, {})
            r_entries = [r_cols_map[rn] for rn in r_pk_names if rn in r_cols_map]
            if len(r_entries) != len(r_pk_names):
                continue
            r_rows: Sequence[Mapping[str, Any]] | None = None
            min_hashes = 2 if r_tbl.row_count_est <= 25 else 5
            per_pos: list[list[tuple[int, str, bool, int]]] = []
            possible = True
            for pos_idx, r_name in enumerate(r_pk_names):
                r_entry = r_entries[pos_idx]
                r_toks = _comp_toks(r_name)
                is_trailing_pos = pos_idx == len(r_pk_names) - 1
                pos_cands: list[tuple[int, str, bool, int]] = []
                for lc in usable_cols:
                    cname = lc.col_name
                    l_entry = l_cols_map[cname]
                    compat, uses_norm = _compatible_col_entries(l_entry, r_entry)
                    if not compat or not l_entry.digests:
                        continue
                    is_decl = lc.fk_ref == f"{r_tbl.table_name}.{r_name}"
                    has_stem = matches_table_stem(r_tbl.table_name, cname)
                    exact_name = cname.lower().replace("_", "") == r_name.lower().replace("_", "")
                    if (
                        not is_decl
                        and not exact_name
                        and _is_non_fk_measure_int(cname, lc.format_shape)
                    ):
                        continue
                    comp_ratio = len(l_entry.digests & r_entry.digests) / len(l_entry.digests)
                    if uses_norm and l_entry.numeric_norm_digests:
                        r_norm = r_entry.numeric_norm_digests or r_entry.digests
                        norm_ratio = len(l_entry.numeric_norm_digests & r_norm) / len(
                            l_entry.numeric_norm_digests
                        )
                        if norm_ratio > comp_ratio:
                            comp_ratio = norm_ratio
                    shared_toks = bool(r_toks & _comp_toks(cname))
                    if (
                        is_trailing_pos
                        and (
                            lc.format_shape == "INT_SEQ"
                            or l_entry.has_zero_padded_digits
                            or uses_norm
                        )
                        and not is_decl
                    ):
                        if not (
                            has_fk_suffix(cname)
                            or has_stem
                            or exact_name
                            or shared_toks
                            or comp_ratio >= _MIN_POS_CONTAINMENT
                        ):
                            continue
                        l_ratio = (
                            lc.shape_stats.distinct_ratio
                            if lc.shape_stats is not None
                            else lc.distinct_count_est / max(1, l_tbl.row_count_est)
                        )
                        if l_ratio >= 0.95 and not exact_name and not has_stem:
                            continue
                    in_single = (
                        l_tbl.table_id, cname, r_tbl.table_id, r_name
                    ) in single_valid_pairs
                    lex_score = (
                        (4 if in_single else 0)
                        + (3 if exact_name else 0)
                        + (2 if shared_toks else 0)
                        + (2 if has_stem else 0)
                        + (5 if is_decl else 0)
                    )
                    l_small_seq = (
                        lc.format_shape == "INT_SEQ"
                        and not l_entry.has_zero_padded_digits
                        and not _is_offset_domain_int(l_entry)
                    )
                    emp_score = (
                        0
                        if (lex_score == 0 and l_small_seq)
                        else (
                            3
                            if comp_ratio >= 0.85
                            else (2 if comp_ratio >= _MIN_POS_CONTAINMENT else 0)
                        )
                    )
                    score = lex_score + emp_score
                    if score <= 0:
                        continue
                    if has_fk_suffix(cname):
                        score += 1
                    pos_cands.append((score, cname, uses_norm, lex_score))
                if not pos_cands:
                    possible = False
                    break
                pos_cands.sort(key=lambda item: (-item[0], item[1]))
                per_pos.append(pos_cands[:4])
            if not possible:
                continue

            scored_tuples = sorted(
                (
                    (
                        sum(item[0] for item in combo),
                        tuple(item[1] for item in combo),
                        tuple(item[2] for item in combo),
                        tuple(item[3] for item in combo),
                    )
                    for combo in itertools.product(*per_pos)
                    if len({item[1] for item in combo}) == len(r_pk_names)
                ),
                key=lambda item: (-item[0], item[1]),
            )
            norm_r_cache: dict[tuple[bool, ...], tuple[set[int], int]] = {}
            for _, l_names, norm_slots, lex_scores in scored_tuples[:_MAX_COMPOSITE_TUPLES]:
                if any(norm_slots):
                    if r_rows is None:
                        r_rows = rows_by_table.get(r_tbl.table_id, ())
                    if r_rows:
                        cached_r = norm_r_cache.get(norm_slots)
                        if cached_r is None:
                            r_eval_digests, r_eval_valid, _ = _tuple_digests(
                                r_rows,
                                [re_entry.col for re_entry in r_entries],
                                salt_bytes,
                                True,
                                norm_slots=norm_slots,
                            )
                            norm_r_cache[norm_slots] = (r_eval_digests, r_eval_valid)
                        else:
                            r_eval_digests, r_eval_valid = cached_r
                    elif all(
                        re_entry.type_family == "NUMERIC" and not re_entry.has_zero_padded_digits
                        for re_entry, use_n in zip(r_entries, norm_slots, strict=True)
                        if use_n
                    ):
                        r_eval_digests, r_eval_valid = r_digests, r_valid_rows
                    else:
                        continue
                    l_tuple_digests, l_valid_rows, l_sentinel_cnt = _tuple_digests(
                        l_rows,
                        [l_cols_map[ln].col for ln in l_names],
                        salt_bytes,
                        norm_slots=norm_slots,
                    )
                else:
                    r_eval_digests, r_eval_valid = r_digests, r_valid_rows
                    l_tuple_digests, l_valid_rows, l_sentinel_cnt = _tuple_digests(
                        l_rows, [l_cols_map[ln].col for ln in l_names], salt_bytes
                    )
                if len(l_tuple_digests) < min_hashes or not r_eval_digests:
                    continue

                total_lex_score = sum(lex_scores)
                all_plain_int_seq = all(
                    l_cols_map[ln].col.format_shape == "INT_SEQ"
                    and not l_cols_map[ln].has_zero_padded_digits
                    for ln in l_names
                )
                if total_lex_score == 0 and all_plain_int_seq:
                    if len(l_tuple_digests) < 8 and not any(
                        _is_offset_domain_int(l_cols_map[ln]) for ln in l_names
                    ):
                        continue
                elif (
                    any(ls == 0 for ls in lex_scores)
                    and all_plain_int_seq
                    and len(l_tuple_digests) < 8
                ):
                    continue

                shared = len(l_tuple_digests & r_eval_digests)
                if not shared:
                    continue
                ratio = shared / len(l_tuple_digests)
                rev_ratio = shared / len(r_eval_digests)
                declared_comp = all(
                    l_cols_map[ln].col.fk_ref == f"{r_tbl.table_name}.{rn}"
                    for ln, rn in zip(l_names, r_pk_names, strict=True)
                )
                if ratio >= 0.70 or (declared_comp and ratio >= 0.50):
                    tier: Literal["HIGH", "MEDIUM"] = (
                        "HIGH" if (ratio >= 0.90 and r_comp) or declared_comp else "MEDIUM"
                    )
                    card = infer_edge_cardinality(
                        left_distinct=len(l_tuple_digests),
                        left_valid_rows=l_valid_rows,
                        left_is_sole_pk=False,
                        right_distinct=len(r_eval_digests),
                        right_valid_rows=r_eval_valid,
                        right_is_full_pk=True,
                        right_pk_uniqueness=r_tbl.pk_uniqueness_ratio,
                    )
                    out.append(
                        to_overlap_dto(
                            l_src,
                            l_tbl.table_id,
                            l_names,
                            r_src,
                            r_tbl.table_id,
                            r_pk_names,
                            overlap_ratio=ratio,
                            compared_hashes=len(l_tuple_digests),
                            reverse_overlap=rev_ratio,
                            right_distinct=len(r_eval_digests),
                            left_is_complete=l_comp,
                            right_is_complete=r_comp,
                            edge_kind="composite_fk",
                            confidence_tier=tier,
                            sentinel_filtered_count=l_sentinel_cnt,
                            inferred_cardinality=card,
                        )
                    )
    return out


__all__ = ["evaluate_composite_fks"]

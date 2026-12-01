"""Composite FK (arity 2..4) containment evaluation helpers for containment.py."""

from __future__ import annotations

import itertools
from collections.abc import Mapping, Sequence
from functools import lru_cache
from typing import Any, Final, Literal

from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.sources import ColumnProfile, TableProfile
from opendv.sources._containment_helpers import (
    _TOK_RE,
    ColEntry,
    _canon,
    _is_non_fk_measure_int,
    digest_tuple,
    has_fk_suffix,
    matches_table_stem,
    should_skip_column,
    to_overlap_dto,
)

_COMPOSITE_GENERIC_TOKS: Final[frozenset[str]] = frozenset(
    {"id", "sk", "pk", "fk", "key", "code", "no", "num"}
)
_MAX_COMPOSITE_TUPLES: Final[int] = 16


@lru_cache(maxsize=8192)
def _comp_toks(name: str) -> frozenset[str]:
    return frozenset(
        t
        for t in _TOK_RE.split(name.lower())
        if len(t) >= 2 and t not in _COMPOSITE_GENERIC_TOKS
    )


def _tuple_digests(
    rows: Sequence[Mapping[str, Any]],
    cols: Sequence[ColumnProfile],
    salt_bytes: bytes,
    is_pk: bool | None = None,
) -> set[int]:
    digests: set[int] = set()
    for row in rows:
        parts: list[str] = []
        for c in cols:
            canon = _canon(row, c, is_pk)
            if canon is None:
                break
            parts.append(canon)
        else:
            digests.add(digest_tuple(parts, salt_bytes=salt_bytes))
    return digests


def evaluate_composite_fks(
    table_entries: Sequence[tuple[str, TableProfile, bool]],
    col_by_tbl: Mapping[str, dict[str, ColEntry]],
    rows_by_table: Mapping[str, Sequence[Mapping[str, Any]]],
    target_digests_map: Mapping[str, Mapping[str, Sequence[int]]],
    single_valid_pairs: set[tuple[str, str, str, str]],
    *,
    salt_bytes: bytes,
) -> list[PkContainmentOverlap]:
    """Evaluate arity 2..4 composite FK->PK containment using top-K candidate tuples."""
    targets: list[tuple[str, TableProfile, bool, tuple[str, ...], set[int]]] = []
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
        else:
            tgt_digests = _tuple_digests(
                rows_by_table.get(tbl.table_id, ()), pk_cols, salt_bytes, True
            )
        if tgt_digests:
            targets.append((src_id, tbl, is_complete, pk_names, tgt_digests))

    if not targets:
        return []

    out: list[PkContainmentOverlap] = []
    for l_src, l_tbl, l_comp in table_entries:
        l_rows = rows_by_table.get(l_tbl.table_id, ())
        if not l_rows:
            continue
        l_cols_map = col_by_tbl.get(l_tbl.table_id, {})
        usable_cols = [
            c for c in l_tbl.columns if not should_skip_column(c) and c.col_name in l_cols_map
        ]
        for r_src, r_tbl, r_comp, r_pk_names, r_digests in targets:
            if l_tbl.table_id == r_tbl.table_id:
                continue
            r_cols_map = col_by_tbl.get(r_tbl.table_id, {})
            r_fams = [r_cols_map[rn].type_family for rn in r_pk_names if rn in r_cols_map]
            if len(r_fams) != len(r_pk_names):
                continue
            min_hashes = 2 if r_tbl.row_count_est <= 25 else 5
            per_pos: list[list[tuple[int, str]]] = []
            possible = True
            for pos_idx, r_name in enumerate(r_pk_names):
                rfam = r_fams[pos_idx]
                r_toks = _comp_toks(r_name)
                is_trailing_pos = pos_idx == len(r_pk_names) - 1
                pos_cands: list[tuple[int, str]] = []
                for lc in usable_cols:
                    cname = lc.col_name
                    if l_cols_map[cname].type_family != rfam or not l_cols_map[cname].digests:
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
                    shared_toks = bool(r_toks & _comp_toks(cname))
                    if is_trailing_pos and lc.format_shape == "INT_SEQ" and not is_decl:
                        if not (has_fk_suffix(cname) or has_stem or exact_name or shared_toks):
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
                    score = (
                        (4 if in_single else 0)
                        + (3 if exact_name else 0)
                        + (2 if shared_toks else 0)
                        + (2 if has_stem else 0)
                        + (5 if is_decl else 0)
                    )
                    if score <= 0:
                        continue
                    if has_fk_suffix(cname):
                        score += 1
                    pos_cands.append((score, cname))
                if not pos_cands:
                    possible = False
                    break
                pos_cands.sort(key=lambda item: (-item[0], item[1]))
                per_pos.append(pos_cands[:4])
            if not possible:
                continue

            scored_tuples = sorted(
                (
                    (sum(item[0] for item in combo), tuple(item[1] for item in combo))
                    for combo in itertools.product(*per_pos)
                    if len({item[1] for item in combo}) == len(r_pk_names)
                ),
                key=lambda item: (-item[0], item[1]),
            )
            for _, l_names in scored_tuples[:_MAX_COMPOSITE_TUPLES]:
                l_tuple_digests = _tuple_digests(
                    l_rows, [l_cols_map[ln].col for ln in l_names], salt_bytes
                )
                if len(l_tuple_digests) < min_hashes:
                    continue
                shared = len(l_tuple_digests & r_digests)
                if not shared:
                    continue
                ratio = shared / len(l_tuple_digests)
                rev_ratio = shared / len(r_digests)
                declared_comp = all(
                    l_cols_map[ln].col.fk_ref == f"{r_tbl.table_name}.{rn}"
                    for ln, rn in zip(l_names, r_pk_names, strict=True)
                )
                if ratio >= 0.70 or (declared_comp and ratio >= 0.50):
                    tier: Literal["HIGH", "MEDIUM"] = (
                        "HIGH" if (ratio >= 0.90 and r_comp) or declared_comp else "MEDIUM"
                    )
                    out.append(
                        to_overlap_dto(
                            l_src, l_tbl.table_id, l_names, r_src, r_tbl.table_id, r_pk_names,
                            overlap_ratio=ratio, compared_hashes=len(l_tuple_digests),
                            reverse_overlap=rev_ratio, right_distinct=len(r_digests),
                            left_is_complete=l_comp, right_is_complete=r_comp,
                            edge_kind="composite_fk", confidence_tier=tier,
                        )
                    )
    return out


__all__ = ["evaluate_composite_fks"]

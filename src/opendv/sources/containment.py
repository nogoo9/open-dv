"""Pure in-memory inverted-index single & composite FK->PK containment with diagnostics."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from opendv.models.grounding_packets import ContainmentDiagnostics
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.pii_tokenizer import tokenize_pii_scalar
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import DecimalType, map_sql_to_portable_type
from opendv.sources._containment_composite import evaluate_composite_fks
from opendv.sources._containment_helpers import (
    ColEntry,
    canonicalize_key_value,
    digest_scalar,
    digest_tuple,
    infer_edge_cardinality,
    is_fk_sentinel_value,
    is_int_seq_coincidence,
    is_target_col,
    matches_table_stem,
    normalize_salt,
    normalize_zero_padded_int_text,
    right_rank,
    self_hierarchy_valid,
    should_skip_column,
    to_overlap_dto,
    type_family,
)


@dataclass
class _EvalCandidate:
    left: ColEntry
    right: ColEntry
    overlap_ratio: float
    reverse_overlap: float
    is_declared_fk: bool
    edge_kind: Literal["foreign_key", "self_table_hierarchy", "composite_fk", "lookup"]
    confidence_tier: Literal["HIGH", "MEDIUM", "LOW_SUPPRESSED"]
    compared_hashes: int
    right_distinct: int


def _extract_col_digests(
    rows: Sequence[Mapping[str, Any]],
    col: ColumnProfile,
    *,
    salt_bytes: bytes,
    digest_cache: dict[str, int] | None = None,
) -> tuple[set[int], list[str], int, int]:
    digests: set[int] = set()
    raw_texts: list[str] = []
    valid_row_count = 0
    sentinel_filtered_count = 0
    col_name = col.col_name
    sql_type = col.sql_type
    format_shape = col.format_shape
    is_pk = col.is_pk
    is_dec = isinstance(map_sql_to_portable_type(sql_type), DecimalType)
    for row in rows:
        raw_val = row.get(col_name)
        if not is_pk and is_fk_sentinel_value(raw_val, col):
            sentinel_filtered_count += 1
            continue
        canon = canonicalize_key_value(
            raw_val,
            sql_type=sql_type,
            format_shape=format_shape,
            is_pk=is_pk,
            is_decimal_type=is_dec,
            col=col,
        )
        if canon is None:
            continue
        valid_row_count += 1
        raw_texts.append(canon)
        if digest_cache is not None:
            d = digest_cache.get(canon)
            if d is None:
                d = digest_scalar(canon, salt_bytes=salt_bytes)
                digest_cache[canon] = d
            digests.add(d)
        else:
            digests.add(digest_scalar(canon, salt_bytes=salt_bytes))
    return digests, raw_texts, valid_row_count, sentinel_filtered_count


def compute_pk_containment_overlaps_with_diagnostics(
    profiles: Sequence[SourceProfile],
    source_rows_by_table: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    table_sample_flags: Mapping[str, bool] | None = None,
    target_key_digests_by_table: Mapping[str, Mapping[str, Sequence[int]]] | None = None,
    digest_salt: bytes | str | None = None,
    capped_target_tables: Collection[str] | None = None,
) -> tuple[list[PkContainmentOverlap], ContainmentDiagnostics]:
    """Compute single/composite FK->PK containment overlaps and isolated diagnostics."""
    salt_bytes = normalize_salt(digest_salt)
    sample_flags = table_sample_flags or {}
    target_digests_map = target_key_digests_by_table or {}
    capped_set: set[str] = set(capped_target_tables or ())

    table_entries: list[tuple[str, TableProfile, bool]] = []
    col_entries: list[ColEntry] = []
    col_by_tbl: dict[str, dict[str, ColEntry]] = defaultdict(dict)
    digest_cache: dict[str, int] = {}

    for prof in profiles:
        for tbl in prof.tables:
            rows = source_rows_by_table.get(tbl.table_id, ())
            tbl_digests = target_digests_map.get(tbl.table_id, {})
            is_complete = bool(sample_flags.get(tbl.table_id, bool(rows)))
            if not rows and not tbl_digests:
                continue
            for key_vals in tbl_digests.values():
                if len(key_vals) >= 10_000 and tbl.row_count_est > 10_000:
                    capped_set.add(tbl.table_id)
            table_entries.append((prof.source_id, tbl, is_complete))

            for col in tbl.columns:
                if should_skip_column(col):
                    continue
                is_tgt = is_target_col(tbl, col)
                pre_digests = tbl_digests.get(col.col_name)
                if is_tgt and not is_complete and pre_digests:
                    digests = {int(d) for d in pre_digests}
                    raw_texts: list[str] = []
                    valid_rows = tbl.row_count_est
                    sentinel_cnt = 0
                else:
                    digests, raw_texts, valid_rows, sentinel_cnt = _extract_col_digests(
                        rows, col, salt_bytes=salt_bytes, digest_cache=digest_cache
                    )
                if not digests:
                    continue
                fam = type_family(col)
                norm_digests: set[int] = set()
                has_zp = False
                if not col.pii_tags:
                    if (
                        fam == "STRING"
                        and raw_texts
                        and all(t.isascii() and t.isdigit() for t in raw_texts)
                        and any(len(t) > 1 and t[0] == "0" for t in raw_texts)
                    ):
                        nvals = [
                            nv
                            for t in raw_texts
                            if (nv := normalize_zero_padded_int_text(t, is_pk=col.is_pk))
                            is not None
                        ]
                        if nvals and len(set(nvals)) == len(digests):
                            has_zp = True
                            for nv in set(nvals):
                                nd = digest_cache.get(nv)
                                if nd is None:
                                    nd = digest_scalar(nv, salt_bytes=salt_bytes)
                                    digest_cache[nv] = nd
                                norm_digests.add(nd)
                    elif fam == "NUMERIC" and (
                        not raw_texts or all(t.isascii() and t.isdigit() for t in raw_texts)
                    ):
                        norm_digests = set(digests)
                entry = ColEntry(
                    source_id=prof.source_id,
                    table=tbl,
                    col=col,
                    digests=digests,
                    raw_texts=raw_texts,
                    is_complete=is_complete,
                    is_target=is_tgt,
                    type_family=fam,
                    numeric_norm_digests=norm_digests,
                    has_zero_padded_digits=has_zp,
                    valid_row_count=valid_rows,
                    sentinel_filtered_count=sentinel_cnt,
                )
                col_entries.append(entry)
                col_by_tbl[tbl.table_id][col.col_name] = entry

    target_list = [e for e in col_entries if e.is_target]
    has_pii_targets = any(t.col.pii_tags for t in target_list)
    has_pii_lefts = any(e.col.pii_tags for e in col_entries)
    inverted_index: dict[int, list[int]] = defaultdict(list)
    norm_inverted_index: dict[int, list[int]] = defaultdict(list)
    pii_target_inverted_index: dict[int, list[int]] = defaultdict(list)
    for t_idx, tgt in enumerate(target_list):
        for d in tgt.digests:
            inverted_index[d].append(t_idx)
        for nd in tgt.numeric_norm_digests:
            norm_inverted_index[nd].append(t_idx)
        if has_pii_lefts and not tgt.col.pii_tags and tgt.raw_texts:
            tok_tgt_digests = {
                digest_scalar(tok, salt_bytes=salt_bytes)
                for txt in tgt.raw_texts
                if (tok := tokenize_pii_scalar(txt, salt=salt_bytes)) is not None
            }
            for td in tok_tgt_digests:
                pii_target_inverted_index[td].append(t_idx)

    valid_pairs: dict[tuple[str, str, str, str], _EvalCandidate] = {}
    suppressed_records: list[PkContainmentOverlap] = []
    suppression_counts: Counter[str] = Counter()
    pii_asym_pairs: list[str] = []
    sampled_mismatch_pairs: list[str] = []
    seen_pii_pairs: set[str] = set()
    seen_sm_pairs: set[str] = set()

    def _record_suppressed(
        left: ColEntry,
        right: ColEntry,
        *,
        overlap_ratio: float,
        reverse_overlap: float,
        reason: str,
        edge_kind: Literal["foreign_key", "self_table_hierarchy", "composite_fk", "lookup"],
        compared_hashes: int | None = None,
        right_distinct: int | None = None,
    ) -> None:
        suppression_counts[reason] += 1
        suppressed_records.append(
            to_overlap_dto(
                left.source_id,
                left.table.table_id,
                [left.col.col_name],
                right.source_id,
                right.table.table_id,
                [right.col.col_name],
                overlap_ratio=overlap_ratio,
                compared_hashes=len(left.digests) if compared_hashes is None else compared_hashes,
                reverse_overlap=reverse_overlap,
                right_distinct=len(right.digests) if right_distinct is None else right_distinct,
                left_is_complete=left.is_complete,
                right_is_complete=right.is_complete,
                edge_kind=edge_kind,
                confidence_tier="LOW_SUPPRESSED",
                suppression_reasons=[reason],
                sentinel_filtered_count=left.sentinel_filtered_count,
            )
        )

    for left in col_entries:
        hits: Counter[int] = Counter()
        for d in left.digests:
            for t_idx in inverted_index.get(d, ()):
                hits[t_idx] += 1

        norm_hits: Counter[int] = Counter()
        if left.numeric_norm_digests:
            for nd in left.numeric_norm_digests:
                for t_idx in norm_inverted_index.get(nd, ()):
                    rt = target_list[t_idx]
                    if (
                        (left.has_zero_padded_digits and rt.type_family == "NUMERIC")
                        or (left.type_family == "NUMERIC" and rt.has_zero_padded_digits)
                        or (left.has_zero_padded_digits and rt.has_zero_padded_digits)
                    ):
                        norm_hits[t_idx] += 1

        pii_probe_hits: Counter[int] = Counter()
        if has_pii_targets and not left.col.pii_tags and left.raw_texts:
            tok_digests = {
                digest_scalar(tok, salt_bytes=salt_bytes)
                for txt in left.raw_texts
                if (tok := tokenize_pii_scalar(txt, salt=salt_bytes)) is not None
            }
            for td in tok_digests:
                for t_idx in inverted_index.get(td, ()):
                    if target_list[t_idx].col.pii_tags:
                        pii_probe_hits[t_idx] += 1
        elif left.col.pii_tags and pii_target_inverted_index:
            for d in left.digests:
                for t_idx in pii_target_inverted_index.get(d, ()):
                    pii_probe_hits[t_idx] += 1

        probed_targets = set(hits.keys()) | set(norm_hits.keys()) | set(pii_probe_hits.keys())
        if not left.col.is_pk:
            for t_idx, right in enumerate(target_list):
                if t_idx in probed_targets or left.table.table_id == right.table.table_id:
                    continue
                if (
                    not right.is_complete
                    and right.table.table_id in capped_set
                    and (
                        matches_table_stem(right.table.table_name, left.col.col_name)
                        or left.col.fk_ref == f"{right.table.table_name}.{right.col.col_name}"
                    )
                ):
                    probed_targets.add(t_idx)

        for t_idx in sorted(probed_targets):
            right = target_list[t_idx]
            if left.table.table_id == right.table.table_id and (
                left.col.col_name == right.col.col_name or left.col.is_pk
            ):
                continue

            is_self = left.table.table_id == right.table.table_id
            edge_kind: Literal["foreign_key", "self_table_hierarchy", "composite_fk", "lookup"] = (
                "self_table_hierarchy"
                if is_self
                else ("lookup" if right.table.row_count_est <= 25 else "foreign_key")
            )
            via_numeric_norm = norm_hits.get(t_idx, 0) > hits.get(t_idx, 0)
            if via_numeric_norm:
                shared = norm_hits[t_idx]
                left_denom = len(left.numeric_norm_digests)
                right_denom = len(right.numeric_norm_digests or right.digests)
            else:
                shared = max(hits.get(t_idx, 0), pii_probe_hits.get(t_idx, 0))
                left_denom = len(left.digests)
                right_denom = len(right.digests)
            overlap_ratio = shared / left_denom
            rev_overlap = shared / right_denom
            pair_label = (
                f"{left.table.table_id}.{left.col.col_name}"
                f"->{right.table.table_id}.{right.col.col_name}"
            )
            is_declared = left.col.fk_ref == f"{right.table.table_name}.{right.col.col_name}"

            if bool(left.col.pii_tags) != bool(right.col.pii_tags):
                if overlap_ratio >= 0.50 or pii_probe_hits.get(t_idx, 0) > 0:
                    if pair_label not in seen_pii_pairs:
                        seen_pii_pairs.add(pair_label)
                        pii_asym_pairs.append(pair_label)
                    _record_suppressed(
                        left,
                        right,
                        overlap_ratio=overlap_ratio,
                        reverse_overlap=rev_overlap,
                        reason="pii_asymmetry",
                        edge_kind=edge_kind,
                        compared_hashes=left_denom,
                        right_distinct=right_denom,
                    )
                continue

            if left.type_family != right.type_family and not via_numeric_norm:
                if overlap_ratio >= 0.50:
                    _record_suppressed(
                        left,
                        right,
                        overlap_ratio=overlap_ratio,
                        reverse_overlap=rev_overlap,
                        reason="type_family_mismatch",
                        edge_kind=edge_kind,
                        compared_hashes=left_denom,
                        right_distinct=right_denom,
                    )
                continue

            if overlap_ratio < 0.50:
                if not right.is_complete and (
                    right.table.table_id in capped_set
                    or matches_table_stem(right.table.table_name, left.col.col_name)
                    or is_declared
                ):
                    if pair_label not in seen_sm_pairs:
                        seen_sm_pairs.add(pair_label)
                        sampled_mismatch_pairs.append(pair_label)
                    _record_suppressed(
                        left,
                        right,
                        overlap_ratio=overlap_ratio,
                        reverse_overlap=rev_overlap,
                        reason="sampled_mismatch",
                        edge_kind=edge_kind,
                        compared_hashes=left_denom,
                        right_distinct=right_denom,
                    )
                continue

            min_hashes = 2 if (is_self or right.table.row_count_est <= 25) else 5
            if left_denom < min_hashes:
                _record_suppressed(
                    left,
                    right,
                    overlap_ratio=overlap_ratio,
                    reverse_overlap=rev_overlap,
                    reason="below_min_hashes",
                    edge_kind=edge_kind,
                    compared_hashes=left_denom,
                    right_distinct=right_denom,
                )
                continue

            if is_self and not self_hierarchy_valid(
                left, right, source_rows_by_table.get(left.table.table_id, ())
            ):
                _record_suppressed(
                    left,
                    right,
                    overlap_ratio=overlap_ratio,
                    reverse_overlap=rev_overlap,
                    reason="identity_alias_copy",
                    edge_kind=edge_kind,
                    compared_hashes=left_denom,
                    right_distinct=right_denom,
                )
                continue

            if is_int_seq_coincidence(
                left, right, rev_overlap, via_numeric_norm=via_numeric_norm
            ):
                _record_suppressed(
                    left,
                    right,
                    overlap_ratio=overlap_ratio,
                    reverse_overlap=rev_overlap,
                    reason="int_seq_coincidence",
                    edge_kind=edge_kind,
                    compared_hashes=left_denom,
                    right_distinct=right_denom,
                )
                continue

            if overlap_ratio < 0.70 and not is_declared:
                reason = "sampled_mismatch" if not right.is_complete else "below_overlap_threshold"
                if not right.is_complete and pair_label not in seen_sm_pairs:
                    seen_sm_pairs.add(pair_label)
                    sampled_mismatch_pairs.append(pair_label)
                _record_suppressed(
                    left,
                    right,
                    overlap_ratio=overlap_ratio,
                    reverse_overlap=rev_overlap,
                    reason=reason,
                    edge_kind=edge_kind,
                    compared_hashes=left_denom,
                    right_distinct=right_denom,
                )
                continue

            tier: Literal["HIGH", "MEDIUM"] = (
                "HIGH" if (overlap_ratio >= 0.90 and right.is_complete) or is_declared else "MEDIUM"
            )
            key = (left.table.table_id, left.col.col_name, right.table.table_id, right.col.col_name)
            valid_pairs[key] = _EvalCandidate(
                left=left,
                right=right,
                overlap_ratio=overlap_ratio,
                reverse_overlap=rev_overlap,
                is_declared_fk=is_declared,
                edge_kind=edge_kind,
                confidence_tier=tier,
                compared_hashes=left_denom,
                right_distinct=right_denom,
            )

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

    composite_overlaps = evaluate_composite_fks(
        table_entries,
        col_by_tbl,
        source_rows_by_table,
        target_digests_map,
        set(valid_pairs.keys()),
        salt_bytes=salt_bytes,
    )

    all_overlaps = [*final_single, *composite_overlaps]
    all_overlaps.sort(
        key=lambda o: (
            o.left_table_id,
            tuple(o.left_cols or [o.left_col]),
            o.right_table_id,
            tuple(o.right_cols or [o.right_col]),
        )
    )
    suppressed_records.sort(
        key=lambda o: (
            o.left_table_id,
            tuple(o.left_cols or [o.left_col]),
            o.right_table_id,
            tuple(o.right_cols or [o.right_col]),
        )
    )
    diagnostics = ContainmentDiagnostics(
        schema_version=1,
        suppressed_pairs=suppressed_records,
        suppression_counts_by_reason=dict(sorted(suppression_counts.items())),
        pii_asymmetry_pairs=sorted(pii_asym_pairs),
        sampled_mismatch_pairs=sorted(sampled_mismatch_pairs),
        target_digests_tables_capped=len(capped_set),
    )
    return all_overlaps, diagnostics


def compute_pk_containment_overlaps(
    profiles: Sequence[SourceProfile],
    source_rows_by_table: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    table_sample_flags: Mapping[str, bool] | None = None,
    target_key_digests_by_table: Mapping[str, Mapping[str, Sequence[int]]] | None = None,
    digest_salt: bytes | str | None = None,
    capped_target_tables: Collection[str] | None = None,
) -> list[PkContainmentOverlap]:
    """Compute asymmetric FK->PK containment overlaps over local sampled rows and digests."""
    overlaps, _ = compute_pk_containment_overlaps_with_diagnostics(
        profiles,
        source_rows_by_table,
        table_sample_flags=table_sample_flags,
        target_key_digests_by_table=target_key_digests_by_table,
        digest_salt=digest_salt,
        capped_target_tables=capped_target_tables,
    )
    return overlaps


__all__ = [
    "canonicalize_key_value",
    "compute_pk_containment_overlaps",
    "compute_pk_containment_overlaps_with_diagnostics",
    "digest_scalar",
    "digest_tuple",
]

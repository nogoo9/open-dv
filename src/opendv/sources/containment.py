"""Pure in-memory inverted-index single & composite FK->PK containment with diagnostics."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Collection, Mapping, Sequence
from typing import Any, Final, Literal

from opendv.models.grounding_packets import ContainmentDiagnostics
from opendv.models.modeling_preferences import PkContainmentOverlap, ProvingRowStorePort
from opendv.models.pii_tokenizer import tokenize_pii_scalar
from opendv.models.sources import SourceProfile, TableProfile
from opendv.sources._containment_capped import (
    EvalCandidate as _EvalCandidate,
)
from opendv.sources._containment_capped import (
    FallbackRowMapping,
    build_capped_fallback_indexes,
    build_digest_indexes,
    extract_col_digests,
    finalize_single_overlaps,
    probe_capped_fallback_targets,
)
from opendv.sources._containment_composite import evaluate_composite_fks
from opendv.sources._containment_helpers import (
    ColEntry,
    canonicalize_key_value,
    digest_scalar,
    digest_tuple,
    is_int_seq_coincidence,
    is_target_col,
    matches_table_stem,
    normalize_salt,
    normalize_zero_padded_int_text,
    self_hierarchy_valid,
    should_skip_column,
    to_overlap_dto,
    type_family,
)
from opendv.sources._profiler_batch import ProvingRowStoreMapping

_STREAM_BATCH_SIZE: Final[int] = 64
_MIN_COMPOSITE_CAND_OVERLAP: Final[float] = 0.65


def compute_pk_containment_overlaps_with_diagnostics(
    profiles: Sequence[SourceProfile],
    source_rows_by_table: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    *,
    table_sample_flags: Mapping[str, bool] | None = None,
    target_key_digests_by_table: Mapping[str, Mapping[str, Sequence[int]]] | None = None,
    digest_salt: bytes | str | None = None,
    capped_target_tables: Collection[str] | None = None,
    proving_row_store: ProvingRowStorePort | None = None,
) -> tuple[list[PkContainmentOverlap], ContainmentDiagnostics]:
    """Compute single/composite FK->PK containment overlaps and isolated diagnostics."""
    base_rows: Mapping[str, Sequence[Mapping[str, Any]]] = (
        source_rows_by_table if source_rows_by_table is not None else {}
    )
    salt_bytes: bytes | None = normalize_salt(digest_salt) if digest_salt is not None else None
    sample_flags = table_sample_flags or {}
    target_digests_map = target_key_digests_by_table or {}
    capped_set: set[str] = set(capped_target_tables or ())

    table_entries: list[tuple[str, TableProfile, bool]] = []
    col_entries: list[ColEntry] = []
    col_by_tbl: dict[str, dict[str, ColEntry]] = defaultdict(dict)
    digest_cache: dict[str, int] = {}

    all_profile_tables: list[tuple[str, TableProfile]] = [
        (prof.source_id, tbl) for prof in profiles for tbl in prof.tables
    ]
    missing_store_ids = (
        [tbl.table_id for _, tbl in all_profile_tables if tbl.table_id not in base_rows]
        if proving_row_store is not None
        else []
    )

    if salt_bytes is None and proving_row_store is not None and missing_store_ids:
        first_chunk_ids = {tbl.table_id for _, tbl in all_profile_tables[:_STREAM_BATCH_SIZE]}
        if not any(tid in first_chunk_ids for tid in missing_store_ids):
            _, _, peek_salt = proving_row_store.load_tables_for_batch([missing_store_ids[0]])
            if peek_salt is not None:
                salt_bytes = normalize_salt(peek_salt)

    for start in range(0, len(all_profile_tables), _STREAM_BATCH_SIZE):
        chunk = all_profile_tables[start : start + _STREAM_BATCH_SIZE]
        batch_rows: dict[str, list[dict[str, Any]]] = {}
        batch_flags: dict[str, bool] = {}
        if proving_row_store is not None:
            need_ids = [tbl.table_id for _, tbl in chunk if tbl.table_id not in base_rows]
            if need_ids:
                batch_rows, batch_flags, batch_salt = proving_row_store.load_tables_for_batch(
                    need_ids
                )
                if salt_bytes is None and batch_salt is not None:
                    salt_bytes = normalize_salt(batch_salt)
        eff_salt = salt_bytes if salt_bytes is not None else normalize_salt(None)

        for source_id, tbl in chunk:
            rows: Sequence[Mapping[str, Any]] = (
                base_rows[tbl.table_id]
                if tbl.table_id in base_rows
                else batch_rows.get(tbl.table_id, ())
            )
            tbl_digests = target_digests_map.get(tbl.table_id, {})
            if tbl.table_id in sample_flags:
                is_complete = bool(sample_flags[tbl.table_id])
            elif tbl.table_id in batch_flags:
                is_complete = bool(batch_flags[tbl.table_id])
            else:
                is_complete = bool(rows)
            if not rows and not tbl_digests:
                continue
            for key_vals in tbl_digests.values():
                if len(key_vals) >= 10_000 and tbl.row_count_est > 10_000:
                    capped_set.add(tbl.table_id)
            table_entries.append((source_id, tbl, is_complete))

            pk_count = sum(1 for c in tbl.columns if c.is_pk)
            for col in tbl.columns:
                if should_skip_column(col):
                    continue
                is_tgt = is_target_col(tbl, col, pk_count=pk_count)
                pre_digests = tbl_digests.get(col.col_name)
                if is_tgt and not is_complete and pre_digests:
                    digests = {int(d) for d in pre_digests}
                    raw_texts: list[str] = []
                    valid_rows = tbl.row_count_est
                    sentinel_cnt = 0
                else:
                    digests, raw_texts, valid_rows, sentinel_cnt = extract_col_digests(
                        rows, col, salt_bytes=eff_salt, digest_cache=digest_cache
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
                                    nd = digest_scalar(nv, salt_bytes=eff_salt)
                                    digest_cache[nv] = nd
                                norm_digests.add(nd)
                    elif fam == "NUMERIC" and (
                        not raw_texts or all(t.isascii() and t.isdigit() for t in raw_texts)
                    ):
                        norm_digests = set(digests)
                entry = ColEntry(
                    source_id=source_id,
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

    if salt_bytes is None:
        salt_bytes = normalize_salt(None)
    if proving_row_store is not None and missing_store_ids:
        lazy_store_rows = ProvingRowStoreMapping(proving_row_store, missing_store_ids)
        row_lookup: Mapping[str, Sequence[Mapping[str, Any]]] = (
            FallbackRowMapping(base_rows, lazy_store_rows) if base_rows else lazy_store_rows
        )
    else:
        row_lookup = base_rows

    comp_pk_table_ids = {
        tbl.table_id
        for _, tbl, _ in table_entries
        if 2 <= sum(1 for c in tbl.columns if c.is_pk) <= 4
    }
    target_list = [e for e in col_entries if e.is_target]
    has_pii_targets = any(t.col.pii_tags for t in target_list)
    has_pii_lefts = any(e.col.pii_tags for e in col_entries)
    (
        inverted_index,
        nonpk_inverted_index,
        norm_inverted_index,
        pii_target_inverted_index,
    ) = build_digest_indexes(
        target_list, has_pii_lefts=has_pii_lefts, salt_bytes=salt_bytes
    )

    capped_fallback_index, capped_declared_index = build_capped_fallback_indexes(
        target_list, capped_set
    )

    valid_pairs: dict[tuple[str, str, str, str], _EvalCandidate] = {}
    composite_cand_pairs: set[tuple[str, str]] = set()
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

    inv_get = inverted_index.get
    nonpk_get = nonpk_inverted_index.get if nonpk_inverted_index else None
    norm_get = norm_inverted_index.get
    pii_get = pii_target_inverted_index.get
    for left in col_entries:
        hits: dict[int, int] = {}
        for d in left.digests:
            bucket = inv_get(d)
            if bucket is not None:
                for t_idx in bucket:
                    hits[t_idx] = hits.get(t_idx, 0) + 1
            if nonpk_get is not None:
                np_bucket = nonpk_get(d)
                if np_bucket is not None:
                    for t_idx in np_bucket:
                        hits[t_idx] = hits.get(t_idx, 0) + 1

        norm_hits: dict[int, int] = {}
        if left.numeric_norm_digests:
            l_zp = left.has_zero_padded_digits
            l_num = left.type_family == "NUMERIC"
            for nd in left.numeric_norm_digests:
                nbucket = norm_get(nd)
                if nbucket is not None:
                    for t_idx in nbucket:
                        rt = target_list[t_idx]
                        if (
                            (l_zp and rt.type_family == "NUMERIC")
                            or (l_num and rt.has_zero_padded_digits)
                            or (l_zp and rt.has_zero_padded_digits)
                        ):
                            norm_hits[t_idx] = norm_hits.get(t_idx, 0) + 1

        pii_probe_hits: dict[int, int] = {}
        if has_pii_targets and not left.col.pii_tags and left.raw_texts:
            tok_digests = {
                digest_scalar(tok, salt_bytes=salt_bytes)
                for txt in left.raw_texts
                if (tok := tokenize_pii_scalar(txt, salt=salt_bytes)) is not None
            }
            for td in tok_digests:
                for getter in (inv_get, nonpk_get):
                    if getter is None:
                        continue
                    tbucket = getter(td)
                    if tbucket is not None:
                        for t_idx in tbucket:
                            if target_list[t_idx].col.pii_tags:
                                pii_probe_hits[t_idx] = pii_probe_hits.get(t_idx, 0) + 1
        elif left.col.pii_tags and pii_target_inverted_index:
            for d in left.digests:
                pbucket = pii_get(d)
                if pbucket is not None:
                    for t_idx in pbucket:
                        pii_probe_hits[t_idx] = pii_probe_hits.get(t_idx, 0) + 1

        probed_targets: set[int] = set(hits)
        if norm_hits:
            probed_targets.update(norm_hits)
        if pii_probe_hits:
            probed_targets.update(pii_probe_hits)
        if not left.col.is_pk and capped_set:
            probe_capped_fallback_targets(
                left, target_list, capped_fallback_index, capped_declared_index, probed_targets
            )
        if not probed_targets:
            continue

        ordered_targets = (
            probed_targets if len(probed_targets) == 1 else sorted(probed_targets)
        )
        for t_idx in ordered_targets:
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
            if (
                not is_self
                and right.col.is_pk
                and right.table.table_id in comp_pk_table_ids
                and overlap_ratio >= _MIN_COMPOSITE_CAND_OVERLAP
            ):
                composite_cand_pairs.add((left.table.table_id, right.table.table_id))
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
                left, right, row_lookup.get(left.table.table_id, ())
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

    final_single = finalize_single_overlaps(valid_pairs)

    composite_overlaps = evaluate_composite_fks(
        table_entries,
        col_by_tbl,
        row_lookup,
        target_digests_map,
        set(valid_pairs.keys()),
        salt_bytes=salt_bytes,
        composite_candidate_pairs=composite_cand_pairs,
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

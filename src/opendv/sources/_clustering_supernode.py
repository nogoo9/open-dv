"""O(V + E) super-node extraction, DF pruning, IDF weighting, & boundary-gain partitioning."""

from __future__ import annotations

import hashlib
import heapq
import math
import re
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from typing import Final

from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.sources import QueryLogJoinHint, TableProfile

TECHNICAL_COL_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:hk_|hd_|hash_diff|load_dts|rec_src|created_at|updated_at|tenant_id)"
)
MAX_LSH_BUCKET_SIZE: Final[int] = 50
ANCHOR_HUB_CLUSTER_MAX_SIZE: Final[int] = 40
_DF_MIN_FLOOR: Final[int] = 10
_DF_FRACTION: Final[float] = 0.15


def format_cluster_id(idx: int, total_clusters: int) -> str:
    """Format cluster_id using 3-digit padding below 1,000 clusters and 5-digit at >= 1,000."""
    pad = 5 if total_clusters >= 1000 else 3
    return f"cluster_{idx:0{pad}d}"


def _resolve_fk_target(
    fk_ref: str,
    mapping: Mapping[str, str],
    *,
    blocked_names: frozenset[str] = frozenset(),
) -> str | None:
    """Resolve schema-qualified or unqualified fk_ref table name against mapping."""
    target_name = fk_ref.rsplit(".", 1)[0] if "." in fk_ref else fk_ref
    if target_name in blocked_names:
        return None
    if target_name in mapping:
        return mapping[target_name]
    unqualified = target_name.rsplit(".", 1)[-1]
    if unqualified in blocked_names:
        return None
    # Skip unqualified fallback when the schema-qualified target itself is a blocked supernode.
    if "." in target_name and any(b.endswith(f".{unqualified}") for b in blocked_names):
        return None
    return mapping.get(unqualified)


def identify_supernodes(
    sorted_tables: Sequence[TableProfile],
    containment_overlaps: Sequence[PkContainmentOverlap],
    registry_hub_table_ids: frozenset[str],
) -> frozenset[str]:
    """Identify registry-matched hubs and high-in-degree tables (deg_in > max(25, 2*sqrt(V)))."""
    if not sorted_tables:
        return frozenset()
    id_set = {t.table_id for t in sorted_tables}
    name_to_tid = {t.table_name: t.table_id for t in sorted_tables}
    in_feeders: dict[str, set[str]] = defaultdict(set)

    for tbl in sorted_tables:
        for col in tbl.columns:
            if not col.fk_ref:
                continue
            dst_tid = _resolve_fk_target(col.fk_ref, name_to_tid)
            if dst_tid and dst_tid != tbl.table_id:
                in_feeders[dst_tid].add(tbl.table_id)

    for ov in containment_overlaps:
        if ov.confidence_tier == "LOW_SUPPRESSED":
            continue
        src_tid = (
            ov.left_table_id if ov.left_table_id in id_set else name_to_tid.get(ov.left_table_id)
        )
        dst_tid = (
            ov.right_table_id if ov.right_table_id in id_set else name_to_tid.get(ov.right_table_id)
        )
        if src_tid and dst_tid and src_tid != dst_tid:
            in_feeders[dst_tid].add(src_tid)

    threshold = max(25.0, 2.0 * math.sqrt(max(1, len(sorted_tables))))
    return frozenset(
        tid
        for tid in id_set
        if tid in registry_hub_table_ids or len(in_feeders.get(tid, ())) > threshold
    )


def prune_dense_and_technical_columns(
    group_names: Sequence[str],
    group_tables: Mapping[str, Sequence[TableProfile]],
    normalize_sql_type_fn: Callable[[str], str],
) -> tuple[dict[str, frozenset[int]], int]:
    """Strip DV2/audit technical columns and prune DF > max(10, 0.15*N) columns before MinHash."""
    raw_group_tokens: dict[str, set[str]] = {}
    doc_freq: dict[str, int] = defaultdict(int)
    dropped_tech: set[str] = set()

    for g in group_names:
        tokens: set[str] = set()
        for tbl in group_tables[g]:
            for col in tbl.columns:
                c_norm = col.col_name.strip().lower()
                if TECHNICAL_COL_RE.match(c_norm):
                    dropped_tech.add(c_norm)
                    continue
                t_norm = normalize_sql_type_fn(col.sql_type)
                tokens.add(f"{c_norm}:{t_norm}")
        raw_group_tokens[g] = tokens
        for tok in tokens:
            doc_freq[tok] += 1

    # Avoid wiping out a <=25-table domain inside tiny (<50-group) estates where DF=12 is 50%.
    eff_fraction = _DF_FRACTION if len(group_names) >= 50 else 0.60
    df_limit = max(_DF_MIN_FLOOR, eff_fraction * len(group_names))
    dense_tokens = {tok for tok, df in doc_freq.items() if df > df_limit}
    dropped_count = len(dropped_tech) + len(dense_tokens)

    group_bags: dict[str, frozenset[int]] = {}
    for g in group_names:
        filtered = raw_group_tokens[g] - dense_tokens
        if not filtered:
            filtered = {f"__empty__:{g.lower()}"}
        group_bags[g] = frozenset(
            int.from_bytes(hashlib.blake2b(tok.encode("utf-8"), digest_size=4).digest(), "big")
            for tok in filtered
        )
    return group_bags, dropped_count


def _pair_key(a: str, b: str) -> tuple[str, str]:
    return (a, b) if a < b else (b, a)


def build_idf_weighted_graph(
    group_names: Sequence[str],
    group_sigs: Mapping[str, list[int]],
    leaf_tables: Sequence[TableProfile],
    containment_overlaps: Sequence[PkContainmentOverlap],
    query_hints: Sequence[QueryLogJoinHint],
    supernode_ids: frozenset[str],
    *,
    collapse_shard_name_fn: Callable[[str], str],
    num_bands: int,
    rows_per_band: int,
    jaccard_threshold: float,
    sig_jaccard_fn: Callable[[list[int], list[int]], float],
    total_group_count: int,
    supernode_names: frozenset[str] = frozenset(),
) -> tuple[dict[str, dict[str, float]], int]:
    """Build leaf adjacency with LSH >50 cap and IDF-weighted FK/containment/query-log edges."""
    buckets: dict[tuple[int, tuple[int, ...]], list[str]] = defaultdict(list)
    for g in group_names:
        sig = group_sigs[g]
        for b in range(num_bands):
            start = b * rows_per_band
            buckets[(b, tuple(sig[start : start + rows_per_band]))].append(g)

    candidate_pairs: set[tuple[str, str]] = set()
    for members in buckets.values():
        if len(members) < 2 or len(members) > MAX_LSH_BUCKET_SIZE:
            continue
        for i, ga in enumerate(members):
            for gb in members[i + 1 :]:
                candidate_pairs.add(_pair_key(ga, gb))

    w_ns: dict[tuple[str, str], float] = {}
    for pair in candidate_pairs:
        sim = sig_jaccard_fn(group_sigs[pair[0]], group_sigs[pair[1]])
        if sim >= jaccard_threshold:
            w_ns[pair] = sim

    leaf_id_to_group = {t.table_id: collapse_shard_name_fn(t.table_name) for t in leaf_tables}
    leaf_name_to_group = {t.table_name: collapse_shard_name_fn(t.table_name) for t in leaf_tables}
    ref_to_group: dict[str, str] = {}
    for t in leaf_tables:
        grp = leaf_id_to_group[t.table_id]
        ref_to_group[t.table_id] = grp
        ref_to_group.setdefault(t.table_name, grp)

    def _resolve_leaf_group(ref: str) -> str | None:
        if ref in supernode_ids:
            return None
        if ref in leaf_id_to_group:
            return leaf_id_to_group[ref]
        return ref_to_group.get(ref)

    w_fk: dict[tuple[str, str], float] = {}
    for t in leaf_tables:
        src_g = leaf_id_to_group[t.table_id]
        for col in t.columns:
            if not col.fk_ref:
                continue
            dst_g = _resolve_fk_target(
                col.fk_ref, leaf_name_to_group, blocked_names=supernode_names
            )
            if dst_g and dst_g != src_g:
                pair = _pair_key(src_g, dst_g)
                w_fk[pair] = max(w_fk.get(pair, 0.0), 2.0)

    w_containment: dict[tuple[str, str], float] = {}
    for ov in containment_overlaps:
        if ov.confidence_tier == "LOW_SUPPRESSED":
            continue
        ov_src_g = _resolve_leaf_group(ov.left_table_id)
        ov_dst_g = _resolve_leaf_group(ov.right_table_id)
        if not ov_src_g or not ov_dst_g or ov_src_g == ov_dst_g:
            continue
        edge_w = (
            2.0
            if (
                ov.confidence_tier == "HIGH"
                or (ov.confidence_tier is None and ov.overlap_ratio >= 0.90)
            )
            else 1.5
        )
        pair = _pair_key(ov_src_g, ov_dst_g)
        w_containment[pair] = max(w_containment.get(pair, 0.0), edge_w)

    co_joins: dict[tuple[str, str], int] = defaultdict(int)
    for hint in query_hints:
        h_src_g = _resolve_leaf_group(hint.left_table_id)
        h_dst_g = _resolve_leaf_group(hint.right_table_id)
        if not h_src_g or not h_dst_g or h_src_g == h_dst_g:
            continue
        co_joins[_pair_key(h_src_g, h_dst_g)] += hint.occurrence_count

    all_pairs = set(w_ns) | set(w_fk) | set(w_containment) | set(co_joins)
    raw_neighbors: dict[str, set[str]] = defaultdict(set)
    for u, v in all_pairs:
        raw_neighbors[u].add(v)
        raw_neighbors[v].add(u)

    n_total = max(1, total_group_count)
    idf_score = {
        g: max(0.0, math.log(n_total / max(1, len(raw_neighbors.get(g, ())))))
        for g in group_names
    }

    adj: dict[str, dict[str, float]] = {g: {} for g in group_names}
    idf_edges_used = 0
    for pair in all_pairs:
        u, v = pair
        cj = co_joins.get(pair, 0)
        idf_w = cj * idf_score[u] * idf_score[v] if cj > 0 else 0.0
        if idf_w > 0.0:
            idf_edges_used += 1
        total_w = w_fk.get(pair, 0.0) + w_containment.get(pair, 0.0) + w_ns.get(pair, 0.0) + idf_w
        if total_w > 0.0:
            adj[u][v] = total_w
            adj[v][u] = total_w

    return adj, idf_edges_used


def partition_oversized_component(
    comp: Sequence[str],
    adj: Mapping[str, Mapping[str, float]],
    group_weights: Mapping[str, int],
    *,
    min_size: int,
    max_size: int,
) -> list[list[str]]:
    """Partition oversized component with an O(1)-update boundary-gain dict & lazy heap."""
    ordered = sorted(comp)
    rem_w = sum(group_weights[g] for g in ordered)
    if rem_w <= max_size or len(ordered) <= 1:
        return [ordered]

    remaining = set(ordered)
    rem_deg: dict[str, int] = {}
    rem_ext_w: dict[str, float] = {}
    seed_heap: list[tuple[int, str]] = []
    for g in ordered:
        nbs = [(nb, w) for nb, w in adj[g].items() if nb in remaining]
        rem_deg[g] = len(nbs)
        rem_ext_w[g] = sum(w for _, w in nbs)
        heapq.heappush(seed_heap, (rem_deg[g], g))

    chunks: list[list[str]] = []
    # Bucket remaining nodes by integer weight so fallback picks stay O(V * distinct_weights).
    weight_buckets: dict[int, list[str]] = defaultdict(list)
    for g in ordered:
        w = group_weights[g]
        if w <= max_size:
            weight_buckets[w].append(g)
    bucket_weights = sorted(weight_buckets)
    bucket_pos = {w: 0 for w in bucket_weights}

    def _pop_seed() -> str | None:
        while seed_heap:
            deg, node = heapq.heappop(seed_heap)
            if node in remaining and rem_deg[node] == deg:
                return node
        return None

    def _absorb(
        u: str,
        internal_gain: dict[str, float],
        gain_dict: dict[str, float],
        heap: list[tuple[float, str]],
    ) -> None:
        for nb, w in adj[u].items():
            if nb not in remaining:
                continue
            rem_ext_w[nb] -= w
            rem_deg[nb] -= 1
            heapq.heappush(seed_heap, (rem_deg[nb], nb))
            internal_gain[nb] = internal_gain.get(nb, 0.0) + w
            g = internal_gain[nb] - 0.25 * rem_ext_w[nb]
            gain_dict[nb] = g
            heapq.heappush(heap, (-g, nb))

    while rem_w > max_size and len(remaining) > 1:
        seed = _pop_seed()
        if seed is None:
            break
        n_chunks = math.ceil(rem_w / max_size)
        target = max(min_size, min(max_size, math.ceil(rem_w / n_chunks)))

        chunk = [seed]
        cw = group_weights[seed]
        remaining.remove(seed)
        rem_w -= cw

        internal_gain: dict[str, float] = {}
        gain_dict: dict[str, float] = {}
        heap: list[tuple[float, str]] = []
        _absorb(seed, internal_gain, gain_dict, heap)

        if cw < max_size:
            while cw < target and remaining:
                picked: str | None = None
                while heap:
                    neg_g, cand = heapq.heappop(heap)
                    if cand not in remaining or gain_dict.get(cand) != -neg_g:
                        continue
                    w_cand = group_weights[cand]
                    if cw + w_cand > max_size:
                        continue
                    leftover = rem_w - w_cand
                    if 0 < leftover < min_size:
                        continue
                    picked = cand
                    break

                if picked is None:
                    if cw >= min_size:
                        break
                    max_allowed_w = max_size - cw
                    best_cand: str | None = None
                    for w in bucket_weights:
                        if w > max_allowed_w:
                            break
                        leftover = rem_w - w
                        if 0 < leftover < min_size:
                            continue
                        bucket = weight_buckets[w]
                        pos = bucket_pos[w]
                        while pos < len(bucket) and bucket[pos] not in remaining:
                            pos += 1
                        bucket_pos[w] = pos
                        if pos < len(bucket):
                            cand = bucket[pos]
                            if best_cand is None or cand < best_cand:
                                best_cand = cand
                    picked = best_cand
                    if picked is None:
                        break

                chunk.append(picked)
                remaining.remove(picked)
                w_picked = group_weights[picked]
                cw += w_picked
                rem_w -= w_picked
                _absorb(picked, internal_gain, gain_dict, heap)

        chunks.append(sorted(chunk))

    if remaining:
        chunks.append(sorted(remaining))
    return chunks


__all__ = [
    "ANCHOR_HUB_CLUSTER_MAX_SIZE",
    "MAX_LSH_BUCKET_SIZE",
    "TECHNICAL_COL_RE",
    "build_idf_weighted_graph",
    "format_cluster_id",
    "identify_supernodes",
    "partition_oversized_component",
    "prune_dense_and_technical_columns",
]

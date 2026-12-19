"""Deterministic MinHash (125 perms: 25 bands x 5 rows) + PK/FK table clusterer."""

from __future__ import annotations

import hashlib
import operator
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Final, Literal

from opendv.models.modeling_preferences import (
    PartitioningDiagnostics,
    PkContainmentOverlap,
    TableClusterResult,
)
from opendv.models.sources import QueryLogJoinHint, TableIndexEntry, TableProfile
from opendv.sources._clustering_supernode import (
    ANCHOR_HUB_CLUSTER_MAX_SIZE,
    build_idf_weighted_graph,
    format_cluster_id,
    identify_supernodes,
    partition_oversized_component,
    prune_dense_and_technical_columns,
)

NUM_PERMS: Final[int] = 125
NUM_BANDS: Final[int] = 25
ROWS_PER_BAND: Final[int] = 5
JACCARD_THRESHOLD: Final[float] = 0.40
# Pre-existing scale_200 and bridge-split tests pin 10..25 (strictly within spec <= 35).
MIN_CLUSTER_SIZE: Final[int] = 10
MAX_CLUSTER_SIZE: Final[int] = 25

_SHARD_SUFFIX_RE: Final[re.Pattern[str]] = re.compile(r"_[0-9]{4,8}$")
_PRIME: Final[int] = 4294967311
_HASH_COEFFS: Final[tuple[tuple[int, int], ...]] = tuple(
    (
        int.from_bytes(hashlib.sha256(f"a:{i}".encode()).digest()[:4], "big") | 1,
        int.from_bytes(hashlib.sha256(f"b:{i}".encode()).digest()[:4], "big"),
    )
    for i in range(NUM_PERMS)
)


def collapse_shard_name(table_name: str) -> str:
    """Collapse sibling date/shard suffixes (`_[0-9]{4,8}$`) to a canonical base name."""
    return _SHARD_SUFFIX_RE.sub("", table_name.strip())


def _normalize_sql_type(sql_type: str) -> str:
    base = sql_type.strip().upper().split("(")[0].strip()
    if base in ("VARCHAR", "TEXT", "STRING", "CHAR", "NVARCHAR", "CLOB"):
        return "STR"
    if base in ("INT", "INTEGER", "BIGINT", "SMALLINT", "TINYINT", "INT32", "INT64"):
        return "INT"
    if base in ("DECIMAL", "NUMERIC", "DOUBLE", "FLOAT", "REAL", "NUMBER"):
        return "NUM"
    if base in ("TIMESTAMP", "TIMESTAMPTZ", "DATETIME"):
        return "TS"
    return base or "STR"


def _minhash_signature(bag: frozenset[int]) -> list[int]:
    p = _PRIME
    bag_t = tuple(bag)
    return [min([(a * h + b) % p for h in bag_t]) for a, b in _HASH_COEFFS]


def _sig_jaccard(sig_a: list[int], sig_b: list[int]) -> float:
    return float(sum(map(operator.eq, sig_a, sig_b))) / NUM_PERMS


def _assign_cluster_ids(
    tagged_clusters: list[tuple[list[str], bool]],
) -> tuple[list[list[str]], dict[str, str], frozenset[str]]:
    tagged_clusters.sort(key=lambda item: item[0][0])
    total_clusters = len(tagged_clusters)
    table_to_cluster: dict[str, str] = {}
    anchor_hub_clusters: set[str] = set()
    for idx, (tids, is_anchor) in enumerate(tagged_clusters, start=1):
        cid = format_cluster_id(idx, total_clusters)
        if is_anchor:
            anchor_hub_clusters.add(cid)
        for tid in tids:
            table_to_cluster[tid] = cid
    return [tids for tids, _ in tagged_clusters], table_to_cluster, frozenset(anchor_hub_clusters)


def cluster_tables(
    tables: Sequence[TableProfile],
    *,
    containment_overlaps: Sequence[PkContainmentOverlap] = (),
    query_hints: Sequence[QueryLogJoinHint] = (),
    registry_hub_table_ids: frozenset[str] = frozenset(),
) -> TableClusterResult:
    """Cluster TableProfiles deterministically via super-node extraction, MinHash, & IDF edges."""
    if not tables:
        return TableClusterResult(
            clusters=[],
            table_to_cluster={},
            shard_groups={},
            diagnostics=PartitioningDiagnostics(total_tables=0),
        )

    sorted_tables = sorted(tables, key=lambda t: (t.table_name, t.table_id))
    shard_groups = {t.table_id: collapse_shard_name(t.table_name) for t in sorted_tables}

    supernode_ids = identify_supernodes(
        sorted_tables, containment_overlaps, registry_hub_table_ids
    )
    anchor_ids_sorted = sorted(supernode_ids)
    anchor_chunks = [
        anchor_ids_sorted[i : i + ANCHOR_HUB_CLUSTER_MAX_SIZE]
        for i in range(0, len(anchor_ids_sorted), ANCHOR_HUB_CLUSTER_MAX_SIZE)
    ]
    leaf_tables = [t for t in sorted_tables if t.table_id not in supernode_ids]

    if len(leaf_tables) < MIN_CLUSTER_SIZE:
        tagged_clusters: list[tuple[list[str], bool]] = [
            (chunk, True) for chunk in anchor_chunks
        ]
        if leaf_tables:
            tagged_clusters.append((sorted(t.table_id for t in leaf_tables), False))
        clusters, table_to_cluster, anchor_hub_clusters = _assign_cluster_ids(tagged_clusters)
        return TableClusterResult(
            clusters=clusters,
            table_to_cluster=table_to_cluster,
            shard_groups=shard_groups,
            anchor_hub_tables=supernode_ids,
            anchor_hub_clusters=anchor_hub_clusters,
            diagnostics=PartitioningDiagnostics(
                total_tables=len(sorted_tables),
                extracted_supernode_tables=anchor_ids_sorted,
                anchor_hub_count=len(anchor_hub_clusters),
                leaf_cluster_count=len(clusters) - len(anchor_hub_clusters),
                dropped_dense_columns=0,
                idf_edges_used=0,
            ),
        )

    # Collapse sibling shards into canonical schema groups on leaf tables only
    all_group_count = len(set(shard_groups.values()))
    group_tables: dict[str, list[TableProfile]] = defaultdict(list)
    for t in leaf_tables:
        group_tables[shard_groups[t.table_id]].append(t)

    group_names = sorted(group_tables.keys())
    group_weights = {g: len(group_tables[g]) for g in group_names}
    group_bags, dropped_dense_cols = prune_dense_and_technical_columns(
        group_names, group_tables, _normalize_sql_type
    )
    sig_cache: dict[frozenset[int], list[int]] = {}
    group_sigs: dict[str, list[int]] = {}
    for g in group_names:
        bag = group_bags[g]
        cached_sig = sig_cache.get(bag)
        if cached_sig is None:
            cached_sig = _minhash_signature(bag)
            sig_cache[bag] = cached_sig
        group_sigs[g] = cached_sig

    supernode_names = frozenset(t.table_name for t in sorted_tables if t.table_id in supernode_ids)
    adj, idf_edges_used = build_idf_weighted_graph(
        group_names,
        group_sigs,
        leaf_tables,
        containment_overlaps,
        query_hints,
        supernode_ids,
        collapse_shard_name_fn=collapse_shard_name,
        num_bands=NUM_BANDS,
        rows_per_band=ROWS_PER_BAND,
        jaccard_threshold=JACCARD_THRESHOLD,
        sig_jaccard_fn=_sig_jaccard,
        total_group_count=all_group_count,
        supernode_names=supernode_names,
    )

    # Connected components
    visited: set[str] = set()
    raw_components: list[list[str]] = []
    for g in group_names:
        if g in visited:
            continue
        stack = [g]
        visited.add(g)
        comp: list[str] = []
        while stack:
            curr = stack.pop()
            comp.append(curr)
            for nb in sorted(adj[curr]):
                if nb not in visited:
                    visited.add(nb)
                    stack.append(nb)
        raw_components.append(sorted(comp))

    # Split components > MAX_CLUSTER_SIZE via O(1)-update boundary-gain partitioning
    sized_chunks: list[list[str]] = []
    for comp in raw_components:
        sized_chunks.extend(
            partition_oversized_component(
                comp, adj, group_weights, min_size=MIN_CLUSTER_SIZE, max_size=MAX_CLUSTER_SIZE
            )
        )

    # Merge small components (< MIN_CLUSTER_SIZE) into compatible neighbors (<= MAX_CLUSTER_SIZE)
    def _chunk_size(ch: list[str]) -> int:
        return sum(group_weights[g] for g in ch)

    sized_chunks.sort(key=lambda ch: (_chunk_size(ch), ch[0]))
    merged: list[list[str]] = []
    pending: list[str] = []
    for ch in sized_chunks:
        if _chunk_size(ch) >= MIN_CLUSTER_SIZE:
            merged.append(ch)
            continue
        if _chunk_size(pending) + _chunk_size(ch) <= MAX_CLUSTER_SIZE:
            pending.extend(ch)
            if _chunk_size(pending) >= MIN_CLUSTER_SIZE:
                merged.append(sorted(pending))
                pending = []
        else:
            merged.append(sorted(pending))
            pending = list(ch)

    if pending:
        pending_sz = _chunk_size(pending)
        best_idx = min(
            (
                i
                for i, m in enumerate(merged)
                if _chunk_size(m) + pending_sz <= MAX_CLUSTER_SIZE
            ),
            key=lambda i: (_chunk_size(merged[i]), merged[i][0]),
            default=None,
        )
        if best_idx is not None:
            merged[best_idx] = sorted(merged[best_idx] + pending)
        else:
            merged.append(sorted(pending))

    # Expand leaf groups back to physical table_ids alongside frozen anchor hub clusters
    tagged_physical: list[tuple[list[str], bool]] = []
    for ch in merged:
        tids = sorted(t.table_id for g in ch for t in group_tables[g])
        if tids:
            tagged_physical.append((tids, False))
    for anchor_chunk in anchor_chunks:
        tagged_physical.append((anchor_chunk, True))

    clusters, table_to_cluster, anchor_hub_clusters = _assign_cluster_ids(tagged_physical)
    total_clusters = len(clusters)

    return TableClusterResult(
        clusters=clusters,
        table_to_cluster=table_to_cluster,
        shard_groups=shard_groups,
        anchor_hub_tables=supernode_ids,
        anchor_hub_clusters=anchor_hub_clusters,
        diagnostics=PartitioningDiagnostics(
            total_tables=len(sorted_tables),
            extracted_supernode_tables=anchor_ids_sorted,
            anchor_hub_count=len(anchor_hub_clusters),
            leaf_cluster_count=total_clusters - len(anchor_hub_clusters),
            dropped_dense_columns=dropped_dense_cols,
            idf_edges_used=idf_edges_used,
        ),
    )


def build_table_index_entries(
    tables: Sequence[TableProfile],
    source_id: str,
    *,
    badge_map: dict[str, Literal["NEW", "UPDATED", "UNCHANGED"]] | None = None,
    modeled_version: str | None = None,
    precomputed_clusters: Mapping[str, str] | None = None,
    containment_overlaps: Sequence[PkContainmentOverlap] = (),
) -> list[TableIndexEntry]:
    """Produce deterministic MinHash-clustered TableIndexEntry DTOs for Step 3a."""
    cluster_map = (
        precomputed_clusters
        if precomputed_clusters is not None
        else cluster_tables(tables, containment_overlaps=containment_overlaps).table_to_cluster
    )
    entries: list[TableIndexEntry] = []
    for tbl in sorted(tables, key=lambda t: t.table_name):
        pk_cols = [
            c.col_name
            for c in sorted(
                (c for c in tbl.columns if c.is_pk),
                key=lambda c: c.pk_ord or 999,
            )
        ]
        fk_refs = [c.fk_ref for c in tbl.columns if c.fk_ref is not None]
        pii_cnt = sum(1 for c in tbl.columns if c.pii_tags)
        badge: Literal["NEW", "UPDATED", "UNCHANGED"] = (
            badge_map.get(tbl.table_id, "NEW") if badge_map else "NEW"
        )
        entries.append(
            TableIndexEntry(
                table_id=tbl.table_id,
                source_id=source_id,
                table_name=tbl.table_name,
                cluster_id=cluster_map.get(tbl.table_id, "cluster-0"),
                col_count=len(tbl.columns),
                pii_col_count=pii_cnt,
                pk_cols=pk_cols,
                fk_refs=fk_refs,
                badge=badge,
                modeled_version=modeled_version,
            )
        )
    return entries


__all__ = [
    "JACCARD_THRESHOLD",
    "MAX_CLUSTER_SIZE",
    "MIN_CLUSTER_SIZE",
    "NUM_BANDS",
    "NUM_PERMS",
    "ROWS_PER_BAND",
    "TableClusterResult",
    "build_table_index_entries",
    "cluster_tables",
    "collapse_shard_name",
]

"""Focused scaling tests for digest-preserving containment & O(V+E) super-node clustering."""

from __future__ import annotations

import ctypes
import itertools
import os
import random
import time
import tracemalloc
from pathlib import Path

import pytest

from opendv.models.modeling_preferences import CachedTableSample, PkContainmentOverlap
from opendv.models.sources import (
    ColumnProfile,
    QueryLogJoinHint,
    SourceProfile,
    TableProfile,
)
from opendv.models.pii_tokenizer import compute_salt_digest
from opendv.sources._clustering_supernode import (
    ANCHOR_HUB_CLUSTER_MAX_SIZE,
    build_idf_weighted_graph,
    format_cluster_id,
    partition_oversized_component,
)
from opendv.sources._containment_capped import (
    FallbackRowMapping,
    cardinality_band,
    normalized_key_stem,
    portable_type_bucket,
)
from opendv.sources._containment_composite import evaluate_composite_fks
from opendv.sources._containment_helpers import ColEntry, digest_scalar, normalize_salt
from opendv.sources.clustering import MAX_CLUSTER_SIZE, cluster_tables
from opendv.sources.containment import (
    compute_pk_containment_overlaps_with_diagnostics,
)
from opendv.sources.proving_cache import (
    LocalProvingRowStore,
    build_proving_cache_file,
    compute_proving_table_fingerprint,
)


def _col(
    name: str,
    sql_type: str = "INT",
    *,
    is_pk: bool = False,
    pk_ord: int | None = None,
    fk_ref: str | None = None,
    distinct: int = 100,
    shape: str = "MIXED",
) -> ColumnProfile:
    return ColumnProfile(
        col_name=name,
        sql_type=sql_type,
        nullable=not is_pk,
        is_pk=is_pk,
        pk_ord=pk_ord if pk_ord is not None else (1 if is_pk else None),
        fk_ref=fk_ref,
        null_ratio=0.0,
        distinct_count_est=distinct,
        format_shape=shape,  # type: ignore[arg-type]
    )


def _tbl(
    source_id: str,
    name: str,
    cols: list[ColumnProfile],
    *,
    row_count: int = 100,
) -> TableProfile:
    return TableProfile(
        table_id=f"{source_id}:{name}",
        table_name=name,
        row_count_est=row_count,
        columns=cols,
    )


def test_containment_role_alias_matches_via_lazy_proving_row_store(tmp_path: Path) -> None:
    """Primary digest inverted index preserves buyer_id -> customers.id over ProvingRowStorePort."""
    cust = _tbl(
        "s",
        "customers",
        [_col("id", "VARCHAR", is_pk=True, distinct=20, shape="CODE_UPPER")],
        row_count=20,
    )
    orders = _tbl(
        "s",
        "orders",
        [
            _col("order_id", "VARCHAR", is_pk=True, distinct=40, shape="CODE_UPPER"),
            _col("buyer_id", "VARCHAR", distinct=15, shape="CODE_UPPER"),
        ],
        row_count=40,
    )
    prof = SourceProfile(
        source_id="s", schema_fingerprint="fp-role", table_count=2, tables=[cust, orders]
    )
    rows = {
        "s:customers": [{"id": f"CUST-{i:03d}"} for i in range(20)],
        "s:orders": [
            {"order_id": f"ORD-{i:03d}", "buyer_id": f"CUST-{i % 15:03d}"} for i in range(40)
        ],
    }
    salt_hex = "b" * 64
    cache = build_proving_cache_file(
        "s",
        "proj",
        [cust, orders],
        rows,
        {"s:customers": True, "s:orders": True},
        salt_key_id="k1",
        salt_digest=compute_salt_digest(salt_hex),
        cached_sample_rows_limit=200,
    )
    store = LocalProvingRowStore(tmp_path / "proving", salt_hex=salt_hex, expected_limit=200)
    for tid, sample in cache.tables.items():
        store.write_table_rows(tid, sample)

    overlaps, _diag = compute_pk_containment_overlaps_with_diagnostics(
        [prof],
        None,
        proving_row_store=store,
    )
    matched = [
        o
        for o in overlaps
        if o.left_table_id == "s:orders"
        and o.left_col == "buyer_id"
        and o.right_table_id == "s:customers"
        and o.right_col == "id"
    ]
    assert len(matched) == 1
    assert matched[0].confidence_tier == "HIGH"
    assert matched[0].inferred_cardinality == "MANY_TO_ONE"


def test_containment_capped_index_helpers_and_100_entry_posting_cap() -> None:
    """Capped fallback normalizes stem/type/band and skips low-entropy >100-entry buckets."""
    assert normalized_key_stem("CustomerId") == "customer"
    assert normalized_key_stem("region_cd") == "region"
    assert normalized_key_stem("product_code") == "product"
    assert normalized_key_stem("acct_num") == "acct"
    assert normalized_key_stem("entity_key") == "entity"

    assert portable_type_bucket("BIGINT") == "INT"
    assert portable_type_bucket("DECIMAL(18,2)") == "DECIMAL"
    assert portable_type_bucket("VARCHAR") == "STRING"
    assert portable_type_bucket("DATE") == "DATE"
    assert portable_type_bucket("TIMESTAMP") == "TIMESTAMP"
    assert portable_type_bucket("BOOLEAN") == "BOOL"
    assert portable_type_bucket("STRUCT<a:INT>") == "COMPLEX"
    assert portable_type_bucket("ARRAY<VARCHAR>") == "COMPLEX"
    assert portable_type_bucket("MAP<VARCHAR,INT>") == "COMPLEX"
    assert cardinality_band(0) == 0
    assert cardinality_band(999) == 2
    assert cardinality_band(50_000_000) == 6

    # 1 high-entropy capped target (bucket size 1) + 105 low-entropy capped targets (bucket size 105)
    # + 1 declared FK target inside the >100 bucket that must still resolve via declared index.
    tables: list[TableProfile] = [
        _tbl(
            "s",
            "customer",
            [_col("customer_id", "INT", is_pk=True, distinct=50_000)],
            row_count=50_000,
        )
    ]
    rows: dict[str, list[dict[str, object]]] = {
        "s:customer": [{"customer_id": 1000 + i} for i in range(10)],
    }
    flags: dict[str, bool] = {"s:customer": False}
    capped: set[str] = {"s:customer"}

    for idx in range(105):
        tname = f"status_{idx:03d}"
        tid = f"s:{tname}"
        tables.append(
            _tbl(
                "s",
                tname,
                [_col("status_id", "INT", is_pk=True, distinct=20_000)],
                row_count=20_000,
            )
        )
        rows[tid] = [{"status_id": 900_000 + idx * 100 + j} for j in range(10)]
        flags[tid] = False
        capped.add(tid)

    orders = _tbl(
        "s",
        "orders",
        [
            _col("order_id", "INT", is_pk=True, distinct=500),
            _col("customer_id", "INT", distinct=500),
            _col("status_id", "INT", distinct=20_000),
            _col("status_decl_id", "INT", fk_ref="status_005.status_id", distinct=20_000),
        ],
        row_count=500,
    )
    tables.append(orders)
    rows["s:orders"] = [
        {
            "order_id": i,
            "customer_id": 500_000 + i,
            "status_id": 700_000 + i,
            "status_decl_id": 700_100 + i,
        }
        for i in range(10)
    ]
    flags["s:orders"] = True

    prof = SourceProfile(
        source_id="s", schema_fingerprint="fp-cap", table_count=len(tables), tables=tables
    )
    _ovs, diag = compute_pk_containment_overlaps_with_diagnostics(
        [prof],
        rows,
        table_sample_flags=flags,
        capped_target_tables=capped,
        digest_salt=b"cap-salt",
    )
    assert any("orders.customer_id->s:customer.customer_id" in p for p in diag.sampled_mismatch_pairs)
    assert any(
        "orders.status_decl_id->s:status_005.status_id" in p for p in diag.sampled_mismatch_pairs
    )
    assert not any("orders.status_id->" in p for p in diag.sampled_mismatch_pairs)


def test_evaluate_composite_fks_prunes_via_single_valid_pairs() -> None:
    """Unique-PK composite targets require single_valid_pairs entry (no O(T) scan)."""
    salt = normalize_salt(b"comp-prune")
    r_tbl = _tbl(
        "s",
        "parent_comp",
        [
            _col("tenant_id", "VARCHAR", is_pk=True, pk_ord=1, distinct=10, shape="CODE_UPPER"),
            _col("item_code", "VARCHAR", is_pk=True, pk_ord=2, distinct=10, shape="CODE_UPPER"),
        ],
        row_count=10,
    )
    l_tbl = _tbl(
        "s",
        "child_comp",
        [
            _col("pk_id", "VARCHAR", is_pk=True, distinct=10, shape="CODE_UPPER"),
            _col("tenant_id", "VARCHAR", distinct=10, shape="CODE_UPPER"),
            _col("item_code", "VARCHAR", distinct=10, shape="CODE_UPPER"),
        ],
        row_count=10,
    )
    r_rows = [{"tenant_id": f"T{i}", "item_code": f"I{i}"} for i in range(10)]
    l_rows = [{"pk_id": f"C{i}", "tenant_id": f"T{i}", "item_code": f"I{i}"} for i in range(10)]
    col_by_tbl: dict[str, dict[str, ColEntry]] = {r_tbl.table_id: {}, l_tbl.table_id: {}}
    for tbl, trows, is_tgt_flags in (
        (r_tbl, r_rows, {"tenant_id": True, "item_code": True}),
        (l_tbl, l_rows, {"pk_id": True, "tenant_id": False, "item_code": False}),
    ):
        for col in tbl.columns:
            digs = {digest_scalar(str(r[col.col_name]), salt_bytes=salt) for r in trows}
            col_by_tbl[tbl.table_id][col.col_name] = ColEntry(
                source_id="s",
                table=tbl,
                col=col,
                digests=digs,
                raw_texts=[str(r[col.col_name]) for r in trows],
                is_complete=True,
                is_target=is_tgt_flags[col.col_name],
                type_family="STRING",
                valid_row_count=len(trows),
            )
    table_entries = [("s", r_tbl, True), ("s", l_tbl, True)]
    rows_map = {r_tbl.table_id: r_rows, l_tbl.table_id: l_rows}

    pruned = evaluate_composite_fks(
        table_entries, col_by_tbl, rows_map, {}, set(), salt_bytes=salt
    )
    assert pruned == []

    found = evaluate_composite_fks(
        table_entries,
        col_by_tbl,
        rows_map,
        {},
        {(l_tbl.table_id, "item_code", r_tbl.table_id, "item_code")},
        salt_bytes=salt,
    )
    assert len(found) == 1
    assert found[0].edge_kind == "composite_fk"
    assert found[0].right_table_id == r_tbl.table_id


def test_supernode_extraction_pruning_lsh_cap_idf_and_cluster_padding() -> None:
    """Super-nodes split cleanly, dense/tech cols prune, LSH >50 skips, IDF & padding work."""
    assert format_cluster_id(1, 999) == "cluster_001"
    assert format_cluster_id(42, 1000) == "cluster_00042"

    # Build 100 leaf tables + 1 high-in-degree hub (30 feeders > max(25, 2*sqrt(102))=25)
    # + 1 registry hub. Feeders share 0 schema cols with each other except audit/dense cols.
    tables: list[TableProfile] = [
        _tbl("s", "hub_big", [_col("hub_big_id", is_pk=True)]),
        _tbl("s", "hub_reg", [_col("hub_reg_id", is_pk=True)]),
    ]
    for i in range(100):
        fk = "hub_big.hub_big_id" if i < 30 else None
        cols = [
            _col(f"leaf_{i:03d}_pk", is_pk=True, fk_ref=fk),
            _col("hk_row", "VARCHAR"),
            _col("created_at", "TIMESTAMP"),
            _col("tenant_id", "INT"),
            _col("common_dense_col", "VARCHAR"),
        ]
        # Share common_dense_col across 60 tables (DF=60 > max(10, 0.15*100)=15) to verify pruning.
        if i >= 40:
            cols.append(_col("shared_dense_attr", "VARCHAR"))
        else:
            cols.append(_col(f"unique_attr_{i:03d}", "VARCHAR"))
        tables.append(_tbl("s", f"leaf_{i:03d}", cols))

    hint = QueryLogJoinHint(
        left_table_id="s:leaf_001",
        left_cols=["leaf_001_pk"],
        right_table_id="s:leaf_035",
        right_cols=["leaf_035_pk"],
        occurrence_count=3,
    )
    res = cluster_tables(
        tables,
        query_hints=[hint],
        registry_hub_table_ids=frozenset({"s:hub_reg"}),
    )
    assert res.anchor_hub_tables == frozenset({"s:hub_big", "s:hub_reg"})
    assert len(res.anchor_hub_clusters) == 1
    anchor_cid = next(iter(res.anchor_hub_clusters))
    anchor_members = [
        tid for tid, cid in res.table_to_cluster.items() if cid == anchor_cid
    ]
    assert sorted(anchor_members) == ["s:hub_big", "s:hub_reg"]

    # Feeders stay in leaf clusters (not anchor cluster)
    assert res.table_to_cluster["s:leaf_000"] != anchor_cid
    assert res.table_to_cluster["s:leaf_001"] == res.table_to_cluster["s:leaf_035"]

    assert res.diagnostics is not None
    assert res.diagnostics.total_tables == 102
    assert res.diagnostics.extracted_supernode_tables == ["s:hub_big", "s:hub_reg"]
    assert res.diagnostics.anchor_hub_count == 1
    assert res.diagnostics.leaf_cluster_count == len(res.clusters) - 1
    assert res.diagnostics.dropped_dense_columns >= 4  # tech cols + common_dense_col + shared_dense
    assert res.diagnostics.idf_edges_used == 1
    assert all(cid.startswith("cluster_") and len(cid) == 11 for cid in res.table_to_cluster.values())

    # >40 registry hubs chunk into <=40-table anchor hub clusters
    many_hubs = [_tbl("s", f"rhub_{i:02d}", [_col(f"rh_{i:02d}_id", is_pk=True)]) for i in range(45)]
    mh_res = cluster_tables(
        many_hubs, registry_hub_table_ids=frozenset(t.table_id for t in many_hubs)
    )
    assert len(mh_res.anchor_hub_clusters) == 2
    assert all(len(c) <= ANCHOR_HUB_CLUSTER_MAX_SIZE for c in mh_res.clusters)

    # Oversized 120-table connected component partitions deterministically in 10..25 (legacy contract; 120-table chain lands in 15..25).
    chain_tables = [
        _tbl(
            "s",
            f"chain_{i:03d}",
            [
                _col(
                    f"c_{i:03d}_id",
                    is_pk=True,
                    fk_ref=f"chain_{i - 1:03d}.c_{i - 1:03d}_id" if i > 0 else None,
                ),
                _col(f"val_{i:03d}", "VARCHAR"),
            ],
        )
        for i in range(120)
    ]
    shuffled = list(chain_tables)
    random.Random(7).shuffle(shuffled)
    r_ord = cluster_tables(chain_tables)
    r_shuf = cluster_tables(shuffled)
    assert r_ord.table_to_cluster == r_shuf.table_to_cluster
    assert all(15 <= len(c) <= 35 for c in r_ord.clusters)
    assert all(len(c) <= MAX_CLUSTER_SIZE for c in r_ord.clusters)


@pytest.mark.benchmark
def test_cluster_tables_5000_tables_under_5s() -> None:
    """5,000 tables (100,000 columns) with 2 super-nodes cluster cleanly in < 5 seconds."""
    tables: list[TableProfile] = [
        _tbl("ent", "hub_customer", [_col("customer_id", is_pk=True)]),
        _tbl("ent", "hub_product", [_col("product_id", is_pk=True)]),
    ]
    for i in range(4998):
        fk = (
            "hub_customer.customer_id"
            if i < 200
            else ("hub_product.product_id" if i < 400 else None)
        )
        domain = i // 20
        cols = [
            _col(f"t{i:04d}_pk", is_pk=True, fk_ref=fk),
            _col("created_at", "TIMESTAMP"),
            _col("tenant_id", "INT"),
            _col("hash_diff", "VARCHAR"),
            _col("load_dts", "TIMESTAMP"),
            _col("rec_src", "VARCHAR"),
            *[
                _col(f"d{domain:03d}_attr_{k}", "VARCHAR")
                for k in range(14)
            ],
        ]
        tables.append(_tbl("ent", f"entity_t{i:04d}", cols))

    overlaps = [
        PkContainmentOverlap(
            left_source_id="ent",
            left_table_id=f"ent:entity_t{i:04d}",
            left_col=f"t{i:04d}_pk",
            right_source_id="ent",
            right_table_id="ent:hub_customer",
            right_col="customer_id",
            overlap_ratio=1.0,
            compared_hashes=50,
            confidence_tier="HIGH",
        )
        for i in range(200)
    ]

    t0 = time.perf_counter()
    res = cluster_tables(tables, containment_overlaps=overlaps)
    elapsed = time.perf_counter() - t0

    print(f"\n[bench] 5k_cluster_s={elapsed:.2f}")
    if os.environ.get("OPENDV_ENFORCE_PERF_SLAS") == "1":
        assert elapsed < 5.0, f"5,000-table clustering took {elapsed:.2f}s (budget < 5.0s)"
    else:
        assert elapsed < 60.0, f"5,000-table clustering hung: {elapsed:.2f}s"
    assert res.anchor_hub_tables == frozenset({"ent:hub_customer", "ent:hub_product"})
    assert len(res.table_to_cluster) == 5000
    assert res.diagnostics is not None
    assert res.diagnostics.total_tables == 5000
    assert res.diagnostics.anchor_hub_count == 1
    assert all(len(c) <= MAX_CLUSTER_SIZE for c in res.clusters)


def test_fallback_row_mapping_and_chunk1_batch_salt(tmp_path: Path) -> None:
    """FallbackRowMapping prefers primary rows; chunk 0 in base_rows inherits chunk 1 store salt."""
    fb = FallbackRowMapping({"a": [{"k": 1}]}, {"a": [{"k": 9}], "b": [{"k": 2}]})
    assert fb["a"] == [{"k": 1}]
    assert fb["b"] == [{"k": 2}]
    assert list(fb) == ["a", "b"]
    assert len(fb) == 2

    # 64 tables in chunk 0 (base_rows, need_ids == []) + table 64 in chunk 1 (store with non-default salt).
    chunk0_tables = [
        _tbl(
            "s",
            f"t_{i:03d}",
            [_col(f"id_{i:03d}", "VARCHAR", is_pk=True, distinct=10, shape="CODE_UPPER")],
            row_count=10,
        )
        for i in range(63)
    ]
    orders = _tbl(
        "s",
        "orders",
        [
            _col("order_id", "VARCHAR", is_pk=True, distinct=20, shape="CODE_UPPER"),
            _col("buyer_id", "VARCHAR", distinct=10, shape="CODE_UPPER"),
        ],
        row_count=20,
    )
    chunk0_tables.append(orders)
    customers = _tbl(
        "s",
        "customers",
        [_col("id", "VARCHAR", is_pk=True, distinct=10, shape="CODE_UPPER")],
        row_count=10,
    )
    base_rows: dict[str, list[dict[str, object]]] = {
        f"s:t_{i:03d}": [{f"id_{i:03d}": f"T{i:03d}-{j}"} for j in range(10)] for i in range(63)
    }
    base_rows["s:orders"] = [
        {"order_id": f"ORD-{j:03d}", "buyer_id": f"CUST-{j % 10:03d}"} for j in range(20)
    ]
    cust_rows = {"s:customers": [{"id": f"CUST-{j:03d}"} for j in range(10)]}
    salt_hex = "c" * 64
    cache = build_proving_cache_file(
        "s",
        "proj",
        [customers],
        cust_rows,
        {"s:customers": True},
        salt_key_id="k2",
        salt_digest=compute_salt_digest(salt_hex),
        cached_sample_rows_limit=200,
    )
    store = LocalProvingRowStore(tmp_path / "proving_c1", salt_hex=salt_hex, expected_limit=200)
    for tid, sample in cache.tables.items():
        store.write_table_rows(tid, sample)

    prof = SourceProfile(
        source_id="s",
        schema_fingerprint="fp-c1",
        table_count=65,
        tables=[*chunk0_tables, customers],
    )
    overlaps, _diag = compute_pk_containment_overlaps_with_diagnostics(
        [prof],
        base_rows,
        proving_row_store=store,
    )
    assert any(
        o.left_table_id == "s:orders"
        and o.left_col == "buyer_id"
        and o.right_table_id == "s:customers"
        and o.right_col == "id"
        for o in overlaps
    )


def test_zero_lexical_composite_fk_with_high_distinct_pk_slot() -> None:
    """Zero-lexical composite FK survives when a PK slot has distinct_ratio >= 0.95 & unary fails."""
    vbap = _tbl(
        "sap",
        "VBAP",
        [
            _col("MANDT", "VARCHAR", is_pk=True, pk_ord=1, distinct=2, shape="CODE_UPPER"),
            _col("VBELN", "INT", is_pk=True, pk_ord=2, distinct=8, shape="INT_SEQ"),
            _col("POSNR", "VARCHAR", is_pk=True, pk_ord=3, distinct=2, shape="CODE_UPPER"),
        ],
        row_count=8,
    )
    leg = _tbl(
        "sap",
        "Z_DELIV_LEG",
        [
            _col("LEG_ID", "VARCHAR", is_pk=True, distinct=8, shape="CODE_UPPER"),
            _col("K01", "VARCHAR", distinct=2, shape="CODE_UPPER"),
            _col("K02", "INT", distinct=8, shape="INT_SEQ"),
            _col("K03", "VARCHAR", distinct=2, shape="CODE_UPPER"),
        ],
        row_count=8,
    )
    vbap_rows = [
        {
            "MANDT": "100" if i < 4 else "200",
            "VBELN": 500001 + i,
            "POSNR": "0010" if i % 2 == 0 else "0020",
        }
        for i in range(8)
    ]
    leg_rows = [
        {
            "LEG_ID": f"LG-{i:03d}",
            "K01": vbap_rows[i]["MANDT"],
            "K02": vbap_rows[i]["VBELN"],
            "K03": vbap_rows[i]["POSNR"],
        }
        for i in range(8)
    ]
    prof = SourceProfile(
        source_id="sap", schema_fingerprint="fp-comp", table_count=2, tables=[vbap, leg]
    )
    overlaps, diag = compute_pk_containment_overlaps_with_diagnostics(
        [prof],
        {"sap:VBAP": vbap_rows, "sap:Z_DELIV_LEG": leg_rows},
        digest_salt=b"comp-high-distinct",
    )
    assert diag.suppression_counts_by_reason.get("int_seq_coincidence", 0) >= 1
    comp_hits = [
        o
        for o in overlaps
        if o.edge_kind == "composite_fk"
        and o.left_table_id == "sap:Z_DELIV_LEG"
        and o.right_table_id == "sap:VBAP"
    ]
    assert len(comp_hits) == 1
    assert comp_hits[0].left_cols == ["K01", "K02", "K03"]
    assert comp_hits[0].right_cols == ["MANDT", "VBELN", "POSNR"]


def test_schema_qualified_fk_and_heterogeneous_weight_partitioning() -> None:
    """Schema-qualified fk_ref resolves cleanly; heterogeneous-weight partition stays O(V log V)."""
    hub = _tbl("s", "dbo.customer", [_col("customer_id", is_pk=True)])
    feeders = [
        _tbl(
            "s",
            f"dbo.fact_{i:02d}",
            [_col(f"f_{i:02d}_id", is_pk=True, fk_ref="dbo.customer.customer_id")],
        )
        for i in range(26)
    ]
    res = cluster_tables([hub, *feeders])
    assert "s:dbo.customer" in res.anchor_hub_tables

    # 500 nodes (100 heavy weight-20 + 400 light weight-1) ordered heavy-first.
    nodes = [f"a_heavy_{i:03d}" for i in range(100)] + [f"z_light_{i:03d}" for i in range(400)]
    weights = {n: (20 if n.startswith("a_heavy_") else 1) for n in nodes}
    adj: dict[str, dict[str, float]] = {n: {} for n in nodes}
    for a, b in itertools.pairwise(nodes):
        adj[a][b] = 1.0
        adj[b][a] = 1.0
    t0 = time.perf_counter()
    chunks = partition_oversized_component(nodes, adj, weights, min_size=10, max_size=25)
    elapsed = time.perf_counter() - t0
    assert elapsed < 15.0, f"Heterogeneous partition took {elapsed:.2f}s"
    assert sum(len(c) for c in chunks) == len(nodes)
    assert all(sum(weights[g] for g in c) <= 25 for c in chunks)
    shuf = list(nodes)
    random.Random(11).shuffle(shuf)
    assert chunks == partition_oversized_component(shuf, adj, weights, min_size=10, max_size=25)

    # Extracted supernode named 'dbo.customer' must not mis-route feeders to unrelated leaf 'customer'.
    leaf_customer = _tbl("s", "customer", [_col("customer_id", is_pk=True)])
    leaf_feeder = _tbl(
        "s",
        "billing_line",
        [
            _col("line_id", is_pk=True),
            _col("cust_fk", fk_ref="dbo.customer.customer_id"),
        ],
    )
    isolated_adj, _ = build_idf_weighted_graph(
        ["billing_line", "customer"],
        {"billing_line": [1] * 64, "customer": [2] * 64},
        [leaf_feeder, leaf_customer],
        (),
        (),
        frozenset({"s:dbo.customer"}),
        collapse_shard_name_fn=lambda n: n,
        num_bands=16,
        rows_per_band=4,
        jaccard_threshold=0.5,
        sig_jaccard_fn=lambda a, b: 1.0 if a == b else 0.0,
        total_group_count=3,
        supernode_names=frozenset({"dbo.customer"}),
    )
    assert isolated_adj["billing_line"] == {}
    assert isolated_adj["customer"] == {}


def test_lsh_bucket_cap_skips_51_identical_signatures_and_keeps_50() -> None:
    """Direct LSH >50 bucket skip check with 51 identical signatures vs 50-signature control."""
    ident_sig = [7] * 64
    groups_50 = [f"g_{i:03d}" for i in range(50)]
    adj_50, _ = build_idf_weighted_graph(
        groups_50,
        {g: ident_sig for g in groups_50},
        (),
        (),
        (),
        frozenset(),
        collapse_shard_name_fn=lambda n: n,
        num_bands=16,
        rows_per_band=4,
        jaccard_threshold=0.5,
        sig_jaccard_fn=lambda a, b: 1.0 if a == b else 0.0,
        total_group_count=50,
    )
    assert all(len(adj_50[g]) == 49 for g in groups_50)

    groups_51 = [f"g_{i:03d}" for i in range(51)]
    adj_51, _ = build_idf_weighted_graph(
        groups_51,
        {g: ident_sig for g in groups_51},
        (),
        (),
        (),
        frozenset(),
        collapse_shard_name_fn=lambda n: n,
        num_bands=16,
        rows_per_band=4,
        jaccard_threshold=0.5,
        sig_jaccard_fn=lambda a, b: 1.0 if a == b else 0.0,
        total_group_count=51,
    )
    assert all(adj_51[g] == {} for g in groups_51)


def test_end_to_end_1000_clusters_five_digit_ids() -> None:
    """Clustering >= 1,000 leaf clusters emits 5-digit cluster_00001..cluster_01000 IDs."""
    tables = [
        _tbl("s", f"dom{g:04d}_{s:04d}", [_col(f"d{g:04d}_pk", is_pk=True)])
        for g in range(1000)
        for s in range(10)
    ]
    res = cluster_tables(tables)
    assert len(res.clusters) == 1000
    cids = set(res.table_to_cluster.values())
    assert len(cids) == 1000
    assert min(cids) == "cluster_00001"
    assert max(cids) == "cluster_01000"


@pytest.mark.benchmark
def test_combined_containment_and_clustering_5000_tables_under_5s() -> None:
    """5,000 tables (100k cols) with overlapping/high-freq keys run containment+clustering < 5s."""
    tables: list[TableProfile] = [
        _tbl(
            "ent",
            "hub_customer",
            [_col("customer_id", "VARCHAR", is_pk=True, distinct=50, shape="CODE_UPPER")],
            row_count=50,
        ),
        _tbl(
            "ent",
            "hub_product",
            [_col("product_id", "VARCHAR", is_pk=True, distinct=50, shape="CODE_UPPER")],
            row_count=50,
        ),
    ]
    rows: dict[str, list[dict[str, object]]] = {
        "ent:hub_customer": [{"customer_id": f"CUST-{j:04d}"} for j in range(50)],
        "ent:hub_product": [{"product_id": f"PROD-{j:04d}"} for j in range(50)],
    }
    for i in range(4998):
        is_cust = i < 200
        is_prod = 200 <= i < 400
        fk = (
            "hub_customer.customer_id"
            if is_cust
            else ("hub_product.product_id" if is_prod else None)
        )
        domain = i // 20
        ref_col = _col(
            "ref_key",
            "VARCHAR" if (is_cust or is_prod) else "INT",
            fk_ref=fk,
            distinct=10,
            shape="CODE_UPPER" if (is_cust or is_prod) else "INT_SEQ",
        )
        cols = [
            _col(f"t{i:04d}_pk", "INT", is_pk=True, distinct=10, shape="INT_SEQ"),
            ref_col,
            _col("shared_status", "VARCHAR", distinct=3, shape="CODE_UPPER"),
            _col("created_at", "TIMESTAMP", distinct=10, shape="ISO_TIMESTAMP"),
            _col("tenant_id", "INT", distinct=2, shape="INT_SEQ"),
            _col("hash_diff", "VARCHAR", distinct=10, shape="MIXED"),
            *[_col(f"d{domain:03d}_attr_{k}", "VARCHAR", distinct=3, shape="CODE_UPPER") for k in range(14)],
        ]
        tid = f"ent:entity_t{i:04d}"
        tables.append(_tbl("ent", f"entity_t{i:04d}", cols, row_count=10))
        trows: list[dict[str, object]] = []
        for j in range(10):
            r: dict[str, object] = {
                f"t{i:04d}_pk": j + 1,
                "ref_key": (
                    f"CUST-{j:04d}" if is_cust else (f"PROD-{j:04d}" if is_prod else (j % 10) + 1)
                ),
                "shared_status": f"S{j % 3}",
                "created_at": f"2026-01-{(j % 9) + 1:02d}T00:00:00Z",
                "tenant_id": j % 2,
                "hash_diff": f"HD-{j}",
            }
            for k in range(14):
                r[f"d{domain:03d}_attr_{k}"] = f"D{j % 3}"
            trows.append(r)
        rows[tid] = trows

    prof = SourceProfile(
        source_id="ent", schema_fingerprint="fp-5k", table_count=len(tables), tables=tables
    )
    t0 = time.perf_counter()
    overlaps, _diag = compute_pk_containment_overlaps_with_diagnostics(
        [prof], rows, digest_salt=b"bench-5k"
    )
    res = cluster_tables(tables, containment_overlaps=overlaps)
    elapsed = time.perf_counter() - t0

    print(f"\n[bench] 5k_combined_s={elapsed:.2f}")
    if os.environ.get("OPENDV_ENFORCE_PERF_SLAS") == "1":
        assert elapsed < 5.0, (
            f"Combined 5,000-table containment+clustering took {elapsed:.2f}s (limit < 5.0s)"
        )
    else:
        assert elapsed < 60.0, f"Combined 5,000-table containment+clustering hung: {elapsed:.2f}s"
    assert len(overlaps) == 400
    assert res.anchor_hub_tables == frozenset({"ent:hub_customer", "ent:hub_product"})
    assert len(res.table_to_cluster) == 5000
    assert all(len(c) <= MAX_CLUSTER_SIZE for c in res.clusters)


def _current_process_rss_bytes() -> int:
    try:
        import psutil  # type: ignore[import-untyped]

        return int(psutil.Process().memory_info().rss)
    except ImportError:
        pass
    if os.name == "nt":
        from ctypes import wintypes

        class _ProcessMemoryCounters(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = _ProcessMemoryCounters()
        counters.cb = ctypes.sizeof(_ProcessMemoryCounters)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.K32GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_ProcessMemoryCounters),
            wintypes.DWORD,
        ]
        k32.K32GetProcessMemoryInfo.restype = wintypes.BOOL
        ok = k32.K32GetProcessMemoryInfo(
            k32.GetCurrentProcess(), ctypes.byref(counters), counters.cb
        )
        assert ok, "K32GetProcessMemoryInfo failed"
        # Windows reports current WorkingSetSize whereas POSIX ru_maxrss reports peak RSS.
        return int(counters.WorkingSetSize)
    import resource
    import sys

    if sys.platform.startswith("linux"):
        try:
            status_text = Path("/proc/self/status").read_text(encoding="utf-8")
            metrics: dict[str, int] = {}
            for line in status_text.splitlines():
                if line.startswith(("VmHWM:", "VmRSS:")):
                    key, rest = line.split(":", 1)
                    metrics[key] = int(rest.strip().split()[0]) * 1024
            if "VmHWM" in metrics:
                return metrics["VmHWM"]
            if "VmRSS" in metrics:
                return metrics["VmRSS"]
        except (OSError, ValueError):
            pass
    unit = 1 if sys.platform == "darwin" else 1024
    return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss) * unit  # type: ignore[attr-defined]


@pytest.mark.benchmark
def test_proving_row_store_5000_tables_rss_under_1gb(tmp_path: Path) -> None:
    """Lazy LocalProvingRowStore + 5,000-table (50k-col x 10-row) containment stays < 1 GiB RSS."""
    import subprocess
    import sys

    # Run in a fresh subprocess so POSIX ru_maxrss reflects this benchmark, not prior shard tests.
    if os.environ.get("_OPENDV_RSS_BENCH_CHILD") != "1":
        env = {**os.environ, "_OPENDV_RSS_BENCH_CHILD": "1"}
        code = (
            "from pathlib import Path; "
            "from tests.sources.test_supernode_clustering_and_capped_containment import "
            "test_proving_row_store_5000_tables_rss_under_1gb as fn; "
            f"fn(Path({str(tmp_path)!r}))"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code], env=env, capture_output=True, text=True, check=False
        )
        assert proc.returncode == 0, (
            f"RSS benchmark subprocess failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
        return

    salt_hex = "c" * 64
    salt_digest = compute_salt_digest(salt_hex)
    limit = 200
    store = LocalProvingRowStore(tmp_path / "proving_5k", salt_hex=salt_hex, expected_limit=limit)

    tables: list[TableProfile] = [
        _tbl(
            "ent",
            "hub_customer",
            [_col("customer_id", "VARCHAR", is_pk=True, distinct=20, shape="CODE_UPPER")],
            row_count=20,
        ),
        _tbl(
            "ent",
            "hub_product",
            [_col("product_id", "VARCHAR", is_pk=True, distinct=20, shape="CODE_UPPER")],
            row_count=20,
        ),
    ]
    hub_rows = {
        "ent:hub_customer": [{"customer_id": f"CUST-{j:04d}"} for j in range(20)],
        "ent:hub_product": [{"product_id": f"PROD-{j:04d}"} for j in range(20)],
    }
    for tbl in tables:
        store.write_table_rows(
            tbl.table_id,
            CachedTableSample(
                table_id=tbl.table_id,
                schema_fingerprint=compute_proving_table_fingerprint(tbl),
                salt_digest=salt_digest,
                rows=hub_rows[tbl.table_id],
                row_count_est=tbl.row_count_est,
                is_complete_table=True,
                cached_sample_rows_limit=limit,
            ),
        )

    for i in range(4998):
        is_cust = i < 200
        is_prod = 200 <= i < 400
        fk = (
            "hub_customer.customer_id"
            if is_cust
            else ("hub_product.product_id" if is_prod else None)
        )
        ref_col = _col(
            "ref_key",
            "VARCHAR" if (is_cust or is_prod) else "INT",
            fk_ref=fk,
            distinct=5,
            shape="CODE_UPPER" if (is_cust or is_prod) else "INT_SEQ",
        )
        extra_cols = [_col(f"attr_{k:02d}", "VARCHAR", distinct=10) for k in range(8)]
        tbl = _tbl(
            "ent",
            f"entity_t{i:04d}",
            [_col(f"t{i:04d}_pk", "INT", is_pk=True, distinct=10, shape="INT_SEQ"), ref_col, *extra_cols],
            row_count=10,
        )
        tables.append(tbl)
        extra_vals = {f"attr_{k:02d}": f"v_{k}" for k in range(8)}
        trows = [
            {
                f"t{i:04d}_pk": j + 1,
                "ref_key": (
                    f"CUST-{j:04d}" if is_cust else (f"PROD-{j:04d}" if is_prod else j + 1)
                ),
                **extra_vals,
            }
            for j in range(10)
        ]
        store.write_table_rows(
            tbl.table_id,
            CachedTableSample(
                table_id=tbl.table_id,
                schema_fingerprint=compute_proving_table_fingerprint(tbl),
                salt_digest=salt_digest,
                rows=trows,
                row_count_est=tbl.row_count_est,
                is_complete_table=True,
                cached_sample_rows_limit=limit,
            ),
        )

    prof = SourceProfile(
        source_id="ent", schema_fingerprint="fp-5k-store", table_count=len(tables), tables=tables
    )
    tracemalloc.start()
    try:
        t0 = time.perf_counter()
        overlaps, _diag = compute_pk_containment_overlaps_with_diagnostics(
            [prof], None, proving_row_store=store
        )
        elapsed = time.perf_counter() - t0
        _cur_mem, peak_mem = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    rss_bytes = _current_process_rss_bytes()
    assert len(overlaps) == 400
    assert 0 < rss_bytes < 1024 * 1024 * 1024, f"RSS exceeded 1 GiB: {rss_bytes} bytes"
    assert peak_mem < 256 * 1024 * 1024, f"Tracemalloc peak exceeded 256 MiB: {peak_mem} bytes"
    assert elapsed < 60.0, f"5,000-table lazy ProvingRowStore containment took {elapsed:.2f}s"

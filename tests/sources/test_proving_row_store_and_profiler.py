"""Behavioral tests for ProvingRowStorePort, metadata-first profiler, and glob filtering."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from pydantic import ValidationError

from opendv.models import (
    PartitioningDiagnostics,
    ProvingRowStorePort,
    TableCluster,
    TableClusterResult,
)
from opendv.models.pii_tokenizer import PII_TOKEN_RE, compute_salt_digest
from opendv.sources import (
    LocalProvingRowStore,
    profile_source,
    profile_source_with_metadata,
    proving_table_sample_relpath,
)
from opendv.sources._profiler_batch import MAX_PROFILER_WORKERS


def _build_multi_table_sqlite(db_path: Path, *, table_count: int = 12) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "CREATE TABLE DIM_CUSTOMER ("
            "cust_id INTEGER PRIMARY KEY, email TEXT NOT NULL, tier TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO DIM_CUSTOMER VALUES "
            "(1, 'alice@example.com', 'GOLD'), "
            "(2, 'bob@example.com', 'SILVER')"
        )
        conn.execute(
            "CREATE TABLE dim_tmp_stage (cust_id INTEGER, note TEXT)"
        )
        conn.execute("INSERT INTO dim_tmp_stage VALUES (1, 'tmp')")
        conn.execute(
            "CREATE TABLE FACT_ORDERS ("
            "order_id INTEGER PRIMARY KEY, cust_id INTEGER NOT NULL, amount REAL)"
        )
        conn.execute(
            "INSERT INTO FACT_ORDERS VALUES (10, 1, 99.5), (11, 2, 42.0)"
        )
        conn.execute(
            "CREATE TABLE fact_audit (audit_id INTEGER PRIMARY KEY, msg TEXT)"
        )
        conn.execute("INSERT INTO fact_audit VALUES (1, 'ok')")
        for idx in range(table_count):
            tname = f"ext_batch_{idx:03d}"
            conn.execute(f"CREATE TABLE {tname} (id INTEGER PRIMARY KEY, code TEXT)")
            conn.execute(f"INSERT INTO {tname} VALUES ({idx + 1}, 'C{idx}')")
        conn.commit()
    finally:
        conn.close()


def test_models_partitioning_diagnostics_and_anchor_hub_defaults() -> None:
    """Layer-1 PartitioningDiagnostics, TableCluster.is_anchor_hub, & TableClusterResult fields."""
    diag = PartitioningDiagnostics(
        total_tables=100,
        extracted_supernode_tables=["src:hub_cust"],
        anchor_hub_count=1,
        leaf_cluster_count=4,
        dropped_dense_columns=12,
        idf_edges_used=45,
    )
    assert diag.total_tables == 100
    assert diag.extracted_supernode_tables == ["src:hub_cust"]
    with pytest.raises(ValidationError):
        PartitioningDiagnostics(total_tables=1, unexpected_field=True)  # type: ignore[call-arg]

    tc_default = TableCluster(cluster_id="cluster_001", table_ids=["t1"])
    assert tc_default.is_anchor_hub is False
    tc_anchor = TableCluster(cluster_id="cluster_002", table_ids=["hub"], is_anchor_hub=True)
    assert tc_anchor.is_anchor_hub is True

    res = TableClusterResult(clusters=[["t1"]], table_to_cluster={"t1": "cluster_001"}, shard_groups={})
    assert res.anchor_hub_tables == frozenset()
    assert res.anchor_hub_clusters == frozenset()


def test_select_exclude_glob_precedence_at_catalog_fetch(tmp_path: Path) -> None:
    """Case-insensitive fnmatch select/exclude globs where exclude_patterns overrides select."""
    db_path = tmp_path / "catalog.sqlite"
    _build_multi_table_sqlite(db_path, table_count=4)

    prof = profile_source(
        "src_glob",
        "sqlite",
        str(db_path),
        selected_tables=["fact_audit"],
        select_patterns=["DIM_*", "fact_*"],
        exclude_patterns=["*TMP*", "FACT_AUDIT"],
    )
    names = {t.table_name for t in prof.tables}
    assert names == {"DIM_CUSTOMER", "FACT_ORDERS"}


def test_proving_row_store_lazy_roundtrip_pii_and_resumable_checkpoints(
    tmp_path: Path,
) -> None:
    """ProvingRowStorePort lazy write/iter/load with HMAC PII, containment, and checkpoints."""
    assert MAX_PROFILER_WORKERS == 8
    db_path = tmp_path / "multi.sqlite"
    _build_multi_table_sqlite(db_path, table_count=16)  # 20 tables total

    store_dir = tmp_path / "proving_samples"
    ckpt_dir = tmp_path / "checkpoints"
    salt_hex = "a" * 64
    row_store = LocalProvingRowStore(store_dir, salt_hex=salt_hex, expected_limit=50)
    assert isinstance(row_store, ProvingRowStorePort)

    res = profile_source_with_metadata(
        "src_res",
        "sqlite",
        str(db_path),
        proving_sample_rows=50,
        real_row_proving=True,
        pii_salt=salt_hex,
        proving_row_store=row_store,
        checkpoint_dir=ckpt_dir,
    )
    # Rows were streamed lazily into ProvingRowStorePort rather than retained in RAM
    assert res.rows_by_table == {}
    assert res.profile.table_count == 20
    # FK->PK containment between FACT_ORDERS.cust_id and DIM_CUSTOMER.cust_id still discovered lazily
    assert any(
        ov.left_table_id == "src_res:FACT_ORDERS"
        and ov.right_table_id == "src_res:DIM_CUSTOMER"
        for ov in res.profile.pk_containment_overlaps
    )

    cust_tid = "src_res:DIM_CUSTOMER"
    iterated_rows = list(row_store.iter_table_rows(cust_tid))
    assert len(iterated_rows) == 2
    for row in iterated_rows:
        assert "alice@example.com" not in str(row)
        assert PII_TOKEN_RE.fullmatch(str(row["email"]))

    loaded_rows, loaded_flags, loaded_salt = row_store.load_tables_for_batch(
        [cust_tid, "src_res:FACT_ORDERS"]
    )
    assert loaded_salt == salt_hex
    assert loaded_flags == {cust_tid: True, "src_res:FACT_ORDERS": True}
    assert len(loaded_rows[cust_tid]) == 2
    assert len(loaded_rows["src_res:FACT_ORDERS"]) == 2

    # Verify per-table checkpoints exist and can resume after partial loss
    safe_src, cust_fname = proving_table_sample_relpath(cust_tid)
    cust_ckpt = ckpt_dir / safe_src / cust_fname
    assert cust_ckpt.is_file()
    cust_mtime_before = cust_ckpt.stat().st_mtime_ns

    # Remove checkpoints & cached sample for 3 tables to simulate partial interruption
    dropped_tids = ["src_res:ext_batch_000", "src_res:ext_batch_001", "src_res:ext_batch_002"]
    for dtid in dropped_tids:
        s_slug, fname = proving_table_sample_relpath(dtid)
        (ckpt_dir / s_slug / fname).unlink()
        (store_dir / "tables" / s_slug / fname).unlink()

    res_resume = profile_source_with_metadata(
        "src_res",
        "sqlite",
        str(db_path),
        proving_sample_rows=50,
        real_row_proving=True,
        pii_salt=salt_hex,
        proving_row_store=row_store,
        checkpoint_dir=ckpt_dir,
    )
    assert res_resume.profile.table_count == 20
    # Unchanged checkpointed table was skipped (file mtime untouched)
    assert cust_ckpt.stat().st_mtime_ns == cust_mtime_before
    # Dropped tables were restored on resume
    reloaded_rows, reloaded_flags, _ = row_store.load_tables_for_batch(dropped_tids)
    assert set(reloaded_rows) == set(dropped_tids)
    assert all(reloaded_flags[t] is True for t in dropped_tids)

    # Modifying the SQLite file invalidates checkpoints automatically
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("INSERT INTO DIM_CUSTOMER VALUES (3, 'carol@example.com', 'BRONZE')")
        conn.commit()
    finally:
        conn.close()

    res_after_edit = profile_source_with_metadata(
        "src_res",
        "sqlite",
        str(db_path),
        proving_sample_rows=50,
        real_row_proving=True,
        pii_salt=salt_hex,
        proving_row_store=row_store,
        checkpoint_dir=ckpt_dir,
    )
    cust_after = next(t for t in res_after_edit.profile.tables if t.table_id == cust_tid)
    assert cust_after.row_count_est == 3
    assert len(list(row_store.iter_table_rows(cust_tid))) == 3
    assert compute_salt_digest(salt_hex)

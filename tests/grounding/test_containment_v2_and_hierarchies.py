"""Containment v2, local target_key_digests, self-hierarchies, composite FKs, and grounding_adapter tests."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from opendv.models.grounding_ext import CatalogDescriptionBundle, RawDescriptionEntry
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.wire_dtos_vault import ProfileBundle
from opendv.sources.containment import (
    canonicalize_key_value,
    compute_pk_containment_overlaps,
    compute_pk_containment_overlaps_with_diagnostics,
)
from opendv.sources.grounding_adapter import (
    profile_bundle_to_grounding_request,
    source_profiles_to_grounding_request,
)
from opendv.sources.profiler import profile_source, profile_source_with_metadata


def test_local_target_key_digests_nullable_fk_small_lookup_and_10k_cap(tmp_path: Path) -> None:
    """Post-TableProfile target_key_digests, 85%-NULL real FK, small lookup, & >10k cap diagnostics."""
    # 1. SQLite with >200 rows so is_complete_table=False, 85%-NULL real FK, small lookup, & >10k cap
    db_path = tmp_path / "containment.sqlite"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("CREATE TABLE employees (emp_id INT PRIMARY KEY, emp_name TEXT)")
        conn.executemany("INSERT INTO employees VALUES (?, ?)", [(i, f"Emp {i}") for i in range(1, 301)])

        conn.execute("CREATE TABLE shippers (shipper_id INT PRIMARY KEY, company TEXT)")
        conn.executemany("INSERT INTO shippers VALUES (?, ?)", [(1, "Fast"), (2, "Air"), (3, "Sea")])

        conn.execute(
            "CREATE TABLE orders (order_id INT PRIMARY KEY, sales_rep_id INT, ship_via INT, "
            "seq_num INT, priority_level INT)"
        )
        order_rows = []
        for i in range(1, 221):
            rep = (i % 10) + 250 if i % 7 == 0 else None  # ~85% NULL, targets tail IDs 250..259 beyond 200-row sample!
            ship = (i % 3) + 1
            order_rows.append((i, rep, ship, i, (i % 5) + 1))
        conn.executemany("INSERT INTO orders VALUES (?, ?, ?, ?, ?)", order_rows)
        conn.commit()
    finally:
        conn.close()

    res = profile_source_with_metadata(
        "erp",
        "sqlite",
        str(db_path),
        proving_sample_rows=200,
        pii_salt="containment-salt-v2",
    )
    plain = profile_source("erp", "sqlite", str(db_path))
    assert res.profile.schema_fingerprint == plain.schema_fingerprint

    # Incomplete employees table got local target_key_digests; complete shippers did not
    assert "erp:employees" in res.table_target_key_digests
    assert "emp_id" in res.table_target_key_digests["erp:employees"]
    assert "erp:shippers" not in res.table_target_key_digests

    ov_pairs = {
        (o.left_table_id, o.left_col, o.right_table_id, o.right_col): o
        for o in res.profile.pk_containment_overlaps
    }
    # 85%-NULL sales_rep_id hits tail emp_ids via target_key_digests with overlap_ratio == 1.0
    assert ("erp:orders", "sales_rep_id", "erp:employees", "emp_id") in ov_pairs
    assert ov_pairs[("erp:orders", "sales_rep_id", "erp:employees", "emp_id")].overlap_ratio == 1.0
    # Small lookup shippers (<=25 rows) matched via ship_via
    assert ("erp:orders", "ship_via", "erp:shippers", "shipper_id") in ov_pairs
    # Integer coincidence traps (seq_num, priority_level) isolated strictly to ContainmentDiagnostics
    assert ("erp:orders", "seq_num", "erp:employees", "emp_id") not in ov_pairs
    assert ("erp:orders", "priority_level", "erp:employees", "emp_id") not in ov_pairs
    assert res.containment_diagnostics is not None
    assert res.containment_diagnostics.suppression_counts_by_reason.get("int_seq_coincidence", 0) >= 1

    # 2. >10k lookup table capping increments target_digests_tables_capped & sampled_mismatch
    cap_db = tmp_path / "capped.sqlite"
    cc = sqlite3.connect(str(cap_db))
    try:
        cc.execute("CREATE TABLE d_icd_diagnoses (icd_code TEXT PRIMARY KEY, descr TEXT)")
        cc.executemany(
            "INSERT INTO d_icd_diagnoses VALUES (?, ?)",
            [(f"ICD_{i:05d}", "Diagnosis") for i in range(10_050)],
        )
        cc.execute("CREATE TABLE visits (visit_id INT PRIMARY KEY, icd_code TEXT)")
        cc.executemany(
            "INSERT INTO visits VALUES (?, ?)",
            [(i, f"ICD_{10_010 + (i % 10):05d}") for i in range(1, 20)],
        )
        cc.commit()
    finally:
        cc.close()

    cap_res = profile_source_with_metadata(
        "ehr", "sqlite", str(cap_db), proving_sample_rows=200, pii_salt="cap-salt"
    )
    assert cap_res.containment_diagnostics is not None
    assert cap_res.containment_diagnostics.target_digests_tables_capped >= 1
    assert any("visits.icd_code" in p for p in cap_res.containment_diagnostics.sampled_mismatch_pairs)


def test_self_hierarchy_vs_identity_alias_and_composite_fk_arities(tmp_path: Path) -> None:
    """Self-table hierarchies (6-manager & 9-row), identity_alias_copy suppression, & composite FKs (arity 2..3)."""
    # 1. Single-table SQLite with 9-row Employees.ReportsTo -> triggers containment at >= 1 table!
    nw_emp = tmp_path / "employees_only.sqlite"
    ec = sqlite3.connect(str(nw_emp))
    try:
        ec.execute("CREATE TABLE Employees (EmployeeID INT PRIMARY KEY, ReportsTo INT, AliasID INT)")
        rows = [(i, (1 if i <= 5 else 2) if i > 1 else None, i) for i in range(1, 10)]
        ec.executemany("INSERT INTO Employees VALUES (?, ?, ?)", rows)
        ec.commit()
    finally:
        ec.close()

    emp_res = profile_source_with_metadata("nw", "sqlite", str(nw_emp))
    assert len(emp_res.profile.tables) == 1
    self_ovs = {
        o.left_col: o for o in emp_res.profile.pk_containment_overlaps if o.edge_kind == "self_table_hierarchy"
    }
    assert "ReportsTo" in self_ovs
    assert "AliasID" not in self_ovs
    assert emp_res.containment_diagnostics is not None
    assert emp_res.containment_diagnostics.suppression_counts_by_reason.get("identity_alias_copy", 0) >= 1

    # 2. Composite FK (arity 2 and 3) without declared FK constraints
    comp_db = tmp_path / "composite_nofk.sqlite"
    cc = sqlite3.connect(str(comp_db))
    try:
        cc.execute("CREATE TABLE customers (tenant_id INT, customer_id INT, name TEXT, PRIMARY KEY (tenant_id, customer_id))")
        cc.execute("CREATE TABLE inventory (w_id INT, i_id INT, d_id INT, qty INT, PRIMARY KEY (w_id, i_id, d_id))")
        cc.execute("CREATE TABLE orders (order_id INT PRIMARY KEY, cust_tenant_id INT, cust_id INT, w_id INT, i_id INT, d_id INT)")
        cc.executemany("INSERT INTO customers VALUES (?, ?, ?)", [(1, i, f"C{i}") for i in range(1, 12)])
        cc.executemany("INSERT INTO inventory VALUES (?, ?, ?, ?)", [(1, i, 2026, 5) for i in range(1, 12)])
        cc.executemany(
            "INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?)",
            [(i, 1, (i % 10) + 1, 1, (i % 10) + 1, 2026) for i in range(1, 20)],
        )
        cc.commit()
    finally:
        cc.close()

    comp_res = profile_source_with_metadata("erp", "sqlite", str(comp_db))
    comp_ovs = [o for o in comp_res.profile.pk_containment_overlaps if o.edge_kind == "composite_fk"]
    assert any(
        o.right_table_id == "erp:customers"
        and o.left_cols == ["cust_tenant_id", "cust_id"]
        and o.right_cols == ["tenant_id", "customer_id"]
        for o in comp_ovs
    )
    assert any(
        o.right_table_id == "erp:inventory"
        and o.left_cols == ["w_id", "i_id", "d_id"]
        and o.right_cols == ["w_id", "i_id", "d_id"]
        for o in comp_ovs
    )


def test_numeric_normalization_sentinels_pii_asymmetry_and_int_seq_traps() -> None:
    """Float-only integral normalization, CanonicalSentinels, pii_asymmetry, & int_seq_coincidence."""
    assert canonicalize_key_value("101.0", sql_type="DOUBLE", format_shape="DECIMAL", is_pk=False) == "101"
    assert canonicalize_key_value("0101", sql_type="VARCHAR", format_shape="INT_SEQ", is_pk=False) == "0101"
    for sentinel in ("UNKNOWN", "-1", "0", "N/A"):
        assert canonicalize_key_value(sentinel, sql_type="VARCHAR", format_shape="MIXED", is_pk=False) is None
    assert canonicalize_key_value("0.0", sql_type="DOUBLE", format_shape="DECIMAL", is_pk=False) is None

    prof = SourceProfile(
        source_id="s",
        schema_fingerprint="fp",
        table_count=3,
        tables=[
            TableProfile(
                table_id="s:users",
                table_name="users",
                row_count_est=10,
                columns=[
                    ColumnProfile(col_name="id", sql_type="INTEGER", nullable=False, is_pk=True, null_ratio=0.0, distinct_count_est=10, format_shape="INT_SEQ", surrogate_score=1.0),
                    ColumnProfile(col_name="email", sql_type="VARCHAR", nullable=False, is_pk=False, null_ratio=0.0, distinct_count_est=10, pii_tags=["EMAIL"]),
                ],
            ),
            TableProfile(
                table_id="s:codes",
                table_name="codes",
                row_count_est=10,
                columns=[
                    ColumnProfile(col_name="code_int", sql_type="INTEGER", nullable=False, is_pk=True, null_ratio=0.0, distinct_count_est=10),
                ],
            ),
            TableProfile(
                table_id="s:events",
                table_name="events",
                row_count_est=10,
                columns=[
                    ColumnProfile(col_name="event_id", sql_type="INTEGER", nullable=False, is_pk=True, null_ratio=0.0, distinct_count_est=10),
                    ColumnProfile(col_name="priority_level", sql_type="INTEGER", nullable=False, is_pk=False, null_ratio=0.0, distinct_count_est=5, format_shape="INT_SEQ"),
                    ColumnProfile(col_name="ref_float", sql_type="DOUBLE", nullable=False, is_pk=False, null_ratio=0.0, distinct_count_est=6, format_shape="DECIMAL"),
                    ColumnProfile(col_name="contact_ref", sql_type="VARCHAR", nullable=False, is_pk=False, null_ratio=0.0, distinct_count_est=6),
                ],
            ),
        ],
    )
    rows = {
        "s:users": [{"id": i, "email": f"u{i}@example.com"} for i in range(1, 11)],
        "s:codes": [{"code_int": 100 + i} for i in range(1, 11)],
        "s:events": [
            {
                "event_id": i,
                "priority_level": (i % 5) + 1,
                "ref_float": float(100 + (i % 6) + 1),
                "contact_ref": f"u{i}@example.com" if i <= 6 else "UNKNOWN",
            }
            for i in range(1, 11)
        ],
    }
    ovs, diag = compute_pk_containment_overlaps_with_diagnostics([prof], rows)
    pairs = {(o.left_table_id, o.left_col, o.right_table_id, o.right_col) for o in ovs}
    # DOUBLE ref_float (101.0) matches INTEGER code_int (101)
    assert ("s:events", "ref_float", "s:codes", "code_int") in pairs
    # priority_level (1..5) -> users.id (<=50) suppressed as int_seq_coincidence
    assert ("s:events", "priority_level", "s:users", "id") not in pairs
    assert diag.suppression_counts_by_reason.get("int_seq_coincidence", 0) >= 1
    # pii_asymmetry isolated to ContainmentDiagnostics
    assert ("s:events", "contact_ref", "s:users", "email") not in pairs
    assert "s:events.contact_ref->s:users.email" in diag.pii_asymmetry_pairs
    # Pure wrapper matches
    assert compute_pk_containment_overlaps([prof], rows) == ovs


def test_grounding_adapter_caps_descriptions_and_top3_containment_hints() -> None:
    """grounding_adapter lifts defaults to 1000/20000, injects descriptions & top-3 TableEvidence hints."""
    prof = SourceProfile(
        source_id="erp",
        schema_fingerprint="fp",
        table_count=1,
        tables=[
            TableProfile(
                table_id="erp:orders",
                table_name="orders",
                row_count_est=10,
                columns=[ColumnProfile(col_name="order_id", sql_type="INT", nullable=False, is_pk=True, null_ratio=0.0, distinct_count_est=10)],
            )
        ],
        pk_containment_overlaps=[
            # 4 overlaps + 1 LOW_SUPPRESSED -> TableEvidence gets top 3 non-suppressed only
            {
                "left_source_id": "erp",
                "left_table_id": "erp:orders",
                "left_col": f"c{i}",
                "right_source_id": "erp",
                "right_table_id": f"erp:t{i}",
                "right_col": "id",
                "overlap_ratio": ratio,
                "compared_hashes": 10,
                "confidence_tier": tier,
            }
            for i, (ratio, tier) in enumerate(
                [(0.72, "MEDIUM"), (0.98, "HIGH"), (0.85, "MEDIUM"), (0.91, "HIGH"), (0.99, "LOW_SUPPRESSED")]
            )
        ],  # type: ignore[list-item]
    )
    bundle_meta = CatalogDescriptionBundle(
        bundle_sha256="a" * 64,
        entries=[
            RawDescriptionEntry(
                source_id="erp",
                table_id="erp:orders",
                column_name=None,
                raw_text="Catalog orders table",
                origin="catalog_comment",
                origin_locator="catalog:orders",
            ),
            RawDescriptionEntry(
                source_id="erp",
                table_id="erp:orders",
                column_name="order_id",
                raw_text="Sidecar order id",
                origin="sidecar_csv",
                origin_locator="dict.csv:row=1",
            ),
        ],
    )
    req = source_profiles_to_grounding_request([prof], catalog_metadata={"erp": bundle_meta})
    assert req.max_tables == 1000
    assert req.max_columns == 20000
    tbl_ev = req.tables[0]
    assert tbl_ev.catalog_description == "Catalog orders table"
    assert tbl_ev.columns[0].sidecar_description == "Sidecar order id"
    assert len(tbl_ev.containment_hints) == 3
    assert [h.overlap_ratio for h in tbl_ev.containment_hints] == [0.98, 0.91, 0.85]

    p_bundle = ProfileBundle(
        profiles=[prof],
        pk_containment_overlaps=list(prof.pk_containment_overlaps),
        catalog_metadata={"erp": bundle_meta},
    )
    req_from_bundle = profile_bundle_to_grounding_request(p_bundle)
    assert req_from_bundle.tables[0].containment_hints == tbl_ev.containment_hints


def test_grounding_adapter_preserves_composite_fks_ahead_of_lookups() -> None:
    """Composite FKs are never evicted from TableEvidence.containment_hints[:3] by 1-col lookups."""
    prof = SourceProfile(
        source_id="erp",
        schema_fingerprint="fp",
        table_count=1,
        tables=[
            TableProfile(
                table_id="erp:order_items",
                table_name="order_items",
                row_count_est=20,
                columns=[
                    ColumnProfile(
                        col_name="item_id",
                        sql_type="INT",
                        nullable=False,
                        is_pk=True,
                        null_ratio=0.0,
                        distinct_count_est=20,
                    )
                ],
            )
        ],
        pk_containment_overlaps=[
            {
                "left_source_id": "erp",
                "left_table_id": "erp:order_items",
                "left_col": "status_code",
                "left_cols": ["status_code"],
                "right_source_id": "erp",
                "right_table_id": "erp:a_statuses",
                "right_col": "code",
                "right_cols": ["code"],
                "overlap_ratio": 1.0,
                "compared_hashes": 5,
                "edge_kind": "lookup",
                "confidence_tier": "HIGH",
            },
            {
                "left_source_id": "erp",
                "left_table_id": "erp:order_items",
                "left_col": "region_code",
                "left_cols": ["region_code"],
                "right_source_id": "erp",
                "right_table_id": "erp:b_regions",
                "right_col": "code",
                "right_cols": ["code"],
                "overlap_ratio": 1.0,
                "compared_hashes": 5,
                "edge_kind": "lookup",
                "confidence_tier": "HIGH",
            },
            {
                "left_source_id": "erp",
                "left_table_id": "erp:order_items",
                "left_col": "parent_item_id",
                "left_cols": ["parent_item_id"],
                "right_source_id": "erp",
                "right_table_id": "erp:order_items",
                "right_col": "item_id",
                "right_cols": ["item_id"],
                "overlap_ratio": 1.0,
                "compared_hashes": 5,
                "edge_kind": "self_table_hierarchy",
                "confidence_tier": "HIGH",
            },
            {
                "left_source_id": "erp",
                "left_table_id": "erp:order_items",
                "left_col": "customer_id",
                "left_cols": ["tenant_id", "customer_id"],
                "right_source_id": "erp",
                "right_table_id": "erp:customers",
                "right_col": "customer_id",
                "right_cols": ["tenant_id", "customer_id"],
                "overlap_ratio": 0.92,
                "compared_hashes": 10,
                "edge_kind": "composite_fk",
                "confidence_tier": "MEDIUM",
            },
            {
                "left_source_id": "erp",
                "left_table_id": "erp:order_items",
                "left_col": "product_id",
                "left_cols": ["tenant_id", "product_id"],
                "right_source_id": "erp",
                "right_table_id": "erp:products",
                "right_col": "product_id",
                "right_cols": ["tenant_id", "product_id"],
                "overlap_ratio": 1.0,
                "compared_hashes": 10,
                "edge_kind": "composite_fk",
                "confidence_tier": "HIGH",
            },
        ],  # type: ignore[list-item]
    )
    req = source_profiles_to_grounding_request([prof])
    hints = req.tables[0].containment_hints
    assert len(hints) == 3
    comp_targets = {h.right_table_id for h in hints if h.edge_kind == "composite_fk"}
    assert comp_targets == {"erp:customers", "erp:products"}


def test_real_sqlite_4table_schema_zero_int_seq_and_self_hierarchy_false_positives(
    tmp_path: Path,
) -> None:
    """4-table SQLite E2E: real self-hierarchy + composite FKs pass; seq_num/priority_level/tenant_id traps suppressed."""
    db_path = tmp_path / "four_table.sqlite"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("CREATE TABLE employees (emp_id INT PRIMARY KEY, supervisor_id INT, name TEXT)")
        conn.executemany(
            "INSERT INTO employees VALUES (?, ?, ?)",
            [(i, (1 if i <= 5 else 2) if i > 1 else None, f"E{i}") for i in range(1, 11)],
        )
        conn.execute(
            "CREATE TABLE customers (tenant_id INT, customer_id INT, name TEXT, "
            "PRIMARY KEY (tenant_id, customer_id))"
        )
        conn.executemany(
            "INSERT INTO customers VALUES (?, ?, ?)",
            [(t, cid, f"C{t}_{cid}") for t in (1, 2) for cid in range(1, 6)],
        )
        conn.execute(
            "CREATE TABLE products (tenant_id INT, product_id INT, title TEXT, "
            "PRIMARY KEY (tenant_id, product_id))"
        )
        conn.executemany(
            "INSERT INTO products VALUES (?, ?, ?)",
            [(t, pid, f"P{t}_{pid}") for t in (1, 2) for pid in range(1, 6)],
        )
        conn.execute(
            "CREATE TABLE order_items (item_id INT PRIMARY KEY, tenant_id INT, customer_id INT, "
            "product_id INT, seq_num INT, priority_level INT)"
        )
        conn.executemany(
            "INSERT INTO order_items VALUES (?, ?, ?, ?, ?, ?)",
            [(i, (i % 2) + 1, (i % 5) + 1, ((i + 1) % 5) + 1, i, (i % 5) + 1) for i in range(1, 21)],
        )
        conn.commit()
    finally:
        conn.close()

    res = profile_source_with_metadata("erp", "sqlite", str(db_path))
    edges = {
        (o.left_table_id, tuple(o.left_cols), o.right_table_id, tuple(o.right_cols), o.edge_kind)
        for o in res.profile.pk_containment_overlaps
    }
    assert edges == {
        (
            "erp:employees",
            ("supervisor_id",),
            "erp:employees",
            ("emp_id",),
            "self_table_hierarchy",
        ),
        (
            "erp:order_items",
            ("tenant_id", "customer_id"),
            "erp:customers",
            ("tenant_id", "customer_id"),
            "composite_fk",
        ),
        (
            "erp:order_items",
            ("tenant_id", "product_id"),
            "erp:products",
            ("tenant_id", "product_id"),
            "composite_fk",
        ),
    }
    assert res.containment_diagnostics is not None
    assert res.containment_diagnostics.suppression_counts_by_reason.get("int_seq_coincidence", 0) >= 1
    assert res.containment_diagnostics.suppression_counts_by_reason.get("identity_alias_copy", 0) >= 1


def test_stem_sharing_non_fk_measure_and_version_cols_suppressed_while_shipvia_passes(
    tmp_path: Path,
) -> None:
    """Stem-sharing non-FK INT_SEQ measures/versions suppressed; Orders.ShipVia & composite_fk pass."""
    db_path = tmp_path / "stem_measure_trap.sqlite"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("CREATE TABLE Orders (OrderID INT PRIMARY KEY, ShipVia INT)")
        conn.executemany("INSERT INTO Orders VALUES (?, ?)", [(i, (i % 3) + 1) for i in range(1, 21)])
        conn.execute("CREATE TABLE Shippers (ShipperID INT PRIMARY KEY, CompanyName TEXT)")
        conn.executemany(
            "INSERT INTO Shippers VALUES (?, ?)", [(1, "Speedy"), (2, "United"), (3, "Federal")]
        )
        conn.execute("CREATE TABLE products (product_id INT PRIMARY KEY)")
        conn.executemany("INSERT INTO products VALUES (?)", [(i,) for i in range(1, 21)])
        conn.execute("CREATE TABLE customers (customer_id INT PRIMARY KEY)")
        conn.executemany("INSERT INTO customers VALUES (?)", [(i,) for i in range(1, 21)])
        conn.execute(
            "CREATE TABLE order_items (item_id INT PRIMARY KEY, order_qty INT, "
            "product_rating INT, customer_tier INT)"
        )
        conn.executemany(
            "INSERT INTO order_items VALUES (?, ?, ?, ?)",
            [(i, (i % 5) + 1, (i % 5) + 1, (i % 3) + 1) for i in range(1, 21)],
        )
        conn.execute(
            "CREATE TABLE d_icd_diagnoses (icd_code TEXT, icd_version INT, "
            "PRIMARY KEY (icd_code, icd_version))"
        )
        conn.executemany(
            "INSERT INTO d_icd_diagnoses VALUES (?, ?)",
            [(f"ICD_{i}", 9 if i <= 5 else 10) for i in range(1, 11)],
        )
        conn.execute(
            "CREATE TABLE diagnoses_icd (hadm_id INT PRIMARY KEY, icd_code TEXT, icd_version INT)"
        )
        conn.executemany(
            "INSERT INTO diagnoses_icd VALUES (?, ?, ?)",
            [(i, f"ICD_{((i - 1) % 10) + 1}", 9 if ((i - 1) % 10) + 1 <= 5 else 10) for i in range(1, 21)],
        )
        conn.commit()
    finally:
        conn.close()

    res = profile_source_with_metadata("erp", "sqlite", str(db_path))
    pairs = {
        (o.left_table_id, tuple(o.left_cols), o.right_table_id, tuple(o.right_cols), o.edge_kind)
        for o in res.profile.pk_containment_overlaps
    }
    assert ("erp:Orders", ("ShipVia",), "erp:Shippers", ("ShipperID",), "lookup") in pairs
    assert (
        "erp:diagnoses_icd",
        ("icd_code", "icd_version"),
        "erp:d_icd_diagnoses",
        ("icd_code", "icd_version"),
        "composite_fk",
    ) in pairs
    assert ("erp:order_items", ("order_qty",), "erp:Orders", ("OrderID",), "lookup") not in pairs
    assert (
        "erp:order_items",
        ("product_rating",),
        "erp:products",
        ("product_id",),
        "lookup",
    ) not in pairs
    assert (
        "erp:order_items",
        ("customer_tier",),
        "erp:customers",
        ("customer_id",),
        "lookup",
    ) not in pairs
    assert (
        "erp:d_icd_diagnoses",
        ("icd_version",),
        "erp:diagnoses_icd",
        ("hadm_id",),
        "lookup",
    ) not in pairs
    assert res.containment_diagnostics is not None
    assert res.containment_diagnostics.suppression_counts_by_reason.get("int_seq_coincidence", 0) >= 4


def test_composite_fk_suppresses_trailing_measure_rating_tier_while_preserving_exact_composite_pks(
    tmp_path: Path,
) -> None:
    """Multi-tenant composite-PK schema suppresses (tenant_id, order_qty/product_rating/customer_tier) FKs."""
    db_path = tmp_path / "multi_tenant_composite.sqlite"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "CREATE TABLE orders (tenant_id INT, order_id INT, PRIMARY KEY (tenant_id, order_id))"
        )
        conn.execute(
            "CREATE TABLE products (tenant_id INT, product_id INT, PRIMARY KEY (tenant_id, product_id))"
        )
        conn.execute(
            "CREATE TABLE customers (tenant_id INT, customer_id INT, PRIMARY KEY (tenant_id, customer_id))"
        )
        for tbl in ("orders", "products", "customers"):
            conn.executemany(
                f"INSERT INTO {tbl} VALUES (?, ?)",
                [(t, k) for t in (1, 2) for k in range(1, 21)],
            )
        conn.execute(
            "CREATE TABLE order_items ("
            "item_id INT PRIMARY KEY, tenant_id INT, order_id INT, customer_id INT, "
            "product_id INT, order_qty INT, order_units INT, product_rating INT, customer_tier INT)"
        )
        conn.executemany(
            "INSERT INTO order_items VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    i,
                    1 if i <= 20 else 2,
                    ((i - 1) % 20) + 1,
                    ((i - 1) % 20) + 1,
                    ((i - 1) % 20) + 1,
                    ((i - 1) % 5) + 1,
                    ((i - 1) % 5) + 1,
                    ((i - 1) % 5) + 1,
                    ((i - 1) % 3) + 1,
                )
                for i in range(1, 41)
            ],
        )
        conn.execute(
            "CREATE TABLE d_icd_diagnoses (icd_code TEXT, icd_version INT, "
            "PRIMARY KEY (icd_code, icd_version))"
        )
        conn.executemany(
            "INSERT INTO d_icd_diagnoses VALUES (?, ?)",
            [(f"ICD_{i}", 9 if i <= 5 else 10) for i in range(1, 11)],
        )
        conn.execute(
            "CREATE TABLE diagnoses_icd (hadm_id INT PRIMARY KEY, icd_code TEXT, icd_version INT)"
        )
        conn.executemany(
            "INSERT INTO diagnoses_icd VALUES (?, ?, ?)",
            [(i, f"ICD_{((i - 1) % 10) + 1}", 9 if ((i - 1) % 10) + 1 <= 5 else 10) for i in range(1, 21)],
        )
        conn.execute(
            "CREATE TABLE diagnoses_icd_camel (hadm_id INT PRIMARY KEY, icd_code TEXT, ICDVersion INT)"
        )
        conn.executemany(
            "INSERT INTO diagnoses_icd_camel VALUES (?, ?, ?)",
            [(i, f"ICD_{((i - 1) % 10) + 1}", 9 if ((i - 1) % 10) + 1 <= 5 else 10) for i in range(1, 21)],
        )
        conn.commit()
    finally:
        conn.close()

    res = profile_source_with_metadata("erp", "sqlite", str(db_path))
    comp_edges = {
        (o.left_table_id, tuple(o.left_cols), o.right_table_id, tuple(o.right_cols), o.confidence_tier)
        for o in res.profile.pk_containment_overlaps
        if o.edge_kind == "composite_fk"
    }
    assert ("erp:order_items", ("tenant_id", "order_id"), "erp:orders", ("tenant_id", "order_id"), "HIGH") in comp_edges
    assert ("erp:order_items", ("tenant_id", "product_id"), "erp:products", ("tenant_id", "product_id"), "HIGH") in comp_edges
    assert ("erp:order_items", ("tenant_id", "customer_id"), "erp:customers", ("tenant_id", "customer_id"), "HIGH") in comp_edges
    assert ("erp:diagnoses_icd", ("icd_code", "icd_version"), "erp:d_icd_diagnoses", ("icd_code", "icd_version"), "HIGH") in comp_edges
    assert ("erp:diagnoses_icd_camel", ("icd_code", "ICDVersion"), "erp:d_icd_diagnoses", ("icd_code", "icd_version"), "HIGH") in comp_edges

    comp_pairs = {(l_t, l_c, r_t, r_c) for (l_t, l_c, r_t, r_c, _) in comp_edges}
    assert ("erp:order_items", ("tenant_id", "order_qty"), "erp:orders", ("tenant_id", "order_id")) not in comp_pairs
    assert ("erp:order_items", ("tenant_id", "order_units"), "erp:orders", ("tenant_id", "order_id")) not in comp_pairs
    assert ("erp:order_items", ("tenant_id", "product_rating"), "erp:products", ("tenant_id", "product_id")) not in comp_pairs
    assert ("erp:order_items", ("tenant_id", "customer_tier"), "erp:customers", ("tenant_id", "customer_id")) not in comp_pairs


def test_composite_fk_tpcds_shared_semantic_tokens_and_high_ratio_trap_guard(
    tmp_path: Path,
) -> None:
    """Bug #2 regression: shared-token trailing INT_SEQ FKs emit when ratio < 0.95; traps suppressed."""
    db_path = tmp_path / "tpcds_like.sqlite"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "CREATE TABLE store_sales (ss_item_sk INT, ss_ticket_number INT, "
            "PRIMARY KEY (ss_item_sk, ss_ticket_number))"
        )
        # 20 distinct (item_sk, ticket_number) pairs across 40 sales rows
        sales_rows = [(((i - 1) % 5) + 1, 5001 + ((i - 1) // 2)) for i in range(1, 21)]
        conn.executemany("INSERT INTO store_sales VALUES (?, ?)", sales_rows)

        conn.execute(
            "CREATE TABLE store_returns (sr_return_sk INT PRIMARY KEY, "
            "sr_item_sk INT, sr_ticket_number INT)"
        )
        # 12 return rows referencing 6 distinct ticket numbers (l_ratio = 6/12 = 0.50 < 0.95)
        ret_rows = [
            (i, sales_rows[(i - 1) % 6][0], sales_rows[(i - 1) % 6][1])
            for i in range(1, 13)
        ]
        conn.executemany("INSERT INTO store_returns VALUES (?, ?, ?)", ret_rows)

        # High-ratio (>= 0.95) coincidence trap sharing semantic tokens ("ticket", "number")
        conn.execute(
            "CREATE TABLE coincidence_high_ratio (b_pk INT PRIMARY KEY, "
            "b_item_sk INT, b_ticket_number INT)"
        )
        # 10 rows with 10 distinct ticket_numbers -> l_ratio = 1.0 >= 0.95
        distinct_sales = sales_rows[::2]
        trap_rows = [(i, distinct_sales[i - 1][0], distinct_sales[i - 1][1]) for i in range(1, 11)]
        conn.executemany("INSERT INTO coincidence_high_ratio VALUES (?, ?, ?)", trap_rows)

        # Unrelated trailing INT_SEQ with FK suffix (_no) and ratio < 0.95
        conn.execute(
            "CREATE TABLE unrelated_suffix (u_pk INT PRIMARY KEY, "
            "u_item_sk INT, sr_batch_no INT)"
        )
        unrel_rows = [
            (i, sales_rows[(i - 1) % 6][0], sales_rows[(i - 1) % 6][1])
            for i in range(1, 13)
        ]
        conn.executemany("INSERT INTO unrelated_suffix VALUES (?, ?, ?)", unrel_rows)
        conn.commit()
    finally:
        conn.close()

    res = profile_source_with_metadata("s", "sqlite", str(db_path))
    comp_edges = {
        (o.left_table_id, tuple(o.left_cols), o.right_table_id, tuple(o.right_cols), o.confidence_tier)
        for o in res.profile.pk_containment_overlaps
        if o.edge_kind == "composite_fk"
    }
    assert (
        "s:store_returns",
        ("sr_item_sk", "sr_ticket_number"),
        "s:store_sales",
        ("ss_item_sk", "ss_ticket_number"),
        "HIGH",
    ) in comp_edges

    comp_pairs = {(l_t, l_c, r_t, r_c) for (l_t, l_c, r_t, r_c, _) in comp_edges}
    assert (
        "s:coincidence_high_ratio",
        ("b_item_sk", "b_ticket_number"),
        "s:store_sales",
        ("ss_item_sk", "ss_ticket_number"),
    ) not in comp_pairs
    assert (
        "s:unrelated_suffix",
        ("u_item_sk", "sr_batch_no"),
        "s:store_sales",
        ("ss_item_sk", "ss_ticket_number"),
    ) not in comp_pairs

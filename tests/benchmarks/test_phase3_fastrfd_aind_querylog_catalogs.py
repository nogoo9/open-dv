"""Slice 3.1 TDD benchmark & invariant suite: FastRFD, AIND, SQL Query-Log Miner & Catalog Sidecars.

Zero internal opendv.* mocks (REQ-MOCK-01) and zero pytest skips (0-skip shard gate).
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from opendv.modeling._sharding_helpers import _split_wide_table
from opendv.models.grounding_ext import RawDescriptionEntry
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptAttribute,
    ConceptTableBinding,
    GraphAOntology,
)
from opendv.models.pii_tokenizer import REDACTED_LEAK_RE
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.service.parsing_svc import ParsingService, resolve_local_source_blob
from opendv.service.workflows._doc_enrichment import (
    EnrichmentDocInput,
    retrieve_trimmed_enrichment_packets,
    stateless_doc_id,
)
from opendv.sources.containment import compute_pk_containment_overlaps
from opendv.sources.profiler import profile_source_with_metadata
from opendv.sources.sidecar_dict import parse_sidecar_dictionaries
from opendv.verifier._v6b_ontology_ap import lint_ontology_antipatterns
from opendv.verifier._v6b_ontology_ap_local import classify_table_role_hint


def _create_cryptic_20col_wide_sqlite(db_path: Path) -> None:
    """Create a 200-row, 20-column cryptic table C01..C20 with 3 embedded sub-entities & 1.5% noise."""
    conn = sqlite3.connect(db_path)
    try:
        cols_ddl = ", ".join(
            ["C01 INTEGER PRIMARY KEY"] + [f"C{i:02d} TEXT NOT NULL" for i in range(2, 21)]
        )
        conn.execute(f"CREATE TABLE T_WIDE_OPS ({cols_ddl})")

        rows: list[tuple[object, ...]] = []
        for idx in range(200):
            pk_val = idx + 1
            # Sub-entity 1: C02 (10 distinct customers) -> C03, C04, C05 (with 1.5% = 3/200 dirty rows)
            k_id = idx % 10
            c02 = f"K{100 + k_id}"
            c03 = f"CUST_NAME_{k_id:02d}"
            c04 = f"REG_{k_id % 4}" if idx not in (17, 83, 149) else "DIRTY_REG_ERR"
            c05 = f"TIER_{k_id % 3}" if idx not in (41, 112) else "DIRTY_TIER_ERR"

            # Sub-entity 2: C06 (8 distinct products) -> C07, C08, C09 (with 1.5% = 3/200 dirty rows)
            p_id = (idx // 3) % 8
            c06 = f"M{200 + p_id}"
            c07 = f"PROD_FAM_{p_id:02d}"
            c08 = ("EA", "KG", "BOX", "PAL")[p_id % 4] if idx not in (11, 99, 177) else "ERR_UOM"
            c09 = f"WCLASS_{p_id % 5}"

            # Sub-entity 3: C10 (5 distinct facilities) -> C11, C12, C13 (with 1.0% = 2/200 dirty rows)
            w_id = (idx // 7) % 5
            c10 = f"W{300 + w_id}"
            c11 = ("US", "DE", "JP", "GB", "SG")[w_id]
            c12 = ("EST", "CET", "JST", "GMT", "SGT")[w_id] if idx not in (55, 165) else "BAD_TZ"
            c13 = f"HUB_ZONE_{w_id}"

            # Trap 1: C14 is 100% row-unique transaction reference (quasi-key trap)
            c14 = f"TXref{pk_val:05d}"
            # Trap 2: C15 is 99.5% constant status (trivial-entropy dependent trap)
            c15 = "ACTIVE" if idx != 199 else "HOLD"
            # Independent high-entropy transaction attributes C16..C20
            c16 = f"AMT_{(idx * 37) % 29}"
            c17 = f"2026-{(idx % 12) + 1:02d}-{(idx % 28) + 1:02d}"
            c18 = f"BATCH_{(idx * 13) % 19}"
            c19 = f"CHANNEL_{(idx * 7) % 6}"
            c20 = f"NOTE_HASH_{(idx * 23) % 31}"

            rows.append(
                (
                    pk_val,
                    c02,
                    c03,
                    c04,
                    c05,
                    c06,
                    c07,
                    c08,
                    c09,
                    c10,
                    c11,
                    c12,
                    c13,
                    c14,
                    c15,
                    c16,
                    c17,
                    c18,
                    c19,
                    c20,
                )
            )
        placeholders = ", ".join(["?"] * 20)
        conn.executemany(f"INSERT INTO T_WIDE_OPS VALUES ({placeholders})", rows)
        conn.commit()
    finally:
        conn.close()


def test_fastrfd_discovers_three_cryptic_subentities_under_dirty_noise_and_triggers_ont_ap_001(
    tmp_path: Path,
) -> None:
    """FastRFD discovers 3 sub-entity nuclei in C01..C20 under 1.5% noise and wires downstream."""
    from opendv.models.sources import ApproximateFdCluster

    db_path = tmp_path / "cryptic_wide.sqlite"
    _create_cryptic_20col_wide_sqlite(db_path)

    res = profile_source_with_metadata(
        "erp",
        "sqlite",
        str(db_path),
        proving_sample_rows=200,
    )
    tbl = res.profile.tables[0]
    assert tbl.table_id == "erp:T_WIDE_OPS"
    assert len(tbl.approx_fd_clusters) >= 3

    by_det: dict[tuple[str, ...], ApproximateFdCluster] = {
        tuple(fd.determinant_cols): fd for fd in tbl.approx_fd_clusters
    }
    assert ("C02",) in by_det
    assert ("C06",) in by_det
    assert ("C10",) in by_det
    # Row-unique C14 must NOT be promoted as a fake sub-entity determinant
    assert ("C14",) not in by_det

    for det_key, expected_deps in (
        (("C02",), {"C03", "C04", "C05"}),
        (("C06",), {"C07", "C08", "C09"}),
        (("C10",), {"C11", "C12", "C13"}),
    ):
        cluster = by_det[det_key]
        assert expected_deps.issubset(set(cluster.dependent_cols))
        # Near-constant C15 must NOT attach as a spurious dependent
        assert "C15" not in cluster.dependent_cols
        assert 0.0 < cluster.max_g3_error <= 0.02
        assert cluster.sampled_row_count == 200

    # Gate-1 role classifier catches cryptic wide table with zero _id suffixes
    role_hint = classify_table_role_hint(tbl)
    assert role_hint.role == "wide_multi_entity_candidate"
    assert any("approx_fd_clusters" in r for r in role_hint.reasons)

    # Gate-3 / V6b ONT-AP-001 catches monolithic 1:1 concept cloning C01..C16
    monolithic_cols = [f"C{i:02d}" for i in range(1, 17)]
    def _attr(col_name: str, *, is_bk: bool = False, is_int: bool = False) -> ConceptAttribute:
        return ConceptAttribute(
            name=col_name,
            logical_type="INT64" if is_int else "UTF8_STRING",
            sql_type_hint="INTEGER" if is_int else "TEXT",
            nullable=not is_bk,
            is_business_key=is_bk,
            is_pii=False,
        )

    bad_concept = CanonicalBusinessConcept(
        concept_uri="urn:opendv:WideOpsRecord",
        concept_name="WideOpsRecord",
        description="Monolithic clone of cryptic wide table.",
        key_authority_tier="TIER_2_ENTERPRISE_SOR",
        attributes=[_attr(col, is_bk=(col == "C01"), is_int=(col == "C01")) for col in monolithic_cols],
        table_bindings=[
            ConceptTableBinding(
                source_id="erp", table_id=tbl.table_id, col_name=col, attribute_name=col
            )
            for col in monolithic_cols
        ],
    )
    bad_ont = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="opendv",
        concepts=[bad_concept],
    )
    diags = lint_ontology_antipatterns(bad_ont, [res.profile])
    ap001 = [d for d in diags if d.rule_id == "ONT-AP-001"]
    assert ap001, f"Expected ONT-AP-001 on monolithic cryptic wide concept, got: {diags}"

    # Properly normalized sub-entity concepts produce zero ONT-AP-001 diagnostics
    split_concepts = [
        CanonicalBusinessConcept(
            concept_uri="urn:opendv:CustomerAccount",
            concept_name="CustomerAccount",
            description="Customer master nucleus C02->C03..C05.",
            key_authority_tier="TIER_2_ENTERPRISE_SOR",
            attributes=[
                _attr("C02", is_bk=True),
                _attr("C03"),
                _attr("C04"),
                _attr("C05"),
            ],
            table_bindings=[
                ConceptTableBinding(
                    source_id="erp", table_id=tbl.table_id, col_name=c, attribute_name=c
                )
                for c in ("C02", "C03", "C04", "C05")
            ],
        ),
        CanonicalBusinessConcept(
            concept_uri="urn:opendv:MaterialItem",
            concept_name="MaterialItem",
            description="Product master nucleus C06->C07..C09.",
            key_authority_tier="TIER_2_ENTERPRISE_SOR",
            attributes=[
                _attr("C06", is_bk=True),
                _attr("C07"),
                _attr("C08"),
                _attr("C09"),
            ],
            table_bindings=[
                ConceptTableBinding(
                    source_id="erp", table_id=tbl.table_id, col_name=c, attribute_name=c
                )
                for c in ("C06", "C07", "C08", "C09")
            ],
        ),
    ]
    clean_ont = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="opendv",
        concepts=split_concepts,
    )
    clean_diags = lint_ontology_antipatterns(clean_ont, [res.profile])
    assert not [d for d in clean_diags if d.rule_id == "ONT-AP-001"]

    # Wide-table sharding pins every discovered determinant (C02, C06, C10) into every slice
    slices = _split_wide_table(
        tbl,
        max_cols=9,
        tok_cap=50_000,
        fk_cols=set(),
        hubs=set(),
    )
    assert len(slices) >= 2
    for sl in slices:
        slice_col_names = {c.col_name for c in sl.columns}
        assert {"C01", "C02", "C06", "C10"}.issubset(slice_col_names)

    # StructuredEnrichmentPacket carries approx_fd_clusters and wide_table blind spot
    md_path = tmp_path / "ops_dictionary.md"
    md_path.write_text(
        "# T_WIDE_OPS Operational Specification\n\n"
        "Table `T_WIDE_OPS` embeds Customer (`C02`), Product (`C06`), and Facility (`C10`) "
        "sub-entity attributes alongside order grain `C01`.\n",
        encoding="utf-8",
    )
    with resolve_local_source_blob(md_path, allowed_roots=[tmp_path]) as blob:
        doc_ir = ParsingService(allowed_roots=[tmp_path]).parse_document(
            blob, sink_class="LOCAL_HUMAN_IO", redaction="off"
        )
        enr_doc = EnrichmentDocInput(
            doc_id=stateless_doc_id(blob),
            filename=md_path.name,
            binary_sha256=blob.binary_sha256,
            parsed_ir=doc_ir,
        )
    packets, _, _ = retrieve_trimmed_enrichment_packets(
        [enr_doc],
        source_profiles=[res.profile],
        catalog_metadata={},
        containment_overlaps=[],
        grounding_response=None,
        existing_ontology=None,
        active_glossary_labels=frozenset(),
    )
    assert len(packets) == 1
    pkt = packets[0]
    assert len(pkt.approx_fd_clusters) >= 3
    assert all(fd.table_id == "erp:T_WIDE_OPS" for fd in pkt.approx_fd_clusters)
    assert any(bs.kind == "wide_table" for bs in pkt.blind_spots)


def test_fastrfd_discovers_minimal_binary_composite_determinant_mandt_kunnr() -> None:
    """Binary FastRFD discovers (MANDT, KUNNR) -> {NAME1, ORT01, WAERS} when KUNNR collides per client."""
    from opendv.sources.fast_rfd import discover_approximate_fds

    col_specs = [
        ("MANDT", "CHAR(3)", True, 1, 2),
        ("VBELN", "CHAR(10)", True, 2, 40),
        ("POSNR", "CHAR(6)", True, 3, 5),
        ("KUNNR", "CHAR(10)", False, None, 5),
        ("NAME1", "VARCHAR(40)", False, None, 10),
        ("ORT01", "VARCHAR(40)", False, None, 10),
        ("WAERS", "CHAR(3)", False, None, 4),
        ("MATNR", "CHAR(18)", False, None, 25),
        ("KWMENG", "INTEGER", False, None, 35),
        ("VRKME", "CHAR(3)", False, None, 4),
    ]
    columns = [
        ColumnProfile(
            col_name=name,
            sql_type=stype,
            nullable=False,
            is_pk=is_pk,
            pk_ord=pk_ord,
            null_ratio=0.0,
            distinct_count_est=dist,
            format_shape="INT_SEQ" if stype == "INTEGER" else "CODE_UPPER",
        )
        for name, stype, is_pk, pk_ord, dist in col_specs
    ]

    rows: list[dict[str, str]] = []
    for idx in range(200):
        mandt = "100" if idx < 100 else "200"
        vbeln = f"009000{idx // 5:04d}"
        posnr = f"0000{(idx % 5 + 1) * 10:02d}"
        k_idx = idx % 5
        kunnr = f"000010000{k_idx}"
        # Same KUNNR means completely different customer entity in MANDT 100 vs MANDT 200!
        if mandt == "100":
            name1 = f"EU_CORP_{k_idx}"
            ort01 = ("BERLIN", "MUNICH", "ZURICH", "VIENNA", "PARIS")[k_idx]
            waers = ("EUR", "EUR", "CHF", "EUR", "EUR")[k_idx]
        else:
            name1 = f"APAC_CORP_{k_idx}"
            ort01 = ("TOKYO", "OSAKA", "SEOUL", "SINGAPORE", "SYDNEY")[k_idx]
            waers = ("JPY", "JPY", "KRW", "SGD", "AUD")[k_idx]
        rows.append(
            {
                "MANDT": mandt,
                "VBELN": vbeln,
                "POSNR": posnr,
                "KUNNR": kunnr,
                "NAME1": name1,
                "ORT01": ort01,
                "WAERS": waers,
                "MATNR": f"MAT_{(idx * 11) % 25:03d}",
                "KWMENG": str((idx * 7) % 35 + 1),
                "VRKME": ("EA", "BOX", "KG", "L")[(idx * 3) % 4],
            }
        )

    clusters = discover_approximate_fds(columns, rows, table_id="sap:Z_VBAP_WIDE", epsilon=0.02)
    binary_hits = [fd for fd in clusters if set(fd.determinant_cols) == {"MANDT", "KUNNR"}]
    assert len(binary_hits) == 1
    hit = binary_hits[0]
    assert {"NAME1", "ORT01", "WAERS"}.issubset(set(hit.dependent_cols))
    assert hit.max_g3_error == 0.0
    # Neither MANDT alone nor KUNNR alone should appear as unary determinant of NAME1/ORT01
    for fd in clusters:
        if len(fd.determinant_cols) == 1 and fd.determinant_cols[0] in ("MANDT", "KUNNR"):
            assert "NAME1" not in fd.dependent_cols
            assert "ORT01" not in fd.dependent_cols


def test_aind_rescues_25pct_sentinel_polluted_fk_and_tracks_orphan_ratio(tmp_path: Path) -> None:
    """AIND filters 25% legacy sentinels (-1, '00000000', 'UNK', 'N/A') prior to overlap_ratio."""
    db_path = tmp_path / "sentinel_aind.sqlite"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE dim_counterparty (cpty_code TEXT PRIMARY KEY, legal_name TEXT)")
        conn.executemany(
            "INSERT INTO dim_counterparty VALUES (?, ?)",
            [(f"CP-{i:03d}", f"Counterparty {i}") for i in range(1, 31)],
        )
        conn.execute(
            "CREATE TABLE fact_trades (trade_id INTEGER PRIMARY KEY, cpty_ref TEXT, notional INTEGER)"
        )
        trade_rows: list[tuple[int, str, int]] = []
        tid = 1
        # 25% sentinel rows (25 of 100 rows)
        for sentinel, count in (("00000000", 10), ("-1", 8), ("UNK", 4), ("N/A", 3)):
            for _ in range(count):
                trade_rows.append((tid, sentinel, 1000 * tid))
                tid += 1
        # 69 valid matched rows across 23 distinct counterparties CP-001..CP-023
        for i in range(1, 24):
            for _ in range(3):
                trade_rows.append((tid, f"CP-{i:03d}", 500 * tid))
                tid += 1
        # 6 genuine orphan rows across 2 distinct missing counterparties CP-998, CP-999
        for orphan in ("CP-998", "CP-999"):
            for _ in range(3):
                trade_rows.append((tid, orphan, 250 * tid))
                tid += 1
        assert len(trade_rows) == 100
        conn.executemany("INSERT INTO fact_trades VALUES (?, ?, ?)", trade_rows)
        conn.commit()
    finally:
        conn.close()

    res = profile_source_with_metadata("trd", "sqlite", str(db_path), proving_sample_rows=200)
    matches = [
        ov
        for ov in res.profile.pk_containment_overlaps
        if ov.left_table_id == "trd:fact_trades"
        and ov.left_col == "cpty_ref"
        and ov.right_table_id == "trd:dim_counterparty"
    ]
    assert len(matches) == 1
    ov = matches[0]
    assert ov.sentinel_filtered_count == 25
    assert ov.compared_hashes == 25
    assert ov.overlap_ratio == pytest.approx(23 / 25, abs=1e-4)
    assert ov.orphan_ratio == pytest.approx(2 / 25, abs=1e-4)
    assert ov.inferred_cardinality == "MANY_TO_ONE"
    assert ov.confidence_tier == "HIGH"


def test_aind_disambiguates_one_to_one_vs_many_to_one_and_discovers_zero_lexical_composite_fk(
    tmp_path: Path,
) -> None:
    """AIND distinguishes ONE_TO_ONE vs MANY_TO_ONE and discovers zero-lexical (MANDT, VBELN, POSNR)."""
    db_path = tmp_path / "aind_composite.sqlite"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE employees (emp_no INTEGER PRIMARY KEY, full_label TEXT)")
        conn.executemany(
            "INSERT INTO employees VALUES (?, ?)",
            [(100000 + i, f"Employee_{i}") for i in range(1, 41)],
        )
        # Zero-lexical 1:1 satellite/extension table (offset domain integers 100001..100035)
        conn.execute(
            "CREATE TABLE badge_assignment (badge_pk TEXT PRIMARY KEY, holder_fk INTEGER NOT NULL)"
        )
        conn.executemany(
            "INSERT INTO badge_assignment VALUES (?, ?)",
            [(f"BDG-{i:03d}", 100000 + i) for i in range(1, 36)],
        )
        # N:1 child activity table (each employee appears 4 times + 10 '-1' sentinels)
        conn.execute(
            "CREATE TABLE timesheet_entry (ts_pk INTEGER PRIMARY KEY, worker_emp_no INTEGER NOT NULL)"
        )
        ts_rows = [(idx + 1, 100001 + (idx % 20)) for idx in range(80)] + [
            (81 + s, -1) for s in range(10)
        ]
        conn.executemany("INSERT INTO timesheet_entry VALUES (?, ?)", ts_rows)

        # SAP composite PK table VBAP(MANDT, VBELN, POSNR)
        conn.execute(
            "CREATE TABLE VBAP ("
            "MANDT TEXT NOT NULL, "
            "VBELN TEXT NOT NULL, "
            "POSNR TEXT NOT NULL, "
            "NETWR INTEGER NOT NULL, "
            "PRIMARY KEY (MANDT, VBELN, POSNR))"
        )
        vbap_keys: list[tuple[str, str, str]] = []
        for m in ("100", "200"):
            for v in range(1, 11):
                for p in (10, 20):
                    vbap_keys.append((m, f"50000{v:03d}", f"0000{p:02d}"))
        conn.executemany(
            "INSERT INTO VBAP VALUES (?, ?, ?, ?)",
            [(m, v, p, 100 * idx) for idx, (m, v, p) in enumerate(vbap_keys, start=1)],
        )

        # Cryptic zero-lexical child table Z_DELIV_LEG(LEG_ID PK, K01, K02, K03)
        conn.execute(
            "CREATE TABLE Z_DELIV_LEG ("
            "LEG_ID TEXT PRIMARY KEY, "
            "K01 TEXT NOT NULL, "
            "K02 TEXT NOT NULL, "
            "K03 TEXT NOT NULL)"
        )
        leg_rows: list[tuple[str, str, str, str]] = []
        for idx in range(76):
            m, v, p = vbap_keys[idx % 38]
            leg_rows.append((f"LG-{idx + 1:04d}", m, v, p))
        for s_idx in range(4):
            leg_rows.append((f"LG-S{s_idx}", "100", "00000000", "UNK"))
        conn.executemany("INSERT INTO Z_DELIV_LEG VALUES (?, ?, ?, ?)", leg_rows)
        conn.commit()
    finally:
        conn.close()

    res = profile_source_with_metadata("sap", "sqlite", str(db_path), proving_sample_rows=200)
    overlaps = compute_pk_containment_overlaps(
        [res.profile],
        res.rows_by_table,
        table_sample_flags=res.sample_flags,
        digest_salt=b"slice31-fixed-salt",
    )

    one_to_one = [
        ov
        for ov in overlaps
        if ov.left_table_id == "sap:badge_assignment"
        and ov.left_col == "holder_fk"
        and ov.right_table_id == "sap:employees"
    ]
    assert len(one_to_one) == 1
    assert one_to_one[0].inferred_cardinality == "ONE_TO_ONE"
    assert one_to_one[0].orphan_ratio == 0.0

    many_to_one = [
        ov
        for ov in overlaps
        if ov.left_table_id == "sap:timesheet_entry"
        and ov.left_col == "worker_emp_no"
        and ov.right_table_id == "sap:employees"
    ]
    assert len(many_to_one) == 1
    assert many_to_one[0].inferred_cardinality == "MANY_TO_ONE"
    assert many_to_one[0].sentinel_filtered_count == 10

    comp_hits = [
        ov
        for ov in overlaps
        if ov.edge_kind == "composite_fk"
        and ov.left_table_id == "sap:Z_DELIV_LEG"
        and ov.right_table_id == "sap:VBAP"
    ]
    assert len(comp_hits) == 1
    comp = comp_hits[0]
    assert comp.left_cols == ["K01", "K02", "K03"]
    assert comp.right_cols == ["MANDT", "VBELN", "POSNR"]
    assert comp.overlap_ratio == pytest.approx(1.0)
    assert comp.orphan_ratio == pytest.approx(0.0)
    assert comp.sentinel_filtered_count == 4
    assert comp.inferred_cardinality == "MANY_TO_ONE"
    assert comp.confidence_tier == "HIGH"


def _make_simple_col(name: str, sql_type: str = "VARCHAR", *, is_pk: bool = False) -> ColumnProfile:
    return ColumnProfile(
        col_name=name,
        sql_type=sql_type,
        nullable=not is_pk,
        is_pk=is_pk,
        pk_ord=1 if is_pk else None,
        null_ratio=0.0,
        distinct_count_est=25,
        format_shape="CODE_UPPER",
    )


def test_query_log_ast_miner_extracts_joins_roles_survivorship_metrics_and_scrubs_pii() -> None:
    """AST query-log miner extracts role-joins, aliases, COALESCE, metrics, and scrubs all PII."""
    from opendv.storage.query_log_miner import apply_query_log_hints, mine_sql_query_logs

    tables = [
        TableProfile(
            table_id="wh:trades",
            table_name="trades",
            row_count_est=500,
            columns=[
                _make_simple_col("trade_id", is_pk=True),
                _make_simple_col("mandt"),
                _make_simple_col("book_cd"),
                _make_simple_col("cpty_a"),
                _make_simple_col("cpty_b"),
                _make_simple_col("c07"),
                _make_simple_col("c08"),
                _make_simple_col("gross_amt", "DECIMAL(18,2)"),
                _make_simple_col("fee_amt", "DECIMAL(18,2)"),
                _make_simple_col("fx_rate", "DECIMAL(18,6)"),
                _make_simple_col("stl_sts"),
            ],
        ),
        TableProfile(
            table_id="wh:party",
            table_name="party",
            row_count_est=120,
            columns=[
                _make_simple_col("pty_id", is_pk=True),
                _make_simple_col("legal_nm"),
            ],
        ),
        TableProfile(
            table_id="wh:trading_book",
            table_name="trading_book",
            row_count_est=30,
            columns=[
                _make_simple_col("mandt", is_pk=True),
                _make_simple_col("book_cd", is_pk=True),
                _make_simple_col("desk_nm"),
            ],
        ),
        TableProfile(
            table_id="wh:crm_party",
            table_name="crm_party",
            row_count_est=100,
            columns=[_make_simple_col("pty_id", is_pk=True), _make_simple_col("lei_cd")],
        ),
        TableProfile(
            table_id="wh:erp_party",
            table_name="erp_party",
            row_count_est=100,
            columns=[_make_simple_col("pty_id", is_pk=True), _make_simple_col("tax_ref")],
        ),
    ]
    profile = SourceProfile(
        source_id="wh",
        schema_fingerprint="fp-wh-001",
        table_count=len(tables),
        tables=tables,
    )

    sql_logs = [
        # Query 1: Role-playing joins + composite join + business alias + PII alias + arithmetic + CASE
        """
        SELECT
            t.c07 AS settlement_currency,
            t.c08 AS "alice.smith@hedgefund.com",
            (t.gross_amt - t.fee_amt) / NULLIF(t.fx_rate, 0) AS net_usd_notional,
            CASE
                WHEN t.stl_sts = 'F' AND custodian.legal_nm <> 'john.doe@bank.com' THEN 'FAILED_TRADE'
                ELSE 'SETTLED_OK'
            END AS settlement_health_bucket
        FROM CORE.TRADES t
        INNER JOIN CORE.PARTY AS custodian
            ON t.cpty_a = custodian.pty_id
        LEFT JOIN CORE.PARTY AS issuer
            ON t.cpty_b = issuer.pty_id
        INNER JOIN CORE.TRADING_BOOK b
            ON t.mandt = b.mandt AND t.book_cd = b.book_cd
        WHERE custodian.legal_nm <> '123-45-6789'
        """,
        # Query 2: Repeat custodian join + COALESCE survivorship priority with PII literal fallback
        """
        SELECT
            COALESCE(crm.lei_cd, erp.tax_ref, 'ops.owner@ hedgefund.com') AS canonical_party_identifier
        FROM trades t
        JOIN party AS custodian ON t.cpty_a = custodian.pty_id
        LEFT JOIN crm_party crm ON custodian.pty_id = crm.pty_id
        LEFT JOIN erp_party erp ON custodian.pty_id = erp.pty_id
        """,
        # Query 3: Corrupt/truncated log line must be skipped gracefully without raising
        "SELECT FROM ((( WHERE @@SYNTAX_BROKEN",
    ]

    mined = mine_sql_query_logs(sql_logs, tables, source_id="wh", dialect="snowflake")
    assert mined.parsed_query_count == 2
    assert mined.skipped_query_count >= 1
    assert mined.pii_literals_scrubbed >= 2

    # Role-playing joins: custodian (occurrence=2) & issuer (occurrence=1)
    custodian_joins = [
        jh
        for jh in mined.join_hints
        if "wh:party" in (jh.left_table_id, jh.right_table_id)
        and "custodian" in (jh.left_role_alias, jh.right_role_alias)
    ]
    assert len(custodian_joins) == 1
    assert custodian_joins[0].occurrence_count == 2
    # Syntactic 1-letter alias 't' must NOT be recorded as a semantic role alias
    assert custodian_joins[0].left_role_alias != "t"
    assert custodian_joins[0].right_role_alias != "t"

    issuer_joins = [
        jh for jh in mined.join_hints if "issuer" in (jh.left_role_alias, jh.right_role_alias)
    ]
    assert len(issuer_joins) == 1

    # Composite join (mandt, book_cd)
    comp_joins = [
        jh
        for jh in mined.join_hints
        if len(jh.left_cols) == 2 and set(jh.left_cols) == {"mandt", "book_cd"}
    ]
    assert len(comp_joins) == 1

    # SELECT col AS business_alias -> RawDescriptionEntry(origin="query_log_alias"), PII alias dropped
    alias_by_col = {e.column_name: e for e in mined.alias_descriptions}
    assert "c07" in alias_by_col
    assert alias_by_col["c07"].origin == "query_log_alias"
    assert "settlement_currency" in alias_by_col["c07"].raw_text
    assert "c08" not in alias_by_col

    # COALESCE survivorship priority order preserved
    assert len(mined.survivorship_hints) == 1
    surv = mined.survivorship_hints[0]
    assert surv.target_alias == "canonical_party_identifier"
    assert surv.ordered_column_refs == ["wh:crm_party.lei_cd", "wh:erp_party.tax_ref"]

    # Derived metrics (arithmetic + case_when) with zero PII or raw literals
    metrics_by_alias = {m.metric_alias: m for m in mined.derived_metric_hints}
    assert metrics_by_alias["net_usd_notional"].expression_kind == "arithmetic"
    assert set(metrics_by_alias["net_usd_notional"].source_column_refs) == {
        "wh:trades.fee_amt",
        "wh:trades.fx_rate",
        "wh:trades.gross_amt",
    }
    assert metrics_by_alias["settlement_health_bucket"].expression_kind == "case_when"

    serialized_all = json.dumps(mined.model_dump(mode="json"))
    for forbidden in (
        "alice.smith@hedgefund.com",
        "john.doe@bank.com",
        "123-45-6789",
        "FAILED_TRADE",
    ):
        assert forbidden not in serialized_all
    assert not REDACTED_LEAK_RE.search(serialized_all)

    # apply_query_log_hints updates SourceProfile & CatalogDescriptionBundle cleanly
    enriched_prof, cat_bundle, _ = apply_query_log_hints(profile, sql_logs, dialect="snowflake")
    assert len(enriched_prof.query_log_join_hints) >= 3
    assert len(enriched_prof.query_log_survivorship_hints) == 1
    assert len(enriched_prof.query_log_derived_metrics) == 2
    assert cat_bundle is not None
    assert any(e.origin == "query_log_alias" and e.column_name == "c07" for e in cat_bundle.entries)


def test_sap_ddic_relational_join_oracle_pg_snowflake_and_sql_comment_on_sidecars() -> None:
    """Multi-table SAP DDIC + Oracle + Postgres + Snowflake JSON + SQL COMMENT ON sidecar ingestion."""
    from opendv.sources._sap_ddic_parser import enrich_tables_with_sap_ddic, parse_sap_ddic_sidecars

    tables = [
        TableProfile(
            table_id="erp:VBAK",
            table_name="VBAK",
            row_count_est=100,
            columns=[
                _make_simple_col("MANDT"),
                _make_simple_col("VBELN"),
                _make_simple_col("VBTYP"),
                _make_simple_col("KUNNR"),
            ],
        ),
        TableProfile(
            table_id="erp:VBAP",
            table_name="VBAP",
            row_count_est=400,
            columns=[
                _make_simple_col("MANDT"),
                _make_simple_col("VBELN"),
                _make_simple_col("POSNR"),
                _make_simple_col("NETWR", "DECIMAL(15,2)"),
            ],
        ),
        TableProfile(
            table_id="erp:CUST_ACCT",
            table_name="CUST_ACCT",
            row_count_est=80,
            columns=[
                _make_simple_col("ACCT_ID", is_pk=True),
                _make_simple_col("ACCT_STS"),
                _make_simple_col("RISK_CD"),
            ],
        ),
        TableProfile(
            table_id="erp:LEDGER_POSTING",
            table_name="LEDGER_POSTING",
            row_count_est=1000,
            columns=[
                _make_simple_col("POST_ID", is_pk=True),
                _make_simple_col("POST_AMT", "DECIMAL(18,2)"),
                _make_simple_col("FISC_PER"),
            ],
        ),
    ]

    dd02t = (
        b"TABNAME,DDLANGUAGE,AS4LOCAL,DDTEXT\n"
        b"VBAK,D,A,Verkaufsbeleg: Kopfdaten\n"
        b"VBAK,E,A,Sales Document: Header Data\n"
        b"VBAP,E,A,Sales Document: Item Data\n"
    )
    dd03l = (
        b"TABNAME,FIELDNAME,AS4LOCAL,POSITION,KEYFLAG,ROLLNAME,DOMNAME,CHECKTABLE\n"
        b"VBAK,MANDT,A,0001,X,MANDT,MANDT,T000\n"
        b"VBAK,VBELN,A,0002,X,VBELN_VA,VBELN,\n"
        b"VBAK,VBTYP,A,0003,,VBTYP,VBTYP,\n"
        b"VBAK,KUNNR,A,0004,,KUNAG,KUNNR,KNA1\n"
        b"VBAP,.INCLUDE,A,0000,,,,\n"
        b"VBAP,MANDT,A,0001,X,MANDT,MANDT,T000\n"
        b"VBAP,VBELN,A,0002,X,VBELN_VA,VBELN,VBAK\n"
        b"VBAP,POSNR,A,0003,X,POSNR_VA,POSNR,\n"
        b"VBAP,NETWR,A,0004,,NETWR_AP,WERTV8,\n"
    )
    dd04t = (
        b"ROLLNAME,DDLANGUAGE,AS4LOCAL,SCRTEXT_L,DDTEXT\n"
        b"MANDT,E,A,Client,SAP Client Identifier\n"
        b"VBELN_VA,D,A,Verkaufsbeleg,Verkaufsbelegnummer\n"
        b"VBELN_VA,E,A,Sales Document,Sales and Distribution Document Number\n"
        b"VBTYP,E,A,SD Doc. Category,SD Document Category\n"
        b"KUNAG,E,A,Sold-To Party,Sold-to party (contact steward@acme.com)\n"
        b"POSNR_VA,E,A,Sales Doc. Item,Sales Document Item Number\n"
        b"NETWR_AP,E,A,Net Value,Net value of the order item in document currency\n"
    )
    dd07t = (
        b"DOMNAME,DDLANGUAGE,AS4LOCAL,VALPOS,DOMVALUE_L,DDTEXT\n"
        b"VBTYP,D,A,0001,A,Anfrage\n"
        b"VBTYP,E,A,0001,A,Inquiry\n"
        b"VBTYP,E,A,0002,B,Quotation\n"
        b"VBTYP,E,A,0003,C,Order\n"
    )
    dd08l = (
        b"TABNAME,FIELDNAME,AS4LOCAL,CHECKTABLE,FRKART,CARDLEFT,CARD\nVBAP,VBELN,A,VBAK,KEY,N,1\n"
    )
    dd05s = (
        b"TABNAME,FIELDNAME,PRIMPOS,FORTABLE,FORKEY,CHECKTABLE,CHECKFIELD\n"
        b"VBAP,VBELN,0002,VBAP,VBELN,VBAK,VBELN\n"
        b"VBAP,VBELN,0001,VBAP,MANDT,VBAK,MANDT\n"
    )

    sap_inputs = [
        ("DD02T.csv", dd02t),
        ("DD03L.csv", dd03l),
        ("DD04T.csv", dd04t),
        ("DD07T.csv", dd07t),
        ("DD08L.csv", dd08l),
        ("DD05S.csv", dd05s),
    ]
    sap_res = parse_sap_ddic_sidecars(sap_inputs)
    assert ("VBAK", "VBTYP") in sap_res.domain_enums
    assert sap_res.domain_enums[("VBAK", "VBTYP")] == {
        "A": "Inquiry",
        "B": "Quotation",
        "C": "Order",
    }
    vbap_fks = [
        fk for fk in sap_res.foreign_keys if fk.table_name == "VBAP" and fk.check_table == "VBAK"
    ]
    assert len(vbap_fks) == 1
    # Ordered strictly by PRIMPOS (0001 -> MANDT, 0002 -> VBELN)
    assert vbap_fks[0].left_cols == ("MANDT", "VBELN")
    assert vbap_fks[0].right_cols == ("MANDT", "VBELN")

    enriched_tables = enrich_tables_with_sap_ddic(tables, sap_res)
    vbak_enriched = next(t for t in enriched_tables if t.table_name == "VBAK")
    assert [c.col_name for c in vbak_enriched.columns if c.is_pk] == ["MANDT", "VBELN"]

    # Combined multi-vendor sidecar run: SAP DDIC + Oracle + Postgres + Snowflake JSON + SQL COMMENT ON
    oracle_csv = (
        b"OWNER,TABLE_NAME,COLUMN_NAME,COMMENTS\n"
        b"FIN,CUST_ACCT,ACCT_ID,Unique enterprise customer account key\n"
    )
    pg_tsv = (
        b"relname\tattname\tcol_description\ncust_acct\trisk_cd\tBasel credit risk rating tier\n"
    )
    snowflake_json = json.dumps(
        [
            {
                "TABLE_CATALOG": "PROD_DW",
                "TABLE_SCHEMA": "CORE",
                "TABLE_NAME": "CUST_ACCT",
                "COLUMN_NAME": "ACCT_STS",
                "COMMENT": "Account lifecycle state code",
            }
        ]
    ).encode("utf-8")
    comment_sql = (
        b"-- Enterprise DDL comments\n"
        b'COMMENT ON TABLE "CORE"."LEDGER_POSTING" IS $$General ledger journal postings$$;\n'
        b'COMMENT ON COLUMN "CORE"."LEDGER_POSTING"."POST_AMT" '
        b"IS 'Signed posting amount''s value in functional currency';\n"
        b"COMMENT ON COLUMN CORE.LEDGER_POSTING.FISC_PER IS q'[Fiscal period YYYYMM]';\n"
        b"COMMENT ON COLUMN CORE.LEDGER_POSTING.POST_ID IS NULL;\n"
    )

    bundle, report = parse_sidecar_dictionaries(
        [
            *sap_inputs,
            ("ALL_COL_COMMENTS.csv", oracle_csv),
            ("pg_description.tsv", pg_tsv),
            ("snowflake_cols.json", snowflake_json),
            ("ledger_comments.sql", comment_sql),
        ],
        tables,
        source_id="erp",
    )

    assert report.matched_tables == 4
    by_key: dict[tuple[str, str | None], RawDescriptionEntry] = {
        (e.table_id, e.column_name): e for e in bundle.entries
    }

    # English DD02T preferred over German
    assert "Sales Document: Header Data" in by_key[("erp:VBAK", None)].raw_text
    assert by_key[("erp:VBAK", None)].origin == "sap_ddic"
    # DD04T + DD07T enum synthesis on VBTYP
    vbtyp_text = by_key[("erp:VBAK", "VBTYP")].raw_text
    assert "SD Document Category" in vbtyp_text
    assert "A=Inquiry" in vbtyp_text and "C=Order" in vbtyp_text
    # DD05S composite check-table FK annotated on VBAP.VBELN
    assert "VBAK" in by_key[("erp:VBAP", "VBELN")].raw_text
    # Rogue email in DD04T KUNAG stripped cleanly
    kunnr_entry = by_key[("erp:VBAK", "KUNNR")]
    assert "steward@acme.com" not in kunnr_entry.raw_text
    assert kunnr_entry.pii_spans_stripped >= 1

    # Oracle, Postgres, Snowflake JSON, and SQL COMMENT ON entries
    assert "Unique enterprise customer account key" in by_key[("erp:CUST_ACCT", "ACCT_ID")].raw_text
    assert "Basel credit risk rating tier" in by_key[("erp:CUST_ACCT", "RISK_CD")].raw_text
    assert by_key[("erp:CUST_ACCT", "ACCT_STS")].origin == "sidecar_json"
    assert "Account lifecycle state code" in by_key[("erp:CUST_ACCT", "ACCT_STS")].raw_text
    assert by_key[("erp:LEDGER_POSTING", None)].origin == "sidecar_sql"
    assert "General ledger journal postings" in by_key[("erp:LEDGER_POSTING", None)].raw_text
    assert "Signed posting amount's value" in by_key[("erp:LEDGER_POSTING", "POST_AMT")].raw_text
    assert "Fiscal period YYYYMM" in by_key[("erp:LEDGER_POSTING", "FISC_PER")].raw_text
    assert ("erp:LEDGER_POSTING", "POST_ID") not in by_key


def test_slice31_dto_backward_compatibility_defaults() -> None:
    """Legacy JSON payloads omitting all Slice 3.1 fields validate cleanly under StrictModel."""
    legacy_table = TableProfile.model_validate(
        {
            "table_id": "s1:orders",
            "table_name": "orders",
            "row_count_est": 10,
            "columns": [
                {
                    "col_name": "order_id",
                    "sql_type": "INTEGER",
                    "nullable": False,
                    "is_pk": True,
                    "pk_ord": 1,
                    "null_ratio": 0.0,
                    "distinct_count_est": 10,
                }
            ],
        }
    )
    assert legacy_table.approx_fd_clusters == []

    legacy_profile = SourceProfile.model_validate(
        {
            "source_id": "s1",
            "schema_fingerprint": "abc123",
            "table_count": 1,
            "tables": [legacy_table.model_dump(mode="json")],
        }
    )
    assert legacy_profile.query_log_join_hints == []
    assert legacy_profile.query_log_survivorship_hints == []
    assert legacy_profile.query_log_derived_metrics == []

    legacy_overlap = PkContainmentOverlap.model_validate(
        {
            "left_source_id": "s1",
            "left_table_id": "s1:order_items",
            "left_col": "order_id",
            "right_source_id": "s1",
            "right_table_id": "s1:orders",
            "right_col": "order_id",
            "overlap_ratio": 1.0,
            "compared_hashes": 10,
        }
    )
    assert legacy_overlap.sentinel_filtered_count == 0
    assert legacy_overlap.orphan_ratio == 0.0
    assert legacy_overlap.inferred_cardinality is None


def test_sql_comment_sidecar_linear_lexer_resists_redos_and_parses_dialects() -> None:
    """Linear O(N) SQL comment lexer parses PG/Oracle/MSSQL comments and resists unclosed-delimiter ReDoS."""
    import time
    from opendv.sources._sidecar_parsers import parse_sql_comment_sidecar

    sql = (
        b"/* multi\nline */ -- header\n"
        b"COMMENT ON MATERIALIZED VIEW [dbo].[mv_sales] IS E'Daily\\tsales ''rollup''';\n"
        b"COMMENT ON COLUMN `analytics`.`mv_sales`.`amt` IS $tag$Gross $ amount$tag$;\n"
        b"COMMENT ON COLUMN dbo.mv_sales.note IS Q'{Curly {note}}';\n"
        b"COMMENT ON COLUMN dbo.mv_sales.code IS q'!Bang !code!';\n"
        b"COMMENT ON TABLE dbo.mv_sales IS N'National string';\n"
    )
    warns: list[str] = []
    parsed = parse_sql_comment_sidecar(sql, "comments.sql", warns)
    assert warns == []
    assert [p[:3] for p in parsed] == [
        ("dbo.mv_sales", None, "Daily\tsales 'rollup'"),
        ("analytics.mv_sales", "amt", "Gross $ amount"),
        ("dbo.mv_sales", "note", "Curly {note}"),
        ("dbo.mv_sales", "code", "Bang !code"),
        ("dbo.mv_sales", None, "National string"),
    ]

    adversarial_payloads = [
        b"$A$" + (b"$a$a" * 20_000),
        b"Q'[" + (b"q'[a" * 20_000),
        b"Q'{{" + (b"q'{{a" * 20_000),
        b"Q'(" + (b"q'(a" * 20_000),
        b"Q'<" + (b"q'<a" * 20_000),
        b"Q'!" + (b"q'!a" * 20_000),
        b"[" + (b"[\\" * 20_000),
    ]
    t0 = time.perf_counter()
    for idx, payload in enumerate(adversarial_payloads):
        assert parse_sql_comment_sidecar(payload, f"adv_{idx}.sql", []) == []
    assert (time.perf_counter() - t0) < 0.25

    from opendv.grounding.kernel.pii_core import sanitize_untrusted_text

    assert sanitize_untrusted_text("Alpha <!-- internal --> Beta") == "Alpha Beta"
    t1 = time.perf_counter()
    assert sanitize_untrusted_text("<!--" * 30_000).startswith("<!--")
    assert (time.perf_counter() - t1) < 0.25

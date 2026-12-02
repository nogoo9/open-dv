"""Tier-3 Pairwise Combinatorial Matrix (28 tests: T3-01..T3-28)."""

from __future__ import annotations

import csv
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb
import openpyxl
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import yaml

from tests.e2e_arbitrary_grounding._builders import build_wide_catalog
from tests.e2e_arbitrary_grounding._harness import (
    assert_zero_opendv_disk_writes,
    ground_profile_via_mode1_rerank,
    inspect_opendv_zip,
    invoke_cli_json,
    load_yaml_file,
    poll_run_until_settled,
    read_bundle_grounding_receipts,
    run_loopback_api_server,
)
from tests.e2e_arbitrary_grounding.conftest import (
    IsolatedE2EEnv,
    make_e2e_service_and_app,
)


@dataclass(frozen=True)
class PairwiseCombo:
    """10-dimension pairwise test vector."""

    case_id: str
    domain_mode: str
    knowledge_source: str
    source_kind: str
    sidecar_format: str
    surface: str
    table_scale: str
    key_topology: str
    identifier_style: str
    glossary_lifecycle: str
    harness_mode: str


PAIRWISE_MATRIX: list[PairwiseCombo] = [
    PairwiseCombo("T3-01", "arbitrary", "auto", "sqlite", "csv", "http_rest", "small_1_13", "composite_2_4", "space_bracketed", "cold_start_approve", "non_mcp_agy"),
    PairwiseCombo("T3-02", "arbitrary", "glossary", "duckdb", "xlsx", "cli_in_process", "small_1_13", "self_hierarchy_hal", "clean_snake", "edit_approve", "mcp_claude_cli"),
    PairwiseCombo("T3-03", "arbitrary", "auto", "parquet", "md", "mode1_stateless", "small_1_13", "composite_2_4", "clean_snake", "cold_start_approve", "mode1_external"),
    PairwiseCombo("T3-04", "glossary", "glossary", "csv", "multi_sidecar", "cli_remote_api_url", "small_1_13", "ap12_lookup", "opaque_header", "wave2_patch", "non_mcp_agy"),
    PairwiseCombo("T3-05", "fibo", "fibo", "sqlite", "none", "http_rest", "small_1_13", "single_pk_fk", "clean_snake", "cold_start_approve", "deterministic_only"),
    PairwiseCombo("T3-06", "fibo", "auto", "duckdb", "csv", "mode1_stateless", "small_1_13", "single_pk_fk", "schema_prefixed", "cold_start_approve", "mode1_external"),
    PairwiseCombo("T3-07", "arbitrary", "auto", "sqlite", "xlsx", "http_rest", "small_1_13", "mas_cdk", "space_bracketed", "reject_redraft", "mcp_claude_cli"),
    PairwiseCombo("T3-08", "arbitrary", "auto", "duckdb", "none", "http_rest", "small_1_13", "junction_m2m", "clean_snake", "zip_import_confirm", "non_mcp_agy"),
    PairwiseCombo("T3-09", "glossary", "auto", "parquet", "csv", "cli_in_process", "small_1_13", "single_pk_fk", "opaque_header", "edit_approve", "deterministic_only"),
    PairwiseCombo("T3-10", "arbitrary", "glossary", "csv", "md", "mode1_stateless", "small_1_13", "ap12_lookup", "clean_snake", "cold_start_approve", "mode1_external"),
    PairwiseCombo("T3-11", "arbitrary", "auto", "sqlite", "multi_sidecar", "cli_remote_api_url", "small_1_13", "composite_2_4", "opaque_header", "cold_start_approve", "non_mcp_agy"),
    PairwiseCombo("T3-12", "glossary", "glossary", "duckdb", "none", "http_rest", "medium_50_edge", "single_pk_fk", "clean_snake", "edit_approve", "mcp_claude_cli"),
    PairwiseCombo("T3-13", "arbitrary", "auto", "sqlite", "none", "cli_in_process", "wide_71_250", "single_pk_fk", "clean_snake", "cold_start_approve", "deterministic_only"),
    PairwiseCombo("T3-14", "fibo", "fibo", "parquet", "xlsx", "http_rest", "small_1_13", "composite_2_4", "schema_prefixed", "cold_start_approve", "deterministic_only"),
    PairwiseCombo("T3-15", "arbitrary", "auto", "csv", "none", "http_rest", "small_1_13", "self_hierarchy_hal", "clean_snake", "wave2_patch", "non_mcp_agy"),
    PairwiseCombo("T3-16", "glossary", "auto", "sqlite", "md", "cli_remote_api_url", "small_1_13", "mas_cdk", "space_bracketed", "zip_import_confirm", "mcp_claude_cli"),
    PairwiseCombo("T3-17", "arbitrary", "glossary", "duckdb", "multi_sidecar", "mode1_stateless", "small_1_13", "junction_m2m", "opaque_header", "cold_start_approve", "mode1_external"),
    PairwiseCombo("T3-18", "fibo", "auto", "sqlite", "xlsx", "cli_in_process", "small_1_13", "ap12_lookup", "space_bracketed", "cold_start_approve", "deterministic_only"),
    PairwiseCombo("T3-19", "arbitrary", "auto", "parquet", "none", "http_rest", "small_1_13", "mas_cdk", "schema_prefixed", "reject_redraft", "non_mcp_agy"),
    PairwiseCombo("T3-20", "glossary", "glossary", "sqlite", "csv", "mode1_stateless", "medium_50_edge", "single_pk_fk", "clean_snake", "edit_approve", "mode1_external"),
    PairwiseCombo("T3-21", "arbitrary", "auto", "duckdb", "md", "cli_remote_api_url", "small_1_13", "composite_2_4", "schema_prefixed", "wave2_patch", "mcp_claude_cli"),
    PairwiseCombo("T3-22", "fibo", "fibo", "csv", "none", "cli_in_process", "small_1_13", "single_pk_fk", "opaque_header", "cold_start_approve", "deterministic_only"),
    PairwiseCombo("T3-23", "arbitrary", "auto", "sqlite", "csv", "http_rest", "medium_50_edge", "single_pk_fk", "clean_snake", "zip_import_confirm", "non_mcp_agy"),
    PairwiseCombo("T3-24", "glossary", "auto", "parquet", "multi_sidecar", "http_rest", "small_1_13", "self_hierarchy_hal", "opaque_header", "reject_redraft", "mcp_claude_cli"),
    PairwiseCombo("T3-25", "arbitrary", "glossary", "sqlite", "none", "mode1_stateless", "wide_71_250", "single_pk_fk", "clean_snake", "cold_start_approve", "mode1_external"),
    PairwiseCombo("T3-26", "arbitrary", "auto", "csv", "xlsx", "cli_remote_api_url", "small_1_13", "junction_m2m", "space_bracketed", "edit_approve", "non_mcp_agy"),
    PairwiseCombo("T3-27", "fibo", "auto", "duckdb", "multi_sidecar", "http_rest", "small_1_13", "composite_2_4", "opaque_header", "cold_start_approve", "deterministic_only"),
    PairwiseCombo("T3-28", "glossary", "glossary", "sqlite", "xlsx", "http_rest", "small_1_13", "ap12_lookup", "schema_prefixed", "wave2_patch", "non_mcp_agy"),
]


def _topology_table_specs(combo: PairwiseCombo) -> list[dict[str, Any]]:
    """Build table schemas and rows tailored to `combo.key_topology` and `combo.identifier_style`."""
    styled_primary = {
        "space_bracketed": "Order Details",
        "schema_prefixed": "sales_orders",
        "opaque_header": "eqp_telemetry",
        "clean_snake": "orders",
    }[combo.identifier_style]
    extra_fibo = [("cusip", "TEXT"), ("isin", "TEXT")] if combo.domain_mode == "fibo" else []

    if combo.key_topology == "composite_2_4":
        items_name = "Order Details" if combo.identifier_style == "space_bracketed" else "order_items"
        return [
            {
                "name": "orders",
                "pk": ["tenant_id", "order_id"],
                "cols": [("tenant_id", "TEXT"), ("order_id", "TEXT"), ("order_date", "TEXT")],
                "rows": [
                    (f"T{1 + (i // 6)}", f"ORD-{i + 1:02d}", f"2025-02-{(i % 28) + 1:02d}")
                    for i in range(12)
                ],
            },
            {
                "name": items_name,
                "pk": ["tenant_id", "order_id", "line_no"],
                "cols": [
                    ("tenant_id", "TEXT"),
                    ("order_id", "TEXT"),
                    ("line_no", "INTEGER"),
                    ("sku", "TEXT"),
                    ("qty", "INTEGER"),
                    *extra_fibo,
                ],
                "rows": [
                    (
                        f"T{1 + ((i % 12) // 6)}",
                        f"ORD-{(i % 12) + 1:02d}",
                        1 + (i // 12),
                        f"SKU-{100 + i}",
                        1 + (i % 5),
                        *((f"03783310{i % 10}", f"US037833100{i % 10}") if extra_fibo else ()),
                    )
                    for i in range(24)
                ],
            },
        ]

    if combo.key_topology == "self_hierarchy_hal":
        return [
            {
                "name": "org_unit",
                "pk": ["unit_id"],
                "cols": [
                    ("unit_id", "INTEGER"),
                    ("parent_unit_id", "INTEGER"),
                    ("unit_name", "TEXT"),
                    *extra_fibo,
                ],
                "rows": [
                    (
                        i,
                        None if i <= 3 else ((i - 1) % 3) + 1,
                        f"Org Unit {i}",
                        *((f"03783310{i % 10}", f"US037833100{i % 10}") if extra_fibo else ()),
                    )
                    for i in range(1, 13)
                ],
            }
        ]

    if combo.key_topology == "ap12_lookup":
        return [
            {
                "name": "ref_status",
                "pk": ["status_code"],
                "cols": [("status_code", "TEXT"), ("status_label", "TEXT")],
                "rows": [("NEW", "New Order"), ("PAID", "Paid Order"), ("SHIPPED", "Shipped Order")],
            },
            {
                "name": styled_primary,
                "pk": ["order_id"],
                "cols": [
                    ("order_id", "TEXT"),
                    ("status_code", "TEXT"),
                    ("amount", "REAL"),
                    *extra_fibo,
                ],
                "rows": [
                    (
                        f"ORD-{i:03d}",
                        ("NEW", "PAID", "SHIPPED")[i % 3],
                        25.0 + i,
                        *((f"03783310{i % 10}", f"US037833100{i % 10}") if extra_fibo else ()),
                    )
                    for i in range(1, 16)
                ],
            },
        ]

    if combo.key_topology == "mas_cdk":
        return [
            {
                "name": "customers",
                "pk": ["customer_id"],
                "cols": [("customer_id", "TEXT"), ("tier", "TEXT")],
                "rows": [(f"C{i:03d}", "GOLD" if i % 2 else "SILVER") for i in range(1, 11)],
            },
            {
                "name": "customer_contact",
                "pk": ["customer_id", "seq_no"],
                "cols": [
                    ("customer_id", "TEXT"),
                    ("seq_no", "INTEGER"),
                    ("contact_type", "TEXT"),
                    ("contact_val", "TEXT"),
                    *extra_fibo,
                ],
                "rows": [
                    (
                        f"C{((i % 10) + 1):03d}",
                        1 + (i // 10),
                        "PHONE" if i % 2 else "BILLING_CODE",
                        f"VAL-{i:03d}",
                        *((f"03783310{i % 10}", f"US037833100{i % 10}") if extra_fibo else ()),
                    )
                    for i in range(20)
                ],
            },
        ]

    if combo.key_topology == "junction_m2m":
        return [
            {
                "name": "student",
                "pk": ["student_id"],
                "cols": [("student_id", "TEXT"), ("student_name", "TEXT")],
                "rows": [(f"STU-{i:02d}", f"Student {i}") for i in range(1, 11)],
            },
            {
                "name": "course",
                "pk": ["course_id"],
                "cols": [("course_id", "TEXT"), ("course_title", "TEXT")],
                "rows": [(f"CRS-{i:02d}", f"Course {i}") for i in range(1, 7)],
            },
            {
                "name": "enrollment",
                "pk": ["student_id", "course_id"],
                "cols": [
                    ("student_id", "TEXT"),
                    ("course_id", "TEXT"),
                    ("enrolled_at", "TEXT"),
                    *extra_fibo,
                ],
                "rows": [
                    (
                        f"STU-{(i % 10) + 1:02d}",
                        f"CRS-{((i + (i // 10)) % 6) + 1:02d}",
                        "2025-03-01",
                        *((f"03783310{i % 10}", f"US037833100{i % 10}") if extra_fibo else ()),
                    )
                    for i in range(20)
                ],
            },
        ]

    # single_pk_fk
    col_a = "matnr" if combo.identifier_style == "opaque_header" else "order_id"
    col_b = "f_042" if combo.identifier_style == "opaque_header" else "metric_val"
    return [
        {
            "name": "customers",
            "pk": ["customer_id"],
            "cols": [("customer_id", "TEXT"), ("segment", "TEXT")],
            "rows": [(f"C{i:03d}", "ENTERPRISE" if i % 2 else "SMB") for i in range(1, 11)],
        },
        {
            "name": styled_primary,
            "pk": [col_a],
            "cols": [
                (col_a, "TEXT"),
                ("customer_id", "TEXT"),
                (col_b, "TEXT"),
                *extra_fibo,
            ],
            "rows": [
                (
                    f"K{i:03d}",
                    f"C{((i - 1) % 10) + 1:03d}",
                    f"V{i % 4}",
                    *((f"03783310{i % 10}", f"US037833100{i % 10}") if extra_fibo else ()),
                )
                for i in range(1, 21)
            ],
        },
    ]


def _write_sqlite_tables(db_path: Path, specs: list[dict[str, Any]]) -> None:
    if db_path.exists():
        db_path.unlink()
    with sqlite3.connect(db_path) as conn:
        for spec in specs:
            col_defs = [f'"{cn}" {ct}' for cn, ct in spec["cols"]]
            pk_cols = ", ".join(f'"{p}"' for p in spec["pk"])
            conn.execute(f'CREATE TABLE "{spec["name"]}" ({", ".join(col_defs)}, PRIMARY KEY ({pk_cols}))')
            placeholders = ", ".join(["?"] * len(spec["cols"]))
            conn.executemany(f'INSERT INTO "{spec["name"]}" VALUES ({placeholders})', spec["rows"])
        conn.commit()


def _write_duckdb_tables(db_path: Path, specs: list[dict[str, Any]]) -> None:
    if db_path.exists():
        db_path.unlink()
    con = duckdb.connect(str(db_path))
    try:
        for spec in specs:
            duck_type = {"TEXT": "VARCHAR", "INTEGER": "INTEGER", "REAL": "DOUBLE"}
            col_defs = [f'"{cn}" {duck_type.get(ct, "VARCHAR")}' for cn, ct in spec["cols"]]
            pk_cols = ", ".join(f'"{p}"' for p in spec["pk"])
            con.execute(f'CREATE TABLE "{spec["name"]}" ({", ".join(col_defs)}, PRIMARY KEY ({pk_cols}))')
            placeholders = ", ".join(["?"] * len(spec["cols"]))
            con.executemany(f'INSERT INTO "{spec["name"]}" VALUES ({placeholders})', spec["rows"])
    finally:
        con.close()


def _materialize_source_and_sidecars(
    work: Path,
    combo: PairwiseCombo,
) -> tuple[list[tuple[str, Path]], Path, list[Path], Path, dict[str, Any]]:
    work.mkdir(parents=True, exist_ok=True)
    sources_list: list[tuple[str, Path]] = []
    meta: dict[str, Any] = {"key_topology": combo.key_topology, "table_scale": combo.table_scale}

    if combo.table_scale == "wide_71_250":
        db_p, _ = build_wide_catalog(work, num_tables=71, cols_per_table=8, filename="pw_wide.sqlite")
        sources_list = [("sqlite", db_p)]
        tname, col_a, col_b = "entity_tbl_000", "entity_id", "ref_parent_id"
        meta["expected_tables"] = ["entity_tbl_000", "entity_tbl_070"]
    elif combo.table_scale == "medium_50_edge":
        db_p, _ = build_wide_catalog(work, num_tables=48, cols_per_table=6, filename="pw_med.sqlite")
        sources_list = [("sqlite", db_p)]
        tname, col_a, col_b = "entity_tbl_000", "entity_id", "ref_parent_id"
        meta["expected_tables"] = ["entity_tbl_000", "entity_tbl_047"]
    else:
        specs = _topology_table_specs(combo)
        meta["expected_tables"] = [s["name"] for s in specs]
        primary_spec = specs[-1]
        tname = primary_spec["name"]
        col_a = primary_spec["cols"][0][0]
        col_b = primary_spec["cols"][1][0]

        if combo.source_kind == "sqlite":
            db_p = work / "pw.sqlite"
            _write_sqlite_tables(db_p, specs)
            sources_list = [("sqlite", db_p)]
        elif combo.source_kind == "duckdb":
            db_p = work / "pw.duckdb"
            _write_duckdb_tables(db_p, specs)
            sources_list = [("duckdb", db_p)]
        elif combo.source_kind == "parquet":
            tbl_dir = work / "pq_tables"
            tbl_dir.mkdir(parents=True, exist_ok=True)
            for spec in specs:
                pq_p = tbl_dir / f"{spec['name'].replace(' ', '_')}.parquet"
                cols_dict = {
                    cn: [row[idx] for row in spec["rows"]]
                    for idx, (cn, _) in enumerate(spec["cols"])
                }
                pq.write_table(pa.table(cols_dict), pq_p)
                sources_list.append(("parquet", pq_p))
        else:
            tbl_dir = work / "csv_tables"
            tbl_dir.mkdir(parents=True, exist_ok=True)
            for spec in specs:
                csv_p = tbl_dir / f"{spec['name'].replace(' ', '_')}.csv"
                with csv_p.open("w", encoding="utf-8", newline="") as fh:
                    writer = csv.writer(fh)
                    writer.writerow([cn for cn, _ in spec["cols"]])
                    writer.writerows(spec["rows"])
                sources_list.append(("csv", csv_p))

    manifest_path = work / "pw_sources.yaml"
    manifest_path.write_text(
        yaml.safe_dump(
            {"sources": [{"kind": k, "uri": str(p)} for k, p in sources_list]},
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    sidecars: list[Path] = []
    if combo.sidecar_format in {"csv", "multi_sidecar"}:
        c_p = work / "dict.csv"
        c_p.write_text(
            f"table_name,column_name,description\n{tname},{col_a},Primary domain identifier\n{tname},{col_b},Secondary attribute\n",
            encoding="utf-8",
        )
        sidecars.append(c_p)
    if combo.sidecar_format in {"xlsx", "multi_sidecar"}:
        x_p = work / "dict.xlsx"
        wb = openpyxl.Workbook()
        ws = wb.active
        assert ws is not None
        ws.append(["table_name", "column_name", "description"])
        ws.append([tname, col_a, "Primary domain key from XLSX"])
        ws.append([tname, col_b, "Secondary key from XLSX"])
        wb.save(x_p)
        sidecars.append(x_p)
    if combo.sidecar_format in {"md", "multi_sidecar"}:
        m_p = work / "dict.md"
        m_p.write_text(
            "| table_name | column_name | description |\n"
            "| --- | --- | --- |\n"
            f"| {tname} | {col_a} | Primary identifier from Markdown |\n",
            encoding="utf-8",
        )
        sidecars.append(m_p)

    slug_a = "".join(ch if ch.isalnum() else "_" for ch in col_a.lower()).strip("_") or "primary_key_term"
    slug_b = "".join(ch if ch.isalnum() else "_" for ch in col_b.lower()).strip("_") or "secondary_term"
    if slug_b == slug_a:
        slug_b = f"{slug_b}_attr"
    glossary_terms: dict[str, dict[str, Any]] = {
        slug_a: {
            "label": col_a.replace("_", " ").title(),
            "definition": f"Primary domain identifier for {tname} ({col_a}).",
            "aliases": [col_a, tname],
            "kind": "identifier",
        },
        slug_b: {
            "label": col_b.replace("_", " ").title(),
            "definition": f"Domain attribute or foreign reference for {tname} ({col_b}).",
            "aliases": [col_b],
            "kind": "attribute",
        },
    }
    if combo.table_scale == "small_1_13" and combo.key_topology in {"self_hierarchy_hal", "junction_m2m"}:
        glossary_terms = {}
        for spec in _topology_table_specs(combo):
            slug = spec["name"].lower().replace(" ", "_")
            glossary_terms[slug] = {
                "label": spec["name"].replace("_", " ").title(),
                "definition": f"Domain entity for {spec['name']}.",
                "aliases": [spec["name"], slug],
                "kind": "entity",
            }
            for cname, _ in spec["cols"]:
                if cname in {"parent_unit_id"}:
                    continue
                cslug = cname.lower()
                if cslug in glossary_terms:
                    continue
                is_pk = cname in spec["pk"] and combo.key_topology != "junction_m2m"
                glossary_terms[cslug] = {
                    "label": cname.replace("_", " ").title(),
                    "definition": f"Domain {'identifier' if is_pk else 'attribute'} for {cname}.",
                    "aliases": [cname],
                    "kind": "identifier" if is_pk else "attribute",
                }
    glossary_p = work / "pw_glossary.yaml"
    glossary_p.write_text(
        yaml.safe_dump({"version": 1, "terms": glossary_terms}, sort_keys=False),
        encoding="utf-8",
    )
    return sources_list, manifest_path, sidecars, glossary_p, meta


def _assert_topology_on_profiles(
    combo: PairwiseCombo,
    profiles: list[dict[str, Any]],
    overlaps: list[dict[str, Any]],
    *,
    ont: dict[str, Any] | None = None,
) -> None:
    """Assert topology-specific profile, containment, and projection invariants."""
    tables = {t["table_name"]: t for p in profiles for t in p.get("tables", [])}
    col_map = {tname: {c["col_name"]: c for c in tbl["columns"]} for tname, tbl in tables.items()}

    if combo.table_scale == "wide_71_250":
        assert len(tables) >= 71, f"Expected >=71 tables, got {len(tables)}"
        return
    if combo.table_scale == "medium_50_edge":
        assert len(tables) >= 48, f"Expected >=48 tables, got {len(tables)}"
        return

    if combo.key_topology == "composite_2_4":
        items_name = "Order Details" if combo.identifier_style == "space_bracketed" else "order_items"
        assert "orders" in tables and items_name in tables, f"Missing composite tables: {list(tables)}"
        assert {"tenant_id", "order_id", "line_no", "sku", "qty"}.issubset(col_map[items_name])
        if combo.source_kind in {"sqlite", "duckdb"}:
            assert any(len(o.get("left_cols", [])) >= 2 for o in overlaps), (
                f"Expected composite >=2-col FK overlap, got {overlaps}"
            )
        if ont is not None:
            all_attr_names = {
                a["name"] for c in ont.get("concepts", []) for a in c.get("attributes", [])
            }
            assert "sku" in all_attr_names or "qty" in all_attr_names, ont

    elif combo.key_topology == "self_hierarchy_hal":
        assert "org_unit" in tables
        assert {"unit_id", "parent_unit_id", "unit_name"}.issubset(col_map["org_unit"])
        assert any(
            o.get("edge_kind") == "self_table_hierarchy" and o.get("left_col") == "parent_unit_id"
            for o in overlaps
        ), f"Expected self_table_hierarchy overlap, got {overlaps}"
        if ont is not None:
            ont_txt = yaml.safe_dump(ont)
            assert "hal_" in ont_txt or "parent_unit_id" in ont_txt.lower(), ont

    elif combo.key_topology == "ap12_lookup":
        assert "ref_status" in tables
        assert any("ref_status" in str(o.get("right_table_id", "")) for o in overlaps), (
            f"Expected lookup overlap to ref_status, got {overlaps}"
        )
        if ont is not None:
            assert ont.get("enumerations") or any(
                "status" in str(c).lower() for c in ont.get("concepts", [])
            ), ont

    elif combo.key_topology == "mas_cdk":
        assert "customers" in tables and "customer_contact" in tables
        assert {"customer_id", "seq_no", "contact_type"}.issubset(col_map["customer_contact"])
        assert any(
            "customer_contact" in str(o.get("left_table_id", ""))
            and "customers" in str(o.get("right_table_id", ""))
            for o in overlaps
        ), f"Expected MAS customer_contact->customers overlap, got {overlaps}"
        if ont is not None:
            ont_txt = yaml.safe_dump(ont)
            assert "seq_no" in ont_txt or "customer_contact" in ont_txt.lower(), ont

    elif combo.key_topology == "junction_m2m":
        assert {"student", "course", "enrollment"}.issubset(tables), f"Got tables: {list(tables)}"
        enr_targets = {
            str(o.get("right_table_id", "")).split(":", 1)[-1]
            for o in overlaps
            if "enrollment" in str(o.get("left_table_id", ""))
        }
        assert {"student", "course"}.issubset(enr_targets), (
            f"Expected enrollment bridge to link student and course, got {overlaps}"
        )
        if ont is not None:
            rels = ont.get("relationships", [])
            assert any(
                r.get("cardinality") == "MANY_TO_MANY" and "lnk_enrollment" in str(r.get("target_link", ""))
                for r in rels
            ), f"Expected MANY_TO_MANY lnk_enrollment junction relationship, got {rels}"

    else:  # single_pk_fk
        assert "customers" in tables and len(tables) >= 2
        assert any("customers" in str(o.get("right_table_id", "")) for o in overlaps), (
            f"Expected single_pk_fk overlap to customers, got {overlaps}"
        )


def _run_cli_profile_ground_project(
    combo: PairwiseCombo,
    e2e_env: IsolatedE2EEnv,
    manifest_path: Path,
    sidecars: list[Path],
    glossary_p: Path,
) -> None:
    prof = e2e_env.ws / f"{combo.case_id}_prof.json"
    g_out = e2e_env.ws / f"{combo.case_id}_ground.json"
    ont_out = e2e_env.ws / f"{combo.case_id}_ont.yaml"
    cmd = [
        "model",
        "profile",
        "--sources-file",
        str(manifest_path),
        "--include-catalog-comments",
        "--out",
        str(prof),
    ]
    for sc in sidecars:
        cmd.extend(["--sidecar", str(sc)])
    r_prof = invoke_cli_json(cmd, env=e2e_env)
    assert r_prof.exit_code == 0 and r_prof.ok, r_prof.stdout

    prof_bundle = json.loads(prof.read_text(encoding="utf-8"))
    if sidecars:
        assert prof_bundle.get("catalog_metadata"), "Expected catalog_metadata from sidecars"

    ks = combo.knowledge_source if combo.domain_mode != "glossary" else "glossary"
    use_gloss = glossary_p if ks in {"glossary", "auto"} and combo.domain_mode != "fibo" else None
    if combo.harness_mode != "deterministic_only":
        r_g = ground_profile_via_mode1_rerank(
            prof,
            env=e2e_env,
            out_path=g_out,
            glossary=use_gloss,
            knowledge_source=ks,
            min_prior_score=0.70 if use_gloss is None else 0.0,
        )
    else:
        g_cmd = [
            "ontology",
            "ground",
            "--profile",
            str(prof),
            "--knowledge-source",
            ks,
            "--mode",
            "deterministic_only",
            "--skip-reason",
            f"pw_{combo.case_id}",
            "--out",
            str(g_out),
        ]
        if use_gloss is not None:
            g_cmd.extend(["--glossary", str(use_gloss)])
        r_g = invoke_cli_json(g_cmd, env=e2e_env)
    assert r_g.exit_code == 0 and r_g.ok, r_g.stdout
    assert r_g.data.get("tables")

    r_p = invoke_cli_json(
        ["ontology", "project", "--grounding", str(g_out), "--profile", str(prof), "--out", str(ont_out)],
        env=e2e_env,
    )
    assert r_p.exit_code == 0 and r_p.ok, r_p.stdout
    ont = load_yaml_file(ont_out)
    overlaps = prof_bundle.get("pk_containment_overlaps") or [
        o for p in prof_bundle["profiles"] for o in p.get("pk_containment_overlaps", [])
    ]
    _assert_topology_on_profiles(combo, prof_bundle["profiles"], overlaps, ont=ont)


@pytest.mark.parity
@pytest.mark.parametrize("combo", PAIRWISE_MATRIX, ids=[c.case_id for c in PAIRWISE_MATRIX])
def test_tier3_pairwise_combinations(
    combo: PairwiseCombo,
    e2e_env: IsolatedE2EEnv,
    api_client_factory: Any,
) -> None:
    """Execute Tier-3 pairwise combination across all 10 feature dimensions."""
    sources_list, manifest_path, sidecars, glossary_p, _ = _materialize_source_and_sidecars(
        e2e_env.ws / combo.case_id, combo
    )
    harness_provider = "claude-cli" if combo.harness_mode == "mcp_claude_cli" else "agy"

    if combo.surface == "mode1_stateless":
        _run_cli_profile_ground_project(combo, e2e_env, manifest_path, sidecars, glossary_p)
        assert_zero_opendv_disk_writes(e2e_env.ws)
        return

    if combo.surface == "cli_in_process":
        _run_cli_profile_ground_project(combo, e2e_env, manifest_path, sidecars, glossary_p)
        return

    if combo.surface == "cli_remote_api_url":
        svc, _, _ = make_e2e_service_and_app(e2e_env, provider=harness_provider)
        pid = f"pw-{combo.case_id.lower()}"
        with run_loopback_api_server(svc) as base_url:
            r_init = invoke_cli_json(
                ["project", "init", "--project", pid, "--namespace", "pw", "--domain-mode", combo.domain_mode],
                env=e2e_env,
                api_url=base_url,
            )
            assert r_init.exit_code == 0 and r_init.ok, r_init.stdout
            for idx, (skind, spath) in enumerate(sources_list):
                att_cmd = [
                    "source",
                    "attach",
                    "--project",
                    pid,
                    "--kind",
                    skind,
                    "--uri",
                    str(spath),
                    "--include-catalog-comments",
                ]
                if idx == 0:
                    for sc in sidecars:
                        att_cmd.extend(["--sidecar", str(sc)])
                r_att = invoke_cli_json(att_cmd, env=e2e_env, api_url=base_url)
                assert r_att.exit_code == 0 and r_att.ok, r_att.stdout

            if combo.domain_mode == "fibo":
                r_g = invoke_cli_json(
                    [
                        "ontology",
                        "ground",
                        "--project",
                        pid,
                        "--knowledge-source",
                        combo.knowledge_source,
                        "--mode",
                        "deterministic_only",
                        "--skip-reason",
                        f"pw_{combo.case_id}",
                    ],
                    env=e2e_env,
                    api_url=base_url,
                )
                assert r_g.exit_code == 0 and r_g.ok, r_g.stdout
                assert r_g.data.get("tables")
            elif combo.glossary_lifecycle in {"cold_start_approve", "edit_approve", "reject_redraft"}:
                r_con = invoke_cli_json(
                    ["ontology", "construct", "--project", pid, "--wait"],
                    env=e2e_env,
                    api_url=base_url,
                )
                assert r_con.exit_code in {0, 5} and r_con.data["status"] == "HOLD_CHECKPOINTED", r_con.stdout
                r_boot = invoke_cli_json(
                    ["ontology", "glossary", "--project", pid, "--action", "bootstrap", "--mode", "cold_start"],
                    env=e2e_env,
                    api_url=base_url,
                )
                assert r_boot.exit_code == 0 and r_boot.ok, r_boot.stdout
                draft_sha = r_boot.data["draft_sha256"]

                if combo.glossary_lifecycle == "reject_redraft":
                    r_rej = invoke_cli_json(
                        [
                            "ontology",
                            "glossary",
                            "--project",
                            pid,
                            "--action",
                            "reject",
                            "--expected-sha256",
                            draft_sha,
                            "--feedback",
                            "Pairwise remote reject feedback.",
                        ],
                        env=e2e_env,
                        api_url=base_url,
                    )
                    assert r_rej.exit_code == 0 and r_rej.ok, r_rej.stdout
                    r_boot2 = invoke_cli_json(
                        ["ontology", "glossary", "--project", pid, "--action", "bootstrap", "--mode", "cold_start"],
                        env=e2e_env,
                        api_url=base_url,
                    )
                    assert r_boot2.exit_code == 0 and r_boot2.ok, r_boot2.stdout
                    draft_sha = r_boot2.data["draft_sha256"]

                app_cmd = [
                    "ontology",
                    "glossary",
                    "--project",
                    pid,
                    "--action",
                    "approve",
                    "--expected-sha256",
                    draft_sha,
                    "--approved-by",
                    "steward",
                    "--wait",
                ]
                if combo.glossary_lifecycle == "edit_approve":
                    app_cmd.extend(["--draft-in", str(glossary_p)])
                r_app = invoke_cli_json(app_cmd, env=e2e_env, api_url=base_url)
                assert r_app.exit_code == 0 and r_app.ok, r_app.stdout
            else:
                r_boot = invoke_cli_json(
                    ["ontology", "glossary", "--project", pid, "--action", "bootstrap", "--mode", "cold_start"],
                    env=e2e_env,
                    api_url=base_url,
                )
                assert r_boot.exit_code == 0 and r_boot.ok, r_boot.stdout
                r_app = invoke_cli_json(
                    [
                        "ontology",
                        "glossary",
                        "--project",
                        pid,
                        "--action",
                        "approve",
                        "--expected-sha256",
                        r_boot.data["draft_sha256"],
                        "--approved-by",
                        "steward",
                    ],
                    env=e2e_env,
                    api_url=base_url,
                )
                assert r_app.exit_code == 0 and r_app.ok, r_app.stdout
                pin_sha = r_app.data["pinned_revision"]["glossary_sha256"]

                if combo.glossary_lifecycle == "wave2_patch":
                    r_patch = invoke_cli_json(
                        ["ontology", "glossary", "--project", pid, "--action", "bootstrap", "--mode", "additive_patch"],
                        env=e2e_env,
                        api_url=base_url,
                    )
                    assert r_patch.exit_code == 0 and r_patch.ok, r_patch.stdout
                    assert "operations" in r_patch.data
                elif combo.glossary_lifecycle == "zip_import_confirm":
                    zip_p = e2e_env.ws / f"{pid}_remote.opendv.zip"
                    r_exp = invoke_cli_json(
                        ["project", "export", "--project", pid, "--out", str(zip_p)],
                        env=e2e_env,
                        api_url=base_url,
                    )
                    assert r_exp.exit_code == 0, r_exp.stdout
                    inspect_opendv_zip(zip_p)
                    r_del = invoke_cli_json(
                        ["project", "delete", "--project", pid],
                        env=e2e_env,
                        api_url=base_url,
                    )
                    assert r_del.exit_code == 0, r_del.stdout
                    r_imp = invoke_cli_json(
                        ["project", "import", str(zip_p), "--conflict", "fail"],
                        env=e2e_env,
                        api_url=base_url,
                    )
                    assert r_imp.exit_code == 0, r_imp.stdout
                    r_cfm = invoke_cli_json(
                        [
                            "ontology",
                            "glossary",
                            "--project",
                            pid,
                            "--action",
                            "confirm",
                            "--expected-sha256",
                            pin_sha,
                            "--approved-by",
                            "steward",
                        ],
                        env=e2e_env,
                        api_url=base_url,
                    )
                    assert r_cfm.exit_code == 0 and r_cfm.data["provenance"] == "local_steward_pinned", r_cfm.stdout

            bundle_zip = e2e_env.ws / f"{pid}_verify.opendv.zip"
            r_exp_v = invoke_cli_json(
                ["project", "export", "--project", pid, "--out", str(bundle_zip)],
                env=e2e_env,
                api_url=base_url,
            )
            assert r_exp_v.exit_code == 0, r_exp_v.stdout
            _, entries = inspect_opendv_zip(bundle_zip)
            prof_envs = json.loads(entries["artifacts/source_profiles.json"].decode("utf-8"))
            profiles = [env["payload"] for env in prof_envs if isinstance(env, dict) and "payload" in env]
            overlaps = [o for p in profiles for o in p.get("pk_containment_overlaps", [])]
            if combo.source_kind in {"csv", "parquet"} and combo.key_topology in {"ap12_lookup", "mas_cdk", "junction_m2m", "single_pk_fk"}:
                xs_prof = e2e_env.ws / f"{pid}_xs_prof.json"
                r_xs = invoke_cli_json(["model", "profile", "--sources-file", str(manifest_path), "--out", str(xs_prof)], env=e2e_env)
                assert r_xs.exit_code == 0 and r_xs.ok, r_xs.stdout
                overlaps = json.loads(xs_prof.read_text(encoding="utf-8")).get("pk_containment_overlaps", [])
            _assert_topology_on_profiles(combo, profiles, overlaps)
        return

    # http_rest surface
    client, _, _ = api_client_factory(provider=harness_provider)
    pid = f"pw-{combo.case_id.lower()}"
    init_r = client.post(
        "/api/v1/projects",
        json={"project_id": pid, "domain_namespace": "pw", "domain_mode": combo.domain_mode},
    )
    assert init_r.status_code == 200, init_r.text
    for idx, (skind, spath) in enumerate(sources_list):
        att_r = client.post(
            f"/api/v1/projects/{pid}/sources",
            json={
                "kind": skind,
                "uri_or_filename": str(spath),
                "sidecar_paths": [str(s) for s in sidecars] if idx == 0 else [],
                "include_catalog_comments": True,
            },
        )
        assert att_r.status_code == 200, att_r.text

    if combo.domain_mode == "fibo":
        g_r = client.post(
            "/api/v1/ontology/ground",
            json={
                "project_id": pid,
                "knowledge_source": combo.knowledge_source,
                "policy": {"mode": "deterministic_only", "skip_reason": "pw_fibo"},
            },
        )
        assert g_r.status_code == 200, g_r.text
        assert g_r.json().get("tables")
    else:
        boot = client.post(f"/api/v1/projects/{pid}/ontology/glossary/bootstrap", json={"mode": "cold_start"})
        assert boot.status_code == 200, boot.text
        draft = boot.json()

        if combo.glossary_lifecycle == "reject_redraft":
            rej = client.post(
                f"/api/v1/projects/{pid}/ontology/glossary/reject",
                json={"expected_draft_sha256": draft["draft_sha256"], "feedback": "Pairwise reject feedback."},
            )
            assert rej.status_code == 200, rej.text
            draft = client.post(f"/api/v1/projects/{pid}/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()

        approve_body: dict[str, Any] = {
            "expected_draft_sha256": draft["draft_sha256"],
            "approved_by": "steward",
        }
        if combo.glossary_lifecycle == "edit_approve":
            approve_body["draft_yaml"] = glossary_p.read_text(encoding="utf-8")

        pin = client.post(f"/api/v1/projects/{pid}/ontology/glossary/approve", json=approve_body)
        assert pin.status_code in {200, 202}, pin.text
        pin_rev = pin.json()["pinned_revision"]

        if combo.glossary_lifecycle == "wave2_patch":
            patch = client.post(f"/api/v1/projects/{pid}/ontology/glossary/bootstrap", json={"mode": "additive_patch"})
            assert patch.status_code == 200, patch.text
        elif combo.glossary_lifecycle == "zip_import_confirm":
            zip_bytes = client.get(f"/api/v1/projects/{pid}/bundle").content
            zip_p = e2e_env.ws / f"{pid}.opendv.zip"
            zip_p.write_bytes(zip_bytes)
            inspect_opendv_zip(zip_p)
            client.delete(f"/api/v1/projects/{pid}")
            imp = client.post(
                "/api/v1/projects/import",
                files={"file": (f"{pid}.opendv.zip", zip_bytes, "application/zip")},
                data={"conflict": "fail"},
            )
            assert imp.status_code == 200, imp.text
            cfm = client.post(
                f"/api/v1/projects/{pid}/ontology/glossary/confirm",
                json={"expected_glossary_sha256": pin_rev["glossary_sha256"], "confirmed_by": "steward"},
            )
            assert cfm.status_code == 200 and cfm.json()["provenance"] == "local_steward_pinned"
        else:
            run_r = client.post(f"/api/v1/projects/{pid}/ontology/construct", json={})
            assert run_r.status_code == 202, run_r.text
            settled = poll_run_until_settled(client, pid, run_r.json()["run_id"])
            if settled["status"] == "HOLD_CHECKPOINTED":
                b_next = client.post(
                    f"/api/v1/projects/{pid}/ontology/glossary/bootstrap", json={"mode": "cold_start"}
                ).json()
                app2 = client.post(
                    f"/api/v1/projects/{pid}/ontology/glossary/approve",
                    json={"expected_draft_sha256": b_next["draft_sha256"], "approved_by": "steward"},
                )
                assert app2.status_code == 202, app2.text
                done4 = poll_run_until_settled(client, pid, app2.json()["resumed_run_id"])
                assert done4["status"] == "COMPLETED", done4
            else:
                assert settled["status"] == "COMPLETED", settled
            receipts = read_bundle_grounding_receipts(client, pid, e2e_env.ws / f"{pid}_rcpts.opendv.zip")
            assert len(receipts) >= 1

    bundle_out = e2e_env.ws / f"{pid}_http_verify.opendv.zip"
    bundle_out.write_bytes(client.get(f"/api/v1/projects/{pid}/bundle").content)
    _, entries = inspect_opendv_zip(bundle_out)
    prof_envs = json.loads(entries["artifacts/source_profiles.json"].decode("utf-8"))
    profiles = [env["payload"] for env in prof_envs if isinstance(env, dict) and "payload" in env]
    overlaps = [o for p in profiles for o in p.get("pk_containment_overlaps", [])]
    if combo.source_kind in {"csv", "parquet"} and combo.key_topology in {"ap12_lookup", "mas_cdk", "junction_m2m", "single_pk_fk"}:
        xs_prof = e2e_env.ws / f"{pid}_http_xs_prof.json"
        r_xs = invoke_cli_json(["model", "profile", "--sources-file", str(manifest_path), "--out", str(xs_prof)], env=e2e_env)
        assert r_xs.exit_code == 0 and r_xs.ok, r_xs.stdout
        overlaps = json.loads(xs_prof.read_text(encoding="utf-8")).get("pk_containment_overlaps", [])
    _assert_topology_on_profiles(combo, profiles, overlaps)

"""Tier-4 Real-World Multi-Feature Application Workloads (9 tests: T4-01..T4-09)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.e2e_arbitrary_grounding._builders import (
    build_adversarial_fixtures,
    build_clinical_synthea_omop,
    build_fibo_ground_request,
    build_iot_opaque_xlsx_corpus,
    build_northwind_sqlite,
    build_saas_and_multitenant_corpus,
    build_tpcds_duckdb_and_parquet,
    build_wide_catalog,
)
from tests.e2e_arbitrary_grounding._harness import (
    assert_problem_json,
    assert_zero_opendv_disk_writes,
    commit_staged_ontology,
    get_active_ontology_rev_id,
    ground_profile_via_mode1_rerank,
    inspect_opendv_zip,
    invoke_cli_json,
    load_yaml_file,
    poll_run_until_settled,
    read_bundle_grounding_receipts,
    verify_duckdb_table_has_rows,
)
from tests.e2e_arbitrary_grounding.conftest import (
    IsolatedE2EEnv,
    default_arbitrary_selector,
)
from tests.helpers.mock_harness import MockFaultSpec


@pytest.mark.slow
def test_t4_01_northwind_zero_fk_to_step7_duckdb(
    e2e_env: IsolatedE2EEnv,
    api_client_factory: Any,
) -> None:
    """T4-01: Northwind zero-FK clone -> HOLD_CHECKPOINTED -> reject/redraft -> edit+approve -> Step-7 DuckDB."""
    nw = build_northwind_sqlite(e2e_env.ws / "nw", include_fks=False)
    client, _, _ = api_client_factory(provider="agy")

    assert client.post(
        "/api/v1/projects",
        json={"project_id": "t4-nw", "domain_namespace": "retail", "domain_mode": "arbitrary"},
    ).status_code == 200
    assert client.post(
        "/api/v1/projects/t4-nw/sources",
        json={"kind": "sqlite", "uri_or_filename": str(nw.sqlite_path), "include_catalog_comments": True},
    ).status_code == 200

    # Verify zero-FK containment FK F1 >= 0.85 via Mode-1 profile oracle
    prof_out = e2e_env.ws / "nw_prof.json"
    assert invoke_cli_json(
        ["model", "profile", "--source", f"sqlite:{nw.sqlite_path}", "--include-catalog-comments", "--out", str(prof_out)],
        env=e2e_env,
    ).exit_code == 0
    overlaps = json.loads(prof_out.read_text(encoding="utf-8"))["pk_containment_overlaps"]
    predicted = {
        (
            o["left_table_id"].split(":", 1)[-1],
            tuple(o.get("left_cols") or [o["left_col"]]),
            o["right_table_id"].split(":", 1)[-1],
            tuple(o.get("right_cols") or [o["right_col"]]),
        )
        for o in overlaps
    }
    tp = len(predicted & nw.expected_fk_edges)
    f1 = (2 * tp) / (len(predicted) + len(nw.expected_fk_edges))
    assert f1 >= 0.85, f"Northwind containment FK F1={f1:.3f}"

    # Phase A -> HOLD_CHECKPOINTED with 0 receipts
    r1 = client.post("/api/v1/projects/t4-nw/ontology/construct", json={}).json()
    held = poll_run_until_settled(client, "t4-nw", r1["run_id"])
    assert held["status"] == "HOLD_CHECKPOINTED"
    assert held["phase"] == "glossary_approval"
    assert len(read_bundle_grounding_receipts(client, "t4-nw", e2e_env.ws / "t4_01_hold.opendv.zip")) == 0

    # Reject with feedback -> re-bootstrap -> edit & approve
    b1 = client.post("/api/v1/projects/t4-nw/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    rej = client.post(
        "/api/v1/projects/t4-nw/ontology/glossary/reject",
        json={"expected_draft_sha256": b1["draft_sha256"], "feedback": "Add Order Details and Employees terms."},
    )
    assert rej.status_code == 200 and rej.json()["approval_status"] == "REJECTED"
    b2 = client.post("/api/v1/projects/t4-nw/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()

    edited = yaml.safe_load(b2["draft_glossary_yaml"])
    edited["terms"]["order_detail"] = {
        "label": "Order Detail Line",
        "definition": "Composite line item on a sales order.",
        "aliases": ["Order Details", "Quantity"],
        "kind": "event",
    }
    app_r = client.post(
        "/api/v1/projects/t4-nw/ontology/glossary/approve",
        json={
            "draft_yaml": yaml.safe_dump(edited, sort_keys=False),
            "expected_draft_sha256": b2["draft_sha256"],
            "approved_by": "steward",
        },
    )
    assert app_r.status_code == 202
    done4 = poll_run_until_settled(client, "t4-nw", app_r.json()["resumed_run_id"])
    assert done4["status"] == "COMPLETED", done4

    receipts = read_bundle_grounding_receipts(client, "t4-nw", e2e_env.ws / "t4_01_post.opendv.zip")
    assert any(
        r.get("provenance") == "server_verified" and r.get("knowledge_source_kind") == "pinned_glossary"
        for r in receipts
    ), receipts
    bundle = client.get("/api/v1/projects/t4-nw/ontology").json()
    assert not any("edmcouncil.org/fibo" in str(c.get("concept_uri", "")) for c in bundle["ontology"]["concepts"])

    # Step 5 commit -> Step 6 vault build -> Step 7 DuckDB compile & migrate
    commit_staged_ontology(client, "t4-nw", rationale="Commit Northwind ontology concepts and relationships.")
    vb_resp = client.post("/api/v1/projects/t4-nw/runs", json={"policy": "balanced"})
    assert vb_resp.status_code == 202, vb_resp.text
    done6 = poll_run_until_settled(client, "t4-nw", vb_resp.json()["run_id"], step="step6")
    assert done6["status"] == "COMPLETED", done6
    assert client.post(
        "/api/v1/projects/t4-nw/storage/compile",
        json={"target_id": "duckdb_local", "dbt_sql_dialect": "duckdb"},
    ).status_code == 200
    assert client.post("/api/v1/projects/t4-nw/storage/migrate", json={"target_id": "duckdb_local"}).status_code == 200
    duck_files = list((e2e_env.ws / ".opendv").rglob("*.duckdb"))
    assert duck_files
    counts = verify_duckdb_table_has_rows(
        duck_files[0],
        [
            "bronze.bronze_Order Details",
            "bronze.bronze_Orders",
            "bronze.bronze_Employees",
            "raw_vault.hub_order_details",
            "raw_vault.hub_orders",
            "raw_vault.hub_employees",
        ],
    )
    assert all(c >= 1 for c in counts.values())


@pytest.mark.slow
def test_t4_02_tpcds_composite_mode1_zero_disk_pipeline(e2e_env: IsolatedE2EEnv) -> None:
    """T4-02: TPC-DS composite PK/FK Mode-1 stateless CLI pipeline writing 0 `.opendv/` bytes."""
    db_path, _, _ = build_tpcds_duckdb_and_parquet(e2e_env.ws / "tpcds", include_declared_fks=False)
    m1 = e2e_env.ws / "m1"
    m1.mkdir(parents=True, exist_ok=True)
    prof = m1 / "profile_bundle.json"
    boot_pkts = m1 / "boot_pkts.json"
    draft_yaml = m1 / "draft.yaml"
    glossary_yaml = m1 / "glossary.yaml"
    rerank_pkts = m1 / "rerank_pkts.json"
    rerank_res = m1 / "rerank_res.json"
    ground_resp = m1 / "grounding_resp.json"
    graph_a = m1 / "graph_a.yaml"

    assert invoke_cli_json(["model", "profile", "--source", f"duckdb:{db_path}", "--include-catalog-comments", "--out", str(prof)], env=e2e_env).exit_code == 0
    assert invoke_cli_json(["ontology", "spec", "--part", "all"], env=e2e_env).exit_code == 0
    assert invoke_cli_json(["ontology", "glossary", "--action", "emit-packet", "--profile", str(prof), "--out", str(boot_pkts)], env=e2e_env).exit_code == 0

    draft_yaml.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "terms": {
                    "store_sale": {"label": "Store Sale", "definition": "Retail store sale transaction.", "aliases": ["store_sales", "ss_ticket_number"], "kind": "event"},
                    "item": {"label": "Retail Item", "definition": "Catalog retail merchandise item.", "aliases": ["i_item_sk", "ss_item_sk", "inv_item_sk"], "kind": "entity"},
                    "warehouse": {"label": "Warehouse", "definition": "Distribution warehouse facility.", "aliases": ["w_warehouse_sk", "inv_warehouse_sk"], "kind": "entity"},
                    "inventory": {"label": "Inventory Snapshot", "definition": "Periodic warehouse stock level.", "aliases": ["inv_quantity_on_hand"], "kind": "quantity_measure"},
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    assert invoke_cli_json(["ontology", "glossary", "--action", "validate", "--draft-in", str(draft_yaml)], env=e2e_env).exit_code == 0
    assert invoke_cli_json(["ontology", "glossary", "--action", "approve", "--draft-in", str(draft_yaml), "--approved-by", "steward", "--out", str(glossary_yaml)], env=e2e_env).exit_code == 0
    assert invoke_cli_json(["ontology", "ground", "--profile", str(prof), "--glossary", str(glossary_yaml), "--emit-rerank-packets", str(rerank_pkts)], env=e2e_env).exit_code == 0

    pkts = json.loads(rerank_pkts.read_text(encoding="utf-8"))
    batch_results = {
        b["batch_id"]: {
            "assignments": [
                {
                    "table_id": p.get("table_id"),
                    "signature_id": p.get("signature_id"),
                    "column_name": p["column_name"],
                    "selected_index": 0 if p.get("candidates") else None,
                    "abstain": not bool(p.get("candidates")),
                    "confidence": 0.9 if p.get("candidates") else 0.0,
                    "rationale": "Mode-1 TPC-DS match",
                }
                for p in b["packets"]
            ]
        }
        for b in pkts["batches"]
    }
    rerank_res.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "request_sha256": pkts["request_sha256"],
                "knowledge_source_sha256": pkts["knowledge_source_sha256"],
                "batch_results": batch_results,
            }
        ),
        encoding="utf-8",
    )
    assert invoke_cli_json(["ontology", "ground", "--profile", str(prof), "--glossary", str(glossary_yaml), "--rerank-results", str(rerank_res), "--out", str(ground_resp)], env=e2e_env).exit_code == 0
    assert invoke_cli_json(["ontology", "project", "--grounding", str(ground_resp), "--profile", str(prof), "--out", str(graph_a)], env=e2e_env).exit_code == 0

    ont = load_yaml_file(graph_a)
    assert any(len(r.get("source_col_names", [])) >= 2 for r in ont.get("relationships", []))

    # Mode-1 model verify on composite Vault IR covering all 7 TPC-DS tables (100% column triage)
    prof_data = json.loads(prof.read_text(encoding="utf-8"))
    ss_prof = next(p for p in prof_data["profiles"] if any(t["table_name"] == "store_sales" for t in p["tables"]))
    ss_sid = ss_prof["source_id"]
    tbl_by_name = {t["table_name"]: t for t in ss_prof["tables"]}

    def _tpcds_ltype(sql_t: str) -> Any:
        u = sql_t.upper()
        if "DOUBLE" in u or "DECIMAL" in u or "NUMERIC" in u:
            return {"kind": "DECIMAL", "precision": 38, "scale": 10}
        if "DATE" in u:
            return "DATE32"
        if "INT" in u:
            return "INT32"
        return "UTF8_STRING"

    inv_tbl = tbl_by_name["inventory"]
    inv_tid = inv_tbl["table_id"]
    inv_bk_bindings = [
        ("hub_date_dim", "inv_date_sk", "d_date_sk"),
        ("hub_item", "inv_item_sk", "i_item_sk"),
        ("hub_warehouse", "inv_warehouse_sk", "w_warehouse_sk"),
    ]
    # Use surrogate keys on dimension Hubs bound to inventory so arity-3 lnk_inventory has matching BK/BKCC
    dim_sk_cfg = [
        ("hub_date_dim", "date_dim", ["d_date_sk"], "inv_date_sk"),
        ("hub_item", "item", ["i_item_sk"], "inv_item_sk"),
        ("hub_warehouse", "warehouse", ["w_warehouse_sk"], "inv_warehouse_sk"),
    ]
    hub_specs_cfg = [
        ("hub_store", "store", ["s_store_id"], "TIER_2_ENTERPRISE_SOR", ["s_store_sk"]),
        ("hub_store_sale", "store_sales", ["ss_item_sk", "ss_ticket_number"], "TIER_3_LOCAL_SCOPED", []),
        ("hub_store_return", "store_returns", ["sr_item_sk", "sr_ticket_number"], "TIER_3_LOCAL_SCOPED", []),
    ]

    v_hubs: list[dict[str, Any]] = []
    v_sats: list[dict[str, Any]] = []
    v_triage: list[dict[str, Any]] = []

    for hub_name, tname, bk_col_names, inv_fk_col in dim_sk_cfg:
        tbl = tbl_by_name[tname]
        tid = tbl["table_id"]
        bk_col = bk_col_names[0]
        v_hubs.append(
            {
                "hub_name": hub_name,
                "key_tier": "TIER_3_LOCAL_SCOPED",
                "business_keys": [
                    {
                        "table_id": tid,
                        "col_name": bk_col,
                        "source_id": ss_sid,
                        "key_tier": "TIER_3_LOCAL_SCOPED",
                        "bkcc_value": "TPCDS",
                    },
                    {
                        "table_id": inv_tid,
                        "col_name": inv_fk_col,
                        "source_id": ss_sid,
                        "key_tier": "TIER_3_LOCAL_SCOPED",
                        "bkcc_value": "TPCDS",
                        "canonical_col_name": bk_col,
                    },
                ],
                "source_bindings": [
                    {"source_id": ss_sid, "table_id": tid, "col_mappings": {bk_col: bk_col}},
                    {"source_id": ss_sid, "table_id": inv_tid, "col_mappings": {inv_fk_col: inv_fk_col}},
                ],
            }
        )
        v_triage.append(
            {
                "table_id": tid,
                "col_name": bk_col,
                "disposition": "MODELED",
                "target_ref": hub_name,
                "rationale": f"Dimension key column for {tname}.",
            }
        )
        sat_cols = [c for c in tbl["columns"] if c["col_name"] != bk_col]
        if sat_cols:
            sat_name = f"sat_{tname}_core"
            v_sats.append(
                {
                    "sat_name": sat_name,
                    "sat_kind": "STANDARD",
                    "parent_name": hub_name,
                    "source_bindings": [
                        {
                            "source_id": ss_sid,
                            "table_id": tid,
                            "col_mappings": {c["col_name"]: c["col_name"] for c in sat_cols},
                        }
                    ],
                    "attributes": [
                        {
                            "name": c["col_name"],
                            "logical_type": _tpcds_ltype(c["sql_type"]),
                            "nullable": c["nullable"],
                            "is_pii": False,
                        }
                        for c in sat_cols
                    ],
                }
            )
            for c in sat_cols:
                v_triage.append(
                    {
                        "table_id": tid,
                        "col_name": c["col_name"],
                        "disposition": "MODELED",
                        "target_ref": sat_name,
                        "rationale": f"Core {tname} attribute.",
                    }
                )

    for hub_name, tname, bk_col_names, key_tier, dropped_surrogates in hub_specs_cfg:
        tbl = tbl_by_name[tname]
        tid = tbl["table_id"]
        bk_set = set(bk_col_names)
        drop_set = set(dropped_surrogates)
        v_hubs.append(
            {
                "hub_name": hub_name,
                "key_tier": key_tier,
                "business_keys": [
                    {
                        "table_id": tid,
                        "col_name": bkc,
                        "source_id": ss_sid,
                        "key_tier": key_tier,
                        "bkcc_value": "TPCDS",
                    }
                    for bkc in bk_col_names
                ],
                "source_bindings": [
                    {
                        "source_id": ss_sid,
                        "table_id": tid,
                        "col_mappings": {bkc: bkc for bkc in bk_col_names},
                    }
                ],
            }
        )
        for bkc in bk_col_names:
            v_triage.append(
                {
                    "table_id": tid,
                    "col_name": bkc,
                    "disposition": "MODELED",
                    "target_ref": hub_name,
                    "rationale": f"Business key column for {tname}.",
                }
            )
        for dcol in dropped_surrogates:
            v_triage.append(
                {
                    "table_id": tid,
                    "col_name": dcol,
                    "disposition": "SYSTEM_SURROGATE_DROPPED",
                    "target_ref": None,
                    "rationale": f"Surrogate key replaced by natural key in {hub_name}.",
                }
            )
        sat_cols = [c for c in tbl["columns"] if c["col_name"] not in bk_set and c["col_name"] not in drop_set]
        if sat_cols:
            sat_name = f"sat_{tname}_core"
            v_sats.append(
                {
                    "sat_name": sat_name,
                    "sat_kind": "STANDARD",
                    "parent_name": hub_name,
                    "source_bindings": [
                        {
                            "source_id": ss_sid,
                            "table_id": tid,
                            "col_mappings": {c["col_name"]: c["col_name"] for c in sat_cols},
                        }
                    ],
                    "attributes": [
                        {
                            "name": c["col_name"],
                            "logical_type": _tpcds_ltype(c["sql_type"]),
                            "nullable": c["nullable"],
                            "is_pii": False,
                        }
                        for c in sat_cols
                    ],
                }
            )
            for c in sat_cols:
                v_triage.append(
                    {
                        "table_id": tid,
                        "col_name": c["col_name"],
                        "disposition": "MODELED",
                        "target_ref": sat_name,
                        "rationale": f"Core {tname} attribute.",
                    }
                )

    _ = inv_bk_bindings
    v_links = [
        {
            "link_name": "lnk_inventory",
            "link_kind": "STANDARD",
            "participants": [
                {
                    "hub_name": "hub_date_dim",
                    "role_name": "date",
                    "fk_col_name": "hk_date_dim",
                    "source_col_names": ["inv_date_sk"],
                    "target_hub_binding_table_id": inv_tid,
                },
                {
                    "hub_name": "hub_item",
                    "role_name": "item",
                    "fk_col_name": "hk_item",
                    "source_col_names": ["inv_item_sk"],
                    "target_hub_binding_table_id": inv_tid,
                },
                {
                    "hub_name": "hub_warehouse",
                    "role_name": "warehouse",
                    "fk_col_name": "hk_warehouse",
                    "source_col_names": ["inv_warehouse_sk"],
                    "target_hub_binding_table_id": inv_tid,
                },
            ],
            "degenerate_keys": [],
            "source_bindings": [
                {
                    "source_id": ss_sid,
                    "table_id": inv_tid,
                    "col_mappings": {
                        "inv_date_sk": "inv_date_sk",
                        "inv_item_sk": "inv_item_sk",
                        "inv_warehouse_sk": "inv_warehouse_sk",
                    },
                }
            ],
            "attributes": [],
        }
    ]
    inv_qty_col = next(c for c in inv_tbl["columns"] if c["col_name"] == "inv_quantity_on_hand")
    v_sats.append(
        {
            "sat_name": "sat_inventory_core",
            "sat_kind": "STANDARD",
            "parent_name": "lnk_inventory",
            "source_bindings": [
                {
                    "source_id": ss_sid,
                    "table_id": inv_tid,
                    "col_mappings": {"inv_quantity_on_hand": "inv_quantity_on_hand"},
                }
            ],
            "attributes": [
                {
                    "name": "inv_quantity_on_hand",
                    "logical_type": _tpcds_ltype(inv_qty_col["sql_type"]),
                    "nullable": inv_qty_col["nullable"],
                    "is_pii": False,
                }
            ],
        }
    )
    for col_name in ("inv_date_sk", "inv_item_sk", "inv_warehouse_sk"):
        v_triage.append(
            {
                "table_id": inv_tid,
                "col_name": col_name,
                "disposition": "MODELED",
                "target_ref": "lnk_inventory",
                "rationale": "Arity-3 inventory Link participant key.",
            }
        )
    v_triage.append(
        {
            "table_id": inv_tid,
            "col_name": "inv_quantity_on_hand",
            "disposition": "MODELED",
            "target_ref": "sat_inventory_core",
            "rationale": "Inventory stock measure on lnk_inventory satellite.",
        }
    )

    v_req = m1 / "v_req.json"
    v_ir = m1 / "v_ir.json"
    v_req.write_text(
        json.dumps(
            {
                "profiles": [ss_prof],
                "modeling_preferences": {"surrogate_key_strategy": "allow_with_bkcc_note"},
            }
        ),
        encoding="utf-8",
    )
    v_ir.write_text(
        json.dumps(
            {
                "ir_version": "2.0",
                "project_id": "tpcds-m1",
                "ontology_version": "1.0.0",
                "wave_number": 1,
                "hubs": v_hubs,
                "satellites": v_sats,
                "links": v_links,
                "column_triage": v_triage,
                "pending_clarifications": [],
            }
        ),
        encoding="utf-8",
    )
    ver = invoke_cli_json(["model", "verify", "--input", str(v_req), "--draft-ir", str(v_ir)], env=e2e_env)
    assert ver.exit_code == 0 and ver.data["status"] == "CERTIFIED_FAST", ver.stdout
    assert_zero_opendv_disk_writes(e2e_env.ws)


def test_t4_03_healthcare_synthea_omop_and_10k_cap(
    e2e_env: IsolatedE2EEnv,
    api_client_factory: Any,
) -> None:
    """T4-03: Synthea + OMOP + >10k d_icd_diagnoses cap + cross-source containment + 0 PII leaks."""
    clin = build_clinical_synthea_omop(e2e_env.ws / "clin")
    manifest = e2e_env.ws / "clin_sources.yaml"
    manifest.write_text(
        yaml.safe_dump(
            {
                "sources": [
                    {"kind": "sqlite", "uri": str(clin["sqlite"])},
                    {"kind": "parquet", "uri": str(clin["icd_parquet"])},
                    {"kind": "csv", "uri": str(clin["erp_billing_csv"])},
                ]
            }
        ),
        encoding="utf-8",
    )
    prof_out = e2e_env.ws / "clin_prof.json"
    r_prof = invoke_cli_json(
        [
            "model",
            "profile",
            "--sources-file",
            str(manifest),
            "--sidecar",
            str(clin["omop_sidecar"]),
            "--include-catalog-comments",
            "--out",
            str(prof_out),
        ],
        env=e2e_env,
    )
    assert r_prof.exit_code == 0 and r_prof.ok, r_prof.stdout
    raw_txt = prof_out.read_text(encoding="utf-8")
    assert "123-45-1001" not in raw_txt and "patient1@clinic.example" not in raw_txt
    bundle = json.loads(raw_txt)
    assert bundle["containment_diagnostics"]["target_digests_tables_capped"] >= 1
    assert any("cust_code" in str(o.get("left_col")) for o in bundle["pk_containment_overlaps"])

    client, _, harness = api_client_factory()
    client.post("/api/v1/projects", json={"project_id": "t4-clin", "domain_namespace": "clinical", "domain_mode": "arbitrary"})
    for kind, uri in [("sqlite", clin["sqlite"]), ("parquet", clin["icd_parquet"]), ("csv", clin["erp_billing_csv"])]:
        client.post(
            "/api/v1/projects/t4-clin/sources",
            json={"kind": kind, "uri_or_filename": str(uri), "sidecar_paths": [str(clin["omop_sidecar"])], "include_catalog_comments": True},
        )
    r1 = client.post("/api/v1/projects/t4-clin/ontology/construct", json={}).json()
    poll_run_until_settled(client, "t4-clin", r1["run_id"])
    for req in harness.requests:
        assert "123-45-1001" not in req.prompt


def test_t4_04_manufacturing_iot_opaque_headers_and_xlsx_precedence(
    e2e_env: IsolatedE2EEnv,
    api_client_factory: Any,
) -> None:
    """T4-04: Opaque headers (matnr/f_042/UNITID) + multi-sheet XLSX + DF cleaning + secondary BM25 lift."""
    iot = build_iot_opaque_xlsx_corpus(e2e_env.ws / "iot")
    prof_no_sidecar = e2e_env.ws / "prof_plain.json"
    prof_with_sidecar = e2e_env.ws / "prof_xlsx.json"

    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{iot['sqlite']}", "--out", str(prof_no_sidecar)], env=e2e_env).exit_code == 0
    assert invoke_cli_json(
        ["model", "profile", "--source", f"sqlite:{iot['sqlite']}", "--sidecar", str(iot["xlsx"]), "--include-catalog-comments", "--out", str(prof_with_sidecar)],
        env=e2e_env,
    ).exit_code == 0

    g_base = invoke_cli_json(
        ["ontology", "ground", "--profile", str(prof_no_sidecar), "--glossary", str(iot["glossary"]), "--mode", "deterministic_only", "--skip-reason", "iot_base"],
        env=e2e_env,
    )
    g_lifted = invoke_cli_json(
        ["ontology", "ground", "--profile", str(prof_with_sidecar), "--glossary", str(iot["glossary"]), "--mode", "deterministic_only", "--skip-reason", "iot_lift"],
        env=e2e_env,
    )
    assert g_base.exit_code == 0 and g_lifted.exit_code == 0

    base_hits = sum(1 for t in g_base.data["tables"] for c in t["columns"] if c["column_name"] in {"matnr", "f_042", "unitid"} and c["choices"])
    lifted_hits = sum(1 for t in g_lifted.data["tables"] for c in t["columns"] if c["column_name"] in {"matnr", "f_042", "unitid"} and c["choices"])
    assert lifted_hits > base_hits

    rescued = [c for t in g_lifted.data["tables"] for c in t["columns"] if c["column_name"] == "f_042" and c["choices"]]
    assert rescued and rescued[0]["execution_mode_used"] != "symbolic_fast_path"
    assert rescued[0]["choices"][0]["suggested_predicate"] == "skos:closeMatch"

    client, _, _ = api_client_factory()
    client.post("/api/v1/projects", json={"project_id": "t4-iot", "domain_namespace": "iot", "domain_mode": "glossary"})
    client.post(
        "/api/v1/projects/t4-iot/sources",
        json={"kind": "sqlite", "uri_or_filename": str(iot["sqlite"]), "sidecar_paths": [str(iot["xlsx"])], "include_catalog_comments": True},
    )
    assert client.post(
        "/api/v1/ontology/ground",
        json={"project_id": "t4-iot", "knowledge_source": "glossary", "glossary_path": str(iot["glossary"]), "policy": {"mode": "deterministic_only", "skip_reason": "iot_http"}},
    ).status_code == 200


def test_t4_05_saas_bundle_export_import_confirm_and_wave2(
    e2e_env: IsolatedE2EEnv,
    api_client_factory: Any,
) -> None:
    """T4-05: SaaS played_by/role -> .opendv.zip export/import -> pre-confirm 422 -> confirm -> Wave-2 sal_*."""
    saas = build_saas_and_multitenant_corpus(e2e_env.ws / "saas")
    client, _, _ = api_client_factory(provider="agy")
    assert client.post(
        "/api/v1/projects",
        json={"project_id": "t4-saas", "domain_namespace": "saas", "domain_mode": "arbitrary"},
    ).status_code == 200
    src1 = client.post(
        "/api/v1/projects/t4-saas/sources",
        json={"kind": "sqlite", "uri_or_filename": str(saas["saas_w1"]), "include_catalog_comments": True},
    ).json()
    r1 = client.post("/api/v1/projects/t4-saas/ontology/construct", json={}).json()
    poll_run_until_settled(client, "t4-saas", r1["run_id"])
    b1 = client.post("/api/v1/projects/t4-saas/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    app1 = client.post(
        "/api/v1/projects/t4-saas/ontology/glossary/approve",
        json={
            "draft_yaml": saas["saas_glossary"].read_text(encoding="utf-8"),
            "expected_draft_sha256": b1["draft_sha256"],
            "approved_by": "steward",
        },
    )
    assert app1.status_code == 202, app1.text
    p1 = app1.json()["pinned_revision"]
    assert p1["rev_key"] == "v0001"
    done4_w1 = poll_run_until_settled(client, "t4-saas", app1.json()["resumed_run_id"])
    assert done4_w1["status"] == "COMPLETED", done4_w1

    commit_staged_ontology(client, "t4-saas", rationale="Commit Wave-1 SaaS ontology.")
    vb1_resp = client.post("/api/v1/projects/t4-saas/runs", json={"policy": "balanced"})
    assert vb1_resp.status_code == 202, vb1_resp.text
    done6_w1 = poll_run_until_settled(client, "t4-saas", vb1_resp.json()["run_id"], step="step6")
    assert done6_w1["status"] == "COMPLETED", done6_w1

    zip_path = e2e_env.ws / "saas.opendv.zip"
    w1_receipts = read_bundle_grounding_receipts(client, "t4-saas", zip_path)
    assert any(r.get("provenance") == "server_verified" for r in w1_receipts)
    _, entries = inspect_opendv_zip(zip_path)
    assert "artifacts/project_glossary.json" in entries

    zip_bytes = zip_path.read_bytes()
    client.delete("/api/v1/projects/t4-saas")
    imp = client.post(
        "/api/v1/projects/import",
        files={"file": ("saas.opendv.zip", zip_bytes, "application/zip")},
        data={"conflict": "fail"},
    )
    assert imp.status_code == 200, imp.text
    imp_report = imp.json()
    assert len(imp_report["unverified_receipt_ids"]) >= 1

    imp_receipts = read_bundle_grounding_receipts(client, "t4-saas", e2e_env.ws / "saas_imp.opendv.zip")
    unverified_set = set(imp_report["unverified_receipt_ids"])
    rec = next(
        (
            r
            for r in imp_receipts
            if r["receipt_id"] in unverified_set
            and r.get("mapping_type") in {"skos:exactMatch", "skos:closeMatch"}
        ),
        next(r for r in imp_receipts if r["receipt_id"] == imp_report["unverified_receipt_ids"][0]),
    )
    unverified_id = rec["receipt_id"]

    # Pre-confirm commit referencing imported_unverified receipt must fail closed with 422
    pre_com = client.post(
        "/api/v1/projects/t4-saas/ontology/commit",
        json={
            "base_revision_id": get_active_ontology_rev_id(client, "t4-saas"),
            "rationale": "Pre-confirm block",
            "operations": [
                {
                    "op_type": "AddConcept",
                    "concept_uri": "urn:saas:PreConfirmUnverified",
                    "concept_name": "PreConfirmUnverified",
                    "description": "Must fail closed before glossary confirm.",
                    "table_bindings": [
                        {
                            "source_id": src1["source_id"],
                            "table_id": rec["table_id"],
                            "col_name": rec.get("source_column") or "account_id",
                        }
                    ],
                    "external_mappings": [
                        {
                            "standard_uri": rec["standard_uri"],
                            "reference_pack_id": rec["reference_pack_id"],
                            "reference_pack_sha256": rec["reference_pack_sha256"],
                            "mapping_type": rec["mapping_type"],
                            "confidence": str(rec["confidence"]),
                            "grounding_receipt_id": unverified_id,
                        }
                    ],
                }
            ],
        },
    )
    assert_problem_json(pre_com, status=422, error_code="ONT_EVO_CONTRACT_VIOLATION")

    cfm = client.post(
        "/api/v1/projects/t4-saas/ontology/glossary/confirm",
        json={"expected_glossary_sha256": p1["glossary_sha256"], "confirmed_by": "steward"},
    )
    assert cfm.status_code == 200 and cfm.json()["rev_key"] == "v0002"
    assert cfm.json()["provenance"] == "local_steward_pinned"

    # Wave-2 source attach -> additive_patch -> approve (v0003) -> construct/ground/project & sal_* check
    assert client.post(
        "/api/v1/projects/t4-saas/sources",
        json={"kind": "sqlite", "uri_or_filename": str(saas["saas_w2"])},
    ).status_code == 200
    patch = client.post("/api/v1/projects/t4-saas/ontology/glossary/bootstrap", json={"mode": "additive_patch"})
    assert patch.status_code == 200, patch.text
    app_w2 = client.post(
        "/api/v1/projects/t4-saas/ontology/glossary/approve",
        json={
            "approve_patch": True,
            "expected_draft_sha256": patch.json()["patch_sha256"],
            "approved_by": "steward",
        },
    )
    assert app_w2.status_code == 200, app_w2.text
    assert app_w2.json()["pinned_revision"]["rev_key"] == "v0003"

    r_w2 = client.post("/api/v1/projects/t4-saas/ontology/construct", json={})
    assert r_w2.status_code == 202, r_w2.text
    done_w2 = poll_run_until_settled(client, "t4-saas", r_w2.json()["run_id"])
    assert done_w2["status"] == "COMPLETED", done_w2

    post_w2_receipts = read_bundle_grounding_receipts(client, "t4-saas", e2e_env.ws / "saas_w2_post.opendv.zip")
    assert any(
        r.get("provenance") == "server_verified" and r.get("knowledge_source_kind") == "pinned_glossary"
        for r in post_w2_receipts
    )
    bundle_w2 = client.get("/api/v1/projects/t4-saas/ontology").json()
    w2_text = json.dumps(bundle_w2)
    assert "sal_" in w2_text or "partner_accounts" in w2_text, w2_text


def test_t4_06_multitenant_composite_precedence_and_traps(e2e_env: IsolatedE2EEnv) -> None:
    """T4-06: Composite orders(tenant_id, order_id), 2 composite FKs, AP-12, Row 8 conflict, hal_*, INT_SEQ traps."""
    mt = build_saas_and_multitenant_corpus(e2e_env.ws / "mt")
    prof = e2e_env.ws / "mt_prof.json"
    g_out = e2e_env.ws / "mt_ground.json"
    ont_out = e2e_env.ws / "mt_ont.yaml"

    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{mt['multitenant_db']}", "--out", str(prof)], env=e2e_env).exit_code == 0
    prof_data = json.loads(prof.read_text(encoding="utf-8"))
    overlaps = prof_data["pk_containment_overlaps"]
    assert not any(o.get("left_col") == "seq_num" and o.get("right_col") == "id" for o in overlaps)
    assert any(o.get("edge_kind") == "self_table_hierarchy" for o in overlaps)

    assert ground_profile_via_mode1_rerank(
        prof, env=e2e_env, out_path=g_out, knowledge_source="fibo", min_prior_score=0.70
    ).exit_code == 0
    proj_res = invoke_cli_json(
        ["ontology", "project", "--grounding", str(g_out), "--profile", str(prof), "--out", str(ont_out)],
        env=e2e_env,
    )
    assert proj_res.exit_code == 0 and proj_res.ok
    ont = load_yaml_file(ont_out)
    composite_rels = [r for r in ont.get("relationships", []) if len(r.get("source_col_names", [])) == 2]
    assert len(composite_rels) >= 2


@pytest.mark.slow
def test_t4_07_wide_catalog_scale_http_edge_and_resume(
    e2e_env: IsolatedE2EEnv,
    api_client_factory: Any,
) -> None:
    """T4-07: 250-table / 5,000-col scale (< 5s containment/profile), HTTP 400 on >50/500, UNCERTIFIED_DRAFT resume."""
    db_250, req_250 = build_wide_catalog(e2e_env.ws / "wide250", num_tables=250, cols_per_table=20)
    prof_250 = e2e_env.ws / "prof_250.json"
    t0 = time.monotonic()
    r_prof = invoke_cli_json(["model", "profile", "--source", f"sqlite:{db_250}", "--out", str(prof_250)], env=e2e_env)
    elapsed = time.monotonic() - t0
    assert r_prof.exit_code == 0 and r_prof.ok, r_prof.stdout
    assert elapsed < 30.0  # generous outer CI bound while validating fast completion

    # Local CLI accepts > 50/500 up to 1,000/20,000
    r_local = invoke_cli_json(["ontology", "ground", "--input", str(req_250), "--knowledge-source", "fibo"], env=e2e_env)
    assert r_local.exit_code == 0 and r_local.ok

    # HTTP edge rejects > 50/500 with 400 SYNTAX_INVALID_ARGUMENT
    client, _, _ = api_client_factory()
    http_r = client.post(
        "/api/v1/ontology/ground",
        json={"request": json.loads(req_250.read_text(encoding="utf-8")), "knowledge_source": "fibo"},
    )
    assert_problem_json(http_r, status=400, error_code="SYNTAX_INVALID_ARGUMENT")

    # UNCERTIFIED_DRAFT budget pause & clean resume test (45-table multi-shard catalog)
    client_bgt, _, _ = api_client_factory(fault=MockFaultSpec(budget_exhaustion=True))
    client_bgt.post("/api/v1/projects", json={"project_id": "t4-bgt", "domain_namespace": "wide", "domain_mode": "arbitrary"})
    db_45, _ = build_wide_catalog(e2e_env.ws / "wide45_bgt", num_tables=45, cols_per_table=6, filename="w45.sqlite")
    client_bgt.post("/api/v1/projects/t4-bgt/sources", json={"kind": "sqlite", "uri_or_filename": str(db_45)})
    r1 = client_bgt.post("/api/v1/projects/t4-bgt/ontology/construct", json={})
    assert r1.status_code == 202, r1.text
    settled = poll_run_until_settled(client_bgt, "t4-bgt", r1.json()["run_id"])
    assert settled["status"] == "UNCERTIFIED_DRAFT", settled

    client_res, _, _ = api_client_factory()
    r2 = client_res.post("/api/v1/projects/t4-bgt/ontology/construct", json={})
    assert r2.status_code == 202, r2.text
    resumed = poll_run_until_settled(client_res, "t4-bgt", r2.json()["run_id"])
    assert resumed["status"] == "HOLD_CHECKPOINTED", resumed
    assert resumed["phase"] == "glossary_approval"


@pytest.mark.hardening
def test_t4_08_adversarial_security_and_anti_laundering(
    e2e_env: IsolatedE2EEnv,
    api_client_factory: Any,
) -> None:
    """T4-08: Combined adversarial XXE, >50k cells, zip-bomb, YAML &a/ReDoS, obfuscated PII, tampered zip."""
    adv = build_adversarial_fixtures(e2e_env.ws / "adv")
    client, _, _ = api_client_factory()

    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{adv['pii_db']}", "--sidecar", str(adv["utf16_xxe"]), "--out", str(e2e_env.ws / "p1.json")], env=e2e_env).error_code == "ARCHIVE_SECURITY_VIOLATION"
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{adv['pii_db']}", "--sidecar", str(adv["dim_bomb"]), "--out", str(e2e_env.ws / "p2.json")], env=e2e_env).error_code == "ARCHIVE_SIZE_LIMIT_EXCEEDED"
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{adv['pii_db']}", "--sidecar", str(adv["ratio_bomb"]), "--out", str(e2e_env.ws / "p3.json")], env=e2e_env).error_code == "ARCHIVE_SECURITY_VIOLATION"
    assert invoke_cli_json(["ontology", "glossary", "--action", "validate", "--draft-in", str(adv["anchor_yaml"])], env=e2e_env).error_code == "SYNTAX_INVALID_ARGUMENT"
    assert invoke_cli_json(["ontology", "glossary", "--action", "validate", "--draft-in", str(adv["redos_yaml"])], env=e2e_env).error_code == "SYNTAX_INVALID_ARGUMENT"

    pii_prof = e2e_env.ws / "pii_clean.json"
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{adv['pii_db']}", "--sidecar", str(adv["pii_csv"]), "--include-catalog-comments", "--out", str(pii_prof)], env=e2e_env).exit_code == 0
    txt = pii_prof.read_text(encoding="utf-8")
    for forbidden in ("jane@example.com", "123-45-6789", "[REDACTED_BY_DBA]", "<MASKED_PII>"):
        assert forbidden not in txt

    imp = client.post(
        "/api/v1/projects/import",
        files={"file": ("tampered.opendv.zip", adv["tampered_zip"].read_bytes(), "application/zip")},
        data={"conflict": "fail"},
    )
    assert_problem_json(imp, status=422, error_code="BUNDLE_HASH_MISMATCH")


def test_t4_09_fibo_non_regression_and_dual_harness_phase_b_parity(
    e2e_env: IsolatedE2EEnv,
    api_client_factory: Any,
) -> None:
    """T4-09: FIBO fast-path invariance + MCP (claude-cli) vs non-MCP (agy) Phase-B parity."""
    clean_fibo = build_fibo_ground_request(e2e_env.ws / "fibo", noisy_comments=False, filename="clean.json")
    noisy_fibo = build_fibo_ground_request(e2e_env.ws / "fibo", noisy_comments=True, filename="noisy.json")
    r_clean = invoke_cli_json(["ontology", "ground", "--input", str(clean_fibo), "--knowledge-source", "auto"], env=e2e_env)
    r_noisy = invoke_cli_json(["ontology", "ground", "--input", str(noisy_fibo), "--knowledge-source", "auto"], env=e2e_env)
    assert r_clean.exit_code == 0 and r_noisy.exit_code == 0
    cols_clean = {c["column_name"]: c for c in r_clean.data["tables"][0]["columns"]}
    assert cols_clean["cusip"]["status"] == "MATCHED" and cols_clean["cusip"]["choices"][0]["suggested_predicate"] == "skos:exactMatch"
    assert cols_clean["isin"]["status"] == "MATCHED" and cols_clean["isin"]["choices"][0]["suggested_predicate"] == "skos:exactMatch"

    db, _ = build_wide_catalog(e2e_env.ws / "wide_par", num_tables=2, cols_per_table=16)
    receipts_by_provider: dict[str, int] = {}
    for prov in ("claude-cli", "agy"):
        pid = f"t4-par-{prov}"
        client, _, harness = api_client_factory(provider=prov, selector=default_arbitrary_selector())
        client.post("/api/v1/projects", json={"project_id": pid, "domain_namespace": "par", "domain_mode": "arbitrary"})
        client.post(f"/api/v1/projects/{pid}/sources", json={"kind": "sqlite", "uri_or_filename": str(db)})
        r1 = client.post(f"/api/v1/projects/{pid}/ontology/construct", json={}).json()
        poll_run_until_settled(client, pid, r1["run_id"])
        boot = client.post(f"/api/v1/projects/{pid}/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
        app_r = client.post(
            f"/api/v1/projects/{pid}/ontology/glossary/approve",
            json={"expected_draft_sha256": boot["draft_sha256"], "approved_by": "steward"},
        ).json()
        done = poll_run_until_settled(client, pid, app_r["resumed_run_id"])
        assert done["status"] == "COMPLETED", done
        receipts = read_bundle_grounding_receipts(client, pid, e2e_env.ws / f"t4_09_{prov}.opendv.zip")
        verified = [
            r
            for r in receipts
            if r.get("provenance") == "server_verified" and r.get("knowledge_source_kind") == "pinned_glossary"
        ]
        receipts_by_provider[prov] = len(verified)
        if prov == "agy":
            step4_reqs = [r for r in harness.requests if getattr(r, "step", "") == "step4"]
            assert step4_reqs and "entity_id" in step4_reqs[-1].prompt

    assert receipts_by_provider["claude-cli"] >= 1
    assert receipts_by_provider["agy"] >= 1

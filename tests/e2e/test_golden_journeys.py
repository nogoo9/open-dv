"""Layer-4 Golden E2E Journeys (J2-J9) complementing `test_mixed_grounding_to_vault_e2e.py` (J1)."""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any

import pytest
import yaml
from mcp.server.mcpserver.exceptions import ToolError

from opendv.cli.mcp_stdio import create_mcp_stdio_server
from opendv.models.errors import ErrorCode
from opendv.models.project_spi import ArtifactKind
from opendv.models.vault_ir import ColumnTriageEntry
from tests.e2e._golden_fixtures import (
    GoldenEnv,
    assert_problem_json,
    assert_zero_opendv_disk_writes,
    build_account_draft_ir,
    build_account_ontology_yaml,
    build_adversarial_corpus,
    build_fibo_ground_request,
    build_northwind_sqlite,
    build_saas_w1_w2,
    build_tpcds_duckdb,
    commit_staged_ontology,
    create_csv_fixture,
    create_digital_pdf,
    create_scanned_pdf,
    default_arbitrary_selector,
    inspect_opendv_zip,
    invoke_cli_json,
    poll_run_until_settled,
    read_bundle_grounding_receipts,
    verify_duckdb_table_has_rows,
)
from tests.helpers.fake_agy import write_fake_agy_wrapper
from tests.helpers.mock_harness import MockFaultSpec, MockTurnScript


def _account_selector(
    *,
    project_id: str,
    source_id: str,
    table_id: str,
    wave_state: dict[str, int] | None = None,
    extra_triage_fn: Any = None,
) -> Any:
    def _sel(req: Any) -> MockTurnScript:
        schema_cls = getattr(req, "output_schema", None)
        schema_name = getattr(schema_cls, "__name__", "")
        agent_id = getattr(req, "agent_id", "")
        if schema_name == "Step4CoordinatorOutput" or getattr(req, "step", "") == "step4":
            return MockTurnScript(
                structured_output={
                    "proposed_ops": [],
                    "clarification_questions": [],
                    "staged_candidate_ids": [],
                    "summary": "Account ontology step4 done.",
                }
            )
        if schema_name == "SemanticCriticVerdict" or agent_id == "dv-semantic-critic":
            return MockTurnScript(
                structured_output={"score": 95, "findings": [], "accepted_waiver_ids": []}
            )
        if schema_name == "HorizonCriticVerdict" or agent_id == "dv-horizon-critic":
            return MockTurnScript(
                structured_output={
                    "score": 94,
                    "classification": "REASONABLY_STABLE",
                    "absorbed_natively": [],
                    "bucket_a_ops": [],
                    "bucket_b_questions": [],
                    "bucket_c_watchlist": [],
                }
            )
        wave = wave_state["wave"] if wave_state else 1
        extra = extra_triage_fn() if extra_triage_fn else ()
        return MockTurnScript(
            structured_output=build_account_draft_ir(
                project_id, source_id, table_id, wave_number=wave, extra_triage=extra
            )
        )

    return _sel


def test_journey_02_two_wave_evolution_and_duckdb_idempotency(
    golden_env: GoldenEnv,
    api_client_factory: Any,
) -> None:
    """J2: Wave-1 attach -> build -> seal -> DuckDB idempotency -> Wave-2 drift + waiver -> seal."""
    wave_state = {"wave": 1}
    extra_holder: dict[str, list[ColumnTriageEntry]] = {"items": []}
    refs: dict[str, str] = {"sid": "", "tid": ""}

    def _sel(req: Any) -> MockTurnScript:
        return _account_selector(
            project_id="j2-custody",
            source_id=refs["sid"],
            table_id=refs["tid"],
            wave_state=wave_state,
            extra_triage_fn=lambda: extra_holder["items"],
        )(req)

    client, _svc, _ = api_client_factory(selector=_sel)
    assert (
        client.post(
            "/api/v1/projects",
            json={
                "project_id": "j2-custody",
                "domain_namespace": "ibor",
                "baseline_content": build_account_ontology_yaml(),
                "baseline_format": "yaml",
            },
        ).status_code
        == 200
    )

    csv_w1 = create_csv_fixture(golden_env.ws / "accounts.csv")
    src1 = client.post(
        "/api/v1/projects/j2-custody/sources",
        json={"kind": "csv", "uri_or_filename": str(csv_w1)},
    ).json()
    refs["sid"] = src1["source_id"]
    refs["tid"] = client.get("/api/v1/projects/j2-custody/evidence/tables/index").json()[0]["table_id"]

    r_s4 = client.post("/api/v1/projects/j2-custody/ontology/construct", json={}).json()
    assert poll_run_until_settled(client, "j2-custody", r_s4["run_id"])["status"] == "COMPLETED"

    r_w1 = client.post("/api/v1/projects/j2-custody/runs", json={"policy": "balanced", "seal": True})
    assert r_w1.status_code == 202
    assert poll_run_until_settled(client, "j2-custody", r_w1.json()["run_id"], step="step6")["status"] == "COMPLETED"

    assert client.post("/api/v1/projects/j2-custody/storage/migrate", json={"target_id": "duckdb_local", "wave_id": "wave-1"}).status_code == 200
    assert client.post("/api/v1/projects/j2-custody/storage/migrate", json={"target_id": "duckdb_local", "wave_id": "wave-1"}).status_code == 200
    q_w1 = client.post(
        "/api/v1/projects/j2-custody/storage/query",
        json={"sql": "SELECT COUNT(*) AS cnt FROM raw_vault.hub_account WHERE account_id LIKE 'ACC-%'"},
    )
    assert q_w1.status_code == 200 and q_w1.json()["rows"][0][0] == 2

    # Wave 2: attach drifted CSV -> auto-opens wave-2 -> steward waiver -> seal
    wave_state["wave"] = 2
    csv_w2 = create_csv_fixture(golden_env.ws / "accounts_w2.csv", extra_col="custody_tier")
    src2 = client.post(
        "/api/v1/projects/j2-custody/sources",
        json={"kind": "csv", "uri_or_filename": str(csv_w2)},
    ).json()
    tid2 = next(
        t["table_id"]
        for t in client.get("/api/v1/projects/j2-custody/evidence/tables/index").json()
        if t["source_id"] == src2["source_id"]
    )
    extra_holder["items"] = [
        ColumnTriageEntry(table_id=tid2, col_name=c, disposition="OMITTED_INTENTIONALLY", target_ref=None, rationale="Wave-2 duplicate or deferred drift")
        for c in ("account_id", "account_name", "status", "custody_tier")
    ]
    assert (
        client.post(
            "/api/v1/projects/j2-custody/vault/waivers",
            json={
                "waiver_id": "w-j2-01",
                "rule_id": "V6B-01",
                "entity_name": "sat_account_core",
                "rationale": "Steward approved wave-2 drift deferral.",
            },
        ).status_code
        == 200
    )
    r_w2 = client.post("/api/v1/projects/j2-custody/runs", json={"policy": "balanced", "seal": True})
    assert r_w2.status_code == 202
    assert poll_run_until_settled(client, "j2-custody", r_w2.json()["run_id"], step="step6")["status"] == "COMPLETED"

    waves = client.get("/api/v1/projects/j2-custody/waves").json()
    assert [(w["wave_id"], w["status"]) for w in waves] == [("wave-1", "SEALED"), ("wave-2", "SEALED")]
    assert client.post("/api/v1/projects/j2-custody/verify").json()["ok"] is True


def test_journey_03_northwind_zero_fk_cold_start_steward_gate(
    golden_env: GoldenEnv,
    api_client_factory: Any,
) -> None:
    """J3: Northwind zero-FK -> containment F1 >= 0.85 -> Phase A HOLD (0 receipts) -> approve -> Step-7 DuckDB."""
    nw = build_northwind_sqlite(golden_env.ws / "nw")
    prof_out = golden_env.ws / "nw_prof.json"
    r_prof = invoke_cli_json(
        ["model", "profile", "--source", f"sqlite:{nw.sqlite_path}", "--include-catalog-comments", "--out", str(prof_out)],
        env=golden_env,
    )
    assert r_prof.exit_code == 0 and r_prof.ok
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
    assert f1 >= 0.85, f"Northwind containment F1={f1:.3f}"

    client, _, _ = api_client_factory()
    assert client.post("/api/v1/projects", json={"project_id": "j3-nw", "domain_namespace": "retail", "domain_mode": "arbitrary"}).status_code == 200
    assert client.post("/api/v1/projects/j3-nw/sources", json={"kind": "sqlite", "uri_or_filename": str(nw.sqlite_path), "include_catalog_comments": True}).status_code == 200

    r1 = client.post("/api/v1/projects/j3-nw/ontology/construct", json={}).json()
    held = poll_run_until_settled(client, "j3-nw", r1["run_id"])
    assert held["status"] == "HOLD_CHECKPOINTED" and held["phase"] == "glossary_approval"
    assert len(read_bundle_grounding_receipts(client, "j3-nw", golden_env.ws / "j3_hold.opendv.zip")) == 0

    b1 = client.post("/api/v1/projects/j3-nw/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    rej = client.post("/api/v1/projects/j3-nw/ontology/glossary/reject", json={"expected_draft_sha256": b1["draft_sha256"], "feedback": "Add Order Details."})
    assert rej.status_code == 200 and rej.json()["approval_status"] == "REJECTED"
    b2 = client.post("/api/v1/projects/j3-nw/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    edited = yaml.safe_load(b2["draft_glossary_yaml"])
    edited["terms"]["order_detail"] = {"label": "Order Detail Line", "definition": "Composite order line.", "aliases": ["Order Details", "Quantity"], "kind": "event"}

    app_r = client.post(
        "/api/v1/projects/j3-nw/ontology/glossary/approve",
        json={"draft_yaml": yaml.safe_dump(edited, sort_keys=False), "expected_draft_sha256": b2["draft_sha256"], "approved_by": "steward"},
    )
    assert app_r.status_code == 202
    assert poll_run_until_settled(client, "j3-nw", app_r.json()["resumed_run_id"])["status"] == "COMPLETED"
    assert any(r.get("provenance") == "server_verified" for r in read_bundle_grounding_receipts(client, "j3-nw", golden_env.ws / "j3_post.opendv.zip"))

    commit_staged_ontology(client, "j3-nw", rationale="Commit Northwind ontology.")
    vb = client.post("/api/v1/projects/j3-nw/runs", json={"policy": "balanced"}).json()
    assert poll_run_until_settled(client, "j3-nw", vb["run_id"], step="step6")["status"] == "COMPLETED"
    assert client.post("/api/v1/projects/j3-nw/storage/migrate", json={"target_id": "duckdb_local"}).status_code == 200
    duck_files = list((golden_env.ws / ".opendv").rglob("*.duckdb"))
    assert duck_files
    counts = verify_duckdb_table_has_rows(duck_files[0], ["bronze.bronze_Order Details", "raw_vault.hub_orders", "raw_vault.hub_order_details"])
    assert all(c >= 1 for c in counts.values())


def test_journey_04_composite_pk_fk_mode1_zero_disk_pipeline(golden_env: GoldenEnv) -> None:
    """J4: TPC-DS composite PK/FK Mode-1 stateless CLI pipeline writing 0 `.opendv/` bytes."""
    db_path = build_tpcds_duckdb(golden_env.ws / "tpcds")
    m1 = golden_env.ws / "m1"
    m1.mkdir(parents=True, exist_ok=True)
    prof, boot, draft, gloss, pkts_p, res_p, ground_p, ont_p = (
        m1 / n for n in ("prof.json", "boot.json", "draft.yaml", "gloss.yaml", "pkts.json", "res.json", "ground.json", "ont.yaml")
    )

    assert invoke_cli_json(["model", "profile", "--source", f"duckdb:{db_path}", "--include-catalog-comments", "--out", str(prof)], env=golden_env).exit_code == 0
    assert invoke_cli_json(["ontology", "glossary", "--action", "emit-packet", "--profile", str(prof), "--out", str(boot)], env=golden_env).exit_code == 0

    draft.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "terms": {
                    "store_sale": {"label": "Store Sale", "definition": "Retail store sale.", "aliases": ["store_sales", "ss_ticket_number"], "kind": "event"},
                    "item": {"label": "Retail Item", "definition": "Merchandise item.", "aliases": ["i_item_sk", "ss_item_sk", "inv_item_sk"], "kind": "entity"},
                    "warehouse": {"label": "Warehouse", "definition": "Warehouse facility.", "aliases": ["w_warehouse_sk", "inv_warehouse_sk"], "kind": "entity"},
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    assert invoke_cli_json(["ontology", "glossary", "--action", "validate", "--draft-in", str(draft)], env=golden_env).exit_code == 0
    assert invoke_cli_json(["ontology", "glossary", "--action", "approve", "--draft-in", str(draft), "--approved-by", "steward", "--out", str(gloss)], env=golden_env).exit_code == 0
    assert invoke_cli_json(["ontology", "ground", "--profile", str(prof), "--glossary", str(gloss), "--emit-rerank-packets", str(pkts_p)], env=golden_env).exit_code == 0

    pkts = json.loads(pkts_p.read_text(encoding="utf-8"))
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
                    "rationale": "Mode-1 match",
                }
                for p in b["packets"]
            ]
        }
        for b in pkts["batches"]
    }
    res_p.write_text(
        json.dumps({"schema_version": 1, "request_sha256": pkts["request_sha256"], "knowledge_source_sha256": pkts["knowledge_source_sha256"], "batch_results": batch_results}),
        encoding="utf-8",
    )
    assert invoke_cli_json(["ontology", "ground", "--profile", str(prof), "--glossary", str(gloss), "--rerank-results", str(res_p), "--out", str(ground_p)], env=golden_env).exit_code == 0
    assert invoke_cli_json(["ontology", "project", "--grounding", str(ground_p), "--profile", str(prof), "--out", str(ont_p)], env=golden_env).exit_code == 0
    ont = yaml.safe_load(ont_p.read_text(encoding="utf-8"))
    assert any(len(r.get("source_col_names", [])) >= 2 for r in ont.get("relationships", []))
    assert_zero_opendv_disk_writes(golden_env.ws)


def test_journey_05_portable_bundle_export_import_rename_confirm_and_wave2(
    golden_env: GoldenEnv,
    api_client_factory: Any,
) -> None:
    """J5: SaaS .opendv.zip export -> import rename/fail -> pre-confirm 422 -> confirm -> Wave-2."""
    saas = build_saas_w1_w2(golden_env.ws / "saas")
    client, _, _ = api_client_factory()
    assert client.post("/api/v1/projects", json={"project_id": "j5-saas", "domain_namespace": "saas", "domain_mode": "arbitrary"}).status_code == 200
    src1 = client.post("/api/v1/projects/j5-saas/sources", json={"kind": "sqlite", "uri_or_filename": str(saas["saas_w1"])}).json()
    r1 = client.post("/api/v1/projects/j5-saas/ontology/construct", json={}).json()
    poll_run_until_settled(client, "j5-saas", r1["run_id"])
    b1 = client.post("/api/v1/projects/j5-saas/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
    app1 = client.post(
        "/api/v1/projects/j5-saas/ontology/glossary/approve",
        json={"draft_yaml": saas["saas_glossary"].read_text(encoding="utf-8"), "expected_draft_sha256": b1["draft_sha256"], "approved_by": "steward"},
    )
    assert app1.status_code == 202
    p1 = app1.json()["pinned_revision"]
    assert poll_run_until_settled(client, "j5-saas", app1.json()["resumed_run_id"])["status"] == "COMPLETED"
    commit_staged_ontology(client, "j5-saas", rationale="Commit Wave-1 SaaS ontology.")

    zip_path = golden_env.ws / "saas.opendv.zip"
    assert any(r.get("provenance") == "server_verified" for r in read_bundle_grounding_receipts(client, "j5-saas", zip_path))
    zip_bytes = zip_path.read_bytes()

    # Conflict rename creates j5-saas-copy while preserving original
    imp_ren = client.post("/api/v1/projects/import", files={"file": ("saas.opendv.zip", zip_bytes, "application/zip")}, data={"conflict": "rename"})
    assert imp_ren.status_code == 200 and imp_ren.json()["project_id"] == "j5-saas-copy"
    imp_receipts = read_bundle_grounding_receipts(client, "j5-saas-copy", golden_env.ws / "saas_copy.opendv.zip")
    rec = next(r for r in imp_receipts if r["receipt_id"] in set(imp_ren.json()["unverified_receipt_ids"]))

    pre_com = client.post(
        "/api/v1/projects/j5-saas-copy/ontology/commit",
        json={
            "base_revision_id": client.get("/api/v1/projects/j5-saas-copy").json()["active_ontology_rev_id"],
            "rationale": "Pre-confirm block",
            "operations": [
                {
                    "op_type": "AddConcept",
                    "concept_uri": "urn:saas:BlockedPreConfirm",
                    "concept_name": "BlockedPreConfirm",
                    "description": "Must fail closed.",
                    "table_bindings": [{"source_id": src1["source_id"], "table_id": rec["table_id"], "col_name": rec.get("source_column") or "account_id"}],
                    "external_mappings": [
                        {
                            "standard_uri": rec["standard_uri"],
                            "reference_pack_id": rec["reference_pack_id"],
                            "reference_pack_sha256": rec["reference_pack_sha256"],
                            "mapping_type": rec["mapping_type"],
                            "confidence": str(rec["confidence"]),
                            "grounding_receipt_id": rec["receipt_id"],
                        }
                    ],
                }
            ],
        },
    )
    assert_problem_json(pre_com, status=422, error_code="ONT_EVO_CONTRACT_VIOLATION")

    cfm = client.post(
        "/api/v1/projects/j5-saas-copy/ontology/glossary/confirm",
        json={"expected_glossary_sha256": p1["glossary_sha256"], "confirmed_by": "steward"},
    )
    assert cfm.status_code == 200 and cfm.json()["provenance"] == "local_steward_pinned"

    assert client.post("/api/v1/projects/j5-saas-copy/sources", json={"kind": "sqlite", "uri_or_filename": str(saas["saas_w2"])}).status_code == 200
    patch_r = client.post("/api/v1/projects/j5-saas-copy/ontology/glossary/bootstrap", json={"mode": "additive_patch"})
    assert patch_r.status_code == 200
    app_w2 = client.post(
        "/api/v1/projects/j5-saas-copy/ontology/glossary/approve",
        json={"approve_patch": True, "expected_draft_sha256": patch_r.json()["patch_sha256"], "approved_by": "steward"},
    )
    assert app_w2.status_code == 200 and app_w2.json()["pinned_revision"]["rev_key"] == "v0003"


def test_journey_06_multi_surface_rest_cli_mcp_governance_parity(
    golden_env: GoldenEnv,
    api_client_factory: Any,
) -> None:
    """J6: Single real project exercised across REST, CLI, and in-process MCP (capability gating + pagination/spill)."""
    client, svc, _ = api_client_factory()
    assert client.post("/api/v1/projects", json={"project_id": "j6-par", "domain_namespace": "ibor"}).status_code == 200

    cli_proj = invoke_cli_json(["project", "show", "--project", "j6-par"], env=golden_env)
    assert cli_proj.exit_code == 0 and cli_proj.data["project_id"] == "j6-par"

    pdf_path = create_digital_pdf(
        golden_env.ws / "j6_spill.pdf",
        pages=["Page 1: " + ("Custody reconciliation rules. " * 20)],
    )
    spill_dir = golden_env.state_root / "parse_spill"

    async def _run_mcp() -> None:
        ro = create_mcp_stdio_server(profile="all", capability="read_only", project_id="j6-par", workspace_root=golden_env.ws, state_dir=golden_env.state_root / "opendv", service=svc)
        with pytest.raises(ToolError) as denied:
            await ro.call_tool("artifact_put", {"kind": "core.audit_log", "key": "k1", "payload": {"event_type": "X", "actor": "human", "step": "step1", "summary": "s"}})
        assert ErrorCode.CAPABILITY_DENIED in str(denied.value)

        full = create_mcp_stdio_server(
            profile="all",
            capability="steward_full",
            project_id="j6-par",
            workspace_root=golden_env.ws,
            state_dir=golden_env.state_root / "opendv",
            allow_roots=[golden_env.ws],
            max_inline_bytes=256,
            spill_dir=spill_dir,
            service=svc,
        )
        for idx in range(62):
            await full.call_tool("artifact_put", {"kind": "core.audit_log", "key": f"log-{idx:03d}", "payload": {"event_type": "J6", "actor": "human", "step": "step1", "summary": f"Item {idx}"}})
        collected: list[str] = []
        cursor: str | None = None
        while True:
            args: dict[str, Any] = {"kind": "core.audit_log", "limit": 20}
            if cursor:
                args["cursor"] = cursor
            page = json.loads((await full.call_tool("artifact_list", args)).content[0].text)
            collected.extend(it["revision_id"] for it in page["items"])
            cursor = page.get("next_cursor")
            if not cursor:
                break
        assert len(collected) >= 62 and len(collected) == len(set(collected))
        parsed = json.loads((await full.call_tool("parse_extract", {"uri": str(pdf_path)})).content[0].text)
        assert parsed.get("spilled") is True or "spill_ref" in parsed

    asyncio.run(_run_mcp())


def test_journey_07_lease_fencing_crash_recovery_and_budget_exhaustion(
    golden_env: GoldenEnv,
    api_client_factory: Any,
) -> None:
    """J7: Active lease 409, dead-PID recovery, corrupt DB quarantine + sweep, and 202 UNCERTIFIED_DRAFT."""
    client, svc, _ = api_client_factory()
    assert client.post("/api/v1/projects", json={"project_id": "j7-live", "domain_namespace": "ibor"}).status_code == 200
    assert client.post("/api/v1/projects", json={"project_id": "j7-corrupt", "domain_namespace": "ibor"}).status_code == 200

    # Dead-PID active lease in runtime.sqlite recovers cleanly; live-PID lease blocks delete with 409
    from opendv.service.workflows._harness_factory import acquire_project_job_lease

    seed_lease = acquire_project_job_lease(
        svc.project_service,
        "j7-live",
        "seed-run",
        harness_provider="agy",
        step="step6",
    )
    svc.force_release_lease("j7-live", lease_key=seed_lease.lease_key, reason="obtain local host_id")
    svc.runtime_store.claim_lease(
        project_id="j7-live",
        lease_key=seed_lease.lease_key,
        lease_kind="active_job_lease",
        target_id=None,
        holder_run_id="dead-run",
        holder_pid=999_999,
        process_start_ts=1,
        host_id=seed_lease.host_id,
        ttl_seconds=300,
    )
    lease = acquire_project_job_lease(
        svc.project_service,
        "j7-live",
        "live-run",
        harness_provider="agy",
        step="step6",
    )
    assert lease.holder_run_id == "live-run"
    blocked = client.delete("/api/v1/projects/j7-live")
    assert_problem_json(blocked, status=409, error_code=ErrorCode.PROJECT_JOB_ACTIVE)
    assert client.delete(f"/api/v1/projects/j7-live/leases/{lease.lease_key}?reason=manual_recovery").status_code == 200

    # Corrupt second DB quarantined without blocking healthy projects; aged .trash-* swept
    corrupt_db = golden_env.ws / ".opendv" / "projects" / "j7-corrupt" / "project.sqlite"
    corrupt_db.write_bytes(b"CORRUPT_HEADER_BYTES" * 16)
    aged_trash = golden_env.ws / ".opendv" / "projects" / ".trash-j7-aged"
    aged_trash.mkdir(parents=True, exist_ok=True)
    old_ts = time.time() - 7200.0
    os.utime(aged_trash, (old_ts, old_ts))
    doc = invoke_cli_json(["doctor"], env=golden_env)
    assert doc.exit_code == 0
    assert any(d["project_id"] == "j7-corrupt" for d in doc.data["project_store"]["degraded_projects"])
    assert not aged_trash.exists()

    # Budget exhaustion across multi-shard Phase A -> UNCERTIFIED_DRAFT -> clean resume
    import sqlite3

    c_bgt, _, _ = api_client_factory(fault=MockFaultSpec(budget_exhaustion=True))
    c_bgt.post("/api/v1/projects", json={"project_id": "j7-bgt", "domain_namespace": "wide", "domain_mode": "arbitrary"})
    w45_db = golden_env.ws / "w45_bgt.sqlite"
    with sqlite3.connect(w45_db) as conn:
        for i in range(45):
            conn.execute(f"CREATE TABLE ent_{i:02d} (id TEXT PRIMARY KEY, val_a TEXT, val_b INT)")
            conn.execute(f"INSERT INTO ent_{i:02d} VALUES ('K{i}', 'v', {i})")
        conn.commit()
    c_bgt.post("/api/v1/projects/j7-bgt/sources", json={"kind": "sqlite", "uri_or_filename": str(w45_db)})
    r_bgt = c_bgt.post("/api/v1/projects/j7-bgt/ontology/construct", json={}).json()
    assert poll_run_until_settled(c_bgt, "j7-bgt", r_bgt["run_id"])["status"] == "UNCERTIFIED_DRAFT"

    c_res, _, _ = api_client_factory()
    r_res = c_res.post("/api/v1/projects/j7-bgt/ontology/construct", json={}).json()
    resumed = poll_run_until_settled(c_res, "j7-bgt", r_res["run_id"])
    assert resumed["status"] == "HOLD_CHECKPOINTED" and resumed["phase"] == "glossary_approval"


def test_journey_08_privacy_pii_ocr_consent_and_adversarial_guards(
    golden_env: GoldenEnv,
    api_client_factory: Any,
) -> None:
    """J8: Adversarial XXE/zip-bomb/ReDoS/tampered/symlink zips + PII redaction + scanned PDF consent across waves."""
    adv = build_adversarial_corpus(golden_env.ws / "adv")
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{adv['pii_db']}", "--sidecar", str(adv["utf16_xxe"]), "--out", str(golden_env.ws / "p1.json")], env=golden_env).error_code == "ARCHIVE_SECURITY_VIOLATION"
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{adv['pii_db']}", "--sidecar", str(adv["dim_bomb"]), "--out", str(golden_env.ws / "p2.json")], env=golden_env).error_code == "ARCHIVE_SIZE_LIMIT_EXCEEDED"
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{adv['pii_db']}", "--sidecar", str(adv["ratio_bomb"]), "--out", str(golden_env.ws / "p3.json")], env=golden_env).error_code == "ARCHIVE_SECURITY_VIOLATION"
    assert invoke_cli_json(["ontology", "glossary", "--action", "validate", "--draft-in", str(adv["anchor_yaml"])], env=golden_env).error_code == "SYNTAX_INVALID_ARGUMENT"
    assert invoke_cli_json(["ontology", "glossary", "--action", "validate", "--draft-in", str(adv["redos_yaml"])], env=golden_env).error_code == "SYNTAX_INVALID_ARGUMENT"

    pii_prof = golden_env.ws / "pii_clean.json"
    assert invoke_cli_json(["model", "profile", "--source", f"sqlite:{adv['pii_db']}", "--sidecar", str(adv["pii_csv"]), "--include-catalog-comments", "--out", str(pii_prof)], env=golden_env).exit_code == 0
    prof_txt = pii_prof.read_text(encoding="utf-8")
    for forbidden in ("jane@example.com", "123-45-6789", "[REDACTED_BY_DBA]", "<MASKED_PII>"):
        assert forbidden not in prof_txt

    client, svc, _ = api_client_factory()
    assert_problem_json(
        client.post("/api/v1/projects/import", files={"file": ("tampered.opendv.zip", adv["tampered_zip"].read_bytes(), "application/zip")}, data={"conflict": "fail"}),
        status=422,
        error_code="BUNDLE_HASH_MISMATCH",
    )
    assert_problem_json(
        client.post("/api/v1/projects/import", files={"file": ("symlink.opendv.zip", adv["symlink_zip"].read_bytes(), "application/zip")}, data={"conflict": "fail"}),
        status=422,
        error_code="ARCHIVE_SECURITY_VIOLATION",
    )

    # Scanned PDF wave-1 consent freeze & MCP unredacted scan block
    client.post("/api/v1/projects", json={"project_id": "j8-scan", "domain_namespace": "ibor", "baseline_content": build_account_ontology_yaml(), "baseline_format": "yaml"})
    pdf_scan = create_scanned_pdf(golden_env.ws / "scan.pdf", num_pages=2)
    doc_id = client.post("/api/v1/projects/j8-scan/sources", json={"kind": "pdf", "uri_or_filename": str(pdf_scan)}).json()["source_id"]
    assert client.post(f"/api/v1/projects/j8-scan/evidence/documents/{doc_id}/approve-scan", json={"page_numbers": [1], "rationale": "Approve page 1"}).status_code == 200

    async def _check_scan_mcp() -> None:
        psrv = create_mcp_stdio_server(profile="parsing", capability="read_only", allow_roots=[golden_env.ws], workspace_root=golden_env.ws, state_dir=golden_env.state_root / "opendv", service=svc)
        with pytest.raises(ToolError) as scan_err:
            await psrv.call_tool("parse_render_page", {"uri": str(pdf_scan), "page_number": 1, "approve_scan": False})
        assert ErrorCode.UNREDACTED_SCAN_BLOCKED in str(scan_err.value)

    asyncio.run(_check_scan_mcp())


def test_journey_09_dual_harness_phase_b_and_fibo_non_regression(
    golden_env: GoldenEnv,
    api_client_factory: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """J9: FIBO fast-path non-regression + dual-harness (MCP claude-cli vs non-MCP agy) Phase-B parity."""
    fibo_req = build_fibo_ground_request(golden_env.ws / "fibo")
    r_fibo = invoke_cli_json(["ontology", "ground", "--input", str(fibo_req), "--knowledge-source", "auto"], env=golden_env)
    assert r_fibo.exit_code == 0
    cols = {c["column_name"]: c for c in r_fibo.data["tables"][0]["columns"]}
    assert cols["cusip"]["status"] == "MATCHED" and cols["cusip"]["choices"][0]["suggested_predicate"] == "skos:exactMatch"
    assert cols["isin"]["status"] == "MATCHED" and cols["isin"]["choices"][0]["suggested_predicate"] == "skos:exactMatch"

    nw = build_northwind_sqlite(golden_env.ws / "nw9")
    # Also verify shared fake_agy wrapper executes cleanly via OPENDV_AGY_CLI_BIN
    fake_agy = write_fake_agy_wrapper(
        golden_env.root / "agy9",
        'import json, sys\nprint(json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": json.dumps({"ok": True})}}))\n',
    )
    monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(fake_agy))

    receipts_by_prov: dict[str, int] = {}
    for prov in ("claude-cli", "agy"):
        pid = f"j9-{prov}"
        client, _, harness = api_client_factory(provider=prov, selector=default_arbitrary_selector())
        client.post("/api/v1/projects", json={"project_id": pid, "domain_namespace": "retail", "domain_mode": "arbitrary"})
        client.post(f"/api/v1/projects/{pid}/sources", json={"kind": "sqlite", "uri_or_filename": str(nw.sqlite_path)})
        r1 = client.post(f"/api/v1/projects/{pid}/ontology/construct", json={}).json()
        poll_run_until_settled(client, pid, r1["run_id"])
        boot = client.post(f"/api/v1/projects/{pid}/ontology/glossary/bootstrap", json={"mode": "cold_start"}).json()
        app_r = client.post(f"/api/v1/projects/{pid}/ontology/glossary/approve", json={"expected_draft_sha256": boot["draft_sha256"], "approved_by": "steward"}).json()
        assert poll_run_until_settled(client, pid, app_r["resumed_run_id"])["status"] == "COMPLETED"
        receipts = read_bundle_grounding_receipts(client, pid, golden_env.ws / f"j9_{prov}.opendv.zip")
        receipts_by_prov[prov] = sum(1 for r in receipts if r.get("provenance") == "server_verified")
        if prov == "agy":
            assert any(getattr(r, "step", "") == "step4" for r in harness.requests)

    assert receipts_by_prov["claude-cli"] >= 1
    assert receipts_by_prov["agy"] >= 1

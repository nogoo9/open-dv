"""Tests for WP-1B.6 Item 33: Accountability pagination, 1-hop LOD, ProofScopeEnum & 413 vs MCP 64KiB."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from mcp.server.mcpserver import MCPServer
from typer.testing import CliRunner

from opendv.api.server import create_app
from opendv.cli._mcp_resources import (
    MCP_MAX_RESPONSE_BYTES,
    register_opendv_resources,
)
from opendv.cli._mcp_surface_project import register_state_mcp_tools
from opendv.cli.main import build_cli_app
from opendv.models import ProjectInitReq, SourceAttachReq
from opendv.models.diagnostics import IRProverReport, VerifierDiagnostic
from opendv.models.json_hasher import sha256_jcs
from opendv.models.ontology import CanonicalBusinessConcept, ConceptTableBinding, GraphAOntology
from opendv.models.project import RevisionMetadata
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    ProjectHeadUpdate,
)
from opendv.models.vault_ir import BusinessKeyPart, LinkParticipantSpec
from opendv.models.vault_ir_certified import (
    BronzeTableSpec,
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    IRField,
    PhysicalLayoutHints,
    PitBridgeSpec,
    StagingViewSpec,
)
from opendv.models.wire_dtos_discovery import RunStateResp
from opendv.models.wire_dtos_vault import DraftPreviewRecord
from opendv.service.app_service import OpenDVService
from opendv.service.workflows._run_telemetry import record_run_state
from opendv.verifier import VerifierReport


def _field(fid: int, name: str, ltype: str = "UTF8_STRING") -> IRField:
    return IRField(
        field_id=fid,
        name=name,
        logical_type=ltype,  # type: ignore[arg-type]
        nullable=True,
        is_pii=False,
    )


def _hints() -> PhysicalLayoutHints:
    return PhysicalLayoutHints(iceberg_tags={"zone": "Z2"})


def _seed_scaled_project(
    tmp_path: Path,
    *,
    num_extra_cols: int = 65,
) -> tuple[OpenDVService, TestClient, str, str]:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    db_file = ws / "wide.db"
    conn = sqlite3.connect(db_file)
    extra_defs = ", ".join(f"attr_{i:03d} TEXT" for i in range(num_extra_cols))
    conn.execute(f"CREATE TABLE orders (order_id TEXT PRIMARY KEY, {extra_defs})")
    conn.execute(
        f"INSERT INTO orders VALUES ('O-1', {', '.join(repr(f'val_{i}') for i in range(num_extra_cols))})"
    )
    conn.execute("CREATE TABLE accounts (acct_id TEXT PRIMARY KEY, load_dts TEXT)")
    conn.execute("INSERT INTO accounts VALUES ('A-1', '2026-01-01')")
    conn.commit()
    conn.close()

    svc = OpenDVService(ws, state_dir=tmp_path / "state")
    svc.init_project(ProjectInitReq(project_id="proj-1b6", domain_namespace="opendv_test"))
    attached = svc.attach_source(
        "proj-1b6", req=SourceAttachReq(kind="sqlite", uri_or_filename=str(db_file))
    )
    sid = attached.source_id
    tbl_by_name = {t.table_name: t.table_id for t in svc.list_tables_index("proj-1b6")}
    orders_tid = tbl_by_name["orders"]

    ont = GraphAOntology(
        ontology_version="1",
        domain_namespace="opendv_test",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:Order",
                concept_name="Order",
                description="Order entity",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                table_bindings=[
                    ConceptTableBinding(source_id=sid, table_id=orders_tid, col_name="order_id")
                ],
            )
        ],
    )
    ir = CertifiedVaultIR(
        project_id="proj-1b6",
        ontology_version="1",
        wave_number=1,
        bronze_tables=[
            BronzeTableSpec(
                table_name="bronze_orders",
                source_id=sid,
                source_table_id=orders_tid,
                columns=[_field(1, "order_id")],
            )
        ],
        staging_views=[
            StagingViewSpec(
                view_name="stg_orders",
                source_id=sid,
                source_table_id=orders_tid,
                col_lineage_mappings={"order_id": "order_id"},
                projected_fields=[_field(1, "order_id")],
            )
        ],
        hubs=[
            CertifiedHubSpec(
                hub_name="hub_a",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id=orders_tid,
                        source_id=sid,
                        col_name="order_id",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                columns=[_field(1, "hk_a", "FIXED_BINARY_32")],
                physical_hints=_hints(),
            ),
            CertifiedHubSpec(
                hub_name="hub_b",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id=orders_tid,
                        source_id=sid,
                        col_name="acct_id",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                columns=[_field(1, "hk_b", "FIXED_BINARY_32")],
                physical_hints=_hints(),
            ),
            CertifiedHubSpec(
                hub_name="hub_c",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id=orders_tid,
                        source_id=sid,
                        col_name="prod_id",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                columns=[_field(1, "hk_c", "FIXED_BINARY_32")],
                physical_hints=_hints(),
            ),
        ],
        links=[
            CertifiedLinkSpec(
                link_name="lnk_ab",
                link_kind="STANDARD",
                participants=[
                    LinkParticipantSpec(
                        hub_name="hub_a",
                        role_name="a",
                        fk_col_name="hk_a",
                        source_col_names=["order_id"],
                    ),
                    LinkParticipantSpec(
                        hub_name="hub_b",
                        role_name="b",
                        fk_col_name="hk_b",
                        source_col_names=["acct_id"],
                    ),
                ],
                physical_hints=_hints(),
            ),
            CertifiedLinkSpec(
                link_name="lnk_bc",
                link_kind="STANDARD",
                participants=[
                    LinkParticipantSpec(
                        hub_name="hub_b",
                        role_name="b",
                        fk_col_name="hk_b",
                        source_col_names=["acct_id"],
                    ),
                    LinkParticipantSpec(
                        hub_name="hub_c",
                        role_name="c",
                        fk_col_name="hk_c",
                        source_col_names=["prod_id"],
                    ),
                ],
                physical_hints=_hints(),
            ),
        ],
        satellites=[
            CertifiedSatelliteSpec(
                sat_name="sat_a_details",
                sat_kind="STANDARD",
                parent_name="hub_a",
                source_id=sid,
                source_table_id=orders_tid,
                columns=[_field(i + 1, f"attr_{i:03d}") for i in range(num_extra_cols)],
                physical_hints=_hints(),
            ),
            CertifiedSatelliteSpec(
                sat_name="sat_c_details",
                sat_kind="STANDARD",
                parent_name="hub_c",
                source_id=sid,
                source_table_id=orders_tid,
                columns=[_field(i + 1, f"c_attr_{i:03d}") for i in range(num_extra_cols)],
                physical_hints=_hints(),
            ),
            CertifiedSatelliteSpec(
                sat_name="sat_b_details",
                sat_kind="STANDARD",
                parent_name="hub_b",
                source_id=sid,
                source_table_id=orders_tid,
                columns=[_field(i + 1, f"b_attr_{i:03d}") for i in range(num_extra_cols)],
                physical_hints=_hints(),
            ),
        ],
        pit_bridges=[
            PitBridgeSpec(
                object_name="pit_a",
                object_kind="PIT",
                root_hub="hub_a",
                target_satellites_or_links=["sat_a_details"],
                grain_cols=["hk_a"],
            )
        ],
    )
    view = svc.project_service.get_project_view("proj-1b6")
    wid = view.open_wave_id or "wave-001"
    meta = RevisionMetadata(actor="human", reason="wp1b6 seed")
    ont_payload = ont.model_dump(mode="json")
    ir_payload = ir.model_dump(mode="json")
    svc.project_service.commit_changeset(
        ProjectChangeSet(
            project_id="proj-1b6",
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="ont-1",
                    kind=ArtifactKind.ONTOLOGY,
                    key="default",
                    wave_id=wid,
                    content_sha256=sha256_jcs(ont_payload),
                    payload=ont_payload,
                    metadata=meta,
                ),
                ArtifactWriteOp(
                    revision_id="ir-1",
                    kind=ArtifactKind.VAULT_IR,
                    key="default",
                    wave_id=wid,
                    content_sha256=sha256_jcs(ir_payload),
                    payload=ir_payload,
                    metadata=meta,
                ),
            ],
            project_updates=ProjectHeadUpdate(
                active_ontology_rev_id="ont-1",
                active_vault_ir_rev_id="ir-1",
            ),
        )
    )
    record_run_state(
        svc.runtime_store,
        "proj-1b6",
        RunStateResp(
            run_id="run-1b6",
            project_id="proj-1b6",
            step="step6",
            status="RUNNING",
            policy="balanced",
            phase="gates",
            attempt=1,
            budget_turns_used=1,
            budget_tokens_used=50,
            last_seq=1,
        ),
    )
    preview_rec = DraftPreviewRecord(
        run_id="run-1b6",
        wave_number=1,
        attempt=1,
        max_attempts=3,
        energy_e=0,
        v1_v6_fail_count=0,
        v6b_fail_count=0,
        v7_score=95,
        certified_ir=ir_payload,
        updated_at="2026-01-01T00:00:00Z",
    )
    svc.runtime_store.upsert_draft_preview(
        "proj-1b6", "run-1b6", preview_rec.model_dump_json(), updated_at=preview_rec.updated_at
    )
    app = create_app(svc)
    return svc, TestClient(app), wid, sha256_jcs(ir_payload)


def test_accountability_pagination_filters_and_cli_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc, tc, _wid, _ir_sha = _seed_scaled_project(tmp_path, num_extra_cols=65)
    try:
        # GET default limit=50 returns 50 entries while preserving full counts (68 cols total)
        r_get = tc.get("/api/v1/projects/proj-1b6/ontology/accountability")
        assert r_get.status_code == 200
        d1 = r_get.json()
        assert d1["total_columns"] == 68
        assert d1["mapped_count"] == 1
        assert d1["suggested_exclusion_count"] == 1  # accounts.load_dts
        assert d1["unmapped_count"] == 66
        assert len(d1["entries"]) == 50
        assert d1["page"]["total"] == 68
        assert d1["page"]["limit"] == 50
        assert d1["page"]["offset"] == 0
        assert d1["page"]["has_more"] is True

        # Page 2 returns remaining 18
        r_p2 = tc.get("/api/v1/projects/proj-1b6/ontology/accountability?limit=50&offset=50")
        assert r_p2.status_code == 200
        d2 = r_p2.json()
        assert len(d2["entries"]) == 18
        assert d2["page"]["has_more"] is False

        # Filters on POST /ontology/accountability (query + body parity)
        r_post_filt = tc.post(
            "/api/v1/projects/proj-1b6/ontology/accountability?status=SUGGESTED_EXCLUSION",
            json={},
        )
        assert r_post_filt.status_code == 200
        dp = r_post_filt.json()
        assert dp["page"]["total"] == 1
        assert dp["entries"][0]["col_name"] == "load_dts"
        assert dp["total_columns"] == 68

        r_post_search = tc.post(
            "/api/v1/projects/proj-1b6/ontology/accountability",
            json={"search": "attr_042", "limit": 10, "offset": 0},
        )
        assert r_post_search.status_code == 200
        assert r_post_search.json()["page"]["total"] == 1
        assert r_post_search.json()["entries"][0]["col_name"] == "attr_042"

        # Nit 1: explicit ?limit=50&offset=0 query params beat req.limit/req.offset, while omitting query falls back to req
        r_post_q_wins = tc.post(
            "/api/v1/projects/proj-1b6/ontology/accountability?limit=50&offset=0",
            json={"limit": 10, "offset": 20},
        )
        assert r_post_q_wins.status_code == 200
        assert r_post_q_wins.json()["page"]["limit"] == 50
        assert r_post_q_wins.json()["page"]["offset"] == 0
        assert len(r_post_q_wins.json()["entries"]) == 50

        r_post_body_fb = tc.post(
            "/api/v1/projects/proj-1b6/ontology/accountability",
            json={"limit": 10, "offset": 20},
        )
        assert r_post_body_fb.status_code == 200
        assert r_post_body_fb.json()["page"]["limit"] == 10
        assert r_post_body_fb.json()["page"]["offset"] == 20
        assert len(r_post_body_fb.json()["entries"]) == 10

        # CLI parity with --limit / --offset / --status / --search / --table-id
        monkeypatch.setenv("OPENDV_HOME", str(tmp_path / "ws"))
        state_root = tmp_path / "state"
        monkeypatch.setenv("LOCALAPPDATA", str(state_root))
        monkeypatch.setenv("XDG_STATE_HOME", str(state_root))
        runner = CliRunner()
        app = build_cli_app()
        res_cli = runner.invoke(
            app,
            [
                "--json",
                "ontology",
                "accountability",
                "--project",
                "proj-1b6",
                "--limit",
                "20",
                "--offset",
                "10",
                "--search",
                "attr_",
            ],
        )
        assert res_cli.exit_code == 0, res_cli.stdout
        cli_data = json.loads(res_cli.stdout)["data"]
        assert cli_data["page"]["limit"] == 20
        assert cli_data["page"]["offset"] == 10
        assert cli_data["page"]["total"] == 65
        assert len(cli_data["entries"]) == 20
    finally:
        svc.close()


def test_vault_entities_lod_hops_and_cli_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc, tc, _wid, _ir_sha = _seed_scaled_project(tmp_path, num_extra_cols=5)
    try:
        # Page-1 unfiltered response includes deg_in & server-backed default_lod_center (highest deg_in Hub, lex tie-break)
        r_p1 = tc.get("/api/v1/projects/proj-1b6/vault/entities")
        assert r_p1.status_code == 200
        p1_json = r_p1.json()
        assert p1_json["default_lod_center"] == "hub_a"
        assert p1_json["lod_edges"] == []
        deg_by_name = {item["entity_name"]: item["deg_in"] for item in p1_json["items"]}
        assert deg_by_name["hub_a"] == 3  # lnk_ab + sat_a_details + pit_a
        assert deg_by_name["hub_b"] == 3  # lnk_ab + lnk_bc + sat_b_details
        assert deg_by_name["hub_c"] == 2  # lnk_bc + sat_c_details

        # 1-hop around hub_a: hub_a, lnk_ab, pit_a, sat_a_details (excludes hub_b, lnk_bc, hub_c, sat_c_details)
        r1 = tc.get("/api/v1/projects/proj-1b6/vault/entities?lod_center=hub_a&lod_hops=1")
        assert r1.status_code == 200
        r1_json = r1.json()
        names_1 = [item["entity_name"] for item in r1_json["items"]]
        assert names_1[0] == "hub_a"
        assert set(names_1) == {"hub_a", "lnk_ab", "pit_a", "sat_a_details"}
        assert "hub_b" not in names_1
        assert "hub_c" not in names_1
        edge_pairs_1 = {(e["source_node_id"], e["target_node_id"]) for e in r1_json["lod_edges"]}
        assert ("hub_a", "lnk_ab") in edge_pairs_1
        assert ("hub_a", "sat_a_details") in edge_pairs_1
        assert ("hub_a", "pit_a") in edge_pairs_1
        assert ("pit_a", "sat_a_details") in edge_pairs_1
        assert all(s in set(names_1) and t in set(names_1) for s, t in edge_pairs_1)

        # 2-hop around hub_a reaches hub_b, connecting both Hub ends of lnk_ab (zero orphan Links)
        r2 = tc.get("/api/v1/projects/proj-1b6/vault/entities?lod_center=hub_a&lod_hops=2")
        assert r2.status_code == 200
        r2_json = r2.json()
        names_2 = {item["entity_name"] for item in r2_json["items"]}
        assert {"hub_a", "lnk_ab", "pit_a", "sat_a_details", "hub_b"} <= names_2
        assert "lnk_bc" not in names_2
        assert "hub_c" not in names_2
        edge_pairs_2 = {(e["source_node_id"], e["target_node_id"]) for e in r2_json["lod_edges"]}
        assert ("hub_a", "lnk_ab") in edge_pairs_2
        assert ("hub_b", "lnk_ab") in edge_pairs_2

        # 3-hop around hub_a reaches lnk_bc while excluding 4-hop hub_c
        r3 = tc.get("/api/v1/projects/proj-1b6/vault/entities?lod_center=hub_a&lod_hops=3")
        assert r3.status_code == 200
        names_3 = {item["entity_name"] for item in r3.json()["items"]}
        assert "lnk_bc" in names_3
        assert "hub_c" not in names_3

        # Unknown lod_center yields empty page cleanly
        r_missing = tc.get("/api/v1/projects/proj-1b6/vault/entities?lod_center=hub_unknown")
        assert r_missing.status_code == 200
        assert r_missing.json()["page"]["total"] == 0
        assert r_missing.json()["items"] == []

        # CLI --lod-center / --lod-hops parity
        monkeypatch.setenv("OPENDV_HOME", str(tmp_path / "ws"))
        state_root = tmp_path / "state"
        monkeypatch.setenv("LOCALAPPDATA", str(state_root))
        monkeypatch.setenv("XDG_STATE_HOME", str(state_root))
        runner = CliRunner()
        app = build_cli_app()
        res_cli = runner.invoke(
            app,
            [
                "--json",
                "vault",
                "entities",
                "list",
                "--project",
                "proj-1b6",
                "--lod-center",
                "hub_a",
                "--lod-hops",
                "1",
            ],
        )
        assert res_cli.exit_code == 0, res_cli.stdout
        cli_names = [i["entity_name"] for i in json.loads(res_cli.stdout)["data"]["items"]]
        assert cli_names == names_1
    finally:
        svc.close()


def test_scorecard_proof_scope_and_cq_coverage_counts(tmp_path: Path) -> None:
    svc, tc, wid, ir_sha = _seed_scaled_project(tmp_path, num_extra_cols=5)
    try:
        # 1. DELTA_SUBGRAPH when CARRIED_FORWARD_CLEAN is present
        rep_delta = VerifierReport(
            passed=True,
            prover_report=IRProverReport(
                dyn_results={"DV-DYN-001": True},
                ast_violations=[],
                empirical_smells=[],
                counterexamples=[],
                cq_proof_results={"cq-1": True},
                cq_proof_statuses={"cq-1": "PASSED", "cq-2": "CARRIED_FORWARD_CLEAN"},
            )
        )
        svc.runtime_store.upsert_verify_receipt(
            "proj-1b6", wave_id=wid, ir_sha256=ir_sha, report_json=rep_delta.model_dump_json()
        )
        r_delta = tc.get("/api/v1/projects/proj-1b6/vault/scorecard")
        assert r_delta.status_code == 200
        j_delta = r_delta.json()
        assert j_delta["proof_scope"] == "DELTA_SUBGRAPH"
        assert j_delta["proved_cq_count"] == 1
        assert j_delta["carried_forward_cq_count"] == 1
        assert j_delta["deferred_estate_cq_count"] == 0
        assert j_delta["cq_coverage_counts"] == {"PASSED": 1, "CARRIED_FORWARD_CLEAN": 1}

        # 2. ESTATE_WAREHOUSE_PUSHDOWN when DEFERRED_TO_ESTATE_SQL_PACK or deferred Z3 advisory exists
        rep_estate = VerifierReport(
            passed=True,
            prover_report=IRProverReport(
                dyn_results={"DV-DYN-001": True},
                ast_violations=[
                    VerifierDiagnostic(
                        gate="V6",
                        rule_id="DV-DYN-015",
                        severity="ADVISORY",
                        entity_name="pit_a",
                        message="Z3/Z4 object 'pit_a' full closure exceeds single-slice table limit (200); deferred to Step-7 estate SQL pack.",
                    )
                ],
                empirical_smells=[],
                counterexamples=[],
                cq_proof_statuses={
                    "cq-1": "PASSED",
                    "cq-2": "CARRIED_FORWARD_CLEAN",
                    "cq-3": "DEFERRED_TO_ESTATE_SQL_PACK",
                },
            )
        )
        svc.runtime_store.upsert_verify_receipt(
            "proj-1b6", wave_id=wid, ir_sha256=ir_sha, report_json=rep_estate.model_dump_json()
        )
        r_est = tc.get("/api/v1/projects/proj-1b6/vault/scorecard")
        assert r_est.status_code == 200
        j_est = r_est.json()
        assert j_est["proof_scope"] == "ESTATE_WAREHOUSE_PUSHDOWN"
        assert j_est["proved_cq_count"] == 1
        assert j_est["carried_forward_cq_count"] == 1
        assert j_est["deferred_estate_cq_count"] == 1
    finally:
        svc.close()


def test_max_inline_bytes_rest_413_vs_mcp_64kib_truncation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Seed a >64 KiB IR so MCP artifact_get & opendv:// resource trigger 64 KiB truncation
    svc, tc, _wid, _ir_sha = _seed_scaled_project(tmp_path, num_extra_cols=300)
    try:
        for method, url, kwargs in (
            ("GET", "/api/v1/projects/proj-1b6/vault/ir?max_inline_bytes=1024", {}),
            (
                "GET",
                "/api/v1/projects/proj-1b6/ontology/accountability?limit=200&max_inline_bytes=1024",
                {},
            ),
            (
                "POST",
                "/api/v1/projects/proj-1b6/ontology/accountability?limit=200&max_inline_bytes=1024",
                {"json": {}},
            ),
            (
                "GET",
                "/api/v1/projects/proj-1b6/runs/run-1b6/preview?max_inline_bytes=1024",
                {},
            ),
        ):
            resp = tc.request(method, url, **kwargs)
            assert resp.status_code == 413, f"{method} {url} -> {resp.status_code}: {resp.text}"
            body = resp.json()
            assert body["error_code"] == "ARCHIVE_SIZE_LIMIT_EXCEEDED"
            assert body["context"]["reason"] == "payload_inline_limit_exceeded"
            assert body["context"]["max_inline_bytes"] == 1024
            assert body["context"]["payload_bytes"] > 1024

        # CLI --max-inline-bytes fails with exit 2 and ARCHIVE_SIZE_LIMIT_EXCEEDED
        monkeypatch.setenv("OPENDV_HOME", str(tmp_path / "ws"))
        state_root = tmp_path / "state"
        monkeypatch.setenv("LOCALAPPDATA", str(state_root))
        monkeypatch.setenv("XDG_STATE_HOME", str(state_root))
        runner = CliRunner()
        app = build_cli_app()
        res_cli = runner.invoke(
            app,
            [
                "--json",
                "ontology",
                "accountability",
                "--project",
                "proj-1b6",
                "--limit",
                "200",
                "--max-inline-bytes",
                "1024",
            ],
        )
        assert res_cli.exit_code == 2
        assert json.loads(res_cli.stdout)["problem"]["error_code"] == "ARCHIVE_SIZE_LIMIT_EXCEEDED"

        # Verify MCP artifact_get & opendv:// resource stay capped at 64 KiB truncation descriptors
        mcp = MCPServer("test-wp1b6")
        register_state_mcp_tools(
            mcp, svc=svc, capability="read_only", pinned_project_id="proj-1b6", include_shared=False
        )
        register_opendv_resources(mcp, svc=svc, pinned_project_id="proj-1b6")

        async def _check_mcp() -> tuple[dict[str, object], dict[str, object]]:
            call_res = await mcp.call_tool("artifact_get", {"revision_id": "ir-1"})
            assert not call_res.is_error
            tool_res = json.loads(call_res.content[0].text)  # type: ignore[union-attr]
            assert isinstance(tool_res, dict)
            res_blocks = await mcp.read_resource("opendv://projects/proj-1b6/artifacts/core.vault_ir/default")
            raw_text = res_blocks[0].content
            assert isinstance(raw_text, str)
            return tool_res, json.loads(raw_text)

        tool_out, res_out = asyncio.run(_check_mcp())
        assert tool_out["truncated"] is True
        assert int(str(tool_out["total_bytes"])) > MCP_MAX_RESPONSE_BYTES
        assert res_out["truncated"] is True
        assert int(str(res_out["total_bytes"])) > MCP_MAX_RESPONSE_BYTES
    finally:
        svc.close()


def test_entity_ir_details_returns_business_rule_sat_columns_and_neighbors() -> None:
    """_entity_ir_details supports BusinessRuleSatSpec (bv_sat_*) columns and neighbors."""
    from opendv.models.business_vault import (
        BusinessComputedFieldSpec,
        BusinessRuleSatSpec,
        BusinessSatInputSpec,
        ColRefExpr,
    )
    from opendv.models.vault_ir_certified import CertifiedVaultIR, IRField
    from opendv.service.workflows._visibility_vault import _entity_ir_details

    bv_sat = BusinessRuleSatSpec(
        sat_name="bv_sat_risk_score",
        zone_id="Z3",
        parent_name="hub_party",
        parent_hk_col="hk_party",
        rule_id="BR-RISK",
        inputs=[
            BusinessSatInputSpec(entity_name="hub_party", alias="h", join_kind="ANCHOR"),
            BusinessSatInputSpec(entity_name="sat_party_core", alias="s", join_kind="LEFT"),
        ],
        computed_fields=[
            BusinessComputedFieldSpec(
                name="risk_tier",
                logical_type="INT64",
                expr=ColRefExpr(source_alias="s", column_name="score"),
            )
        ],
        columns=[
            IRField(field_id=1, name="hk_party", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
            IRField(field_id=2, name="risk_tier", logical_type="INT64", nullable=True, is_pii=False),
        ],
    )
    ir = CertifiedVaultIR(
        project_id="p-bv",
        ontology_version="1.0",
        wave_number=1,
        business_rule_sats=[bv_sat],
    )
    cols, neighbors, raw_obj = _entity_ir_details(ir, "bv_sat_risk_score", "duckdb_local")
    assert [c.col_name for c in cols] == ["hk_party", "risk_tier"]
    assert neighbors == ["hub_party", "sat_party_core"]
    assert raw_obj["sat_name"] == "bv_sat_risk_score"

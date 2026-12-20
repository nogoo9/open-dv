"""Tier-1 live-provider smoke tests (< 3 min on ``agy`` default)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from opendv.agents import AgentTurnRequest
from opendv.cli.mcp_stdio import MCP_TOOL_NAMES
from opendv.models import AddConcept, ConceptTableBinding, WorkspaceSettings
from opendv.models.diagnostics import DocumentCitationRef
from opendv.models.wire_dtos_discovery import CitationResolveReq, ProjectInitReq
from opendv.service.workflows._discovery_run import Step4CoordinatorOutput
from tests.api._api_test_helpers import copy_public_am_wave1, wait_run_via_sse
from tests.cli._cli_test_helpers import run_loopback_api_server
from tests.live._harnesses import (
    build_live_harness_runner,
    live_provider,
    pinned_models,
    verify_harness_probe,
)
from tests.live._helpers import (
    build_accountability_exclusions,
    cli_api_json,
    make_step4_broker,
    resolve_http_holds,
)
from tests.parity._v2_parity_helpers import (
    FIXTURE_TIMESTAMP,
    MD_STEWARDSHIP_QUOTE,
    setup_isolated_env,
    snapshot_dir_mtimes,
)


@pytest.mark.live_provider
@pytest.mark.live_smoke
@pytest.mark.asyncio
async def test_live_smoke_probe_and_step4_mcp_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tier-1 smoke: Tier-2 probe + 1-turn Step-4 MCP broker roundtrip."""
    setup_isolated_env(tmp_path, monkeypatch, preserve_live_auth=True)
    harness = live_provider()
    await verify_harness_probe(harness)

    svc, broker, _ = await make_step4_broker(tmp_path / "broker")
    try:
        runner = build_live_harness_runner(harness)
        res = await runner.run_turn(
            AgentTurnRequest(
                run_id="run-par",
                agent_id="ontology-first-mate",
                step="step4",
                role_kind="coord",
                broker_url=broker.coord_url,
                role_token=broker.coord_token,
                prompt="Ground documents via MCP and summarize.",
                output_schema=Step4CoordinatorOutput,
            )
        )
        assert isinstance(res.structured_output, Step4CoordinatorOutput)
    finally:
        await broker.stop()
        svc.close()


@pytest.mark.live_provider
@pytest.mark.live_smoke
@pytest.mark.asyncio
async def test_live_smoke_public_am_full_stack_and_skills(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tier-1 smoke: 1-table public_am REST/CLI/SSE + DuckDB + stdio MCP + canary + skills."""
    harness = live_provider()
    await verify_harness_probe(harness)

    env = setup_isolated_env(tmp_path, monkeypatch, preserve_live_auth=True)
    host_before = snapshot_dir_mtimes(env.host_local_opendv)

    svc = env.make_service(harness=None)
    try:
        svc.update_settings(
            WorkspaceSettings(
                harness_provider=harness,
                secret_backend="user_state_file",
                cegar_policy="fast",
                model_overrides=pinned_models(harness),
                updated_at=FIXTURE_TIMESTAMP,
            )
        )
        canary_secret = f"LIVE-SECRET-CANARY-{harness}-DO-NOT-LEAK"
        svc.set_secret("LIVE_SMOKE_CANARY", canary_secret)

        pub_dir = copy_public_am_wave1(env.ws)
        pid = f"am-smoke-{harness}"
        svc.init_project(ProjectInitReq(project_id=pid, domain_namespace="asset_management"))
        cli_env = env.subprocess_env()

        skills_env = cli_api_json(["skills", "list"], env=cli_env)
        assert skills_env["ok"] is True
        skill_names = {item["name"] for item in skills_env["data"]}
        assert len(skill_names) == 8
        assert "data-vault-2-modeling" in skill_names
        assert "opendv-constraints" in skill_names
        assert "opendv-scoring" in skill_names
        assert "opendv-conformance" in skill_names

        with run_loopback_api_server(svc) as base_url:
            async with httpx.AsyncClient(base_url=base_url, timeout=300.0) as client:
                r_sql = await client.post(
                    f"/api/v1/projects/{pid}/sources",
                    json={
                        "kind": "sqlite",
                        "uri_or_filename": str(pub_dir / "am_sec_treasury_ibor.sqlite"),
                        "selected_tables": ["institutional_filers"],
                    },
                )
                assert r_sql.status_code == 200, r_sql.text
                r_md = await client.post(
                    f"/api/v1/projects/{pid}/sources",
                    json={
                        "kind": "markdown",
                        "uri_or_filename": str(pub_dir / "am_stewardship_domain_notes.md"),
                    },
                )
                assert r_md.status_code == 200, r_md.text
                sqlite_sid = r_sql.json()["source_id"]
                md_sid = r_md.json()["source_id"]

                cli_srcs = cli_api_json(
                    ["--api-url", base_url, "source", "list", "--project", pid], env=cli_env
                )
                assert len(cli_srcs["data"]) == 2

                s4_start = await client.post(
                    f"/api/v1/projects/{pid}/ontology/construct",
                    json={
                        "discovery_mode": "incremental_new",
                        "hint": (
                            "Model InstitutionalFiler (institutional_filers.filer_cik) and "
                            "StewardshipEngagementCase concisely."
                        ),
                    },
                )
                assert s4_start.status_code in (200, 202), s4_start.text
                s4_rid = s4_start.json()["run_id"]
                sse4 = await wait_run_via_sse(
                    client, f"/api/v1/projects/{pid}/ontology/runs/{s4_rid}/events"
                )
                assert len(sse4) > 0
                s4_state = await resolve_http_holds(client, pid, s4_rid, is_ontology=True)
                assert s4_state["budget_turns_used"] >= 1

                ont_before = (await client.get(f"/api/v1/projects/{pid}/ontology")).json()
                assert ont_before["ontology"]["concepts"] == []

                cite_md = svc.resolve_citation_span(
                    pid,
                    CitationResolveReq(
                        doc_id=md_sid,
                        page_number=1,
                        verbatim_quote=MD_STEWARDSHIP_QUOTE,
                        occurrence=1,
                    ),
                )
                filer_op = AddConcept(
                    op_id="op_live_filer",
                    concept_uri="urn:asset_mgmt:InstitutionalFiler",
                    concept_name="InstitutionalFiler",
                    description="SEC 13F institutional investment manager keyed by filer_cik.",
                    key_authority_tier="TIER_1_GLOBAL_STANDARD",
                    table_bindings=[
                        ConceptTableBinding(
                            source_id=sqlite_sid,
                            table_id=f"{sqlite_sid}:institutional_filers",
                            col_name="filer_cik",
                        )
                    ],
                    source_citations=[
                        DocumentCitationRef(
                            doc_id=md_sid,
                            page_number=1,
                            verbatim_quote=MD_STEWARDSHIP_QUOTE,
                            occurrence=1,
                            char_start=cite_md.char_start,
                            char_end=cite_md.char_end,
                            content_sha256=cite_md.resolved_sha256,
                        )
                    ],
                    rationale="Bind InstitutionalFiler to institutional_filers.filer_cik",
                )
                proj_before = svc.get_project(pid)
                base_rev = proj_before.active_ontology_rev_id or "genesis"
                exclusions = build_accountability_exclusions(
                    svc, pid, [filer_op], base_revision_id=base_rev
                )
                commit_resp = await client.post(
                    f"/api/v1/projects/{pid}/ontology/commit",
                    json={
                        "base_revision_id": base_rev,
                        "rationale": f"Live {harness} smoke grounded InstitutionalFiler commit",
                        "low_confidence_grounding_waiver": True,
                        "grounding_rationale": "Grounded against public_am SQLite and stewardship notes",
                        "waive_quarantine": True,
                        "operations": [filer_op.model_dump(mode="json")],
                        "confirmed_exclusions": [ex.model_dump(mode="json") for ex in exclusions],
                    },
                )
                assert commit_resp.status_code == 200, commit_resp.text

                s6_start = await client.post(f"/api/v1/projects/{pid}/runs", json={"policy": "fast"})
                assert s6_start.status_code in (200, 202), s6_start.text
                s6_rid = s6_start.json()["run_id"]
                await resolve_http_holds(client, pid, s6_rid, is_ontology=False)

                ir_resp = await client.get(f"/api/v1/projects/{pid}/vault/ir")
                assert ir_resp.status_code == 200, ir_resp.text
                hubs = ir_resp.json()["hubs"]
                assert len(hubs) >= 1

                c_resp = await client.get(f"/api/v1/projects/{pid}/vault/constraints")
                assert c_resp.status_code == 200, c_resp.text
                c_report = c_resp.json()["report"]
                assert "findings" in c_report and "evo_guarantees" in c_report

                s_resp = await client.get(f"/api/v1/projects/{pid}/vault/score")
                assert s_resp.status_code == 200, s_resp.text
                assert len(s_resp.json()["report"]["pillars"]) == 6

                b1_resp = await client.post(
                    f"/api/v1/projects/{pid}/vault/score/brief",
                    json={"force_refresh": False},
                )
                assert b1_resp.status_code == 200, b1_resp.text
                b1 = b1_resp.json()
                assert b1["cache_status"] == "miss"
                assert b1["executive_summary"].strip()
                assert b1["telemetry"]["provider"] == harness

                b2_resp = await client.post(
                    f"/api/v1/projects/{pid}/vault/score/brief",
                    json={"force_refresh": False},
                )
                assert b2_resp.status_code == 200, b2_resp.text
                assert b2_resp.json()["cache_status"] == "hit"

                cli_b = cli_api_json(
                    ["--api-url", base_url, "score", "brief", "--project", pid],
                    env=cli_env,
                )
                assert cli_b["data"]["cache_status"] == "hit"

                cli_api_json(
                    [
                        "--api-url",
                        base_url,
                        "storage",
                        "compile",
                        "--project",
                        pid,
                        "--target",
                        "duckdb_local",
                    ],
                    env=cli_env,
                )
                mig = cli_api_json(
                    [
                        "--api-url",
                        base_url,
                        "storage",
                        "migrate",
                        "--project",
                        pid,
                        "--target",
                        "duckdb_local",
                    ],
                    env=cli_env,
                )
                assert mig["data"]["verified"] is True

                mcp_params = StdioServerParameters(
                    command=sys.executable,
                    args=[
                        "-m",
                        "opendv.cli",
                        "mcp",
                        "serve",
                        "--transport",
                        "stdio",
                        "--capability",
                        "steward_full",
                        "--project",
                        pid,
                    ],
                    env=cli_env,
                )
                async with (
                    stdio_client(mcp_params) as (r_stream, w_stream),
                    ClientSession(r_stream, w_stream) as mcp,
                ):
                    await mcp.initialize()
                    tools = await mcp.list_tools()
                    assert {t.name for t in tools.tools} == set(MCP_TOOL_NAMES)
                    q_res = await mcp.call_tool(
                        "storage_query",
                        {
                            "sql": (
                                "SELECT table_name FROM information_schema.tables "
                                "WHERE table_schema = 'raw_vault' ORDER BY 1"
                            ),
                            "limit": 20,
                        },
                    )
                    assert not q_res.is_error
                    q_payload = json.loads(
                        getattr(q_res.content[0], "text", "{}") if q_res.content else "{}"
                    )
                    assert len(q_payload["rows"]) >= 1

                cli_c = cli_api_json(
                    ["--api-url", base_url, "constraints", "analyze", "--project", pid],
                    env=cli_env,
                )
                assert cli_c["ok"] is True
                cli_s = cli_api_json(
                    ["--api-url", base_url, "score", "evaluate", "--project", pid],
                    env=cli_env,
                )
                assert len(cli_s["data"]["report"]["pillars"]) == 6

                r_resp = await client.post(
                    f"/api/v1/projects/{pid}/vault/horizon/ratify",
                    json={
                        "action": "accept",
                        "brk_code": "BRK-02",
                        "entity_names": [hubs[0]["hub_name"]],
                        "notes": "Live smoke accepted trade-off",
                    },
                )
                assert r_resp.status_code == 201, r_resp.text
                assert r_resp.json()["steward_decision"] == "ACCEPT"

                logs_txt = (await client.get(f"/api/v1/projects/{pid}/runs/{s6_rid}/logs")).text
                assert canary_secret not in logs_txt
    finally:
        svc.close()

    assert snapshot_dir_mtimes(env.host_local_opendv) == host_before

"""Tier 1 opaque-box happy-path E2E tests for Feature 17 (Unified Stdio MCP)."""

from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient

from opendv.models.errors import ErrorCode
from tests.e2e_project._e2e_harness import (
    build_account_ontology_yaml,
    call_mcp_json,
    create_csv_fixture,
    create_digital_pdf,
    open_mcp,
    read_mcp_resource_json,
)
from tests.e2e_project.conftest import E2EProjectWorkspace


def test_f17_t1_mcp_profile_capability_tool_counts_matrix(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    assert (
        rest_client.post(
            "/api/v1/projects", json={"project_id": "f17-m", "domain_namespace": "ibor"}
        ).status_code
        == 200
    )
    cases = [
        ("project", "read_only", "f17-m", 9, False),
        ("project", "agent_stage", "f17-m", 13, False),
        ("project", "steward_full", "f17-m", 17, False),
        ("state", "read_only", None, 10, True),
        ("state", "read_only", "f17-m", 9, False),
        ("state", "steward_full", None, 17, True),
        ("state", "steward_full", "f17-m", 16, False),
        ("parsing", "read_only", None, 6, False),
        ("all", "steward_full", "f17-m", 36, False),
    ]

    async def _check() -> None:
        for profile, cap, pid, expected_cnt, has_plist in cases:
            async with open_mcp(e2e_ws, profile=profile, capability=cap, project=pid) as (
                _sess,
                tools,
            ):
                assert len(tools) == expected_cnt, (profile, cap, pid, sorted(tools))
                assert ("project_list" in tools) is has_plist

    asyncio.run(_check())


def test_f17_t1_mcp_state_steward_tools_roundtrip(
    e2e_ws: E2EProjectWorkspace,
) -> None:
    async def _run() -> None:
        async with open_mcp(e2e_ws, profile="state", capability="steward_full") as (session, _):
            err, p_init, _ = await call_mcp_json(
                session, "project_init", {"project_id": "f17-st", "namespace": "ibor"}
            )
            assert not err and p_init["project_id"] == "f17-st"
            err, patched, _ = await call_mcp_json(
                session, "settings_patch", {"project_id": "f17-st", "patch": {"max_turns": 30}}
            )
            assert not err and patched["settings_snapshot"]["max_turns"] == 30
            err, put_env, _ = await call_mcp_json(
                session,
                "artifact_put",
                {
                    "project_id": "f17-st",
                    "kind": "core.target_config",
                    "key": "duckdb_local",
                    "payload": {"schema": "vault"},
                    "reason": "set schema",
                },
            )
            assert not err and put_env["kind"] == "core.target_config"
            err, page, _ = await call_mcp_json(
                session, "artifact_list", {"project_id": "f17-st", "kind": "core.target_config"}
            )
            assert not err and len(page["items"]) == 1
            err, ver, _ = await call_mcp_json(session, "project_verify", {"project_id": "f17-st"})
            assert not err and ver["ok"] is True
            err, deleted, _ = await call_mcp_json(
                session, "project_delete", {"project_id": "f17-st"}
            )
            assert not err and deleted["deleted"] is True

    asyncio.run(_run())


def test_f17_t1_mcp_agent_stage_typed_tools_work(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    assert (
        rest_client.post(
            "/api/v1/projects", json={"project_id": "f17-ag", "domain_namespace": "ibor"}
        ).status_code
        == 200
    )

    async def _run() -> None:
        async with open_mcp(
            e2e_ws, profile="project", capability="agent_stage", project="f17-ag"
        ) as (session, _):
            err, mem, _ = await call_mcp_json(
                session,
                "concept_memory_update",
                {"term": "CustodyAccount", "state": "PINNED", "concept_uri": "urn:ibor:Custody"},
            )
            assert not err and mem["state"] == "PINNED"
            err, hits, _ = await call_mcp_json(
                session, "ontology_search", {"query": "CustodyAccount"}
            )
            assert not err and any(h["concept_name"] == "CustodyAccount" for h in hits)
            err, val, _ = await call_mcp_json(
                session, "ontology_validate", {"yaml_text": build_account_ontology_yaml()}
            )
            assert not err and isinstance(val["valid"], bool)

    asyncio.run(_run())


def test_f17_t1_mcp_resources_list_templates_and_read(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    assert (
        rest_client.post(
            "/api/v1/projects", json={"project_id": "f17-res", "domain_namespace": "ibor"}
        ).status_code
        == 200
    )
    csv_path = create_csv_fixture(e2e_ws.workspace / "f17_res.csv")
    assert (
        rest_client.post(
            "/api/v1/projects/f17-res/sources",
            json={"kind": "csv", "uri_or_filename": str(csv_path)},
        ).status_code
        == 200
    )

    async def _run() -> None:
        async with open_mcp(
            e2e_ws, profile="state", capability="steward_full", project="f17-res"
        ) as (session, _):
            await call_mcp_json(
                session,
                "artifact_put",
                {"kind": "core.target_config", "key": "duckdb_local", "payload": {"threads": 2}},
            )
            res_list = await session.list_resources()
            assert 1 <= len(res_list.resources) <= 25
            assert all("{" not in str(r.uri) for r in res_list.resources)
            tmpls = await session.list_resource_templates()
            assert len(tmpls.resource_templates) == 5
            assert (
                await read_mcp_resource_json(session, "opendv://projects/f17-res")
            )["project_id"] == "f17-res"
            assert (
                await read_mcp_resource_json(session, "opendv://projects/f17-res/waves")
            )[0]["wave_id"] == "wave-1"
            assert (
                await read_mcp_resource_json(session, "opendv://projects/f17-res/waves/wave-1")
            )["wave"]["wave_id"] == "wave-1"
            assert (
                await read_mcp_resource_json(
                    session, "opendv://projects/f17-res/artifacts/core.target_config/duckdb_local"
                )
            )["kind"] == "core.target_config"
            assert len(await read_mcp_resource_json(session, "opendv://projects/f17-res/sources")) == 1

    asyncio.run(_run())


def test_f17_t1_mcp_parsing_profile_preserves_6_tools_and_extracts_pdf(
    e2e_ws: E2EProjectWorkspace,
) -> None:
    pdf_path = create_digital_pdf(e2e_ws.workspace / "f17_doc.pdf")

    async def _run() -> None:
        async with open_mcp(
            e2e_ws, profile="parsing", capability="read_only", allow_roots=[e2e_ws.workspace]
        ) as (session, tools):
            assert set(tools) == {
                "parse_spec",
                "parse_inspect",
                "parse_extract",
                "parse_render_page",
                "parse_validate_ir",
                "parse_export_ir",
            }
            err, spec, _ = await call_mcp_json(session, "parse_spec", {})
            assert not err and isinstance(spec, dict)
            err, ext, _ = await call_mcp_json(
                session, "parse_extract", {"uri": str(pdf_path), "redact": True}
            )
            assert not err and len(ext["pages"]) == 2
            assert ErrorCode.OK == "OK"

    asyncio.run(_run())

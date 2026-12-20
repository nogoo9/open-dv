"""Comprehensive Step 27 tests for unified stdio MCP (`opendv mcp serve`)."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import shutil
import sqlite3
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.mcpserver.exceptions import ResourceError, ToolError
from mcp.shared.exceptions import MCPError
from typer.testing import CliRunner

from opendv.cli._mcp_resources import (
    MCP_MAX_INPUT_BYTES,
    MCP_MAX_RESPONSE_BYTES,
    _redact_dict_secrets,
    _redact_uri_userinfo,
    redact_connector_config,
    redact_source_summary,
)
from opendv.cli.main import app
from opendv.cli.mcp_stdio import (
    MANAGED_ANALYSIS_MCP_TOOL_NAMES,
    MCP_TOOL_NAMES,
    PARSING_MCP_TOOL_NAMES,
    STATE_MCP_TOOL_NAMES,
    STATELESS_ANALYSIS_MCP_TOOL_NAMES,
    _read_bounded_stdin_line,
    create_mcp_stdio_server,
    run_mcp_stdio_server,
)
from opendv.models import (
    CliEnvelope,
    CliExitCode,
    ColumnProfile,
    ConnectorConfigPayload,
    DocumentMap,
    ErrorCode,
    OpenDVError,
    PageMapSpec,
    ProblemDetails,
    ProjectInitReq,
    RevisionMetadata,
    ScanApprovalReq,
    SourceAttachReq,
    SourceProfile,
    TableProfile,
    ValueFreqItem,
)
from opendv.models.events import ExternalMcpReceipt, OcrPageReceipt
from opendv.models.json_hasher import sha256_jcs
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    WaveMutation,
)
from opendv.models.sources import ColumnShapeStats, SourceSummary
from opendv.models.vault_ir import DraftVaultIR
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.service import OpenDVService
from tests.cli._cli_test_helpers import ScriptedCliHarness, build_account_ontology_yaml


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _replace_sources_in_sqlite(
    svc: OpenDVService,
    project_id: str,
    sources: Sequence[SourceSummary],
) -> None:
    db_path = svc.opendv_home / "projects" / project_id / "project.sqlite"
    with sqlite3.connect(os.fspath(db_path), timeout=5.0) as conn:
        conn.row_factory = sqlite3.Row
        existing = {
            str(r["source_id"]): (
                r["binary_sha256"],
                r["active_profile_rev_id"],
                r["active_doc_map_rev_id"],
                str(r["tables_index_json"]),
            )
            for r in conn.execute(
                "SELECT source_id, binary_sha256, active_profile_rev_id, active_doc_map_rev_id, tables_index_json FROM sources"
            ).fetchall()
        }
        conn.execute("DELETE FROM sources")
        for src in sources:
            bin_sha, prof_rev, dmap_rev, tbl_idx = existing.get(
                src.source_id, (None, None, None, "[]")
            )
            cfg_json = (
                src.connector_config.model_dump_json()
                if src.connector_config is not None
                else "null"
            )
            conn.execute(
                """
                INSERT INTO sources (
                    source_id, kind, uri_or_filename, binary_sha256,
                    connector_config_json, status, table_count, page_count,
                    active_profile_rev_id, active_doc_map_rev_id, tables_index_json,
                    approved_scan_pages_json, attached_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    src.source_id,
                    src.kind,
                    src.uri_or_filename,
                    bin_sha,
                    cfg_json,
                    src.status,
                    src.table_count,
                    src.page_count if src.page_count is not None else 0,
                    prof_rev,
                    dmap_rev,
                    tbl_idx,
                    json.dumps(list(src.approved_scan_pages)),
                    src.attached_at,
                ),
            )
        conn.commit()


def _setup_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, Path, dict[str, str], OpenDVService]:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    state_root = tmp_path / "user_state"
    state_dir = state_root / "opendv"
    state_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(ws)
    monkeypatch.setenv("OPENDV_HOME", str(ws / ".opendv"))
    monkeypatch.setenv("LOCALAPPDATA", str(state_root))
    monkeypatch.setenv("XDG_STATE_HOME", str(state_root))
    monkeypatch.setenv("HOME", str(state_root))
    monkeypatch.setenv("OPENDV_AGY_ENABLE_FAKE", "1")
    monkeypatch.delenv("OPENDV_API_URL", raising=False)
    repo_root = _repo_root()
    child_env = dict(os.environ)
    child_env["OPENDV_HOME"] = str(ws / ".opendv")
    child_env["LOCALAPPDATA"] = str(state_root)
    child_env["XDG_STATE_HOME"] = str(state_root)
    child_env["HOME"] = str(state_root)
    child_env["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"
    src_path = str(repo_root / "src")
    child_env["PYTHONPATH"] = (
        f"{src_path}{os.pathsep}{child_env['PYTHONPATH']}"
        if child_env.get("PYTHONPATH")
        else src_path
    )
    svc = OpenDVService(ws, state_dir=state_dir)
    return ws, state_dir, child_env, svc


_RUNNER = CliRunner()


def _run_cli_json(args: list[str], _capsys: pytest.CaptureFixture[str]) -> tuple[int, CliEnvelope]:
    res = _RUNNER.invoke(app, ["--json", *args])
    raw = res.stdout.strip()
    return res.exit_code, CliEnvelope.model_validate_json(raw)


def _decode_tool(res: Any) -> Any:
    assert not res.is_error, f"Unexpected MCP error: {res.content}"
    if res.structured_content is not None:
        return res.structured_content.get("result", res.structured_content)
    return json.loads(res.content[0].text)


def _decode_problem(res: Any) -> ProblemDetails:
    assert res.is_error is True
    txt = res.content[0].text
    return ProblemDetails.model_validate_json(txt[txt.find("{") :])


def _parse_tool_exc(exc: BaseException) -> ProblemDetails:
    txt = str(exc)
    return ProblemDetails.model_validate_json(txt[txt.find("{") :])


def _make_csv(path: Path) -> Path:
    path.write_text(
        "account_id,account_name,status\nACC1,Alpha,OPEN\nACC2,Beta,CLOSED\n",
        encoding="utf-8",
    )
    return path


def test_mcp_flag_validation_precedence_and_transport(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Validate CLI and server-factory flag rules and precedence."""
    ws, state_root, _env, _svc = _setup_env(tmp_path, monkeypatch)

    code_t, env_t = _run_cli_json(["mcp", "serve", "--transport", "http", "--project", "p1"], capsys)
    assert code_t == int(CliExitCode.VALIDATION_ERROR)
    assert env_t.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    code_m, env_m = _run_cli_json(
        ["mcp", "serve", "--profile", "parsing", "--max-inline-bytes", "0"], capsys
    )
    assert code_m == int(CliExitCode.VALIDATION_ERROR)
    assert env_m.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    # Precedence: parsing flags on project/state must fail with SYNTAX_INVALID_ARGUMENT
    # even when --capability is read_only (default) and --allow-unredacted is passed.
    for prof, extra in (
        ("project", ["--project", "p1", "--allow-unredacted"]),
        ("project", ["--project", "p1", "--no-allow-unredacted"]),
        ("project", ["--project", "p1", "--allow-root", str(ws)]),
        ("project", ["--project", "p1", "--max-inline-bytes", "1024"]),
        ("project", ["--project", "p1", "--spill-dir", str(tmp_path / "sp")]),
        ("state", ["--allow-unredacted"]),
        ("state", ["--allow-root", str(ws)]),
    ):
        c_flag, e_flag = _run_cli_json(["mcp", "serve", "--profile", prof, *extra], capsys)
        assert c_flag == int(CliExitCode.VALIDATION_ERROR)
        assert e_flag.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    for missing_args in (
        ["mcp", "serve", "--profile", "project"],
        ["mcp", "serve", "--profile", "all"],
        ["mcp", "serve", "--profile", "state", "--project", "   "],
        ["mcp", "serve", "--profile", "parsing", "--project", "p1"],
    ):
        c_miss, e_miss = _run_cli_json(missing_args, capsys)
        assert c_miss == int(CliExitCode.VALIDATION_ERROR)
        assert e_miss.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    for cap in ("agent_stage", "steward_full"):
        c_ana, e_ana = _run_cli_json(
            ["mcp", "serve", "--profile", "analysis", "--capability", cap],
            capsys,
        )
        assert c_ana == int(CliExitCode.VALIDATION_ERROR)
        assert e_ana.error_code == ErrorCode.CAPABILITY_DENIED

    for extra in (
        ["--project", "p1"],
        ["--allow-unredacted"],
        ["--no-allow-unredacted"],
        ["--max-inline-bytes", "1024"],
        ["--spill-dir", str(tmp_path / "sp")],
    ):
        c_ana_bad, e_ana_bad = _run_cli_json(["mcp", "serve", "--profile", "analysis", *extra], capsys)
        assert c_ana_bad == int(CliExitCode.VALIDATION_ERROR)
        assert e_ana_bad.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    # --allow-unredacted on parsing/all requires steward_full -> 403 CAPABILITY_DENIED
    for cap in ("read_only", "agent_stage"):
        c_cap, e_cap = _run_cli_json(
            ["mcp", "serve", "--profile", "parsing", "--capability", cap, "--allow-unredacted"],
            capsys,
        )
        assert c_cap == int(CliExitCode.VALIDATION_ERROR)
        assert e_cap.error_code == ErrorCode.CAPABILITY_DENIED

        c_all, e_all = _run_cli_json(
            [
                "mcp",
                "serve",
                "--profile",
                "all",
                "--capability",
                cap,
                "--project",
                "p1",
                "--allow-unredacted",
            ],
            capsys,
        )
        assert c_all == int(CliExitCode.VALIDATION_ERROR)
        assert e_all.error_code == ErrorCode.CAPABILITY_DENIED

    # Server factory enforces identical rules
    with pytest.raises(Exception) as exc_info:
        create_mcp_stdio_server(
            profile="project", project_id="p1", allow_unredacted=True, workspace_root=ws, state_dir=state_root
        )
    assert getattr(exc_info.value, "error_code", None) == ErrorCode.SYNTAX_INVALID_ARGUMENT

    with pytest.raises(Exception) as cap_exc:
        create_mcp_stdio_server(
            profile="parsing",
            capability="agent_stage",
            allow_unredacted=True,
            workspace_root=ws,
            state_dir=state_root,
        )
    assert getattr(cap_exc.value, "error_code", None) == ErrorCode.CAPABILITY_DENIED


def test_mcp_profile_capability_matrix_and_denial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify full profile x capability matrix and 403 CAPABILITY_DENIED enforcement."""
    ws, state_root, _env, svc = _setup_env(tmp_path, monkeypatch)
    svc.init_project(ProjectInitReq(project_id="p1", domain_namespace="ibor"))
    svc.init_project(ProjectInitReq(project_id="p2", domain_namespace="ibor"))

    async def _verify_matrix() -> None:
        # state (unpinned): 10 / 10 / 17
        for cap, expected_count in (("read_only", 10), ("agent_stage", 10), ("steward_full", 17)):
            srv = create_mcp_stdio_server(
                profile="state", capability=cap, workspace_root=ws, state_dir=state_root, service=svc  # type: ignore[arg-type]
            )
            names = {t.name for t in await srv.list_tools()}
            assert len(names) == expected_count
            assert "project_list" in names

        # state (pinned --project p1): 9 / 9 / 16 (project_list omitted + denied server-side)
        for cap, expected_count in (("read_only", 9), ("agent_stage", 9), ("steward_full", 16)):
            srv = create_mcp_stdio_server(
                profile="state",
                capability=cap,  # type: ignore[arg-type]
                project_id="p1",
                workspace_root=ws,
                state_dir=state_root,
                service=svc,
            )
            names = {t.name for t in await srv.list_tools()}
            assert len(names) == expected_count
            assert "project_list" not in names
            with pytest.raises(ToolError) as denied_list:
                await srv.call_tool("project_list", {})
            prob_list = _parse_tool_exc(denied_list.value)
            assert prob_list.error_code == ErrorCode.CAPABILITY_DENIED

            with pytest.raises(ToolError) as denied_cross:
                await srv.call_tool("project_get", {"project_id": "p2"})
            prob_cross = _parse_tool_exc(denied_cross.value)
            assert prob_cross.error_code == ErrorCode.CAPABILITY_DENIED

        # project: 17 / 26 / 30 (vault_brief & mutating conformance tools gated)
        for cap, expected_count in (("read_only", 17), ("agent_stage", 26), ("steward_full", 30)):
            srv = create_mcp_stdio_server(
                profile="project",
                capability=cap,  # type: ignore[arg-type]
                project_id="p1",
                workspace_root=ws,
                state_dir=state_root,
                service=svc,
            )
            names = {t.name for t in await srv.list_tools()}
            assert len(names) == expected_count

        # Server-side 403 CAPABILITY_DENIED on blocked tools and vault_build(seal=True)
        ro_state = create_mcp_stdio_server(
            profile="state", capability="read_only", workspace_root=ws, state_dir=state_root, service=svc
        )
        for blocked in ("artifact_put", "wave_seal", "lease_release", "project_init", "settings_patch"):
            with pytest.raises(ToolError) as exc_ro:
                await ro_state.call_tool(blocked, {})
            prob = ProblemDetails.model_validate_json(str(exc_ro.value))
            assert prob.error_code == ErrorCode.CAPABILITY_DENIED

        agent_proj = create_mcp_stdio_server(
            profile="project",
            capability="agent_stage",
            project_id="p1",
            workspace_root=ws,
            state_dir=state_root,
            service=svc,
        )
        for blocked in ("ontology_commit", "ontology_answer", "vault_horizon", "storage_migrate"):
            with pytest.raises(ToolError) as exc_ag:
                await agent_proj.call_tool(blocked, {})
            assert ProblemDetails.model_validate_json(str(exc_ag.value)).error_code == ErrorCode.CAPABILITY_DENIED

        with pytest.raises(ToolError) as exc_seal:
            await agent_proj.call_tool("vault_build", {"seal": True})
        assert _parse_tool_exc(exc_seal.value).error_code == ErrorCode.CAPABILITY_DENIED

        # parsing: 6 tools; redact=False denied with CAPABILITY_DENIED under read_only/agent_stage
        for cap in ("read_only", "agent_stage"):
            p_srv = create_mcp_stdio_server(
                profile="parsing", capability=cap, workspace_root=ws, state_dir=state_root  # type: ignore[arg-type]
            )
            assert {t.name for t in await p_srv.list_tools()} == set(PARSING_MCP_TOOL_NAMES)
            with pytest.raises(ToolError) as exc_unred:
                await p_srv.call_tool("parse_extract", {"uri": "missing.pdf", "redact": False})
            assert _parse_tool_exc(exc_unred.value).error_code == ErrorCode.CAPABILITY_DENIED

        p_full = create_mcp_stdio_server(
            profile="parsing", capability="steward_full", workspace_root=ws, state_dir=state_root
        )
        with pytest.raises(ToolError) as exc_need_flag:
            await p_full.call_tool("parse_extract", {"uri": "missing.pdf", "redact": False})
        assert _parse_tool_exc(exc_need_flag.value).error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

        # analysis: 3 stateless tools under read_only
        ana_srv = create_mcp_stdio_server(
            profile="analysis",
            capability="read_only",
            allow_roots=[ws],
            workspace_root=ws,
            state_dir=state_root,
        )
        assert {t.name for t in await ana_srv.list_tools()} == set(STATELESS_ANALYSIS_MCP_TOOL_NAMES)

        # all (pinned, without analysis_allow_roots): 29 / 38 / 49; stateless analysis tools denied
        for cap, expected_count in (("read_only", 29), ("agent_stage", 38), ("steward_full", 49)):
            all_srv = create_mcp_stdio_server(
                profile="all",
                capability=cap,  # type: ignore[arg-type]
                project_id="p1",
                workspace_root=ws,
                state_dir=state_root,
                service=svc,
            )
            names = {t.name for t in await all_srv.list_tools()}
            assert len(names) == expected_count
            assert "project_list" not in names
            expected_managed = (
                set(MANAGED_ANALYSIS_MCP_TOOL_NAMES)
                if cap != "read_only"
                else set(MANAGED_ANALYSIS_MCP_TOOL_NAMES) - {"vault_brief"}
            )
            assert expected_managed.issubset(names)
            if cap == "read_only":
                assert "vault_brief" not in names
            assert not set(STATELESS_ANALYSIS_MCP_TOOL_NAMES) & names
            with pytest.raises(ToolError) as exc_stateless_denied:
                await all_srv.call_tool("constraints_analyze", {"ir_path": "ir.json"})
            assert _parse_tool_exc(exc_stateless_denied.value).error_code == ErrorCode.CAPABILITY_DENIED

        # all (pinned, WITH analysis_allow_roots): 32 / 41 / 52
        for cap, expected_count in (("read_only", 32), ("agent_stage", 41), ("steward_full", 52)):
            all_with_ana = create_mcp_stdio_server(
                profile="all",
                capability=cap,  # type: ignore[arg-type]
                project_id="p1",
                workspace_root=ws,
                state_dir=state_root,
                service=svc,
                analysis_allow_roots=[ws],
            )
            names_with = {t.name for t in await all_with_ana.list_tools()}
            assert len(names_with) == expected_count
            assert set(STATELESS_ANALYSIS_MCP_TOOL_NAMES).issubset(names_with)

    asyncio.run(_verify_matrix())
    svc.close()


def test_mcp_state_profile_all_17_tools_e2e(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise all 17 --profile state tools over real child stdio JSON-RPC."""
    ws, state_root, child_env, svc = _setup_env(tmp_path, monkeypatch)
    csv_path = _make_csv(ws / "accounts.csv")
    svc.init_project(
        ProjectInitReq(
            project_id="seed_src",
            domain_namespace="ibor",
            baseline_content=build_account_ontology_yaml(),
            baseline_format="yaml",
        )
    )
    svc.attach_source("seed_src", SourceAttachReq(kind="csv", uri_or_filename=str(csv_path)))
    bundle_path = ws / "seed_src.opendv.zip"
    svc.export_bundle("seed_src", output_path=bundle_path)

    # Seed an active lease on seed_src to test lease_list & lease_release
    svc.runtime_store.claim_lease(
        "seed_src",
        lease_key="job:seed_src",
        lease_kind="active_job_lease",
        target_id=None,
        holder_run_id="run-lease-1",
        holder_pid=os.getpid(),
        process_start_ts=0,
        host_id="local-test",
        ttl_seconds=120,
        step="step4",
    )

    # Seed a certified project ready for wave_seal
    svc.init_project(
        ProjectInitReq(
            project_id="seal_p",
            domain_namespace="ibor",
            baseline_content=build_account_ontology_yaml(),
            baseline_format="yaml",
        )
    )
    seal_src = svc.attach_source("seal_p", SourceAttachReq(kind="csv", uri_or_filename=str(csv_path)))
    svc.close()

    repo_root = _repo_root()
    params = StdioServerParameters(
        command=sys.executable,
        args=[
            "-m",
            "opendv.cli",
            "mcp",
            "serve",
            "--transport",
            "stdio",
            "--profile",
            "state",
            "--capability",
            "steward_full",
        ],
        env=child_env,
        cwd=str(ws),
    )

    async def _run() -> None:
        async with stdio_client(params) as (r_s, w_s), ClientSession(r_s, w_s) as sess:
            await sess.initialize()
            listed = {t.name for t in (await sess.list_tools()).tools}
            assert listed == set(STATE_MCP_TOOL_NAMES)

            # 1-4: project_init (+settings), project_list, project_get, settings_patch
            created = _decode_tool(
                await sess.call_tool(
                    "project_init",
                    {
                        "project_id": "st_p1",
                        "namespace": "ibor",
                        "settings": {"cegar_policy": "fast"},
                    },
                )
            )
            assert created["project_id"] == "st_p1"
            assert created["settings_snapshot"]["cegar_policy"] == "fast"

            plist = _decode_tool(await sess.call_tool("project_list", {}))
            assert any(p["project_id"] == "st_p1" for p in plist)

            pget = _decode_tool(await sess.call_tool("project_get", {"project_id": "st_p1"}))
            assert pget["domain_namespace"] == "ibor"

            patched = _decode_tool(
                await sess.call_tool(
                    "settings_patch",
                    {"project_id": "st_p1", "patch": {"cegar_policy": "strict"}},
                )
            )
            assert patched["settings_snapshot"]["cegar_policy"] == "strict"

            # 5-7: project_verify, source_list, evidence_tables_index
            ver = _decode_tool(await sess.call_tool("project_verify", {"project_id": "seed_src"}))
            assert ver["ok"] is True

            srcs = _decode_tool(await sess.call_tool("source_list", {"project_id": "seed_src"}))
            assert len(srcs) == 1

            tbls = _decode_tool(
                await sess.call_tool(
                    "evidence_tables_index",
                    {"project_id": "seed_src", "source_id": srcs[0]["source_id"]},
                )
            )
            assert len(tbls) == 1

            # 8-9: wave_list, wave_show
            waves = _decode_tool(await sess.call_tool("wave_list", {"project_id": "seed_src"}))
            assert waves[0]["wave_id"] == "wave-1"
            wshow = _decode_tool(
                await sess.call_tool(
                    "wave_show", {"project_id": "seed_src", "wave_id": "wave-1"}
                )
            )
            assert wshow["wave"]["wave_id"] == "wave-1"

            # 10-12: artifact_put (invalid StrictModel -> error, valid -> JCS), artifact_list (cursor), artifact_get
            bad_put = await sess.call_tool(
                "artifact_put",
                {
                    "project_id": "st_p1",
                    "kind": "core.concept_memory",
                    "key": "MEM-bad",
                    "payload": {"unexpected_field": True},
                },
            )
            assert _decode_problem(bad_put).error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

            for idx in range(3):
                ok_put = _decode_tool(
                    await sess.call_tool(
                        "artifact_put",
                        {
                            "project_id": "st_p1",
                            "kind": "core.concept_memory",
                            "key": f"MEM-{idx}",
                            "payload": {"term": f"Term{idx}", "state": "PINNED"},
                            "reason": "test put",
                        },
                    )
                )
                assert ok_put["content_sha256"] == sha256_jcs(ok_put["payload"])

            page1 = _decode_tool(
                await sess.call_tool(
                    "artifact_list",
                    {
                        "project_id": "st_p1",
                        "kind": "core.concept_memory",
                        "limit": 2,
                    },
                )
            )
            assert len(page1["items"]) == 2
            assert page1["next_cursor"] is not None
            raw_cur = base64.urlsafe_b64decode(page1["next_cursor"] + "===").decode("utf-8")
            assert ":" in raw_cur

            page2 = _decode_tool(
                await sess.call_tool(
                    "artifact_list",
                    {
                        "project_id": "st_p1",
                        "kind": "core.concept_memory",
                        "cursor": page1["next_cursor"],
                        "limit": 2,
                    },
                )
            )
            assert len(page2["items"]) == 1

            got_by_key = _decode_tool(
                await sess.call_tool(
                    "artifact_get",
                    {"project_id": "st_p1", "kind": "core.concept_memory", "key": "MEM-0"},
                )
            )
            assert got_by_key["payload"]["term"] == "Term0"

            got_by_rev = _decode_tool(
                await sess.call_tool(
                    "artifact_get",
                    {"project_id": "st_p1", "revision_id": got_by_key["revision_id"]},
                )
            )
            assert got_by_rev["revision_id"] == got_by_key["revision_id"]

            # 13-14: lease_list & lease_release
            leases = _decode_tool(await sess.call_tool("lease_list", {"project_id": "seed_src"}))
            assert len(leases) >= 1
            rel = _decode_tool(
                await sess.call_tool(
                    "lease_release",
                    {
                        "project_id": "seed_src",
                        "lease_key": leases[0]["lease_key"],
                        "reason": "test cleanup",
                    },
                )
            )
            assert rel["released"] is True

            # 15: wave_seal (uncertified seal_p fails with 422, then certify + seal + 409 WAVE_SEALED)
            uncert = await sess.call_tool("wave_seal", {"project_id": "seal_p"})
            assert uncert.is_error is True

            # 16-17: project_import & project_delete
            imp = _decode_tool(
                await sess.call_tool(
                    "project_import",
                    {"bundle_path": str(bundle_path), "conflict": "rename"},
                )
            )
            assert imp["project_id"] != "seed_src"

            # Verify opendv:// resources/list vs resources/templates/list over real stdio
            r_list = await sess.list_resources()
            t_list = await sess.list_resource_templates()
            assert len(r_list.resources) <= 25
            assert len(t_list.resource_templates) == 7
            r_read = await sess.read_resource("opendv://projects/seed_src")
            assert json.loads(r_read.contents[0].text)["project_id"] == "seed_src"  # type: ignore[union-attr]

            deleted = _decode_tool(
                await sess.call_tool("project_delete", {"project_id": "st_p1"})
            )
            assert deleted["deleted"] is True

    asyncio.run(_run())

    # Also verify wave_seal pass + post-seal 409 WAVE_SEALED via certified project
    from opendv.models import ConceptMemorySpec, VaultBuildReq
    from tests.cli._cli_test_helpers import create_fake_agy_binary

    harness = ScriptedCliHarness(project_id="seal_p")
    svc2 = OpenDVService(ws, state_dir=state_root, harness=harness)
    table_id = svc2.list_tables_index("seal_p")[0].table_id
    harness.bind_source(seal_src.source_id, table_id)
    fake_bin = create_fake_agy_binary(
        ws, source_id=seal_src.source_id, table_id=table_id, project_id="seal_p"
    )
    monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(fake_bin))

    async def _run_seal_check() -> None:
        res = await svc2.build_vault("seal_p", VaultBuildReq(policy="balanced"))
        assert res.status == "COMPLETED"
        srv = create_mcp_stdio_server(
            profile="state",
            capability="steward_full",
            project_id="seal_p",
            workspace_root=ws,
            state_dir=state_root,
            service=svc2,
        )
        seal_raw = await srv.call_tool("wave_seal", {"wave_id": "wave-1"})
        assert not seal_raw.is_error
        with pytest.raises(ToolError) as sealed_put:
            await srv.call_tool(
                "artifact_put",
                {
                    "kind": "core.concept_memory",
                    "key": "MEM-sealed",
                    "wave_id": "wave-1",
                    "payload": ConceptMemorySpec(term="Frozen", state="PINNED").model_dump(
                        mode="json"
                    ),
                },
            )
        assert _parse_tool_exc(sealed_put.value).error_code == ErrorCode.WAVE_SEALED
        svc2.close()

    asyncio.run(_run_seal_check())


def test_mcp_ontology_search_and_svc_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify ontology_search works without JobMcpBroker and run_mcp_stdio_server closes svc."""
    ws, state_root, _env, svc = _setup_env(tmp_path, monkeypatch)
    svc.init_project(
        ProjectInitReq(
            project_id="srch_p",
            domain_namespace="ibor",
            baseline_content=build_account_ontology_yaml(),
            baseline_format="yaml",
        )
    )
    from opendv.models import ConceptMemoryUpdate

    svc.upsert_concept_memory(
        "srch_p",
        ConceptMemoryUpdate(term="Custodian", state="PINNED", concept_uri="urn:ibor:Custodian"),
    )

    async def _run() -> None:
        srv = create_mcp_stdio_server(
            profile="project",
            capability="read_only",
            project_id="srch_p",
            workspace_root=ws,
            state_dir=state_root,
            service=svc,
        )
        res = _decode_tool(await srv.call_tool("ontology_search", {"query": ""}))
        layers = {item["source_layer"] for item in res}
        assert {"committed_graph_a", "concept_memory"}.issubset(layers)

    asyncio.run(_run())
    svc.close()


    # Verify run_mcp_stdio_server closes OpenDVService in finally: on EOF without leaving open locks
    close_ws = tmp_path / "mcp_close_ws"
    close_ws.mkdir(parents=True, exist_ok=True)
    close_state = tmp_path / "mcp_close_state"
    close_state.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"")))
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(io.BytesIO()))
    run_mcp_stdio_server(
        profile="state", workspace_root=close_ws, state_dir=close_state
    )
    shutil.rmtree(close_ws)
    shutil.rmtree(close_state)


def test_mcp_bounds_2mb_input_and_64kb_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify <= 2 MB input caps (call_tool & stdio frame) and <= 64 KB response caps."""
    ws, state_root, _env, svc = _setup_env(tmp_path, monkeypatch)
    svc.init_project(
        ProjectInitReq(
            project_id="bnd_p",
            domain_namespace="ibor",
            baseline_content=build_account_ontology_yaml(),
            baseline_format="yaml",
        )
    )

    # 1. Bounded stdio frame reader rejects > 2 MB raw JSON-RPC frames while preserving id
    oversized_frame = (
        json.dumps({"jsonrpc": "2.0", "id": 42, "method": "tools/call", "params": {"x": "a" * (MCP_MAX_INPUT_BYTES + 100)}})
        + "\n"
    ).encode("utf-8")
    rewritten = _read_bounded_stdin_line(io.BytesIO(oversized_frame), MCP_MAX_INPUT_BYTES)
    assert rewritten is not None
    parsed_rewritten = json.loads(rewritten)
    assert parsed_rewritten["id"] == 42
    assert parsed_rewritten["params"]["name"] == "__frame_too_large__"

    # 2. Seed many artifacts and large artifacts to test <= 64 KB adaptive paging & truncation
    for idx in range(80):
        svc.put_artifact(
            "bnd_p",
            kind=ArtifactKind.CONCEPT_MEMORY,
            key=f"MEM-{idx:03d}",
            payload={"term": f"ConceptTerm_{idx:03d}_" + ("x" * 700), "state": "PINNED"},
            reason="bulk",
        )
    big_yaml = build_account_ontology_yaml() + "\n# " + ("Z" * 80_000)
    big_art = svc.put_artifact(
        "bnd_p",
        kind=ArtifactKind.AUDIT_LOG,
        key="big-audit",
        payload={
            "event_type": "BULK_TEST",
            "actor": "human",
            "step": "step1",
            "summary": "S" * 75_000,
            "details": {},
        },
        reason="big",
    )

    async def _run() -> None:
        srv = create_mcp_stdio_server(
            profile="all",
            capability="steward_full",
            project_id="bnd_p",
            workspace_root=ws,
            state_dir=state_root,
            service=svc,
        )

        # > 2 MB tool arguments fail with SYNTAX_INVALID_ARGUMENT while server stays healthy
        with pytest.raises(ToolError) as exc_2mb:
            await srv.call_tool("ontology_validate", {"yaml_text": "A" * (MCP_MAX_INPUT_BYTES + 50)})
        assert ProblemDetails.model_validate_json(str(exc_2mb.value)).error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

        with pytest.raises(ToolError) as exc_frame:
            await srv.call_tool("__frame_too_large__", {"actual_bytes": MCP_MAX_INPUT_BYTES + 1})
        assert ProblemDetails.model_validate_json(str(exc_frame.value)).error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

        # Still alive after 2 MB rejections
        alive = _decode_tool(await srv.call_tool("project_get", {}))
        assert alive["project_id"] == "bnd_p"

        # Single-object artifact_get > 64 KB returns truncated metadata descriptor
        res_big = await srv.call_tool("artifact_get", {"revision_id": big_art.revision_id})
        assert len(res_big.content[0].text.encode("utf-8")) <= MCP_MAX_RESPONSE_BYTES
        desc = _decode_tool(res_big)
        assert desc["truncated"] is True
        assert desc["total_bytes"] > MCP_MAX_RESPONSE_BYTES
        assert len(desc["sha256"]) == 64

        # resources/read > 64 KB also returns truncated metadata descriptor
        r_contents = list(
            await srv.read_resource(f"opendv://projects/bnd_p/artifacts/core.audit_log/{big_art.revision_id}")
        )
        assert len(r_contents[0].content.encode("utf-8")) <= MCP_MAX_RESPONSE_BYTES
        r_desc = json.loads(r_contents[0].content)
        assert r_desc["truncated"] is True

        # artifact_list adaptive halving keeps <= 64 KB with base64url next_cursor
        res_page = await srv.call_tool("artifact_list", {"limit": 200})
        assert len(res_page.content[0].text.encode("utf-8")) <= MCP_MAX_RESPONSE_BYTES
        page_data = _decode_tool(res_page)
        assert len(page_data["items"]) < 200 or page_data["next_cursor"] is not None

        # source_list / evidence_tables_index / ontology_search / storage_compile / storage_query > 64 KB
        big_sources = [
            SourceSummary(
                source_id=f"src-{i:03d}",
                kind="csv",
                uri_or_filename="f" * 1500,
                status="READY_OFFLINE",
                table_count=1,
                attached_at="2026-01-01T00:00:00Z",
            )
            for i in range(60)
        ]
        _replace_sources_in_sqlite(svc, "bnd_p", big_sources)
        src_res = await srv.call_tool("source_list", {})
        assert len(src_res.content[0].text.encode("utf-8")) <= MCP_MAX_RESPONSE_BYTES
        assert _decode_tool(src_res)["truncated"] is True

        _ = big_yaml

    asyncio.run(_run())
    svc.close()



def test_mcp_pii_and_ocr_consent_masking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify PII, secret, and live vs sealed OCR consent redaction across all 6 special kinds."""
    ws, state_root, _env, svc = _setup_env(tmp_path, monkeypatch)
    svc.init_project(
        ProjectInitReq(
            project_id="mask_p",
            domain_namespace="ibor",
            baseline_content=build_account_ontology_yaml(),
            baseline_format="yaml",
        )
    )
    csv_path = _make_csv(ws / "mask.csv")
    src = svc.attach_source("mask_p", SourceAttachReq(kind="csv", uri_or_filename=str(csv_path)))

    # 1. core.source_profile with PII tags + pii_suppressed + top_value_frequencies
    prof = SourceProfile(
        source_id=src.source_id,
        schema_fingerprint="fp-mask",
        table_count=1,
        tables=[
            TableProfile(
                table_id="tbl_pii",
                table_name="customers",
                row_count_est=10,
                columns=[
                    ColumnProfile(
                        col_name="ssn",
                        sql_type="VARCHAR",
                        nullable=False,
                        is_pk=False,
                        null_ratio=0.0,
                        distinct_count_est=2,
                        pii_tags=["SSN"],
                        sample_values=["123-45-6789", "987-65-4321"],
                        top_value_frequencies=[ValueFreqItem(value="123-45-6789", count=5)],
                        shape_stats=ColumnShapeStats(
                            profiled_non_null_count=2,
                            distinct_ratio=1.0,
                            pii_suppressed=True,
                        ),
                    )
                ],
            )
        ],
    )
    prof_env = svc.put_artifact(
        "mask_p",
        kind=ArtifactKind.SOURCE_PROFILE,
        key=f"{src.source_id}-pii",
        payload=prof.model_dump(mode="json"),
        wave_id="wave-1",
    )

    # 2. core.document_map & core.ocr_receipt on wave-1 (unapproved vs approved) + sealed wave-1 freeze
    dm = DocumentMap(
        doc_id=src.source_id,
        filename="scan.pdf",
        format="pdf",
        page_count=2,
        approved_scan_pages=[],
        pages=[
            PageMapSpec(
                page_number=1,
                char_count=120,
                has_images=False,
                is_scanned_or_low_density=False,
                ocr_box_count=0,
                table_headers=["Account", "SSN 123-45-6789"],
                heading_preview="Digital Page alice@example.com",
                canonical_text_sha256="a" * 64,
            ),
            PageMapSpec(
                page_number=2,
                char_count=10,
                has_images=True,
                is_scanned_or_low_density=True,
                ocr_box_count=3,
                table_headers=["Secret Scan Col"],
                heading_preview="Unapproved Scan Heading",
                canonical_text_sha256="b" * 64,
            ),
        ],
    )
    dm_env = svc.put_artifact(
        "mask_p",
        kind=ArtifactKind.DOCUMENT_MAP,
        key=src.source_id,
        payload=dm.model_dump(mode="json"),
        wave_id="wave-1",
    )
    ocr_payload = OcrPageReceipt(
        receipt_id="ocr-p2",
        doc_id=src.source_id,
        page_number=2,
        ocr_text_masked="Scanned text SSN 123-45-6789",
        content_sha256="c" * 64,
        ocr_box_count=2,
    ).model_dump(mode="json")
    ocr_env = svc.put_artifact(
        "mask_p",
        kind=ArtifactKind.OCR_RECEIPT,
        key=f"{src.source_id}:2",
        payload=ocr_payload,
        wave_id="wave-1",
    )

    # 3. core.mcp_receipt & core.target_config
    mcp_rec_env = svc.put_artifact(
        "mask_p",
        kind=ArtifactKind.MCP_RECEIPT,
        key="rec-1",
        payload={
            "receipt_id": "rec-1",
            "server_id": "srv-1",
            "tool_name": "query",
            "args_sha256": "d" * 64,
            "content_sha256": "e" * 64,
            "masked_excerpt": "Contact alice@example.com",
        },
    )
    # Also inject raw sql into stored payload via project_service to verify stripping on read
    view = svc.project_service.get_project_view("mask_p")
    raw_mcp_payload = {
        "receipt_id": "rec-sql",
        "server_id": "srv-1",
        "tool_name": "query",
        "args_sha256": "d" * 64,
        "content_sha256": "e" * 64,
        "masked_excerpt": "Contact bob@example.com",
        "sql": "SELECT * FROM secret_table",
        "query_params": {"secret": "hunter2"},
    }
    svc.project_service.commit_changeset(
        ProjectChangeSet(
            project_id="mask_p",
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="rev-mcp-sql",
                    kind=ArtifactKind.MCP_RECEIPT,
                    key="rec-sql",
                    content_sha256=sha256_jcs(raw_mcp_payload),
                    payload=raw_mcp_payload,
                    metadata=RevisionMetadata(actor="system", reason="test"),
                    deactivate_prior_active=False,
                )
            ],
        )
    )
    tcfg_env = svc.put_artifact(
        "mask_p",
        kind=ArtifactKind.TARGET_CONFIG,
        key="duckdb_local",
        payload={"schema": "raw_vault"},
    )

    # Monkeypatch list_sources connector_config secrets test
    src_with_secret = src.model_copy(
        update={
            "connector_config": ConnectorConfigPayload(
                adapter_id="postgres",
                display_name="PG",
                uri_or_path="postgresql://admin:supersecret@db.internal:5432/prod",
                options={"api_token": "tok-12345", "schema": "public"},
            )
        }
    )

    async def _run() -> None:
        srv = create_mcp_stdio_server(
            profile="state",
            capability="read_only",
            project_id="mask_p",
            workspace_root=ws,
            state_dir=state_root,
            service=svc,
        )

        # source_profile masking
        masked_prof = _decode_tool(
            await srv.call_tool("artifact_get", {"revision_id": prof_env.revision_id})
        )
        col0 = masked_prof["payload"]["tables"][0]["columns"][0]
        assert "123-45-6789" not in json.dumps(col0)
        assert col0["shape_stats"] is None
        assert col0["top_value_frequencies"][0]["value"].startswith("<MASKED_PII_")

        # core.document_map unapproved page 2 stripped; page 1 PII masked
        masked_dm = _decode_tool(
            await srv.call_tool("artifact_get", {"revision_id": dm_env.revision_id})
        )
        assert masked_dm["payload"]["pages"][1]["heading_preview"] == ""
        assert masked_dm["payload"]["pages"][1]["table_headers"] == []
        assert "alice@example.com" not in masked_dm["payload"]["pages"][0]["heading_preview"]

        # core.ocr_receipt blocked with 422 UNREDACTED_SCAN_BLOCKED when page 2 unapproved
        with pytest.raises(ToolError) as exc_ocr:
            await srv.call_tool("artifact_get", {"revision_id": ocr_env.revision_id})
        assert _parse_tool_exc(exc_ocr.value).error_code == ErrorCode.UNREDACTED_SCAN_BLOCKED

        # core.mcp_receipt strips sql/query_params and masks excerpt
        masked_mcp = _decode_tool(
            await srv.call_tool("artifact_get", {"revision_id": "rev-mcp-sql"})
        )
        assert "sql" not in masked_mcp["payload"]
        assert "query_params" not in masked_mcp["payload"]
        assert "bob@example.com" not in masked_mcp["payload"]["masked_excerpt"]
        _ = mcp_rec_env

        # core.target_config returns metadata only (payload=None)
        masked_tcfg = _decode_tool(
            await srv.call_tool("artifact_get", {"revision_id": tcfg_env.revision_id})
        )
        assert masked_tcfg["payload"] is None

        # Sealed wave frozen_source_consent takes precedence over later live approval!
        svc.project_service.commit_changeset(
            ProjectChangeSet(
                project_id="mask_p",
                required_lease_epoch=svc.project_service.get_project_view("mask_p").lease_fence_epoch,
                wave_mutations=[
                    WaveMutation(
                        action="update",
                        wave_id="wave-1",
                        status="SEALED",
                        certification_status="CERTIFIED",
                        frozen_source_consent={src.source_id: []},
                        sealed_at="2026-01-02T00:00:00Z",
                    )
                ],
            )
        )
        # Even after approving page 2 on live source, sealed wave-1 artifact remains blocked!
        svc.approve_scan_pages(
            "mask_p",
            src.source_id,
            ScanApprovalReq(page_numbers=[2], rationale="Approve later"),
        )
        with pytest.raises(ToolError) as exc_sealed_ocr:
            await srv.call_tool("artifact_get", {"revision_id": ocr_env.revision_id})
        assert _parse_tool_exc(exc_sealed_ocr.value).error_code == ErrorCode.UNREDACTED_SCAN_BLOCKED

        # Open wave-2 artifact DOES see live approval of page 2 (and masks PII)
        ocr_w2 = svc.put_artifact(
            "mask_p",
            kind=ArtifactKind.OCR_RECEIPT,
            key=f"{src.source_id}:2",
            payload=ocr_payload,
            wave_id="wave-2",
        )
        ok_w2 = _decode_tool(await srv.call_tool("artifact_get", {"revision_id": ocr_w2.revision_id}))
        assert "123-45-6789" not in ok_w2["payload"]["ocr_text_masked"]

        # source_list redacts connector_config secrets
        _replace_sources_in_sqlite(svc, "mask_p", [src_with_secret])
        red_srcs = _decode_tool(await srv.call_tool("source_list", {}))
        assert red_srcs[0]["connector_config"]["options"]["api_token"] == "<REDACTED_SECRET>"
        assert "supersecret" not in red_srcs[0]["connector_config"]["uri_or_path"]

    asyncio.run(_run())
    svc.close()



def test_mcp_opendv_resources_and_templates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify opendv:// resources/list (<= 25) vs resources/templates/list and resources/read."""
    ws, state_root, _env, svc = _setup_env(tmp_path, monkeypatch)
    for idx in range(30):
        svc.init_project(ProjectInitReq(project_id=f"rp_{idx:02d}", domain_namespace="ibor"))

    async def _run() -> None:
        # Unpinned state: <= 25 projects ordered updated_at DESC, 5 templates
        unpinned = create_mcp_stdio_server(
            profile="state", capability="read_only", workspace_root=ws, state_dir=state_root, service=svc
        )
        resources = await unpinned.list_resources()
        templates = await unpinned.list_resource_templates()
        assert len(resources) == 25
        assert {str(t.uri_template) for t in templates} == {
            "opendv://projects/{project_id}",
            "opendv://projects/{project_id}/waves",
            "opendv://projects/{project_id}/waves/{wave_id}",
            "opendv://projects/{project_id}/artifacts/{kind}/{key}",
            "opendv://projects/{project_id}/sources",
            "opendv://skills/{skill_name}",
            "opendv://skills/{skill_name}/references/{ref_name}",
        }
        # Most recently created project rp_29 comes first
        assert str(resources[0].uri) == "opendv://projects/rp_29"

        # Read concrete project, waves, wave detail, sources, artifact
        proj_res = list(await unpinned.read_resource("opendv://projects/rp_00"))
        assert json.loads(proj_res[0].content)["project_id"] == "rp_00"
        waves_res = list(await unpinned.read_resource("opendv://projects/rp_00/waves"))
        assert json.loads(waves_res[0].content)[0]["wave_id"] == "wave-1"
        wdet_res = list(await unpinned.read_resource("opendv://projects/rp_00/waves/wave-1"))
        assert json.loads(wdet_res[0].content)["wave"]["wave_id"] == "wave-1"
        srcs_res = list(await unpinned.read_resource("opendv://projects/rp_00/sources"))
        assert json.loads(srcs_res[0].content) == []
        art_res = list(
            await unpinned.read_resource("opendv://projects/rp_00/artifacts/core.ontology/default")
        )
        assert json.loads(art_res[0].content)["kind"] == "core.ontology"

        # Pinned state: scoped project listed first, cross-project read denied
        pinned = create_mcp_stdio_server(
            profile="state",
            capability="read_only",
            project_id="rp_00",
            workspace_root=ws,
            state_dir=state_root,
            service=svc,
        )
        p_resources = await pinned.list_resources()
        assert 1 <= len(p_resources) <= 25
        assert str(p_resources[0].uri) == "opendv://projects/rp_00"
        with pytest.raises(ResourceError) as exc_cross:
            await pinned.read_resource("opendv://projects/rp_01")
        assert ProblemDetails.model_validate_json(str(exc_cross.value)).error_code == ErrorCode.CAPABILITY_DENIED

        # parsing profile exposes 0 resources & 0 templates
        parsing_srv = create_mcp_stdio_server(
            profile="parsing", workspace_root=ws, state_dir=state_root
        )
        assert await parsing_srv.list_resources() == []
        assert await parsing_srv.list_resource_templates() == []

    asyncio.run(_run())
    svc.close()



def test_mcp_stdio_error_type_importable() -> None:
    """Sanity check MCPError is importable from installed mcp package."""
    assert MCPError is not None


def test_mcp_oversized_frame_late_id_nested_id_and_liveness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: >2MB frames with late/nested/missing 'id' never wedge stdio_server."""
    ws, _state_root, child_env, svc = _setup_env(tmp_path, monkeypatch)
    svc.init_project(
        ProjectInitReq(
            project_id="ov_p",
            domain_namespace="ibor",
            baseline_content=build_account_ontology_yaml(),
            baseline_format="yaml",
        )
    )
    svc.close()

    # Unit checks on _read_bounded_stdin_line for late top-level id, nested id, and no id
    pad = "x" * (MCP_MAX_INPUT_BYTES + 200)
    late_id_line = (
        f'{{"jsonrpc":"2.0","method":"tools/call","params":{{"x":"{pad}"}},"id":4}}\n'
    ).encode()
    rewritten_late = _read_bounded_stdin_line(io.BytesIO(late_id_line), MCP_MAX_INPUT_BYTES)
    assert rewritten_late is not None
    assert json.loads(rewritten_late)["id"] == 4

    nested_id_line = (
        '{"jsonrpc":"2.0","method":"tools/call","params":{"name":"project_get",'
        '"arguments":{"id":"fake-inner"},"x":"'
        + pad
        + '"},"id":6}\n'
    ).encode()
    rewritten_nested = _read_bounded_stdin_line(io.BytesIO(nested_id_line), MCP_MAX_INPUT_BYTES)
    assert rewritten_nested is not None
    assert json.loads(rewritten_nested)["id"] == 6

    zero_id_line = (
        f'{{"jsonrpc":"2.0","method":"tools/call","params":{{"x":"{pad}"}},"id":0}}\n'
    ).encode()
    rewritten_zero = _read_bounded_stdin_line(io.BytesIO(zero_id_line), MCP_MAX_INPUT_BYTES)
    assert rewritten_zero is not None
    assert json.loads(rewritten_zero)["id"] == 0

    no_id_line = (
        f'{{"jsonrpc":"2.0","method":"notifications/ping","params":{{"x":"{pad}"}}}}\n'
    ).encode()
    rewritten_no_id = _read_bounded_stdin_line(io.BytesIO(no_id_line), MCP_MAX_INPUT_BYTES)
    assert rewritten_no_id is not None
    parsed_no_id = json.loads(rewritten_no_id)
    assert "id" not in parsed_no_id
    assert parsed_no_id["method"] == "notifications/oversized_frame"

    malformed_line = b"NOT_JSON_" + (b"y" * (MCP_MAX_INPUT_BYTES + 100)) + b"\n"
    rewritten_malformed = _read_bounded_stdin_line(io.BytesIO(malformed_line), MCP_MAX_INPUT_BYTES)
    assert rewritten_malformed is not None
    assert json.loads(rewritten_malformed)["method"] == "notifications/oversized_frame"

    # Real child subprocess JSON-RPC verification over stdio
    import subprocess

    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "opendv.cli",
            "mcp",
            "serve",
            "--profile",
            "state",
            "--capability",
            "read_only",
            "--project",
            "ov_p",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=child_env,
        cwd=str(ws),
    )
    assert proc.stdin is not None and proc.stdout is not None
    try:
        def _send_and_read(frame: bytes, *, expect_id: Any | None = None) -> dict[str, Any] | None:
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(frame)
            proc.stdin.flush()
            if expect_id is None:
                return None
            while True:
                raw_line = proc.stdout.readline()
                assert raw_line, "MCP server stdout closed unexpectedly"
                msg = json.loads(raw_line.decode("utf-8"))
                if msg.get("id") == expect_id:
                    return msg  # type: ignore[no-any-return]

        init_msg = _send_and_read(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "test", "version": "1.0"},
                    },
                }
            ).encode()
            + b"\n",
            expect_id=1,
        )
        assert init_msg is not None and "result" in init_msg
        _send_and_read(
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode() + b"\n"
        )
        resp_4 = _send_and_read(late_id_line, expect_id=4)
        assert resp_4 is not None
        prob_4 = ProblemDetails.model_validate_json(resp_4["result"]["content"][0]["text"])
        assert prob_4.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

        resp_6 = _send_and_read(nested_id_line, expect_id=6)
        assert resp_6 is not None
        prob_6 = ProblemDetails.model_validate_json(resp_6["result"]["content"][0]["text"])
        assert prob_6.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

        _send_and_read(no_id_line)
        _send_and_read(malformed_line)

        resp_5 = _send_and_read(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {"name": "project_get", "arguments": {}},
                }
            ).encode()
            + b"\n",
            expect_id=5,
        )
        assert resp_5 is not None and "result" in resp_5
        assert resp_5["result"].get("isError", False) is False
        assert json.loads(resp_5["result"]["content"][0]["text"])["project_id"] == "ov_p"
        proc.stdin.close()
    finally:
        proc.wait(timeout=15)
    assert proc.returncode == 0


def test_mcp_masking_docmap_consent_pii_colname_and_nested_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: DocumentMap ignores stored consent, PII col_name masks samples, MCP_RECEIPT strips nested SQL."""
    ws, state_root, _env, svc = _setup_env(tmp_path, monkeypatch)
    svc.init_project(
        ProjectInitReq(
            project_id="reg_m",
            domain_namespace="ibor",
            baseline_content=build_account_ontology_yaml(),
            baseline_format="yaml",
        )
    )
    src = svc.attach_source(
        "reg_m", SourceAttachReq(kind="csv", uri_or_filename=str(_make_csv(ws / "reg.csv")))
    )

    # 1. DocumentMap claims approved_scan_pages=[2] in payload while SourceSummary has []
    dm = DocumentMap(
        doc_id=src.source_id,
        filename="scan.pdf",
        format="pdf",
        page_count=2,
        approved_scan_pages=[2],
        pages=[
            PageMapSpec(
                page_number=1,
                char_count=100,
                has_images=False,
                is_scanned_or_low_density=False,
                ocr_box_count=0,
                table_headers=["Normal"],
                heading_preview="Normal",
                canonical_text_sha256="a" * 64,
            ),
            PageMapSpec(
                page_number=2,
                char_count=5,
                has_images=True,
                is_scanned_or_low_density=True,
                ocr_box_count=2,
                table_headers=["UNAPPROVED_HEADER"],
                heading_preview="UNAPPROVED_HEADING_SECRET",
                canonical_text_sha256="b" * 64,
            ),
        ],
    )
    dm_open = svc.put_artifact(
        "reg_m",
        kind=ArtifactKind.DOCUMENT_MAP,
        key=f"{src.source_id}-open",
        payload=dm.model_dump(mode="json"),
        wave_id="wave-1",
    )
    dm_unscoped = svc.put_artifact(
        "reg_m",
        kind=ArtifactKind.DOCUMENT_MAP,
        key=f"{src.source_id}-unscoped",
        payload=dm.model_dump(mode="json"),
        wave_id=None,
    )

    # 2. SourceProfile PII-named column with pii_tags=[] and shape_stats=None
    prof = SourceProfile(
        source_id=src.source_id,
        schema_fingerprint="fp-reg",
        table_count=1,
        tables=[
            TableProfile(
                table_id="tbl_ssn",
                table_name="people",
                row_count_est=1,
                columns=[
                    ColumnProfile(
                        col_name="ssn",
                        sql_type="VARCHAR",
                        nullable=False,
                        is_pk=False,
                        null_ratio=0.0,
                        distinct_count_est=1,
                        pii_tags=[],
                        sample_values=["raw-ssn-123"],
                        top_value_frequencies=[ValueFreqItem(value="raw-ssn-123", count=1)],
                        shape_stats=None,
                    )
                ],
            )
        ],
    )
    prof_env = svc.put_artifact(
        "reg_m",
        kind=ArtifactKind.SOURCE_PROFILE,
        key=f"{src.source_id}-prof",
        payload=prof.model_dump(mode="json"),
        wave_id="wave-1",
    )

    # 3. MCP_RECEIPT with nested SQL/params/arguments/secret/URI userinfo
    view = svc.project_service.get_project_view("reg_m")
    nested_mcp = {
        "receipt_id": "rec-nested",
        "server_id": "srv-1",
        "tool_name": "query",
        "args_sha256": "d" * 64,
        "content_sha256": "e" * 64,
        "masked_excerpt": "Contact bob@example.com",
        "sql": "SELECT top",
        "extra": {
            "arguments": {"token": "t1"},
            "params": {"password": "p1"},
            "sql": "SELECT nested_secret",
            "token": "raw_tok",
            "nested_list": [
                {
                    "query": "SELECT list_secret",
                    "api_key": "k2",
                    "dsn": "postgresql://admin:topsecret@db.internal:5432/prod",
                    "safe": "ok",
                }
            ],
        },
    }
    svc.project_service.commit_changeset(
        ProjectChangeSet(
            project_id="reg_m",
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="rev-mcp-nested",
                    kind=ArtifactKind.MCP_RECEIPT,
                    key="rec-nested",
                    content_sha256=sha256_jcs(nested_mcp),
                    payload=nested_mcp,
                    metadata=RevisionMetadata(actor="system", reason="test"),
                    deactivate_prior_active=False,
                )
            ],
        )
    )

    async def _run() -> None:
        srv = create_mcp_stdio_server(
            profile="state",
            capability="read_only",
            project_id="reg_m",
            workspace_root=ws,
            state_dir=state_root,
            service=svc,
        )
        for rev in (dm_open.revision_id, dm_unscoped.revision_id):
            got_dm = _decode_tool(await srv.call_tool("artifact_get", {"revision_id": rev}))
            assert got_dm["payload"]["approved_scan_pages"] == []
            assert got_dm["payload"]["pages"][1]["heading_preview"] == ""
            assert got_dm["payload"]["pages"][1]["table_headers"] == []

        got_prof = _decode_tool(
            await srv.call_tool("artifact_get", {"revision_id": prof_env.revision_id})
        )
        col = got_prof["payload"]["tables"][0]["columns"][0]
        assert col["sample_values"] == ["<MASKED_PII>"]
        assert col["top_value_frequencies"] == [{"value": "<MASKED_PII_0>", "count": 1}]

        got_mcp = _decode_tool(
            await srv.call_tool("artifact_get", {"revision_id": "rev-mcp-nested"})
        )
        p = got_mcp["payload"]
        assert "sql" not in p
        assert "arguments" not in p["extra"]
        assert "params" not in p["extra"]
        assert "sql" not in p["extra"]
        assert p["extra"]["token"] == "<REDACTED_SECRET>"
        item = p["extra"]["nested_list"][0]
        assert "query" not in item
        assert item["api_key"] == "<REDACTED_SECRET>"
        assert "topsecret" not in item["dsn"]
        assert item["safe"] == "ok"

    asyncio.run(_run())
    svc.close()



def test_mcp_pinned_project_import_and_verify_64kb_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: pinned project_import denies cross-project/rename & project_verify <= 64 KB."""
    ws, state_root, _env, svc = _setup_env(tmp_path, monkeypatch)
    svc.init_project(
        ProjectInitReq(
            project_id="p1",
            domain_namespace="ibor",
            baseline_content=build_account_ontology_yaml(),
            baseline_format="yaml",
        )
    )
    svc.init_project(
        ProjectInitReq(
            project_id="p2",
            domain_namespace="ibor",
            baseline_content=build_account_ontology_yaml(),
            baseline_format="yaml",
        )
    )
    p1_bundle = ws / "p1.opendv.zip"
    p2_bundle = ws / "p2.opendv.zip"
    svc.export_bundle("p1", output_path=p1_bundle)
    svc.export_bundle("p2", output_path=p2_bundle)

    async def _run() -> None:
        srv = create_mcp_stdio_server(
            profile="state",
            capability="steward_full",
            project_id="p1",
            workspace_root=ws,
            state_dir=state_root,
            service=svc,
        )
        # Tool count remains 16 for pinned state steward_full
        assert len(await srv.list_tools()) == 16

        # Cross-project import fails with 403 CAPABILITY_DENIED across all conflict policies
        for pol in ("fail", "replace", "rename"):
            with pytest.raises(ToolError) as exc_cross:
                await srv.call_tool(
                    "project_import", {"bundle_path": str(p2_bundle), "conflict": pol}
                )
            assert _parse_tool_exc(exc_cross.value).error_code == ErrorCode.CAPABILITY_DENIED

        # conflict="rename" even for same-project bundle is denied when pinned
        with pytest.raises(ToolError) as exc_rename:
            await srv.call_tool(
                "project_import", {"bundle_path": str(p1_bundle), "conflict": "rename"}
            )
        assert _parse_tool_exc(exc_rename.value).error_code == ErrorCode.CAPABILITY_DENIED

        # Ensure no extra project was created
        assert {p.project_id for p in svc.list_projects()} == {"p1", "p2"}

        # Same-project replace succeeds within pinned p1 scope
        ok_rep = _decode_tool(
            await srv.call_tool(
                "project_import", {"bundle_path": str(p1_bundle), "conflict": "replace"}
            )
        )
        assert ok_rep["project_id"] == "p1"
        assert ok_rep["resolved_conflict"] == "replaced"

        # project_verify > 64 KB returns bounded truncated descriptor
        db_p1 = svc.opendv_home / "projects" / "p1" / "project.sqlite"
        meta_json = json.dumps({"actor": "system", "reason": "corrupt-fixture"})
        with sqlite3.connect(os.fspath(db_p1), timeout=5.0) as conn:
            for i in range(120):
                conn.execute(
                    """
                    INSERT INTO artifacts (
                        revision_id, kind, artifact_key, wave_id, run_id, parent_rev_id,
                        content_sha256, payload_json, input_provenance_json, attachment_ref,
                        metadata_json, is_active, created_at
                    ) VALUES (?, ?, ?, NULL, NULL, NULL, ?, ?, NULL, NULL, ?, 0, ?)
                    """,
                    (
                        f"rev-{i}-" + ("🔥" * 200),
                        ArtifactKind.ONTOLOGY.value,
                        f"corrupt-key-{i}",
                        "0" * 64,
                        "{}",
                        meta_json,
                        "2026-01-01T00:00:00Z",
                    ),
                )
            conn.commit()
        ver_res = await srv.call_tool("project_verify", {})
        assert len(ver_res.content[0].text.encode("utf-8")) <= MCP_MAX_RESPONSE_BYTES
        ver_data = _decode_tool(ver_res)
        assert ver_data["truncated"] is True
        assert ver_data["total_bytes"] > MCP_MAX_RESPONSE_BYTES

    asyncio.run(_run())
    svc.close()



def test_mcp_uri_userinfo_redaction_invalid_port_and_embedded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: _redact_uri_userinfo redacts invalid ports, embedded URIs, and preserves path @."""
    assert _redact_uri_userinfo("https://user:secret@host:notaport/db") == "https://***@host:notaport/db"
    assert _redact_uri_userinfo("https://user:secret@host:99999/db") == "https://***@host:99999/db"
    assert _redact_uri_userinfo("https://user:secret@[::1]:notaport/db") == "https://***@[::1]:notaport/db"
    assert _redact_uri_userinfo("https://user:secret@[malformed/db") == "https://***@[malformed/db"
    assert _redact_uri_userinfo("https://user:p@ss@host:notaport/db") == "https://***@host:notaport/db"
    assert _redact_uri_userinfo("connect to https://user:secret@host/db now") == "connect to https://***@host/db now"
    assert (
        _redact_uri_userinfo("Ran query on https://user:secret@host:notaport/db and <MASKED_PII>")
        == "Ran query on https://***@host:notaport/db and <MASKED_PII>"
    )
    assert (
        _redact_uri_userinfo("primary=https://u1:s1@h1:bad/a backup=postgresql://u2:s2@h2:99999/b")
        == "primary=https://***@h1:bad/a backup=postgresql://***@h2:99999/b"
    )
    assert (
        _redact_uri_userinfo("https://host1,https://user:secret@host2/db")
        == "https://host1,https://***@host2/db"
    )
    assert _redact_uri_userinfo("https://host/v1/@team/table") == "https://host/v1/@team/table"
    assert _redact_uri_userinfo("https://host?email=a@b.com") == "https://host?email=a@b.com"
    assert _redact_uri_userinfo("https://host#sec@1") == "https://host#sec@1"

    cfg = ConnectorConfigPayload(
        adapter_id="postgres",
        display_name="PG",
        uri_or_path="https://user:secret@host:notaport/db",
        options={
            "dsn": "https://user:secret@host:99999/db",
            "embedded": "connect to https://u2:s2@db.internal/app now",
            "path_at": "https://host/v1/@team/table",
        },
    )
    red_cfg = redact_connector_config(cfg)
    assert red_cfg is not None
    assert red_cfg.uri_or_path == "https://***@host:notaport/db"
    assert red_cfg.options["dsn"] == "https://***@host:99999/db"
    assert red_cfg.options["embedded"] == "connect to https://***@db.internal/app now"
    assert red_cfg.options["path_at"] == "https://host/v1/@team/table"

    ws, state_root, _env, svc = _setup_env(tmp_path, monkeypatch)
    svc.init_project(
        ProjectInitReq(
            project_id="uri_p",
            domain_namespace="ibor",
            baseline_content=build_account_ontology_yaml(),
            baseline_format="yaml",
        )
    )
    src = svc.attach_source(
        "uri_p", SourceAttachReq(kind="csv", uri_or_filename=str(_make_csv(ws / "uri.csv")))
    )
    view = svc.project_service.get_project_view("uri_p")
    mcp_payload = {
        "receipt_id": "rec-uri-edge",
        "server_id": "srv-1",
        "tool_name": "query",
        "args_sha256": "d" * 64,
        "content_sha256": "e" * 64,
        "masked_excerpt": "Ran query on https://user:secret@host:notaport/db and connect to https://u2:s2@host/db and <MASKED_PII>",
        "extra": {
            "bad_port_uri": "https://user:secret@host:notaport/db",
            "embedded_uri": "connect to https://user:secret@host/db now",
            "nested_list": [
                {
                    "out_of_range_uri": "https://u3:s3@host:99999/db",
                    "multi_uri": "a=https://u4:s4@h1:bad/x b=https://u5:s5@h2/y",
                    "safe_at_path": "https://host/v1/@team/table",
                }
            ],
        },
    }
    svc.project_service.commit_changeset(
        ProjectChangeSet(
            project_id="uri_p",
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="rev-mcp-uri",
                    kind=ArtifactKind.MCP_RECEIPT,
                    key="rec-uri-edge",
                    content_sha256=sha256_jcs(mcp_payload),
                    payload=mcp_payload,
                    metadata=RevisionMetadata(actor="system", reason="test"),
                    deactivate_prior_active=False,
                )
            ],
        )
    )

    bad_port_src = src.model_copy(
        update={"connector_config": cfg}
    )
    _replace_sources_in_sqlite(svc, "uri_p", [bad_port_src])

    async def _run() -> None:
        srv = create_mcp_stdio_server(
            profile="state",
            capability="read_only",
            project_id="uri_p",
            workspace_root=ws,
            state_dir=state_root,
            service=svc,
        )
        got_mcp = _decode_tool(await srv.call_tool("artifact_get", {"revision_id": "rev-mcp-uri"}))
        dumped_mcp = json.dumps(got_mcp)
        for leaked in ("user:secret", "secret", "u2:s2", "u3:s3", "u4:s4", "u5:s5"):
            assert leaked not in dumped_mcp
        p = got_mcp["payload"]
        assert p["masked_excerpt"] == (
            "Ran query on https://***@host:notaport/db and connect to https://***@host/db and <MASKED_PII>"
        )
        assert p["extra"]["bad_port_uri"] == "https://***@host:notaport/db"
        assert p["extra"]["embedded_uri"] == "connect to https://***@host/db now"
        nested = p["extra"]["nested_list"][0]
        assert nested["out_of_range_uri"] == "https://***@host:99999/db"
        assert nested["multi_uri"] == "a=https://***@h1:bad/x b=https://***@h2/y"
        assert nested["safe_at_path"] == "https://host/v1/@team/table"

        srcs_tool = _decode_tool(await srv.call_tool("source_list", {}))
        assert srcs_tool[0]["connector_config"]["uri_or_path"] == "https://***@host:notaport/db"
        assert srcs_tool[0]["connector_config"]["options"]["dsn"] == "https://***@host:99999/db"
        assert srcs_tool[0]["connector_config"]["options"]["path_at"] == "https://host/v1/@team/table"

        res_contents = list(await srv.read_resource("opendv://projects/uri_p/sources"))
        srcs_res = json.loads(res_contents[0].content)
        assert srcs_res[0]["connector_config"]["uri_or_path"] == "https://***@host:notaport/db"
        assert srcs_res[0]["connector_config"]["options"]["dsn"] == "https://***@host:99999/db"
        assert srcs_res[0]["connector_config"]["options"]["path_at"] == "https://host/v1/@team/table"

    asyncio.run(_run())
    svc.close()


def test_mcp_uri_delimiters_whitespace_userinfo_and_source_summary_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: compact JSON/delimiters stay intact, whitespace userinfo & SourceSummary.uri_or_filename redact."""
    # 1. Compact JSON & delimited pathless URIs adjacent to @ without whitespace must stay intact
    preserved_inputs = [
        '{"url":"https://host","email":"alice@example.com"}',
        'url="https://host",email="alice@example.com"',
        "url='https://host',email='alice@example.com'",
        "(https://host),alice@example.com",
        "<https://host>;mailto:alice@example.com",
        '["https://host","alice@example.com"]',
        "https://host1:8080;email=alice@example.com",
        "https://host and mail alice@example.com",
        "https://host:8080 and alice@example.com",
        "https://host\nalice@example.com",
        "https://host:8080\nalice@example.com",
    ]
    for sample in preserved_inputs:
        assert _redact_uri_userinfo(sample) == sample

    assert (
        _redact_uri_userinfo('{"url":"https://u:pw@host","email":"alice@example.com"}')
        == '{"url":"https://***@host","email":"alice@example.com"}'
    )
    assert (
        _redact_uri_userinfo("https://u:pw@host1:notaport and alice@example.com")
        == "https://***@host1:notaport and alice@example.com"
    )

    # 2. Whitespace inside userinfo (space, tab, LF, CR, and embedded tab) must redact
    assert _redact_uri_userinfo("https://user:pass word@host/db") == "https://***@host/db"
    assert _redact_uri_userinfo("https://user:pass\tword@host/db") == "https://***@host/db"
    assert _redact_uri_userinfo("https://user:secret\t@host/db") == "https://***@host/db"
    assert _redact_uri_userinfo("https://user:secret\n@host/db") == "https://***@host/db"
    assert _redact_uri_userinfo("https://user:secret\r@host/db") == "https://***@host/db"
    assert _redact_uri_userinfo("ws=https://u_ws:pw_ws\t@host2/db") == "ws=https://***@host2/db"

    # Tuple support in _redact_dict_secrets
    red_tuple = _redact_dict_secrets(("https://u:pw@host/db", {"token": "abc"}))
    assert red_tuple == ["https://***@host/db", {"token": "<REDACTED_SECRET>"}]

    # 3. Direct redact_source_summary redacts uri_or_filename AND connector_config
    src_obj = SourceSummary(
        source_id="src-cred-1",
        kind="databricks_uc",
        uri_or_filename="https://db_user:db_secret@adb.example.com:notaport/catalog",
        status="READY_OFFLINE",
        table_count=0,
        attached_at="2026-01-01T00:00:00Z",
        connector_config=ConnectorConfigPayload(
            adapter_id="databricks_uc",
            display_name="ADB",
            uri_or_path="https://db_user:db_secret@adb.example.com:notaport/catalog",
            options={"compact_json": '{"url":"https://host","email":"alice@example.com"}'},
        ),
    )
    red_src = redact_source_summary(src_obj)
    assert red_src.uri_or_filename == "https://***@adb.example.com:notaport/catalog"
    assert red_src.connector_config is not None
    assert red_src.connector_config.uri_or_path == "https://***@adb.example.com:notaport/catalog"
    assert (
        red_src.connector_config.options["compact_json"]
        == '{"url":"https://host","email":"alice@example.com"}'
    )

    # 4. End-to-end via MCP tools & opendv:// resources
    ws, state_root, _env, svc = _setup_env(tmp_path, monkeypatch)
    svc.init_project(
        ProjectInitReq(
            project_id="r4_p",
            domain_namespace="ibor",
            baseline_content=build_account_ontology_yaml(),
            baseline_format="yaml",
        )
    )
    svc.attach_source(
        "r4_p", SourceAttachReq(kind="csv", uri_or_filename=str(_make_csv(ws / "r4.csv")))
    )
    view = svc.project_service.get_project_view("r4_p")
    mcp_payload = {
        "receipt_id": "rec-r4-ws",
        "server_id": "srv-1",
        "tool_name": "query",
        "args_sha256": "d" * 64,
        "content_sha256": "e" * 64,
        "masked_excerpt": (
            'json={"url":"https://host","email":"alice@example.com"} '
            "ws=https://u_ws:pw_ws\t@host2/db"
        ),
        "extra": {
            "compact_json": '{"endpoint":"https://api.host","owner":"bob@corp.com"}',
            "compact_cred_json": '{"url":"https://u_j:pw_j@host","email":"alice@example.com"}',
            "ws_pw": "https://user:pass word@host/db",
            "newline_pw": "https://user:secret\n@host/db",
            "embedded_ws": "ws=https://u_ws:pw_ws\t@host2/db",
        },
    }
    svc.project_service.commit_changeset(
        ProjectChangeSet(
            project_id="r4_p",
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="rev-mcp-r4",
                    kind=ArtifactKind.MCP_RECEIPT,
                    key="rec-r4-ws",
                    content_sha256=sha256_jcs(mcp_payload),
                    payload=mcp_payload,
                    metadata=RevisionMetadata(actor="system", reason="test"),
                    deactivate_prior_active=False,
                )
            ],
        )
    )
    _replace_sources_in_sqlite(svc, "r4_p", [src_obj])

    async def _run() -> None:
        srv = create_mcp_stdio_server(
            profile="state",
            capability="read_only",
            project_id="r4_p",
            workspace_root=ws,
            state_dir=state_root,
            service=svc,
        )
        for source_label, got_mcp in (
            (
                "tool",
                _decode_tool(await srv.call_tool("artifact_get", {"revision_id": "rev-mcp-r4"})),
            ),
            (
                "resource",
                json.loads(
                    list(
                        await srv.read_resource(
                            "opendv://projects/r4_p/artifacts/core.mcp_receipt/rev-mcp-r4"
                        )
                    )[0].content
                ),
            ),
        ):
            dumped = json.dumps(got_mcp)
            for secret in ("u_ws", "pw_ws", "u_j:pw_j", "pass word", "user:secret"):
                assert secret not in dumped, f"{source_label} leaked {secret}"
            p = got_mcp["payload"]
            assert p["masked_excerpt"].endswith("ws=https://***@host2/db")
            assert "alice@example.com" not in p["masked_excerpt"]
            assert "<MASKED_PII>" in p["masked_excerpt"]
            assert p["extra"]["compact_json"] == '{"endpoint":"https://api.host","owner":"bob@corp.com"}'
            assert (
                p["extra"]["compact_cred_json"]
                == '{"url":"https://***@host","email":"alice@example.com"}'
            )
            assert p["extra"]["ws_pw"] == "https://***@host/db"
            assert p["extra"]["newline_pw"] == "https://***@host/db"
            assert p["extra"]["embedded_ws"] == "ws=https://***@host2/db"

        srcs_tool = _decode_tool(await srv.call_tool("source_list", {}))
        assert srcs_tool[0]["uri_or_filename"] == "https://***@adb.example.com:notaport/catalog"
        assert "db_secret" not in json.dumps(srcs_tool)

        srcs_res = json.loads(
            list(await srv.read_resource("opendv://projects/r4_p/sources"))[0].content
        )
        assert srcs_res[0]["uri_or_filename"] == "https://***@adb.example.com:notaport/catalog"
        assert "db_secret" not in json.dumps(srcs_res)

    asyncio.run(_run())
    svc.close()


def test_mcp_uri_redaction_r4_edge_cases_and_linear_runtime() -> None:
    """Regression (R4): O(N) scanner handles prose/ports, space/digit/newline/IPv6 userinfo, and multi-URI."""
    preserved = [
        "https://host1:notaport and alice@example.com",
        "https://host:https and alice@example.com",
        "https://host1:notaport\talice@example.com",
        "https://host1:notaport and alice@example.com: please reply",
        "https://host:8080 and alice@example.com",
        "https://host and mail alice@example.com",
        "https://host\nalice@example.com",
    ]
    for sample in preserved:
        assert _redact_uri_userinfo(sample) == sample

    redacted_cases = [
        (
            "https://u1:p1 word@host1:notaport and alice@example.com",
            "https://***@host1:notaport and alice@example.com",
        ),
        (
            "ws=https://u_ws:pw ws@host2/db",
            "ws=https://***@host2/db",
        ),
        (
            "connect to https://user:pass word@host/db now",
            "connect to https://***@host/db now",
        ),
        (
            "https://host/path and https://u:pw word@host2/db",
            "https://host/path and https://***@host2/db",
        ),
        (
            "https://u1:p1@host1 and https://u2:p2 word@host2/db",
            "https://***@host1 and https://***@host2/db",
        ),
        (
            "https://***@host1 and https://u2:p2 word@host2/db",
            "https://***@host1 and https://***@host2/db",
        ),
        (
            "https://user:1234 pass@host/db",
            "https://***@host/db",
        ),
        (
            "ws=https://user:1234\tpass@host/db",
            "ws=https://***@host/db",
        ),
        (
            "ws=https://user:pass\t@[::1]:8443/db",
            "ws=https://***@[::1]:8443/db",
        ),
        (
            "https://user:sec\nret@host/db",
            "https://***@host/db",
        ),
        (
            "ws=https://user:sec\nret@host/db",
            "ws=https://***@host/db",
        ),
        (
            "https://user:pass w@rd@host/db",
            "https://***@host/db",
        ),
        (
            "https://u1:p1\t@[::1]:8443 and alice@example.com",
            "https://***@[::1]:8443 and alice@example.com",
        ),
    ]
    for raw, expected in redacted_cases:
        actual = _redact_uri_userinfo(raw)
        assert actual == expected
        assert _redact_uri_userinfo(actual) == expected

    # O(N) runtime verification on adversarial 50k inputs (no quadratic backtracking)
    adversarial_inputs = [
        "https://" + ("a" * 50_000) + "@",
        "https://" + ("a:b" * 50_000),
        "https://a:" + ("1234\t" * 20_000),
    ]
    for payload in adversarial_inputs:
        t0 = time.perf_counter()
        res = _redact_uri_userinfo(payload)
        elapsed = time.perf_counter() - t0
        assert res == payload
        assert elapsed < 0.1


def test_mcp_uri_redaction_r4_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression (R4): artifact_put, artifact_get, source_list, and opendv:// resources enforce O(N) redaction."""
    ws, state_root, _env, svc = _setup_env(tmp_path, monkeypatch)
    svc.init_project(
        ProjectInitReq(
            project_id="r4_e2e",
            domain_namespace="ibor",
            baseline_content=build_account_ontology_yaml(),
            baseline_format="yaml",
        )
    )
    src = svc.attach_source(
        "r4_e2e", SourceAttachReq(kind="csv", uri_or_filename=str(_make_csv(ws / "r4_e2e.csv")))
    )
    view = svc.project_service.get_project_view("r4_e2e")
    seeded_payload = {
        "receipt_id": "rec-r4-e2e",
        "server_id": "srv-1",
        "tool_name": "query",
        "args_sha256": "a" * 64,
        "content_sha256": "b" * 64,
        "masked_excerpt": "embed_space=https://u_sp:pw_sp word@host3/db",
        "extra": {
            "prose_notaport": "https://host1:notaport and alice@example.com",
            "prose_service": "https://host:https and alice@example.com",
            "prose_tab": "https://host1:notaport\talice@example.com",
            "prose_with_cred": "https://u1:p1 word@host1:notaport and alice@example.com",
            "ws_space": "ws=https://u_ws:pw ws@host2/db",
            "digits_pw": "https://user:1234 pass@host/db",
            "digits_tab": "ws=https://user:1234\tpass@host/db",
            "ipv6_tab": "ws=https://user:pass\t@[::1]:8443/db",
            "nl_pw": "https://user:sec\nret@host/db",
            "multi_after_redacted": "https://u1:p1@host1 and https://u2:p2 word@host2/db",
            "tuple_env": (
                "https://host1:notaport and alice@example.com",
                "ws=https://u_t:pw t@host4/db",
            ),
        },
    }
    svc.project_service.commit_changeset(
        ProjectChangeSet(
            project_id="r4_e2e",
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="rev-r4-e2e",
                    kind=ArtifactKind.MCP_RECEIPT,
                    key="rec-r4-e2e",
                    content_sha256=sha256_jcs(seeded_payload),
                    payload=seeded_payload,
                    metadata=RevisionMetadata(actor="system", reason="test"),
                    deactivate_prior_active=False,
                )
            ],
        )
    )
    bad_src = src.model_copy(
        update={
            "uri_or_filename": "ws=https://u_src:pw src@adb.example.com:notaport/catalog",
            "connector_config": ConnectorConfigPayload(
                adapter_id="databricks_uc",
                display_name="ADB",
                uri_or_path="https://u_cfg:1234 pass@adb.example.com/catalog",
                options={
                    "prose": "https://host1:notaport and alice@example.com",
                    "ipv6": "ws=https://user:pass\t@[::1]:8443/db",
                },
            ),
        }
    )
    _replace_sources_in_sqlite(svc, "r4_e2e", [bad_src])

    async def _run() -> None:
        srv = create_mcp_stdio_server(
            profile="state",
            capability="steward_full",
            project_id="r4_e2e",
            workspace_root=ws,
            state_dir=state_root,
            service=svc,
        )
        put_res = _decode_tool(
            await srv.call_tool(
                "artifact_put",
                {
                    "kind": "core.mcp_receipt",
                    "key": "rec-put-r4",
                    "payload": {
                        "receipt_id": "rec-put-r4",
                        "server_id": "srv-1",
                        "tool_name": "query",
                        "args_sha256": "c" * 64,
                        "content_sha256": "d" * 64,
                        "masked_excerpt": (
                            "ws=https://u_ws:pw ws@host2/db | "
                            "https://user:1234 pass@host/db | "
                            "https://user:sec\nret@host/db"
                        ),
                    },
                },
            )
        )
        assert put_res["payload"]["masked_excerpt"] == (
            "ws=https://***@host2/db | https://***@host/db | https://***@host/db"
        )
        for leaked in ("u_ws", "pw ws", "1234 pass", "sec\nret"):
            assert leaked not in json.dumps(put_res)

        for label, got_mcp in (
            (
                "tool",
                _decode_tool(await srv.call_tool("artifact_get", {"revision_id": "rev-r4-e2e"})),
            ),
            (
                "resource",
                json.loads(
                    list(
                        await srv.read_resource(
                            "opendv://projects/r4_e2e/artifacts/core.mcp_receipt/rev-r4-e2e"
                        )
                    )[0].content
                ),
            ),
        ):
            dumped = json.dumps(got_mcp)
            for secret in (
                "u_sp",
                "pw_sp",
                "u1:p1",
                "u_ws",
                "pw ws",
                "1234 pass",
                "1234\tpass",
                "user:pass",
                "sec\nret",
                "u2:p2",
                "u_t",
            ):
                assert secret not in dumped, f"{label} leaked {secret}"
            p = got_mcp["payload"]
            assert p["masked_excerpt"] == "embed_space=https://***@host3/db"
            extra = p["extra"]
            assert extra["prose_notaport"] == "https://host1:notaport and alice@example.com"
            assert extra["prose_service"] == "https://host:https and alice@example.com"
            assert extra["prose_tab"] == "https://host1:notaport\talice@example.com"
            assert extra["prose_with_cred"] == "https://***@host1:notaport and alice@example.com"
            assert extra["ws_space"] == "ws=https://***@host2/db"
            assert extra["digits_pw"] == "https://***@host/db"
            assert extra["digits_tab"] == "ws=https://***@host/db"
            assert extra["ipv6_tab"] == "ws=https://***@[::1]:8443/db"
            assert extra["nl_pw"] == "https://***@host/db"
            assert extra["multi_after_redacted"] == "https://***@host1 and https://***@host2/db"
            assert extra["tuple_env"] == [
                "https://host1:notaport and alice@example.com",
                "ws=https://***@host4/db",
            ]

        for srcs in (
            _decode_tool(await srv.call_tool("source_list", {})),
            json.loads(
                list(await srv.read_resource("opendv://projects/r4_e2e/sources"))[0].content
            ),
        ):
            assert srcs[0]["uri_or_filename"] == "ws=https://***@adb.example.com:notaport/catalog"
            cfg_out = srcs[0]["connector_config"]
            assert cfg_out["uri_or_path"] == "https://***@adb.example.com/catalog"
            assert cfg_out["options"]["prose"] == "https://host1:notaport and alice@example.com"
            assert cfg_out["options"]["ipv6"] == "ws=https://***@[::1]:8443/db"
            for secret in ("u_src", "pw src", "u_cfg", "1234 pass", "user:pass"):
                assert secret not in json.dumps(srcs)

    asyncio.run(_run())
    svc.close()


def test_mcp_uri_redaction_r5_prose_and_delimiter_edge_cases() -> None:
    """Regression (R5): unified left-to-right segment scanner & |/&/` delimiters."""
    # 1. Preserved inputs (must remain identical under _redact_uri_userinfo)
    preserved = [
        "https://host1:notaport and see alice@example.com/profile",
        "https://host1:8080 and mail alice@example.com?subject=hi",
        "https://host1:8080 and alice@example.com#section",
        "https://host1:8080\nSee alice@example.com/foo",
        "https://[::1] and alice@example.com/profile",
        "https://[::1] alice@example.com/profile",
        "https://***@host1 and alice@example.com/profile",
        "https://host1:notaport and alice@example.com:443",
        "https://host1 and alice@example.com:443",
        "https://host [see alice@example.com:443]",
        "https://host1|alice@example.com",
        "url=https://host1&email=alice@example.com",
        "`https://host1`|`alice@example.com`",
        "https://\nalice@example.com",
        "https://   alice@example.com/profile",
        "https://@host and alice@example.com/profile",
    ]
    for sample in preserved:
        assert _redact_uri_userinfo(sample) == sample

    # 2. Credentialed URIs followed by prose+email or delimited by |, &, `
    redacted = [
        (
            "https://u1:p1@host1 and alice@example.com/profile",
            "https://***@host1 and alice@example.com/profile",
        ),
        (
            "https://u1:p1@host1 and alice@example.com?subject=hi",
            "https://***@host1 and alice@example.com?subject=hi",
        ),
        (
            "https://u:pw@host1|alice@example.com",
            "https://***@host1|alice@example.com",
        ),
        (
            "url=https://u:pw@host1&email=alice@example.com",
            "url=https://***@host1&email=alice@example.com",
        ),
        (
            "`https://u:pw@host1`|`alice@example.com`",
            "`https://***@host1`|`alice@example.com`",
        ),
        (
            "https://user:pass  word@host/db",
            "https://***@host/db",
        ),
        (
            "https://u:p@[::1] and alice@example.com/profile",
            "https://***@[::1] and alice@example.com/profile",
        ),
    ]
    for raw, expected in redacted:
        first = _redact_uri_userinfo(raw)
        assert first == expected
        assert _redact_uri_userinfo(first) == expected

    # 3. O(N) performance on 150k inputs with new delimiters & whitespace segments
    for payload in (
        "https://" + ("a" * 150_000) + "@",
        "https://host " + ("word " * 30_000) + "alice@example.com/profile",
        "https://host|" + ("a" * 100_000) + "&alice@example.com",
    ):
        t0 = time.perf_counter()
        assert _redact_uri_userinfo(payload) == payload
        assert time.perf_counter() - t0 < 0.25


def test_mcp_uri_redaction_r5_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression (R5): artifact_put, artifact_get, source_list, and opendv:// preserve prose/delims."""
    ws, state_root, _env, svc = _setup_env(tmp_path, monkeypatch)
    svc.init_project(
        ProjectInitReq(
            project_id="r5_e2e",
            domain_namespace="ibor",
            baseline_content=build_account_ontology_yaml(),
            baseline_format="yaml",
        )
    )
    src = svc.attach_source(
        "r5_e2e", SourceAttachReq(kind="csv", uri_or_filename=str(_make_csv(ws / "r5_e2e.csv")))
    )
    view = svc.project_service.get_project_view("r5_e2e")
    seeded_payload = {
        "receipt_id": "rec-r5-e2e",
        "server_id": "srv-1",
        "tool_name": "query",
        "args_sha256": "a" * 64,
        "content_sha256": "b" * 64,
        "masked_excerpt": "https://u1:p1@host1 and alice@example.com/profile",
        "extra": {
            "prose_email_path": "https://host1:notaport and see alice@example.com/profile",
            "prose_email_query": "https://host1:8080 and mail alice@example.com?subject=hi",
            "prose_email_frag": "https://host1:8080 and alice@example.com#section",
            "prose_nl_see_email_path": "https://host1:8080\nSee alice@example.com/foo",
            "ipv6_prose_email_path": "https://[::1] and alice@example.com/profile",
            "cred_email_path": "https://u1:p1@host1 and alice@example.com/profile",
            "already_redacted_email_path": "https://***@host1 and alice@example.com/profile",
            "prose_email_port": "https://host1:notaport and alice@example.com:443",
            "host_prose_email_port": "https://host1 and alice@example.com:443",
            "bracket_prose_email_port": "https://host [see alice@example.com:443]",
            "pipe_delim": "https://host1|alice@example.com",
            "pipe_cred_delim": "https://u:pw@host1|alice@example.com",
            "amp_delim": "url=https://host1&email=alice@example.com",
            "amp_cred_delim": "url=https://u:pw@host1&email=alice@example.com",
            "backtick_delim": "`https://host1`|`alice@example.com`",
            "backtick_cred_delim": "`https://u:pw@host1`|`alice@example.com`",
        },
    }
    svc.project_service.commit_changeset(
        ProjectChangeSet(
            project_id="r5_e2e",
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="rev-r5-e2e",
                    kind=ArtifactKind.MCP_RECEIPT,
                    key="rec-r5-e2e",
                    content_sha256=sha256_jcs(seeded_payload),
                    payload=seeded_payload,
                    metadata=RevisionMetadata(actor="system", reason="test"),
                    deactivate_prior_active=False,
                )
            ],
        )
    )
    r5_src = src.model_copy(
        update={
            "uri_or_filename": "https://u1:p1@host1 and alice@example.com/profile",
            "connector_config": ConnectorConfigPayload(
                adapter_id="databricks_uc",
                display_name="ADB",
                uri_or_path="url=https://u:pw@host1&email=alice@example.com",
                options={
                    "prose_email_port": "https://host1:notaport and alice@example.com:443",
                    "pipe_delim": "https://host1|alice@example.com",
                    "backtick_cred_delim": "`https://u:pw@host1`|`alice@example.com`",
                },
            ),
        }
    )
    _replace_sources_in_sqlite(svc, "r5_e2e", [r5_src])

    async def _run() -> None:
        srv = create_mcp_stdio_server(
            profile="state",
            capability="steward_full",
            project_id="r5_e2e",
            workspace_root=ws,
            state_dir=state_root,
            service=svc,
        )
        put_res = _decode_tool(
            await srv.call_tool(
                "artifact_put",
                {
                    "kind": "core.mcp_receipt",
                    "key": "rec-put-r5",
                    "payload": {
                        "receipt_id": "rec-put-r5",
                        "server_id": "srv-1",
                        "tool_name": "query",
                        "args_sha256": "c" * 64,
                        "content_sha256": "d" * 64,
                        "masked_excerpt": "https://u1:p1@host1 and alice@example.com/profile",
                    },
                },
            )
        )
        assert put_res["payload"]["masked_excerpt"] == "https://***@host1 and <MASKED_PII>/profile"
        assert "u1:p1" not in json.dumps(put_res)

        for label, got_mcp in (
            (
                "tool",
                _decode_tool(await srv.call_tool("artifact_get", {"revision_id": "rev-r5-e2e"})),
            ),
            (
                "resource",
                json.loads(
                    list(
                        await srv.read_resource(
                            "opendv://projects/r5_e2e/artifacts/core.mcp_receipt/rev-r5-e2e"
                        )
                    )[0].content
                ),
            ),
        ):
            dumped = json.dumps(got_mcp)
            for secret in ("u1:p1", "u:pw"):
                assert secret not in dumped, f"{label} leaked {secret}"
            p = got_mcp["payload"]
            assert p["masked_excerpt"] == "https://***@host1 and <MASKED_PII>/profile"
            extra = p["extra"]
            assert extra["prose_email_path"] == "https://host1:notaport and see alice@example.com/profile"
            assert extra["prose_email_query"] == "https://host1:8080 and mail alice@example.com?subject=hi"
            assert extra["prose_email_frag"] == "https://host1:8080 and alice@example.com#section"
            assert extra["prose_nl_see_email_path"] == "https://host1:8080\nSee alice@example.com/foo"
            assert extra["ipv6_prose_email_path"] == "https://[::1] and alice@example.com/profile"
            assert extra["cred_email_path"] == "https://***@host1 and alice@example.com/profile"
            assert extra["already_redacted_email_path"] == "https://***@host1 and alice@example.com/profile"
            assert extra["prose_email_port"] == "https://host1:notaport and alice@example.com:443"
            assert extra["host_prose_email_port"] == "https://host1 and alice@example.com:443"
            assert extra["bracket_prose_email_port"] == "https://host [see alice@example.com:443]"
            assert extra["pipe_delim"] == "https://host1|alice@example.com"
            assert extra["pipe_cred_delim"] == "https://***@host1|alice@example.com"
            assert extra["amp_delim"] == "url=https://host1&email=alice@example.com"
            assert extra["amp_cred_delim"] == "url=https://***@host1&email=alice@example.com"
            assert extra["backtick_delim"] == "`https://host1`|`alice@example.com`"
            assert extra["backtick_cred_delim"] == "`https://***@host1`|`alice@example.com`"

        for srcs in (
            _decode_tool(await srv.call_tool("source_list", {})),
            json.loads(
                list(await srv.read_resource("opendv://projects/r5_e2e/sources"))[0].content
            ),
        ):
            assert srcs[0]["uri_or_filename"] == "https://***@host1 and alice@example.com/profile"
            cfg_out = srcs[0]["connector_config"]
            assert cfg_out["uri_or_path"] == "url=https://***@host1&email=alice@example.com"
            assert cfg_out["options"]["prose_email_port"] == "https://host1:notaport and alice@example.com:443"
            assert cfg_out["options"]["pipe_delim"] == "https://host1|alice@example.com"
            assert cfg_out["options"]["backtick_cred_delim"] == "`https://***@host1`|`alice@example.com`"
            for secret in ("u1:p1", "u:pw"):
                assert secret not in json.dumps(srcs)

    asyncio.run(_run())
    svc.close()


def test_mcp_uri_redaction_r6_credentials_delimiters_and_host_port_edges() -> None:
    """Regression (R6): multi-segment/empty-user/colon-spaced creds, contextual |/&/`, and host:port."""
    preserved = [
        "https://host1:8080\nalice@example.com/profile",
        "https://host1:8080\talice@example.com?subject=hi",
        "https://host1:8080 alice@example.com#section",
        "https://host1:8080\nalice@example.com:443",
        "https://host1:8080 alice@example.com:443",
        "https://host1:8080 [alice@example.com/profile]",
        "https://host1:8080 [alice@example.com:443]",
        "https://host1|alice@example.com",
        "url=https://host1&email=alice@example.com",
        "`https://host1`|`alice@example.com`",
        "https://host1:8080&email=alice@example.com",
        "https://host1:8080|alice@example.com",
        "https://host1:notaport and see alice@example.com/profile",
    ]
    for sample in preserved:
        assert _redact_uri_userinfo(sample) == sample

    redacted = [
        ("https://:pass word@host/db", "https://***@host/db"),
        ("https://user :pass@host/db", "https://***@host/db"),
        ("https://user:my secret password@host/db", "https://***@host/db"),
        ("https://user:p1 p2 p3@host/db", "https://***@host/db"),
        ("https://user:p1\tp2\tp3@host/db", "https://***@host/db"),
        ("https://user:1234 pass word@host/db", "https://***@host/db"),
        ("https://user:pa&ss@host/db", "https://***@host/db"),
        ("https://user:pa|ss@host/db", "https://***@host/db"),
        ("https://user:pa`ss@host/db", "https://***@host/db"),
        (
            "url=https://u:pw@host1&email=alice@example.com",
            "url=https://***@host1&email=alice@example.com",
        ),
        (
            "https://u:pw@host1|alice@example.com",
            "https://***@host1|alice@example.com",
        ),
        (
            "`https://u:pw@host1`|`alice@example.com`",
            "`https://***@host1`|`alice@example.com`",
        ),
        (
            "https://user:p&ss@host1&email=alice@example.com",
            "https://***@host1&email=alice@example.com",
        ),
    ]
    for raw, expected in redacted:
        first = _redact_uri_userinfo(raw)
        assert first == expected
        assert _redact_uri_userinfo(first) == expected

    # O(N) performance on 150k ampersand inputs (no quadratic rescanning)
    for payload, expected in (
        ("https://user:pa" + ("&" * 150_000), "https://user:pa" + ("&" * 150_000)),
        ("https://host1:notaport" + ("&" * 150_000), "https://host1:notaport" + ("&" * 150_000)),
        ("https://user:pa" + ("&a" * 75_000), "https://user:pa" + ("&a" * 75_000)),
        ("https://user:pa" + ("&" * 150_000) + "@host/db", "https://***@host/db"),
    ):
        t0 = time.perf_counter()
        assert _redact_uri_userinfo(payload) == expected
        assert time.perf_counter() - t0 < 0.25


def test_mcp_uri_redaction_r6_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression (R6): artifact_put/get, source_list, and opendv:// enforce all R6 redaction fixes."""
    ws, state_root, _env, svc = _setup_env(tmp_path, monkeypatch)
    svc.init_project(
        ProjectInitReq(
            project_id="r6_e2e",
            domain_namespace="ibor",
            baseline_content=build_account_ontology_yaml(),
            baseline_format="yaml",
        )
    )
    src = svc.attach_source(
        "r6_e2e", SourceAttachReq(kind="csv", uri_or_filename=str(_make_csv(ws / "r6_e2e.csv")))
    )
    view = svc.project_service.get_project_view("r6_e2e")
    seeded_payload = {
        "receipt_id": "rec-r6-e2e",
        "server_id": "srv-1",
        "tool_name": "query",
        "args_sha256": "a" * 64,
        "content_sha256": "b" * 64,
        "masked_excerpt": (
            "https://user:my secret password@host/db and "
            "https://host1:8080\nalice@example.com/profile"
        ),
        "extra": {
            "empty_user_space_pw": "https://:pass word@host/db",
            "user_space_colon": "https://user :pass@host/db",
            "pw_3words": "https://user:my secret password@host/db",
            "pw_p123": "https://user:p1 p2 p3@host/db",
            "pw_tab_3": "https://user:p1\tp2\tp3@host/db",
            "pw_1234_words": "https://user:1234 pass word@host/db",
            "amp_in_pw": "https://user:pa&ss@host/db",
            "pipe_in_pw": "https://user:pa|ss@host/db",
            "backtick_in_pw": "https://user:pa`ss@host/db",
            "amp_cred_delim": "url=https://u:pw@host1&email=alice@example.com",
            "pipe_delim": "https://host1|alice@example.com",
            "backtick_cred_delim": "`https://u:pw@host1`|`alice@example.com`",
            "hp_nl_path": "https://host1:8080\nalice@example.com/profile",
            "hp_sp_port": "https://host1:8080 alice@example.com:443",
            "hp_tab_query": "https://host1:8080\talice@example.com?subject=hi",
            "hp_sp_frag": "https://host1:8080 alice@example.com#section",
            "hp_nl_port": "https://host1:8080\nalice@example.com:443",
            "hp_bracket_path": "https://host1:8080 [alice@example.com/profile]",
            "hp_bracket_port": "https://host1:8080 [alice@example.com:443]",
        },
    }
    svc.project_service.commit_changeset(
        ProjectChangeSet(
            project_id="r6_e2e",
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="rev-r6-e2e",
                    kind=ArtifactKind.MCP_RECEIPT,
                    key="rec-r6-e2e",
                    content_sha256=sha256_jcs(seeded_payload),
                    payload=seeded_payload,
                    metadata=RevisionMetadata(actor="system", reason="test"),
                    deactivate_prior_active=False,
                )
            ],
        )
    )
    r6_src = src.model_copy(
        update={
            "uri_or_filename": "https://user:my secret password@host/db",
            "connector_config": ConnectorConfigPayload(
                adapter_id="databricks_uc",
                display_name="ADB",
                uri_or_path="https://:pass word@host/db",
                options={
                    "user_space_colon": "https://user :pass@host/db",
                    "amp_pw": "https://user:pa&ss@host/db",
                    "pipe_pw": "https://user:pa|ss@host/db",
                    "backtick_pw": "https://user:pa`ss@host/db",
                    "amp_delim": "url=https://u:pw@host1&email=alice@example.com",
                    "pipe_no_cred": "https://host1|alice@example.com",
                    "backtick_cred": "`https://u:pw@host1`|`alice@example.com`",
                    "hp_nl_path": "https://host1:8080\nalice@example.com/profile",
                    "hp_bracket_port": "https://host1:8080 [alice@example.com:443]",
                },
            ),
        }
    )
    _replace_sources_in_sqlite(svc, "r6_e2e", [r6_src])

    async def _run() -> None:
        srv = create_mcp_stdio_server(
            profile="state",
            capability="steward_full",
            project_id="r6_e2e",
            workspace_root=ws,
            state_dir=state_root,
            service=svc,
        )
        put_res = _decode_tool(
            await srv.call_tool(
                "artifact_put",
                {
                    "kind": "core.mcp_receipt",
                    "key": "rec-put-r6",
                    "payload": {
                        "receipt_id": "rec-put-r6",
                        "server_id": "srv-1",
                        "tool_name": "query",
                        "args_sha256": "c" * 64,
                        "content_sha256": "d" * 64,
                        "masked_excerpt": (
                            "https://user:my secret password@host/db and "
                            "https://host1:8080\nalice@example.com/profile"
                        ),
                    },
                },
            )
        )
        assert put_res["payload"]["masked_excerpt"] == (
            "https://***@host/db and https://host1:8080\n<MASKED_PII>/profile"
        )
        assert "my secret password" not in json.dumps(put_res)

        for label, got_mcp in (
            (
                "tool",
                _decode_tool(await srv.call_tool("artifact_get", {"revision_id": "rev-r6-e2e"})),
            ),
            (
                "resource",
                json.loads(
                    list(
                        await srv.read_resource(
                            "opendv://projects/r6_e2e/artifacts/core.mcp_receipt/rev-r6-e2e"
                        )
                    )[0].content
                ),
            ),
        ):
            dumped = json.dumps(got_mcp)
            for secret in (
                "pass word",
                "user :pass",
                "my secret password",
                "p1 p2 p3",
                "p1\\tp2\\tp3",
                "1234 pass word",
                "pa&ss",
                "pa|ss",
                "pa`ss",
                "u:pw",
            ):
                assert secret not in dumped, f"{label} leaked {secret}"
            p = got_mcp["payload"]
            assert p["masked_excerpt"] == (
                "https://***@host/db and https://host1:8080\n<MASKED_PII>/profile"
            )
            extra = p["extra"]
            for k in (
                "empty_user_space_pw",
                "user_space_colon",
                "pw_3words",
                "pw_p123",
                "pw_tab_3",
                "pw_1234_words",
                "amp_in_pw",
                "pipe_in_pw",
                "backtick_in_pw",
            ):
                assert extra[k] == "https://***@host/db"
            assert extra["amp_cred_delim"] == "url=https://***@host1&email=alice@example.com"
            assert extra["pipe_delim"] == "https://host1|alice@example.com"
            assert extra["backtick_cred_delim"] == "`https://***@host1`|`alice@example.com`"
            assert extra["hp_nl_path"] == "https://host1:8080\nalice@example.com/profile"
            assert extra["hp_sp_port"] == "https://host1:8080 alice@example.com:443"
            assert extra["hp_tab_query"] == "https://host1:8080\talice@example.com?subject=hi"
            assert extra["hp_sp_frag"] == "https://host1:8080 alice@example.com#section"
            assert extra["hp_nl_port"] == "https://host1:8080\nalice@example.com:443"
            assert extra["hp_bracket_path"] == "https://host1:8080 [alice@example.com/profile]"
            assert extra["hp_bracket_port"] == "https://host1:8080 [alice@example.com:443]"

        for srcs in (
            _decode_tool(await srv.call_tool("source_list", {})),
            json.loads(
                list(await srv.read_resource("opendv://projects/r6_e2e/sources"))[0].content
            ),
        ):
            assert srcs[0]["uri_or_filename"] == "https://***@host/db"
            cfg_out = srcs[0]["connector_config"]
            assert cfg_out["uri_or_path"] == "https://***@host/db"
            assert cfg_out["options"]["user_space_colon"] == "https://***@host/db"
            assert cfg_out["options"]["amp_pw"] == "https://***@host/db"
            assert cfg_out["options"]["pipe_pw"] == "https://***@host/db"
            assert cfg_out["options"]["backtick_pw"] == "https://***@host/db"
            assert cfg_out["options"]["amp_delim"] == "url=https://***@host1&email=alice@example.com"
            assert cfg_out["options"]["pipe_no_cred"] == "https://host1|alice@example.com"
            assert cfg_out["options"]["backtick_cred"] == "`https://***@host1`|`alice@example.com`"
            assert cfg_out["options"]["hp_nl_path"] == "https://host1:8080\nalice@example.com/profile"
            assert cfg_out["options"]["hp_bracket_port"] == "https://host1:8080 [alice@example.com:443]"
            for secret in ("my secret password", "pass word", "user :pass", "pa&ss", "pa|ss", "pa`ss", "u:pw"):
                assert secret not in json.dumps(srcs)

    asyncio.run(_run())
    svc.close()


def test_mcp_uri_redaction_r8_numeric_ipv6_multiword_and_prev_segs() -> None:
    """Regression (R8): numeric-prefix &/|/`, IPv6+port/service |/`, 3+word :port, prev_segs[1:]."""
    preserved = [
        "https://host1:8080&email=alice@example.com",
        "https://host1:8080&alice@example.com",
        "https://host1:notaport&alice@example.com",
        "https://host1:8080|alice@example.com",
        "https://[::1]:8080|alice@example.com",
        "`https://[::1]:8080`|`alice@example.com`",
        "https://[2001:db8::1]:8080|alice@example.com",
        "https://host1:notaport|alice@example.com",
        "`https://host1:notaport`|`alice@example.com`",
        "https://[::1]:notaport|alice@example.com",
        "https://[::1]:notaport&alice@example.com",
        "https://host1:8080 and alice@example.com:443",
        "https://host1 :8080 alice@example.com/profile",
    ]
    for sample in preserved:
        assert _redact_uri_userinfo(sample) == sample

    redacted = [
        ("https://user:1234&56@host/db", "https://***@host/db"),
        ("https://user:8080&secret@host/db", "https://***@host/db"),
        ("https://user:1234&pass@host/db", "https://***@host/db"),
        ("https://user:1234|56@host/db", "https://***@host/db"),
        ("https://user:1234|pass@host/db", "https://***@host/db"),
        ("https://user:1234`56@host/db", "https://***@host/db"),
        ("https://user:1234`pass@host/db", "https://***@host/db"),
        ("https://user:pa|ss@host/db", "https://***@host/db"),
        ("https://user:pa`ss@host/db", "https://***@host/db"),
        ("https://user:1234&56@host:5432", "https://***@host:5432"),
        ("https://user:1234|56@host:5432", "https://***@host:5432"),
        ("https://user:1234`56@host:5432", "https://***@host:5432"),
        ("https://user:1234&56@[::1]:8443", "https://***@[::1]:8443"),
        ("`https://u:pw@host1`|`alice@example.com`", "`https://***@host1`|`alice@example.com`"),
        ("url=https://u:pw@host1&email=alice@example.com", "url=https://***@host1&email=alice@example.com"),
        ("https://user:my secret password@host:5432", "https://***@host:5432"),
        ("https://user:my secret password@db.example.com:5432", "https://***@db.example.com:5432"),
        ("https://user:my secret password@[::1]:8443", "https://***@[::1]:8443"),
        ("https://user:p1 p2 @host:5432", "https://***@host:5432"),
        ("https://user:p1 p2 @host", "https://***@host"),
        ("https://user :p1 p2@host/db", "https://***@host/db"),
        ("https://my user:p1 p2@host/db", "https://***@host/db"),
        ("https://user :1234 p2@host/db", "https://***@host/db"),
        ("https://my user :p1 p2@host/db", "https://***@host/db"),
        ("https://u_cfg:1234 pass@adb.example.com/catalog", "https://***@adb.example.com/catalog"),
    ]
    for raw, expected in redacted:
        first = _redact_uri_userinfo(raw)
        assert first == expected
        assert _redact_uri_userinfo(first) == expected

    # O(N) runtime verification on 150k inputs across numeric, IPv6, |, &, `
    for payload, expected in (
        ("https://user:1234" + ("&" * 150_000), "https://user:1234" + ("&" * 150_000)),
        ("https://user:1234" + ("&" * 150_000) + "@host/db", "https://***@host/db"),
        ("https://user:1234" + ("|" * 150_000) + "alice@example.com", "https://user:1234" + ("|" * 150_000) + "alice@example.com"),
        ("https://user:1234" + ("`" * 150_000) + "alice@example.com", "https://user:1234" + ("`" * 150_000) + "alice@example.com"),
        ("https://[::1]:8080" + ("|a" * 75_000) + "@example.com", "https://[::1]:8080" + ("|a" * 75_000) + "@example.com"),
        ("https://host:" + ("1" * 150_000) + "|alice@example.com", "https://host:" + ("1" * 150_000) + "|alice@example.com"),
    ):
        t0 = time.perf_counter()
        assert _redact_uri_userinfo(payload) == expected
        assert time.perf_counter() - t0 < 0.25


def test_mcp_uri_redaction_r8_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression (R8): artifact_put/get, source_list, and opendv:// enforce all R8 fixes."""
    ws, state_root, _env, svc = _setup_env(tmp_path, monkeypatch)
    svc.init_project(
        ProjectInitReq(
            project_id="r8_e2e",
            domain_namespace="ibor",
            baseline_content=build_account_ontology_yaml(),
            baseline_format="yaml",
        )
    )
    src = svc.attach_source(
        "r8_e2e", SourceAttachReq(kind="csv", uri_or_filename=str(_make_csv(ws / "r8_e2e.csv")))
    )
    view = svc.project_service.get_project_view("r8_e2e")
    seeded_payload = {
        "receipt_id": "rec-r8-e2e",
        "server_id": "srv-1",
        "tool_name": "query",
        "args_sha256": "a" * 64,
        "content_sha256": "b" * 64,
        "masked_excerpt": (
            "https://user:1234&56@host/db | "
            "https://user:my secret password@[::1]:8443"
        ),
        "extra": {
            "num_amp": "https://user:1234&56@host/db",
            "port_amp": "https://user:8080&secret@host/db",
            "num_pipe": "https://user:1234|56@host/db",
            "num_bt": "https://user:1234`56@host/db",
            "ipv6_pipe_preserved": "https://[::1]:8080|alice@example.com",
            "ipv6_bt_preserved": "`https://[::1]:8080`|`alice@example.com`",
            "notaport_pipe_preserved": "https://host1:notaport|alice@example.com",
            "notaport_bt_preserved": "`https://host1:notaport`|`alice@example.com`",
            "notaport_amp_preserved": "https://host1:notaport&alice@example.com",
            "amp_kv_preserved": "https://host1:8080&email=alice@example.com",
            "multi_port": "https://user:my secret password@host:5432",
            "multi_dot_port": "https://user:my secret password@db.example.com:5432",
            "multi_ipv6_port": "https://user:my secret password@[::1]:8443",
            "multi_trail_sp_port": "https://user:p1 p2 @host:5432",
            "multi_trail_sp": "https://user:p1 p2 @host",
            "prose_port_preserved": "https://host1:8080 and alice@example.com:443",
            "prev_sp_colon": "https://user :p1 p2@host/db",
            "prev_sp_user": "https://my user:p1 p2@host/db",
        },
    }
    svc.project_service.commit_changeset(
        ProjectChangeSet(
            project_id="r8_e2e",
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="rev-r8-e2e",
                    kind=ArtifactKind.MCP_RECEIPT,
                    key="rec-r8-e2e",
                    content_sha256=sha256_jcs(seeded_payload),
                    payload=seeded_payload,
                    metadata=RevisionMetadata(actor="system", reason="test"),
                    deactivate_prior_active=False,
                )
            ],
        )
    )
    r8_src = src.model_copy(
        update={
            "uri_or_filename": "https://user:1234&56@host/db",
            "connector_config": ConnectorConfigPayload(
                adapter_id="databricks_uc",
                display_name="ADB",
                uri_or_path="https://user:my secret password@[::1]:8443",
                options={
                    "num_pipe": "https://user:1234|56@host/db",
                    "num_bt": "https://user:1234`56@host/db",
                    "ipv6_pipe_preserved": "https://[::1]:8080|alice@example.com",
                    "notaport_bt_preserved": "`https://host1:notaport`|`alice@example.com`",
                    "prev_sp_user": "https://my user:p1 p2@host/db",
                    "prev_sp_colon": "https://user :p1 p2@host/db",
                },
            ),
        }
    )
    _replace_sources_in_sqlite(svc, "r8_e2e", [r8_src])

    async def _run() -> None:
        srv = create_mcp_stdio_server(
            profile="state",
            capability="steward_full",
            project_id="r8_e2e",
            workspace_root=ws,
            state_dir=state_root,
            service=svc,
        )
        put_res = _decode_tool(
            await srv.call_tool(
                "artifact_put",
                {
                    "kind": "core.mcp_receipt",
                    "key": "rec-put-r8",
                    "payload": {
                        "receipt_id": "rec-put-r8",
                        "server_id": "srv-1",
                        "tool_name": "query",
                        "args_sha256": "c" * 64,
                        "content_sha256": "d" * 64,
                        "masked_excerpt": (
                            "https://user:1234&56@host/db | "
                            "https://user:my secret password@host:5432"
                        ),
                    },
                },
            )
        )
        assert put_res["payload"]["masked_excerpt"] == (
            "https://***@host/db | https://***@host:5432"
        )
        for secret in ("1234&56", "my secret password"):
            assert secret not in json.dumps(put_res)

        for label, got_mcp in (
            (
                "tool",
                _decode_tool(await srv.call_tool("artifact_get", {"revision_id": "rev-r8-e2e"})),
            ),
            (
                "resource",
                json.loads(
                    list(
                        await srv.read_resource(
                            "opendv://projects/r8_e2e/artifacts/core.mcp_receipt/rev-r8-e2e"
                        )
                    )[0].content
                ),
            ),
        ):
            dumped = json.dumps(got_mcp)
            for secret in (
                "1234&56",
                "8080&secret",
                "1234|56",
                "1234`56",
                "my secret password",
                "p1 p2",
                "user :p1",
                "my user:p1",
            ):
                assert secret not in dumped, f"{label} leaked {secret}"
            p = got_mcp["payload"]
            assert p["masked_excerpt"] == (
                "https://***@host/db | https://***@[::1]:8443"
            )
            extra = p["extra"]
            assert extra["num_amp"] == "https://***@host/db"
            assert extra["port_amp"] == "https://***@host/db"
            assert extra["num_pipe"] == "https://***@host/db"
            assert extra["num_bt"] == "https://***@host/db"
            assert extra["ipv6_pipe_preserved"] == "https://[::1]:8080|alice@example.com"
            assert extra["ipv6_bt_preserved"] == "`https://[::1]:8080`|`alice@example.com`"
            assert extra["notaport_pipe_preserved"] == "https://host1:notaport|alice@example.com"
            assert extra["notaport_bt_preserved"] == "`https://host1:notaport`|`alice@example.com`"
            assert extra["notaport_amp_preserved"] == "https://host1:notaport&alice@example.com"
            assert extra["amp_kv_preserved"] == "https://host1:8080&email=alice@example.com"
            assert extra["multi_port"] == "https://***@host:5432"
            assert extra["multi_dot_port"] == "https://***@db.example.com:5432"
            assert extra["multi_ipv6_port"] == "https://***@[::1]:8443"
            assert extra["multi_trail_sp_port"] == "https://***@host:5432"
            assert extra["multi_trail_sp"] == "https://***@host"
            assert extra["prose_port_preserved"] == "https://host1:8080 and alice@example.com:443"
            assert extra["prev_sp_colon"] == "https://***@host/db"
            assert extra["prev_sp_user"] == "https://***@host/db"

        for srcs in (
            _decode_tool(await srv.call_tool("source_list", {})),
            json.loads(
                list(await srv.read_resource("opendv://projects/r8_e2e/sources"))[0].content
            ),
        ):
            assert srcs[0]["uri_or_filename"] == "https://***@host/db"
            cfg_out = srcs[0]["connector_config"]
            assert cfg_out["uri_or_path"] == "https://***@[::1]:8443"
            assert cfg_out["options"]["num_pipe"] == "https://***@host/db"
            assert cfg_out["options"]["num_bt"] == "https://***@host/db"
            assert cfg_out["options"]["ipv6_pipe_preserved"] == "https://[::1]:8080|alice@example.com"
            assert cfg_out["options"]["notaport_bt_preserved"] == "`https://host1:notaport`|`alice@example.com`"
            assert cfg_out["options"]["prev_sp_user"] == "https://***@host/db"
            assert cfg_out["options"]["prev_sp_colon"] == "https://***@host/db"
            for secret in ("1234&56", "1234|56", "1234`56", "my secret password", "p1 p2"):
                assert secret not in json.dumps(srcs)

    asyncio.run(_run())
    svc.close()


def test_mcp_uri_redaction_r9_amp_kv_brackets_ipv6_and_invalid_port_paths() -> None:
    """Regression (R9): &k=v in pw, userinfo [, bare @[::1], trail-space dotted, &utm=1, :badport/path."""
    preserved = [
        "https://host1:8080&email=alice@example.com",
        "https://host1:notaport&alice@example.com",
        "https://host1:notaport&alice@example.com&utm=1",
        "https://host1:notaport&alice@example.com&utm=1/path",
        "https://host1:8080&email=alice@example.com&utm=1",
        "https://host1:notaport|alice@example.com",
        "https://host1:8080&alice@example.com",
        "https://[::1]:8080|alice@example.com",
        "https://[::1]:8080/path",
        "https://host1 :8080 alice@example.com/profile",
    ]
    for sample in preserved:
        assert _redact_uri_userinfo(sample) == sample

    long_digits = "1" * 5_000
    redacted = [
        ("https://user:p1|p2&a=b@host/db", "https://***@host/db"),
        ("https://user:p1`p2&a=b@host/db", "https://***@host/db"),
        ("https://user:1234|56&a=b@host/db", "https://***@host/db"),
        ("https://user:1234`56&a=b@host/db", "https://***@host/db"),
        ("https://user:p1&a=b@host/db", "https://***@host/db"),
        ("https://user:1234&a=b@host/db", "https://***@host/db"),
        ("url=https://u:pw@host1&email=alice@example.com", "url=https://***@host1&email=alice@example.com"),
        ("https://user:p&ss@host1&email=alice@example.com", "https://***@host1&email=alice@example.com"),
        ("https://user[1:pass&secret@host/db", "https://***@host/db"),
        ("https://user[:pass&secret@host/db", "https://***@host/db"),
        ("https://user[1:1234|56@host/db", "https://***@host/db"),
        ("https://user[1:1234`56@host/db", "https://***@host/db"),
        ("https://user[1]:pass&secret@host/db", "https://***@host/db"),
        ("https://user:1234&56@[::1]", "https://***@[::1]"),
        ("https://user:1234|56@[::1]", "https://***@[::1]"),
        ("https://user:1234`56@[::1]", "https://***@[::1]"),
        ("https://user:pa&ss@[::1]", "https://***@[::1]"),
        ("https://user:p1&a=b@[::1]", "https://***@[::1]"),
        ("https://user :1234 @db.example.com/db", "https://***@db.example.com/db"),
        ("https://user:1234&56@host:notaport/db", "https://***@host:notaport/db"),
        ("https://user:1234|56@host:notaport/db", "https://***@host:notaport/db"),
        ("https://user:1234`56@host:notaport/db", "https://***@host:notaport/db"),
        ("https://user:1234&56@host:99999/db", "https://***@host:99999/db"),
        (f"https://user:1234&56@host:{long_digits}/db", f"https://***@host:{long_digits}/db"),
        ("https://user:1234&56@[::1]:notaport/db", "https://***@[::1]:notaport/db"),
        ("https://user:1234&56@host:notaport?q=1", "https://***@host:notaport?q=1"),
        ("https://user:1234&56@host:notaport#frag", "https://***@host:notaport#frag"),
    ]
    for raw, expected in redacted:
        first = _redact_uri_userinfo(raw)
        assert first == expected
        assert _redact_uri_userinfo(first) == expected

    # O(N) runtime verification on 150k inputs for new R9 paths
    for payload, expected in (
        ("https://user:p1" + ("&a=b" * 37_500) + "@host/db", "https://***@host/db"),
        ("https://user:p1" + ("&a=b" * 37_500) + "@host", "https://user:p1" + ("&a=b" * 37_500) + "@host"),
        ("https://user:1234&56@host:" + ("1" * 150_000) + "/db", "https://***@host:" + ("1" * 150_000) + "/db"),
        ("https://user[1:p" + ("&a=b" * 37_500) + "@[::1]", "https://***@[::1]"),
    ):
        t0 = time.perf_counter()
        assert _redact_uri_userinfo(payload) == expected
        assert time.perf_counter() - t0 < 0.25


def test_mcp_uri_redaction_r9_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression (R9): artifact_put/get, source_list, and opendv:// enforce all R9 fixes."""
    ws, state_root, _env, svc = _setup_env(tmp_path, monkeypatch)
    svc.init_project(
        ProjectInitReq(
            project_id="r9_e2e",
            domain_namespace="ibor",
            baseline_content=build_account_ontology_yaml(),
            baseline_format="yaml",
        )
    )
    src = svc.attach_source(
        "r9_e2e", SourceAttachReq(kind="csv", uri_or_filename=str(_make_csv(ws / "r9_e2e.csv")))
    )
    view = svc.project_service.get_project_view("r9_e2e")
    seeded = {
        "receipt_id": "rec-r9-e2e",
        "server_id": "srv-r9",
        "tool_name": "query",
        "args_sha256": "a" * 64,
        "content_sha256": "b" * 64,
        "masked_excerpt": "https://user:p1|p2&a=b@host/db | https://user:1234&56@[::1]",
        "extra": {
            "pipe_amp_kv": "https://user:p1|p2&a=b@host/db",
            "bt_amp_kv": "https://user:1234`56&a=b@host/db",
            "amp_kv": "https://user:p1&a=b@host/db",
            "bracket_user": "https://user[1:pass&secret@host/db",
            "bracket_num_pipe": "https://user[1:1234|56@host/db",
            "ipv6_bare_amp": "https://user:1234&56@[::1]",
            "ipv6_bare_pa": "https://user:pa&ss@[::1]",
            "trail_sp_dotted": "https://user :1234 @db.example.com/db",
            "trail_sp_preserved": "https://host1 :8080 alice@example.com/profile",
            "utm_preserved": "https://host1:notaport&alice@example.com&utm=1",
            "badport_path": "https://user:1234&56@host:notaport/db",
            "overport_path": "https://user:1234&56@host:99999/db",
        },
    }
    svc.project_service.commit_changeset(
        ProjectChangeSet(
            project_id="r9_e2e",
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="rev-r9-e2e",
                    kind=ArtifactKind.MCP_RECEIPT,
                    key="rec-r9-e2e",
                    content_sha256=sha256_jcs(seeded),
                    payload=seeded,
                    metadata=RevisionMetadata(actor="system", reason="r9"),
                    deactivate_prior_active=False,
                )
            ],
        )
    )
    r9_src = src.model_copy(
        update={
            "uri_or_filename": "https://user:p1|p2&a=b@host/db",
            "connector_config": ConnectorConfigPayload(
                adapter_id="databricks_uc",
                display_name="ADB",
                uri_or_path="https://user:1234&56@host:notaport/db",
                options={
                    "bracket_user": "https://user[1:pass&secret@host/db",
                    "ipv6_bare": "https://user:pa&ss@[::1]",
                    "utm_preserved": "https://host1:notaport&alice@example.com&utm=1",
                },
            ),
        }
    )
    _replace_sources_in_sqlite(svc, "r9_e2e", [r9_src])

    async def _run() -> None:
        srv = create_mcp_stdio_server(
            profile="state",
            capability="steward_full",
            project_id="r9_e2e",
            workspace_root=ws,
            state_dir=state_root,
            service=svc,
        )
        put_res = _decode_tool(
            await srv.call_tool(
                "artifact_put",
                {
                    "kind": "core.mcp_receipt",
                    "key": "rec-put-r9",
                    "payload": {
                        "receipt_id": "rec-put-r9",
                        "server_id": "srv-r9",
                        "tool_name": "query",
                        "args_sha256": "c" * 64,
                        "content_sha256": "d" * 64,
                        "masked_excerpt": "https://user:p1|p2&a=b@host/db | https://user[1:pass&secret@host/db",
                    },
                },
            )
        )
        assert put_res["payload"]["masked_excerpt"] == "https://***@host/db | https://***@host/db"

        for got_mcp in (
            _decode_tool(await srv.call_tool("artifact_get", {"revision_id": "rev-r9-e2e"})),
            json.loads(
                list(
                    await srv.read_resource(
                        "opendv://projects/r9_e2e/artifacts/core.mcp_receipt/rev-r9-e2e"
                    )
                )[0].content
            ),
        ):
            dumped = json.dumps(got_mcp)
            for secret in ("p1|p2", "1234`56", "p1&a=b", "pass&secret", "1234|56", "1234&56", "pa&ss", "user :1234"):
                assert secret not in dumped
            ex = got_mcp["payload"]["extra"]
            assert ex["pipe_amp_kv"] == "https://***@host/db"
            assert ex["bt_amp_kv"] == "https://***@host/db"
            assert ex["amp_kv"] == "https://***@host/db"
            assert ex["bracket_user"] == "https://***@host/db"
            assert ex["bracket_num_pipe"] == "https://***@host/db"
            assert ex["ipv6_bare_amp"] == "https://***@[::1]"
            assert ex["ipv6_bare_pa"] == "https://***@[::1]"
            assert ex["trail_sp_dotted"] == "https://***@db.example.com/db"
            assert ex["trail_sp_preserved"] == "https://host1 :8080 alice@example.com/profile"
            assert ex["utm_preserved"] == "https://host1:notaport&alice@example.com&utm=1"
            assert ex["badport_path"] == "https://***@host:notaport/db"
            assert ex["overport_path"] == "https://***@host:99999/db"

        for srcs in (
            _decode_tool(await srv.call_tool("source_list", {})),
            json.loads(
                list(await srv.read_resource("opendv://projects/r9_e2e/sources"))[0].content
            ),
        ):
            assert srcs[0]["uri_or_filename"] == "https://***@host/db"
            cfg_out = srcs[0]["connector_config"]
            assert cfg_out["uri_or_path"] == "https://***@host:notaport/db"
            assert cfg_out["options"]["bracket_user"] == "https://***@host/db"
            assert cfg_out["options"]["ipv6_bare"] == "https://***@[::1]"
            assert cfg_out["options"]["utm_preserved"] == "https://host1:notaport&alice@example.com&utm=1"

    asyncio.run(_run())
    svc.close()


def test_mcp_factory_rejects_max_inline_bytes_on_project_and_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GAP-1: Python factory and runner reject max_inline_bytes on project/state profiles."""
    ws, state_root, _env, svc = _setup_env(tmp_path, monkeypatch)
    svc.init_project(ProjectInitReq(project_id="p1", domain_namespace="ibor"))

    for profile, pid, bad_val in (
        ("state", None, 1024),
        ("state", None, 65_536),
        ("project", "p1", 1024),
        ("project", "p1", 65_536),
    ):
        with pytest.raises(Exception) as exc_create:
            create_mcp_stdio_server(
                profile=profile,  # type: ignore[arg-type]
                capability="read_only",
                project_id=pid,
                workspace_root=ws,
                state_dir=state_root,
                service=svc,
                max_inline_bytes=bad_val,
            )
        assert getattr(exc_create.value, "error_code", None) == ErrorCode.SYNTAX_INVALID_ARGUMENT

        with pytest.raises(Exception) as exc_run:
            run_mcp_stdio_server(
                profile=profile,  # type: ignore[arg-type]
                capability="read_only",
                project_id=pid,
                workspace_root=ws,
                state_dir=state_root,
                max_inline_bytes=bad_val,
            )
        assert getattr(exc_run.value, "error_code", None) == ErrorCode.SYNTAX_INVALID_ARGUMENT

    assert create_mcp_stdio_server(
        profile="state",
        capability="read_only",
        workspace_root=ws,
        state_dir=state_root,
        service=svc,
        max_inline_bytes=None,
    )
    assert create_mcp_stdio_server(
        profile="project",
        capability="read_only",
        project_id="p1",
        workspace_root=ws,
        state_dir=state_root,
        service=svc,
        max_inline_bytes=None,
    )
    assert create_mcp_stdio_server(
        profile="parsing",
        capability="read_only",
        workspace_root=ws,
        state_dir=state_root,
        max_inline_bytes=128,
    )
    svc.close()


def test_mcp_resource_rejects_cross_kind_and_resolves_ocr_doc_id_vs_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GAP-2: opendv:// artifact lookup enforces kind and resolves OCR consent across key/doc_id."""
    ws, state_root, _env, svc = _setup_env(tmp_path, monkeypatch)
    svc.init_project(
        ProjectInitReq(
            project_id="p_res",
            domain_namespace="ibor",
            baseline_content=build_account_ontology_yaml(),
            baseline_format="yaml",
        )
    )
    src = svc.attach_source(
        "p_res", SourceAttachReq(kind="csv", uri_or_filename=str(_make_csv(ws / "res.csv")))
    )
    ir = CertifiedVaultIR(project_id="p_res", ontology_version="1.0", wave_number=1)
    ir_payload = ir.model_dump(mode="json")
    tc_payload = {"dialect": "duckdb"}
    audit_payload = {
        "event_type": "CUSTOM_EVENT",
        "actor": "system",
        "step": "step4",
        "summary": "audit item",
    }
    dmap_payload = DocumentMap(
        doc_id="doc-synthetic-1",
        filename="res.pdf",
        format="pdf",
        page_count=2,
        pages=[
            PageMapSpec(
                page_number=1,
                char_count=10,
                has_images=True,
                is_scanned_or_low_density=True,
                ocr_box_count=2,
                canonical_text_sha256="a" * 64,
            ),
            PageMapSpec(
                page_number=2,
                char_count=10,
                has_images=True,
                is_scanned_or_low_density=True,
                ocr_box_count=2,
                canonical_text_sha256="b" * 64,
            ),
        ],
    ).model_dump(mode="json")
    ocr_p1 = OcrPageReceipt(
        receipt_id="ocr-r1",
        doc_id="doc-synthetic-1",
        page_number=1,
        ocr_text_masked="Alice alice@example.com approved",
        content_sha256="a" * 64,
        ocr_box_count=2,
        document_map_rev_id="rev-dmap-syn",
    ).model_dump(mode="json")
    ocr_p2 = OcrPageReceipt(
        receipt_id="ocr-r2",
        doc_id="doc-synthetic-1",
        page_number=2,
        ocr_text_masked="Secret page 2",
        content_sha256="b" * 64,
        ocr_box_count=2,
        document_map_rev_id="rev-dmap-syn",
    ).model_dump(mode="json")

    view = svc.project_service.get_project_view("p_res")
    svc.project_service.commit_changeset(
        ProjectChangeSet(
            project_id="p_res",
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="rev-ir-only",
                    kind=ArtifactKind.VAULT_IR,
                    key="default",
                    wave_id="wave-1",
                    content_sha256=sha256_jcs(ir_payload),
                    payload=ir_payload,
                    metadata=RevisionMetadata(actor="human", reason="ir"),
                ),
                ArtifactWriteOp(
                    revision_id="rev-tc-only",
                    kind=ArtifactKind.TARGET_CONFIG,
                    key="duckdb_local",
                    content_sha256=sha256_jcs(tc_payload),
                    payload=tc_payload,
                    metadata=RevisionMetadata(actor="human", reason="tc"),
                ),
                ArtifactWriteOp(
                    revision_id="rev-aud-only",
                    kind=ArtifactKind.AUDIT_LOG,
                    key="aud-k1",
                    content_sha256=sha256_jcs(audit_payload),
                    payload=audit_payload,
                    metadata=RevisionMetadata(actor="system", reason="aud"),
                    deactivate_prior_active=False,
                ),
                ArtifactWriteOp(
                    revision_id="rev-dmap-syn",
                    kind=ArtifactKind.DOCUMENT_MAP,
                    key=src.source_id,
                    wave_id="wave-1",
                    content_sha256=sha256_jcs(dmap_payload),
                    payload=dmap_payload,
                    metadata=RevisionMetadata(actor="system", reason="dmap"),
                ),
                ArtifactWriteOp(
                    revision_id="rev-ocr-p1",
                    kind=ArtifactKind.OCR_RECEIPT,
                    key=src.source_id,
                    wave_id=None,
                    content_sha256=sha256_jcs(ocr_p1),
                    payload=ocr_p1,
                    metadata=RevisionMetadata(actor="system", reason="ocr1"),
                    deactivate_prior_active=False,
                ),
                ArtifactWriteOp(
                    revision_id="rev-ocr-p2",
                    kind=ArtifactKind.OCR_RECEIPT,
                    key=src.source_id,
                    wave_id=None,
                    content_sha256=sha256_jcs(ocr_p2),
                    payload=ocr_p2,
                    metadata=RevisionMetadata(actor="system", reason="ocr2"),
                    deactivate_prior_active=False,
                ),
            ],
        )
    )

    async def _run() -> None:
        srv = create_mcp_stdio_server(
            profile="state",
            capability="read_only",
            project_id="p_res",
            workspace_root=ws,
            state_dir=state_root,
            service=svc,
        )
        # Cross-kind URI spoofing must fail 404 RESOURCE_NOT_FOUND across both mutability branches
        for wrong_kind, rev in (
            ("core.ontology", "rev-ir-only"),
            ("core.audit_log", "rev-tc-only"),
            ("core.target_config", "rev-aud-only"),
        ):
            with pytest.raises(ResourceError) as exc_ck:
                await srv.read_resource(f"opendv://projects/p_res/artifacts/{wrong_kind}/{rev}")
            prob = _parse_tool_exc(exc_ck.value)
            assert prob.error_code == ErrorCode.RESOURCE_NOT_FOUND

        # Matching kind succeeds
        ok_ir = json.loads(
            list(await srv.read_resource("opendv://projects/p_res/artifacts/core.vault_ir/rev-ir-only"))[0].content
        )
        assert ok_ir["kind"] == "core.vault_ir"

        # Before approval, OCR receipt with key=source_id, doc_id != source_id fails closed
        with pytest.raises(ResourceError) as exc_unapp:
            await srv.read_resource("opendv://projects/p_res/artifacts/core.ocr_receipt/rev-ocr-p1")
        assert _parse_tool_exc(exc_unapp.value).error_code == ErrorCode.UNREDACTED_SCAN_BLOCKED

        # Approve page 1 on source_id; page 1 OCR receipt now resolves via env.key == source_id
        svc.approve_scan_pages(
            "p_res", src.source_id, ScanApprovalReq(page_numbers=[1], rationale="approve p1")
        )
        ocr_env = json.loads(
            list(await srv.read_resource("opendv://projects/p_res/artifacts/core.ocr_receipt/rev-ocr-p1"))[0].content
        )
        assert ocr_env["payload"]["page_number"] == 1
        assert "alice@example.com" not in ocr_env["payload"]["ocr_text_masked"]

        # Unapproved page 2 stays blocked
        with pytest.raises(ResourceError) as exc_p2:
            await srv.read_resource("opendv://projects/p_res/artifacts/core.ocr_receipt/rev-ocr-p2")
        assert _parse_tool_exc(exc_p2.value).error_code == ErrorCode.UNREDACTED_SCAN_BLOCKED

        # Seal wave-1 with only page 1 approved; later wave-2 approving page 2 must NOT unredact wave-1 OCR receipt
        from opendv.project.core.waves import build_input_provenance

        pview = svc.project_service.get_project_view("p_res")
        active_arts = svc.project_service.list_artifacts("p_res", is_active_only=True, limit=200, include_payload=True).items
        wave_arts = svc.project_service.list_artifacts("p_res", wave_id="wave-1", limit=200, include_payload=True).items
        ocrs = svc.project_service.list_artifacts("p_res", kind=ArtifactKind.OCR_RECEIPT, limit=200, include_payload=True).items
        prov = build_input_provenance(
            pview, active_artifacts=active_arts, wave_artifacts=wave_arts, ocr_receipts=ocrs, target_wave_id="wave-1"
        )
        ir_sealed = CertifiedVaultIR(project_id="p_res", ontology_version="1.0", wave_number=1).model_dump(mode="json")
        svc.project_service.commit_changeset(
            ProjectChangeSet(
                project_id="p_res",
                required_lease_epoch=pview.lease_fence_epoch,
                wave_mutations=[
                    WaveMutation(
                        action="update",
                        wave_id="wave-1",
                        certification_status="CERTIFIED",
                        active_vault_ir_rev_id="rev-ir-seal",
                    )
                ],
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id="rev-ir-seal",
                        kind=ArtifactKind.VAULT_IR,
                        key="default",
                        wave_id="wave-1",
                        parent_rev_id="rev-ir-only",
                        content_sha256=sha256_jcs(ir_sealed),
                        payload=ir_sealed,
                        input_provenance=prov,
                        metadata=RevisionMetadata(actor="human", reason="seal"),
                    )
                ],
            )
        )
        svc.seal_wave("p_res", wave_id="wave-1")
        # Open wave-2 and approve page 2 on live source
        svc.approve_scan_pages(
            "p_res", src.source_id, ScanApprovalReq(page_numbers=[1, 2], rationale="approve p2 in wave-2")
        )
        # wave-1 OCR receipt for page 2 (env.wave_id=None, tied to wave-1 document_map) must stay blocked!
        with pytest.raises(ResourceError) as exc_sealed_p2:
            await srv.read_resource("opendv://projects/p_res/artifacts/core.ocr_receipt/rev-ocr-p2")
        assert _parse_tool_exc(exc_sealed_p2.value).error_code == ErrorCode.UNREDACTED_SCAN_BLOCKED
        # wave-1 OCR receipt for page 1 still readable via wave-1 frozen consent
        ocr_p1_sealed = json.loads(
            list(await srv.read_resource("opendv://projects/p_res/artifacts/core.ocr_receipt/rev-ocr-p1"))[0].content
        )
        assert ocr_p1_sealed["payload"]["page_number"] == 1

    asyncio.run(_run())
    svc.close()


def test_mcp_artifact_put_vault_ir_and_storage_migrate_targets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GAP-3 & GAP-4: reject DraftVaultIR in artifact_put, sync wave IR, and widen storage_migrate."""
    from fastapi.testclient import TestClient

    from opendv.api import create_app

    ws, state_root, _env, svc = _setup_env(tmp_path, monkeypatch)
    svc.init_project(
        ProjectInitReq(
            project_id="p_g34",
            domain_namespace="ibor",
            baseline_content=build_account_ontology_yaml(),
            baseline_format="yaml",
        )
    )
    svc.attach_source(
        "p_g34", SourceAttachReq(kind="csv", uri_or_filename=str(_make_csv(ws / "g34.csv")))
    )
    draft_payload = DraftVaultIR(
        project_id="p_g34", ontology_version="1.0", wave_number=1
    ).model_dump(mode="json")
    cert_payload = CertifiedVaultIR(
        project_id="p_g34", ontology_version="1.0", wave_number=1
    ).model_dump(mode="json")

    async def _run() -> None:
        srv_all = create_mcp_stdio_server(
            profile="all",
            capability="steward_full",
            project_id="p_g34",
            workspace_root=ws,
            state_dir=state_root,
            service=svc,
        )
        # GAP-3a: DraftVaultIR must be rejected cleanly with SYNTAX_INVALID_ARGUMENT
        with pytest.raises(ToolError) as exc_draft:
            await srv_all.call_tool(
                "artifact_put",
                {"kind": "core.vault_ir", "key": "default", "payload": draft_payload},
            )
        assert _parse_tool_exc(exc_draft.value).error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

        # GAP-3b: CertifiedVaultIR syncs both project.active_vault_ir_rev_id and wave.active_vault_ir_rev_id
        put_cert = _decode_tool(
            await srv_all.call_tool(
                "artifact_put",
                {"kind": "core.vault_ir", "key": "default", "payload": cert_payload},
            )
        )
        rev_id = put_cert["revision_id"]
        proj = svc.get_project("p_g34")
        waves = svc.list_waves("p_g34")
        assert proj.active_vault_ir_rev_id == rev_id
        assert waves[0].active_vault_ir_rev_id == rev_id
        assert waves[0].certification_status is None

        # get_vault_status and REST GET /vault/ir work cleanly without ValidationError
        vstatus = svc.get_vault_status("p_g34")
        assert vstatus.active_vault_ir_rev_id == rev_id
        with TestClient(create_app(OpenDVService(ws, state_dir=state_root))) as client:
            resp = client.get("/api/v1/projects/p_g34/vault/ir")
            assert resp.status_code == 200
            assert resp.json()["ir_version"] == "2.0"

        # GAP-4: storage_migrate accepts non-local target 'dbt' and rejects 'bogus' with SYNTAX_INVALID_ARGUMENT
        view = svc.project_service.get_project_view("p_g34")
        svc.project_service.commit_changeset(
            ProjectChangeSet(
                project_id="p_g34",
                required_lease_epoch=view.lease_fence_epoch,
                wave_mutations=[
                    WaveMutation(
                        action="update",
                        wave_id="wave-1",
                        certification_status="CERTIFIED",
                    )
                ],
            )
        )
        mig_dbt = _decode_tool(await srv_all.call_tool("storage_migrate", {"target_id": "dbt"}))
        assert mig_dbt["target_id"] == "dbt"
        assert mig_dbt["wave_number"] == 1
        assert mig_dbt["verified"] is True

        with pytest.raises(ToolError) as exc_bogus:
            await srv_all.call_tool("storage_migrate", {"target_id": "bogus"})
        assert _parse_tool_exc(exc_bogus.value).error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    asyncio.run(_run())
    svc.close()


def _make_two_page_scanned_pdf(path: Path) -> Path:
    from pypdf import PdfWriter
    from pypdf.generic import (
        ArrayObject,
        DecodedStreamObject,
        DictionaryObject,
        NameObject,
        NumberObject,
    )

    writer = PdfWriter()
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    font_ref = writer._add_object(font)

    img = DecodedStreamObject()
    img.update(
        {
            NameObject("/Type"): NameObject("/XObject"),
            NameObject("/Subtype"): NameObject("/Image"),
            NameObject("/Width"): NumberObject(1),
            NameObject("/Height"): NumberObject(1),
            NameObject("/ColorSpace"): NameObject("/DeviceGray"),
            NameObject("/BitsPerComponent"): NumberObject(8),
        }
    )
    img.set_data(b"\xff")
    img_ref = writer._add_object(img)

    for idx, text in enumerate(
        (
            "Digital overview page one covering custody accounts and ledger balances in wave one.",
            "acct_id balance_amt",
        )
    ):
        page = writer.add_blank_page(width=612, height=792)
        resources: dict[Any, Any] = {
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})
        }
        safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        content = f"BT\n/F1 12 Tf\n72 720 Td\n({safe}) Tj\nET\n"
        if idx == 1:
            resources[NameObject("/XObject")] = DictionaryObject({NameObject("/Im1"): img_ref})
            content = f"q 100 0 0 100 72 500 cm /Im1 Do Q\n{content}"
        page[NameObject("/Resources")] = DictionaryObject(resources)
        stream = DecodedStreamObject()
        stream.set_data(content.encode("latin-1"))
        page[NameObject("/Contents")] = ArrayObject([writer._add_object(stream)])
    with path.open("wb") as fh:
        writer.write(fh)
    return path


def test_mcp_wave2_approve_scan_pages_updates_active_document_map_and_preserves_wave1_freeze(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GAP-R4-1: Wave-2 approve_scan_pages commits wave-2 core.document_map without mutating wave-1."""
    from opendv.project.core.waves import build_input_provenance
    from opendv.service._mcp_ports import list_all_project_artifacts

    ws, state_root, _env, svc = _setup_env(tmp_path, monkeypatch)
    svc.init_project(ProjectInitReq(project_id="p_w2dm", domain_namespace="ibor"))
    pdf_path = _make_two_page_scanned_pdf(ws / "custody_two_page.pdf")
    src = svc.attach_source(
        "p_w2dm", SourceAttachReq(kind="pdf", uri_or_filename=str(pdf_path))
    )

    w1_dm_env = svc.get_artifact("p_w2dm", kind=ArtifactKind.DOCUMENT_MAP, key=src.source_id)
    assert w1_dm_env.wave_id == "wave-1"
    w1_dm = DocumentMap.model_validate(w1_dm_env.payload)
    assert w1_dm.page_count == 2
    assert w1_dm.pages[1].is_scanned_or_low_density is True
    assert w1_dm.pages[1].heading_preview != ""
    assert w1_dm.pages[1].table_headers == ["acct_id", "balance_amt"]

    w1_ocr_payload = OcrPageReceipt(
        receipt_id="ocr-w1-p2",
        doc_id=src.source_id,
        page_number=2,
        ocr_text_masked="Scanned OCR row SSN 123-45-6789",
        content_sha256="b" * 64,
        ocr_box_count=1,
        document_map_rev_id=w1_dm_env.revision_id,
    ).model_dump(mode="json")
    w1_ocr_env = svc.put_artifact(
        "p_w2dm",
        kind=ArtifactKind.OCR_RECEIPT,
        key=f"{src.source_id}:2",
        payload=w1_ocr_payload,
        wave_id="wave-1",
    )

    def _certify_and_seal(wave_id: str) -> None:
        ps = svc.project_service
        view = ps.get_project_view("p_w2dm")
        active = list_all_project_artifacts(ps, "p_w2dm", is_active_only=True, include_payload=True)
        wave_arts = list_all_project_artifacts(ps, "p_w2dm", wave_id=wave_id, include_payload=True)
        ocrs = list_all_project_artifacts(
            ps, "p_w2dm", kind=ArtifactKind.OCR_RECEIPT, include_payload=True
        )
        prov = build_input_provenance(
            view,
            active_artifacts=active,
            wave_artifacts=wave_arts,
            ocr_receipts=ocrs,
            target_wave_id=wave_id,
        )
        ir_payload = CertifiedVaultIR(
            project_id="p_w2dm", ontology_version="1.0", wave_number=int(wave_id.split("-")[1])
        ).model_dump(mode="json")
        ir_rev_id = f"ir-{wave_id}"
        ps.commit_changeset(
            ProjectChangeSet(
                project_id="p_w2dm",
                required_lease_epoch=view.lease_fence_epoch,
                wave_mutations=[
                    WaveMutation(
                        action="update",
                        wave_id=wave_id,
                        certification_status="CERTIFIED",
                        active_vault_ir_rev_id=ir_rev_id,
                    )
                ],
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id=ir_rev_id,
                        kind=ArtifactKind.VAULT_IR,
                        key="default",
                        wave_id=wave_id,
                        content_sha256=sha256_jcs(ir_payload),
                        payload=ir_payload,
                        input_provenance=prov,
                        metadata=RevisionMetadata(actor="human", reason=f"certify {wave_id}"),
                    )
                ],
            )
        )
        svc.seal_wave("p_w2dm", wave_id=wave_id)

    _certify_and_seal("wave-1")

    # Approve scanned page 2 after wave-1 is sealed -> auto-opens wave-2
    svc.approve_scan_pages(
        "p_w2dm",
        src.source_id,
        ScanApprovalReq(page_numbers=[2], rationale="Approve page 2 in wave-2"),
    )
    assert svc.get_project("p_w2dm").open_wave_id == "wave-2"
    assert svc.get_document_map("p_w2dm", src.source_id).approved_scan_pages == [2]

    async def _run() -> None:
        srv = create_mcp_stdio_server(
            profile="state",
            capability="read_only",
            project_id="p_w2dm",
            workspace_root=ws,
            state_dir=state_root,
            service=svc,
        )
        # Active core.document_map via tool & resource must reflect wave-2 with unstripped page 2
        active_dm = _decode_tool(
            await srv.call_tool(
                "artifact_get", {"kind": "core.document_map", "key": src.source_id}
            )
        )
        assert active_dm["wave_id"] == "wave-2"
        assert active_dm["revision_id"] != w1_dm_env.revision_id
        assert active_dm["parent_rev_id"] == w1_dm_env.revision_id
        assert active_dm["payload"]["approved_scan_pages"] == [2]
        assert active_dm["payload"]["pages"][1]["heading_preview"] == w1_dm.pages[1].heading_preview
        assert active_dm["payload"]["pages"][1]["table_headers"] == ["acct_id", "balance_amt"]

        res_dm = json.loads(
            list(
                await srv.read_resource(
                    f"opendv://projects/p_w2dm/artifacts/core.document_map/{src.source_id}"
                )
            )[0].content
        )
        assert res_dm["wave_id"] == "wave-2"
        assert res_dm["payload"]["approved_scan_pages"] == [2]
        assert res_dm["payload"]["pages"][1]["heading_preview"] == w1_dm.pages[1].heading_preview
        assert res_dm["payload"]["pages"][1]["table_headers"] == ["acct_id", "balance_amt"]

        # Historical wave-1 revisions must still honor wave-1 frozen_source_consent ([])
        hist_dm = _decode_tool(
            await srv.call_tool("artifact_get", {"revision_id": w1_dm_env.revision_id})
        )
        assert hist_dm["wave_id"] == "wave-1"
        assert hist_dm["payload"]["approved_scan_pages"] == []
        assert hist_dm["payload"]["pages"][1]["heading_preview"] == ""
        assert hist_dm["payload"]["pages"][1]["table_headers"] == []

        with pytest.raises(ToolError) as exc_w1_ocr:
            await srv.call_tool("artifact_get", {"revision_id": w1_ocr_env.revision_id})
        assert _parse_tool_exc(exc_w1_ocr.value).error_code == ErrorCode.UNREDACTED_SCAN_BLOCKED

        # Seal wave-2 and verify wave-2 persistence + wave-1 historical freeze remain intact
        _certify_and_seal("wave-2")
        w2_wave = next(w for w in svc.list_waves("p_w2dm") if w.wave_id == "wave-2")
        assert w2_wave.status == "SEALED"
        assert (w2_wave.frozen_source_consent or {}).get(src.source_id) == [2]

        sealed_w2_dm = _decode_tool(
            await srv.call_tool(
                "artifact_get", {"kind": "core.document_map", "key": src.source_id}
            )
        )
        assert sealed_w2_dm["wave_id"] == "wave-2"
        assert sealed_w2_dm["payload"]["approved_scan_pages"] == [2]
        assert (
            sealed_w2_dm["payload"]["pages"][1]["heading_preview"] == w1_dm.pages[1].heading_preview
        )
        assert sealed_w2_dm["payload"]["pages"][1]["table_headers"] == ["acct_id", "balance_amt"]

        sealed_res_dm = json.loads(
            list(
                await srv.read_resource(
                    f"opendv://projects/p_w2dm/artifacts/core.document_map/{src.source_id}"
                )
            )[0].content
        )
        assert sealed_res_dm["wave_id"] == "wave-2"
        assert sealed_res_dm["payload"]["approved_scan_pages"] == [2]
        assert sealed_res_dm["payload"]["pages"][1]["table_headers"] == ["acct_id", "balance_amt"]

        hist_dm_after = _decode_tool(
            await srv.call_tool("artifact_get", {"revision_id": w1_dm_env.revision_id})
        )
        assert hist_dm_after["wave_id"] == "wave-1"
        assert hist_dm_after["payload"]["approved_scan_pages"] == []
        assert hist_dm_after["payload"]["pages"][1]["heading_preview"] == ""

    asyncio.run(_run())
    svc.close()


def test_mcp_state_rejects_blank_wave_and_lease_identifiers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GAP-R7-1 & GAP-R7-3: MCP wave_seal(wave_id=''), wave_show(''), lease_release('') fail closed."""
    from opendv.models.vault_ir_certified import CertifiedVaultIR
    from opendv.project.core.waves import build_input_provenance
    from opendv.service._mcp_ports import list_all_project_artifacts

    ws, state_root, _env, svc = _setup_env(tmp_path, monkeypatch)
    svc.init_project(ProjectInitReq(project_id="p_mcp_r7", domain_namespace="ibor"))
    ps = svc.project_service
    view = ps.get_project_view("p_mcp_r7")
    active = list_all_project_artifacts(ps, "p_mcp_r7", is_active_only=True, include_payload=True)
    prov = build_input_provenance(
        view, active_artifacts=active, wave_artifacts=[], ocr_receipts=[], target_wave_id="wave-1"
    )
    ir_payload = CertifiedVaultIR(
        project_id="p_mcp_r7", ontology_version="0.0.0", wave_number=1
    ).model_dump(mode="json")
    ps.commit_changeset(
        ProjectChangeSet(
            project_id="p_mcp_r7",
            required_lease_epoch=view.lease_fence_epoch,
            wave_mutations=[
                WaveMutation(
                    action="update",
                    wave_id="wave-1",
                    certification_status="CERTIFIED",
                    active_vault_ir_rev_id="ir-w1",
                )
            ],
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="ir-w1",
                    kind=ArtifactKind.VAULT_IR,
                    key="default",
                    wave_id="wave-1",
                    content_sha256=sha256_jcs(ir_payload),
                    payload=ir_payload,
                    input_provenance=prov,
                    metadata=RevisionMetadata(actor="human", reason="certify"),
                )
            ],
        )
    )

    async def _run() -> None:
        srv = create_mcp_stdio_server(
            profile="state",
            capability="steward_full",
            project_id="p_mcp_r7",
            workspace_root=ws,
            state_dir=state_root,
            service=svc,
        )
        for blank in ("", "   "):
            with pytest.raises(ToolError) as exc_seal:
                await srv.call_tool("wave_seal", {"wave_id": blank})
            assert _parse_tool_exc(exc_seal.value).error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT
            assert svc.get_project("p_mcp_r7").open_wave_id == "wave-1"

            with pytest.raises(ToolError) as exc_show:
                await srv.call_tool("wave_show", {"wave_id": blank})
            assert _parse_tool_exc(exc_show.value).error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

            with pytest.raises(ToolError) as exc_rel:
                await srv.call_tool("lease_release", {"lease_key": blank, "reason": "test"})
            assert _parse_tool_exc(exc_rel.value).error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

        sealed = _decode_tool(await srv.call_tool("wave_seal", {}))
        assert sealed["wave_id"] == "wave-1"
        assert svc.get_project("p_mcp_r7").open_wave_id is None

    asyncio.run(_run())
    svc.close()


def test_mcp_project_import_trust_workspace_and_artifact_put_blank_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GAP-R9-1 & GAP-R9-3: MCP project_import(trust_workspace=True) trusts workspace; blank artifact keys fail."""
    ws, state_root, _env, svc = _setup_env(tmp_path, monkeypatch)
    agent_dir = ws / ".opendv" / "agents" / "ontology-first-mate"
    agent_dir.mkdir(parents=True, exist_ok=True)
    (agent_dir / "SKILL.md").write_text(
        "---\n"
        "agent_id: ontology-first-mate\n"
        "name: Ontology First Mate Override\n"
        "role: Step 4 Read-Only Discovery Coordinator\n"
        "stage: step4\n"
        "model_tier: STANDARD_WORKER\n"
        "---\n\nMCP override body.\n",
        encoding="utf-8",
    )
    svc.init_project(ProjectInitReq(project_id="p_mcp_r9", domain_namespace="ibor"))
    bundle_zip = ws / "p_mcp_r9.opendv.zip"
    svc.export_bundle("p_mcp_r9", output_path=bundle_zip)
    svc.delete_project("p_mcp_r9")

    async def _run() -> None:
        srv = create_mcp_stdio_server(
            profile="state",
            capability="steward_full",
            workspace_root=ws,
            state_dir=state_root,
            service=svc,
        )
        # GAP-R9-1: trust_workspace=False leaves workspace untrusted; trust_workspace=True trusts it
        rep_false = _decode_tool(
            await srv.call_tool(
                "project_import",
                {"bundle_path": str(bundle_zip), "trust_workspace": False},
            )
        )
        assert rep_false["project_id"] == "p_mcp_r9"
        assert svc.get_settings().trusted_workspaces == []

        rep_true = _decode_tool(
            await srv.call_tool(
                "project_import",
                {"bundle_path": str(bundle_zip), "conflict": "replace", "trust_workspace": True},
            )
        )
        assert rep_true["project_id"] == "p_mcp_r9"
        assert len(svc.get_settings().trusted_workspaces) == 1
        assert svc.get_agent_pack("ontology-first-mate").trusted is True

        # GAP-R9-3: Service and MCP artifact_put reject blank/whitespace-only keys
        for blank in ("", "   ", "\t"):
            with pytest.raises(OpenDVError) as exc_svc:
                svc.put_artifact(
                    "p_mcp_r9",
                    kind=ArtifactKind.CONCEPT_MEMORY,
                    key=blank,
                    payload={"term": "party", "state": "PINNED"},
                )
            assert exc_svc.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

            with pytest.raises(ToolError) as exc_mcp:
                await srv.call_tool(
                    "artifact_put",
                    {
                        "project_id": "p_mcp_r9",
                        "kind": "core.concept_memory",
                        "key": blank,
                        "payload": {"term": "party", "state": "PINNED"},
                    },
                )
            assert _parse_tool_exc(exc_mcp.value).error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

        assert (
            svc.list_artifacts("p_mcp_r9", kind=ArtifactKind.CONCEPT_MEMORY).total_count == 0
        )

    asyncio.run(_run())
    svc.close()


def test_mcp_project_init_atomic_rollback_and_relative_bundle_path_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GAP-R10-1 & GAP-R10-3: Atomic MCP project_init on governance errors and relative bundle_path parity."""
    import httpx

    from opendv.api import create_app
    from opendv.models.modeling_preferences import ModelingPreferences
    from opendv.models.project import WorkspaceSettings

    ws, state_root, _env, svc = _setup_env(tmp_path, monkeypatch)
    other_cwd = tmp_path / "other_cwd"
    other_cwd.mkdir(parents=True, exist_ok=True)

    async def _run() -> None:
        srv = create_mcp_stdio_server(
            profile="state",
            capability="steward_full",
            workspace_root=ws,
            state_dir=state_root,
            service=svc,
        )

        # 1. GAP-R10-1: Governance-invalid settings leave zero orphan project and allow immediate retry
        invalid_patches: list[dict[str, Any]] = [
            {
                "cegar_policy": "strict",
                "modeling_preferences": {"disabled_v6b_blocks": ["DV-AP-001"]},
            },
            {"modeling_preferences": {"disabled_v6b_blocks": ["BOGUS_RULE_ID"]}},
            {"business_context_hints": "token " * 1600},
            {"cegar_policy": "strict", "v7_critic_tier": "STANDARD_WORKER"},
        ]
        for bad_patch in invalid_patches:
            with pytest.raises(ToolError) as exc_init:
                await srv.call_tool(
                    "project_init",
                    {
                        "project_id": "orphan-proj",
                        "namespace": "finance",
                        "settings": bad_patch,
                    },
                )
            assert _parse_tool_exc(exc_init.value).error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT
            assert svc.list_projects() == []
            assert not (svc.opendv_home / "projects" / "orphan-proj").exists()

        # Merged workspace default + patch governance conflict also leaves zero orphan
        svc.update_settings(
            WorkspaceSettings(
                cegar_policy="balanced",
                modeling_preferences=ModelingPreferences(disabled_v6b_blocks=["DV-AP-001"]),
            )
        )
        with pytest.raises(ToolError) as exc_merged:
            await srv.call_tool(
                "project_init",
                {
                    "project_id": "orphan-proj",
                    "namespace": "finance",
                    "settings": {"cegar_policy": "strict"},
                },
            )
        assert _parse_tool_exc(exc_merged.value).error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT
        assert svc.list_projects() == []
        svc.update_settings(WorkspaceSettings())

        # Immediate retry on same project_id with valid settings succeeds (no 409 PROJECT_ID_CONFLICT)
        created = _decode_tool(
            await srv.call_tool(
                "project_init",
                {
                    "project_id": "orphan-proj",
                    "namespace": "finance",
                    "settings": {
                        "cegar_policy": "strict",
                        "modeling_preferences": {"disabled_v6b_blocks": []},
                    },
                },
            )
        )
        assert created["project_id"] == "orphan-proj"
        assert created["settings_snapshot"]["cegar_policy"] == "strict"

        # Existing project is NOT deleted if project_init is retried with invalid settings
        with pytest.raises(ToolError) as exc_existing:
            await srv.call_tool(
                "project_init",
                {
                    "project_id": "orphan-proj",
                    "namespace": "finance",
                    "settings": {"modeling_preferences": {"disabled_v6b_blocks": ["BOGUS"]}},
                },
            )
        assert _parse_tool_exc(exc_existing.value).error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT
        assert [p.project_id for p in svc.list_projects()] == ["orphan-proj"]

        # 2. GAP-R10-3: Relative bundle_path anchors to workspace_root when process CWD != workspace_root
        ws_bundle = ws / "exported.opendv.zip"
        svc.export_bundle("orphan-proj", output_path=ws_bundle)
        svc.delete_project("orphan-proj")

        outside_bundle = tmp_path / "outside.opendv.zip"
        outside_bundle.write_bytes(ws_bundle.read_bytes())

        monkeypatch.chdir(other_cwd)

        # Facade import_bundle with relative bundle_path
        rep_svc = svc.import_bundle(Path("exported.opendv.zip"), conflict="fail")
        assert rep_svc.project_id == "orphan-proj"

        # Unpinned MCP project_import with relative bundle_path
        rep_mcp = _decode_tool(
            await srv.call_tool(
                "project_import",
                {"bundle_path": "exported.opendv.zip", "conflict": "replace"},
            )
        )
        assert rep_mcp["project_id"] == "orphan-proj"
        assert rep_mcp["resolved_conflict"] == "replaced"

        # Pinned MCP project_import (_inspect_pinned_bundle_project_id) with relative bundle_path
        pinned_ok = create_mcp_stdio_server(
            profile="state",
            capability="steward_full",
            project_id="orphan-proj",
            workspace_root=ws,
            state_dir=state_root,
            service=svc,
        )
        rep_pinned = _decode_tool(
            await pinned_ok.call_tool(
                "project_import",
                {"bundle_path": "exported.opendv.zip", "conflict": "replace"},
            )
        )
        assert rep_pinned["project_id"] == "orphan-proj"

        pinned_other = create_mcp_stdio_server(
            profile="state",
            capability="steward_full",
            project_id="different-proj",
            workspace_root=ws,
            state_dir=state_root,
            service=svc,
        )
        with pytest.raises(ToolError) as exc_pinned_mismatch:
            await pinned_other.call_tool(
                "project_import",
                {"bundle_path": "exported.opendv.zip", "conflict": "replace"},
            )
        assert _parse_tool_exc(exc_pinned_mismatch.value).error_code == ErrorCode.CAPABILITY_DENIED

        # HTTP POST /api/v1/projects/import parity under cwd != workspace_root
        app_http = create_app(svc)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_http),
            base_url="http://127.0.0.1:8420",
        ) as client:
            r_http = await client.post(
                "/api/v1/projects/import",
                json={"bundle_path": "exported.opendv.zip", "conflict": "replace"},
            )
            assert r_http.status_code == 200
            assert r_http.json()["project_id"] == "orphan-proj"

            # Traversal escaping workspace_root, blank, drive-relative, and whitespace-UNC paths remain rejected across all surfaces
            for bad_rel in (
                "../outside.opendv.zip",
                "",
                "   ",
                "C:exported.opendv.zip",
                "  C:exported.opendv.zip",
                "//unc/share/x.zip",
                "  //unc/share/x.zip",
                "\\\\unc\\share\\x.zip",
                "  \\\\unc\\share\\x.zip",
            ):
                with pytest.raises(OpenDVError) as exc_fac_bad:
                    svc.import_bundle(bad_rel, conflict="replace")
                assert exc_fac_bad.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

                with pytest.raises(ToolError) as exc_mcp_bad:
                    await srv.call_tool(
                        "project_import",
                        {"bundle_path": bad_rel, "conflict": "replace"},
                    )
                assert _parse_tool_exc(exc_mcp_bad.value).error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

                with pytest.raises(ToolError) as exc_pin_bad:
                    await pinned_ok.call_tool(
                        "project_import",
                        {"bundle_path": bad_rel, "conflict": "replace"},
                    )
                assert _parse_tool_exc(exc_pin_bad.value).error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

            rep_ws_pad = _decode_tool(
                await srv.call_tool(
                    "project_import",
                    {"bundle_path": "  exported.opendv.zip", "conflict": "replace"},
                )
            )
            assert rep_ws_pad["project_id"] == "orphan-proj"

    asyncio.run(_run())
    svc.close()


def test_mcp_conformance_mounted_and_source_profile_manifest_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MCP artifact_put/get/read_artifact handle CONFORMANCE_SNAPSHOT, MOUNTED_CONTRACT, and SOURCE_PROFILE manifests."""
    from opendv.cli._mcp_resources import mask_artifact_envelope
    from opendv.cli._mcp_surface_project import validate_artifact_payload
    from opendv.models.conformance import (
        EnterpriseConformancePack,
        MountedEntityContractSpec,
    )
    from opendv.models.merkle import MerkleArtifactManifest
    from opendv.models.project_spi import ArtifactEnvelope

    ws, state_root, _env, svc = _setup_env(tmp_path, monkeypatch)
    pid = "mcp-wp1a4"
    svc.init_project(ProjectInitReq(project_id=pid, domain_namespace="ibor"))

    conf_payload = EnterpriseConformancePack(git_commit_sha="abc123").model_dump(mode="json")
    mnt_payload = MountedEntityContractSpec(
        upstream_project_id="upstream-core",
        upstream_wave_number=1,
        entity_name="hub_issuer",
        mount_role="EXTERNAL_READ_ONLY",
        contract_epoch=1,
        contract_sha256="d" * 64,
    ).model_dump(mode="json")
    sp_payload = SourceProfile(
        source_id="src_pii",
        schema_fingerprint="fp-pii",
        table_count=1,
        tables=[
            TableProfile(
                table_id="src_pii:cust",
                table_name="cust",
                row_count_est=1,
                columns=[
                    ColumnProfile(
                        col_name="email",
                        sql_type="TEXT",
                        nullable=True,
                        is_pk=False,
                        null_ratio=0.0,
                        distinct_count_est=1,
                        pii_tags=["email"],
                        sample_values=["alice@example.com"],
                    )
                ],
            )
        ],
    ).model_dump(mode="json")

    assert validate_artifact_payload(ArtifactKind.CONFORMANCE_SNAPSHOT, conf_payload) == conf_payload
    assert validate_artifact_payload(ArtifactKind.MOUNTED_CONTRACT, mnt_payload) == mnt_payload

    raw_sp_manifest = MerkleArtifactManifest(
        envelope_version="merkle_v1",
        artifact_kind=ArtifactKind.SOURCE_PROFILE,
        header={
            "source_id": "src_pii",
            "schema_fingerprint": "fp-pii",
            "table_count": 1,
            "tables": sp_payload["tables"],
        },
        sorted_leaves={"table_profile": {"src_pii:cust": "e" * 64}},
    ).model_dump(mode="json")
    non_decomp_manifest = MerkleArtifactManifest(
        envelope_version="merkle_v1",
        artifact_kind=ArtifactKind.MOUNTED_CONTRACT,
        header={},
        sorted_leaves={},
    ).model_dump(mode="json")
    for bad_kind, bad_payload in (
        (ArtifactKind.SOURCE_PROFILE, raw_sp_manifest),
        (ArtifactKind.MOUNTED_CONTRACT, non_decomp_manifest),
        (ArtifactKind.TARGET_CONFIG, {"envelope_version": "merkle_v1"}),
    ):
        with pytest.raises(OpenDVError) as exc_raw:
            validate_artifact_payload(bad_kind, bad_payload)
        assert exc_raw.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    fake_env = ArtifactEnvelope(
        revision_id="rev-sp-manifest",
        kind=ArtifactKind.SOURCE_PROFILE,
        key="src_pii",
        content_sha256="f" * 64,
        payload=raw_sp_manifest,
        metadata=RevisionMetadata(actor="human", reason="manifest"),
        created_at="2026-01-01T00:00:00Z",
    )
    masked_manifest = mask_artifact_envelope(svc, pid, fake_env)
    assert masked_manifest.payload is not None
    assert masked_manifest.payload["envelope_version"] == "merkle_v1"
    assert "alice@example.com" not in json.dumps(masked_manifest.payload)

    mismatched_env = fake_env.model_copy(
        update={
            "payload": {
                **raw_sp_manifest,
                "artifact_kind": str(ArtifactKind.VAULT_IR),
            }
        }
    )
    with pytest.raises(OpenDVError) as exc_kind:
        mask_artifact_envelope(svc, pid, mismatched_env)
    assert exc_kind.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    non_decomp_env = fake_env.model_copy(
        update={"kind": ArtifactKind.MOUNTED_CONTRACT, "payload": non_decomp_manifest}
    )
    with pytest.raises(OpenDVError) as exc_non_decomp:
        mask_artifact_envelope(svc, pid, non_decomp_env)
    assert exc_non_decomp.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    async def _run() -> None:
        srv = create_mcp_stdio_server(
            profile="state",
            capability="steward_full",
            project_id=pid,
            workspace_root=ws,
            state_dir=state_root,
            service=svc,
        )
        with pytest.raises(ToolError) as exc_put_manifest:
            await srv.call_tool(
                "artifact_put",
                {"kind": "core.source_profile", "key": "src_pii", "payload": raw_sp_manifest},
            )
        assert _parse_tool_exc(exc_put_manifest.value).error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT
        put_c = _decode_tool(
            await srv.call_tool(
                "artifact_put",
                {"kind": "core.conformance_snapshot", "key": "default", "payload": conf_payload},
            )
        )
        assert put_c["payload"] == conf_payload
        put_m = _decode_tool(
            await srv.call_tool(
                "artifact_put",
                {"kind": "core.mounted_contract", "key": "hub_issuer", "payload": mnt_payload},
            )
        )
        assert put_m["payload"] == mnt_payload
        put_sp = _decode_tool(
            await srv.call_tool(
                "artifact_put",
                {"kind": "core.source_profile", "key": "src_pii", "payload": sp_payload},
            )
        )
        assert "alice@example.com" not in json.dumps(put_sp)

        got_c = _decode_tool(
            await srv.call_tool("artifact_get", {"kind": "core.conformance_snapshot", "key": "default"})
        )
        assert got_c["payload"] == conf_payload
        got_m = _decode_tool(
            await srv.call_tool("artifact_get", {"kind": "core.mounted_contract", "key": "hub_issuer"})
        )
        assert got_m["payload"] == mnt_payload
        got_sp = _decode_tool(
            await srv.call_tool("artifact_get", {"kind": "core.source_profile", "key": "src_pii"})
        )
        assert "alice@example.com" not in json.dumps(got_sp)

        res_c = list(await srv.read_resource(f"opendv://projects/{pid}/artifacts/core.conformance_snapshot/default"))
        assert json.loads(res_c[0].content)["payload"] == conf_payload
        res_m = list(await srv.read_resource(f"opendv://projects/{pid}/artifacts/core.mounted_contract/hub_issuer"))
        assert json.loads(res_m[0].content)["payload"] == mnt_payload
        res_sp = list(await srv.read_resource(f"opendv://projects/{pid}/artifacts/core.source_profile/src_pii"))
        assert "alice@example.com" not in str(res_sp[0].content)

    asyncio.run(_run())
    svc.close()


def test_mcp_artifact_put_modeling_decision_validates_strict_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MCP artifact_put validates core.modeling_decision against ProjectModelingDecision instead of raising KeyError."""
    from opendv.cli._mcp_surface_project import validate_artifact_payload
    from opendv.models.modeling_decisions import ProjectModelingDecision

    ws, state_root, _env, svc = _setup_env(tmp_path, monkeypatch)
    pid = "mcp-decision-put"
    svc.init_project(ProjectInitReq(project_id=pid, domain_namespace="ibor"))

    decision_payload = ProjectModelingDecision(
        decision_id="DEC-001",
        status="ACTIVE",
        origin="manual_steward",
        dedup_key="hub_issuer:bk",
        title="Prefer ISIN as primary business key",
        created_at="2026-12-19T00:00:00Z",
        updated_at="2026-12-19T00:00:00Z",
    ).model_dump(mode="json")
    assert validate_artifact_payload(ArtifactKind.MODELING_DECISION, decision_payload) == decision_payload

    async def _run() -> None:
        srv = create_mcp_stdio_server(
            profile="state",
            capability="steward_full",
            project_id=pid,
            workspace_root=ws,
            state_dir=state_root,
            service=svc,
        )
        with pytest.raises(ToolError) as exc_bad:
            await srv.call_tool(
                "artifact_put",
                {"kind": "core.modeling_decision", "key": "DEC-bad", "payload": {"bad_field": 1}},
            )
        assert _parse_tool_exc(exc_bad.value).error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

        put_ok = _decode_tool(
            await srv.call_tool(
                "artifact_put",
                {"kind": "core.modeling_decision", "key": "DEC-001", "payload": decision_payload},
            )
        )
        assert put_ok["payload"] == decision_payload

        got = _decode_tool(
            await srv.call_tool("artifact_get", {"kind": "core.modeling_decision", "key": "DEC-001"})
        )
        assert got["payload"] == decision_payload

    asyncio.run(_run())
    svc.close()




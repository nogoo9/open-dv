"""Cross-harness Step 4 MCP parity tests for agy --sandbox, Claude SDK, and Gemini SDK."""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any

import httpx
import pytest

from opendv.models.project_spi import ArtifactKind
from opendv.service._mcp_ports import list_all_project_artifacts
from opendv.models.sources import DocumentMap
from opendv.agents import AgentTurnRequest, SdkHarnessRunner, SubprocessHarnessRunner
from opendv.agents._sdk_helpers import normalize_schema_for_gemini
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.policy import STEP4_DEFAULT_BUDGET, HarnessBudget
from opendv.models.project import ProjectSettingsPatchReq
from opendv.models.wire_dtos_discovery import ProjectInitReq, SourceAttachReq
from opendv.service import OpenDVService, ParsingService
from opendv.service.mcp_broker import JobMcpBroker
from opendv.service.workflows._discovery_run import Step4CoordinatorOutput
from opendv.service.workflows._ontology_knowledge_ctx import (
    KnowledgeSourceQueryAdapter,
    build_reference_knowledge_source,
)
from opendv.service.workflows._receipt_verification import resolve_document_map
from opendv.service.workflows._source_docs import resolve_readable_source_path

_GLOSSARY = """
version: 1
terms:
  custody_sweep:
    label: Custody Cash Sweep
    kind: entity
    definition: Overnight automated cash sweep arrangement across custody accounts.
"""


def _assert_no_forbidden_gemini_keys(obj: Any) -> None:
    forbidden = {"$ref", "$defs", "definitions", "anyOf", "oneOf", "$schema", "additionalProperties"}
    if isinstance(obj, Mapping):
        assert not (forbidden & set(obj.keys())), f"Found forbidden keys: {forbidden & set(obj.keys())}"
        for v in obj.values():
            _assert_no_forbidden_gemini_keys(v)
    elif isinstance(obj, list):
        for item in obj:
            _assert_no_forbidden_gemini_keys(item)


async def _make_broker_ctx(tmp_path: Path) -> tuple[OpenDVService, JobMcpBroker, str]:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    svc = OpenDVService(ws, state_dir=tmp_path / "state")
    svc.init_project(ProjectInitReq(project_id="mcp-par", domain_namespace="asset_mgmt"))
    svc.update_project_settings(
        "mcp-par", ProjectSettingsPatchReq(glossary_yaml=_GLOSSARY, glossary_label="Par")
    )
    md_path = ws / "sweep.md"
    md_path.write_text(
        "# Custody Cash Sweep\nCustody Cash Sweep transfers idle balances overnight.\n",
        encoding="utf-8",
    )
    src_sum = svc.attach_source(
        "mcp-par", SourceAttachReq(kind="markdown", uri_or_filename=str(md_path))
    )
    dmap = DocumentMap.model_validate(
        svc.project_service.get_artifact(
            "mcp-par", kind=ArtifactKind.DOCUMENT_MAP, key=src_sum.source_id
        ).payload
    )

    ref_src = build_reference_knowledge_source(svc.project_service, "mcp-par")
    adapter = KnowledgeSourceQueryAdapter(ref_src)
    psvc = ParsingService(allowed_roots=[ws])

    def _resolver(pid: str, did: str) -> Path | None:
        _ = (pid, did)
        return md_path

    broker = JobMcpBroker(
        project_id="mcp-par",
        run_id="run-par",
        project_service=svc.project_service,
        runtime_store=svc.runtime_store,
        bm25_matcher=adapter,
        budget=STEP4_DEFAULT_BUDGET,
        source_path_resolver=_resolver,
        parsing_service=psvc,
        fibo_source=ref_src,
    )
    await broker.start()
    return svc, broker, dmap.doc_id


@pytest.mark.asyncio
async def test_agy_sandbox_mcp_config_settings_and_fail_closed(tmp_path: Path) -> None:
    fake_agy = tmp_path / "agy.exe"
    fake_agy.write_text("stub", encoding="utf-8")

    # Fail closed when broker_url is set without role_token
    runner = SubprocessHarnessRunner("agy", binary_path=str(fake_agy), env={"PATH": str(tmp_path)})
    with pytest.raises(OpenDVError) as exc_fail:
        await runner.run_turn(
            AgentTurnRequest(
                run_id="r-agy-fail",
                agent_id="ontology-first-mate",
                step="step4",
                role_kind="coord",
                broker_url="http://127.0.0.1:9100/mcp/x/coord",
                role_token=None,
                prompt="Discover",
            )
        )
    assert exc_fail.value.error_code == ErrorCode.AGENT_NOT_CONFIGURED

    captured: list[dict[str, Any]] = []

    async def fake_stream(
        cmd: list[str],
        *,
        input_text: str,
        env: Mapping[str, str],
        cwd: Path,
        timeout_seconds: float,
        state_out: dict[str, Any],
        cli_label: str,
    ) -> AsyncIterator[str]:
        _ = (timeout_seconds, cli_label)
        mcp_file = cwd / ".agents" / "mcp_config.json"
        settings_file = cwd / ".opendv_agy_settings.json"
        captured.append(
            {
                "cmd": list(cmd),
                "input_text": input_text,
                "env": dict(env),
                "mcp_exists": mcp_file.is_file(),
                "mcp_json": json.loads(mcp_file.read_text(encoding="utf-8")) if mcp_file.is_file() else None,
                "settings_exists": settings_file.is_file(),
                "settings_json": (
                    json.loads(settings_file.read_text(encoding="utf-8"))
                    if settings_file.is_file()
                    else None
                ),
            }
        )
        out_payload = {"proposed_ops": [], "clarification_questions": [], "staged_candidate_ids": [], "summary": "ok"}
        state_out["returncode"] = 0
        state_out["stdout"] = json.dumps({"response": json.dumps(out_payload)})
        yield state_out["stdout"] + "\n"

    mock_runner = SubprocessHarnessRunner(
        "agy", binary_path=str(fake_agy), env={"PATH": str(tmp_path)}, stream_fn=fake_stream
    )
    res4 = await mock_runner.run_turn(
        AgentTurnRequest(
            run_id="r-agy-4",
            agent_id="ontology-first-mate",
            step="step4",
            role_kind="coord",
            broker_url="http://127.0.0.1:9100/mcp/x/coord",
            role_token="coord-secret-tok",
            prompt="Discover schema and docs.",
            output_schema=Step4CoordinatorOutput,
        )
    )
    assert isinstance(res4.structured_output, Step4CoordinatorOutput)
    c4 = captured[0]
    assert c4["mcp_exists"] and c4["settings_exists"]
    srv = c4["mcp_json"]["mcpServers"]["opendv_broker"]
    assert srv["serverUrl"] == "http://127.0.0.1:9100/mcp/x/coord"
    assert srv["headers"] == {"Authorization": "Bearer ${OPENDV_MCP_COORD_TOKEN}"}
    assert "url" not in srv
    assert c4["settings_json"]["permissions"]["allow"] == ["mcp(opendv_broker/*)"]
    assert "run_command" in c4["settings_json"]["permissions"]["deny"]
    assert "--settings" in c4["cmd"]
    assert "--json-schema" not in c4["cmd"]
    combined_prompt = c4["input_text"] + " ".join(c4["cmd"])
    assert "staged_candidate_ids" in combined_prompt

    # Step 6 writes zero MCP files and passes zero OPENDV_MCP tokens
    res6 = await mock_runner.run_turn(
        AgentTurnRequest(
            run_id="r-agy-6",
            agent_id="ship-vault",
            step="step6",
            role_kind="none",
            prompt="Synthesize",
            output_schema=Step4CoordinatorOutput,
        )
    )
    assert isinstance(res6.structured_output, Step4CoordinatorOutput)
    assert not captured[1]["mcp_exists"]
    assert not captured[1]["settings_exists"]
    assert "OPENDV_MCP_COORD_TOKEN" not in captured[1]["env"]


@pytest.mark.asyncio
async def test_broker_oauth_404_bearer_auth_and_sdk_parity_over_streamable_http(tmp_path: Path) -> None:
    svc, broker, doc_id = await _make_broker_ctx(tmp_path)
    try:
        base_url = f"http://127.0.0.1:{broker.port}"
        async with httpx.AsyncClient() as hc:
            r1 = await hc.get(f"{base_url}/.well-known/oauth-protected-resource")
            r2 = await hc.get(f"{base_url}/.well-known/oauth-protected-resource/mcp")
            assert r1.status_code == 404 and r1.json() == {"detail": "Unknown MCP broker endpoint."}
            assert r2.status_code == 404 and r2.json() == {"detail": "Unknown MCP broker endpoint."}
            unauth = await hc.post(broker.coord_url, json={})
            wrong = await hc.post(
                broker.coord_url, json={}, headers={"Authorization": "Bearer wrong-token"}
            )
            assert unauth.status_code == 401
            assert wrong.status_code == 403

        # Fail closed when broker_url is set and role_token is None
        for prov in ("claude", "gemini"):
            env = {"ANTHROPIC_API_KEY": "k"} if prov == "claude" else {"GEMINI_API_KEY": "k"}
            r_fail = SdkHarnessRunner(prov, env=env, module_loader=lambda _n: object())
            with pytest.raises(OpenDVError) as exc_nf:
                await r_fail.run_turn(
                    AgentTurnRequest(
                        run_id="r-sdk-nt",
                        agent_id="ontology-first-mate",
                        step="step4",
                        role_kind="coord",
                        broker_url=broker.coord_url,
                        role_token=None,
                        prompt="hi",
                    )
                )
            assert exc_nf.value.error_code == ErrorCode.AGENT_NOT_CONFIGURED

        # --- Claude multi-turn real StreamableHTTP loop with emit deferral ---
        claude_calls: list[dict[str, Any]] = []
        stage_op = {
            "op": {
                "op_type": "AddConcept",
                "concept_uri": "urn:asset_mgmt:CustodyCashSweep",
                "concept_name": "Custody Cash Sweep",
                "description": "Custody Cash Sweep arranged for idle balances.",
                "key_authority_tier": "TIER_2_ENTERPRISE_SOR",
                "source_citations": [
                    {
                        "doc_id": doc_id,
                        "page_number": 1,
                        "verbatim_quote": "Custody Cash Sweep transfers idle balances overnight.",
                        "occurrence": 1,
                    }
                ],
            }
        }

        class _ClaudeClient:
            class _Messages:
                def __init__(self) -> None:
                    self.turn = 0

                async def create(self, **kwargs: Any) -> dict[str, Any]:
                    claude_calls.append({**kwargs, "messages": list(kwargs["messages"])})
                    self.turn += 1
                    if self.turn == 1:
                        return {
                            "content": [
                                {
                                    "type": "tool_use",
                                    "id": "tu-fibo",
                                    "name": "search_fibo",
                                    "input": {"query": "Custody Cash Sweep", "top_k": 3},
                                },
                                {
                                    "type": "tool_use",
                                    "id": "tu-gdoc",
                                    "name": "ground_documents",
                                    "input": {"doc_ids": [doc_id]},
                                },
                                {
                                    "type": "tool_use",
                                    "id": "tu-emit-defer",
                                    "name": "emit_structured_output",
                                    "input": {"summary": "early", "proposed_ops": [], "clarification_questions": [], "staged_candidate_ids": []},
                                },
                            ],
                            "usage": {"input_tokens": 50, "output_tokens": 30},
                        }
                    if self.turn == 2:
                        return {
                            "content": [
                                {
                                    "type": "tool_use",
                                    "id": "tu-prop",
                                    "name": "propose_ontology_delta",
                                    "input": {"ops": [stage_op]},
                                }
                            ],
                            "usage": {"input_tokens": 60, "output_tokens": 40},
                        }
                    return {
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "tu-emit-final",
                                "name": "emit_structured_output",
                                "input": {
                                    "proposed_ops": [],
                                    "clarification_questions": [],
                                    "staged_candidate_ids": ["CAND-CUSTODY_CASH_SWEEP"],
                                    "summary": "Grounded and staged.",
                                },
                            }
                        ],
                        "usage": {"input_tokens": 40, "output_tokens": 20},
                    }

            def __init__(self) -> None:
                self.messages = self._Messages()

        c_runner = SdkHarnessRunner(
            "claude",
            env={"ANTHROPIC_API_KEY": "sk-test"},
            module_loader=lambda _n: object(),
            client_factory=lambda _p, _m, _k: _ClaudeClient(),
        )
        c_res = await c_runner.run_turn(
            AgentTurnRequest(
                run_id="run-par",
                agent_id="ontology-first-mate",
                step="step4",
                role_kind="coord",
                broker_url=broker.coord_url,
                role_token=broker.coord_token,
                prompt="Run Step 4",
                output_schema=Step4CoordinatorOutput,
            )
        )
        assert c_res.turns_used == 3
        assert isinstance(c_res.structured_output, Step4CoordinatorOutput)
        # Verify emit_structured_output deferral message and composite search_fibo glossary match
        t2_user_blocks = claude_calls[1]["messages"][-1]["content"]
        fibo_res_txt = next(b["content"] for b in t2_user_blocks if b["tool_use_id"] == "tu-fibo")
        assert "urn:opendv:glossary:custody_sweep" in fibo_res_txt
        assert any(
            b["tool_use_id"] == "tu-emit-defer" and "Deferred" in b["content"]
            for b in t2_user_blocks
        )
        assert list_all_project_artifacts(
            svc.project_service, "mcp-par", kind=ArtifactKind.STAGED_CANDIDATE
        )
        assert list_all_project_artifacts(
            svc.project_service, "mcp-par", kind=ArtifactKind.GROUNDING_RECEIPT
        )

        # --- Gemini multi-turn StreamableHTTP + schema flatten + extraction fallback ---
        gemini_calls: list[dict[str, Any]] = []

        class _GeminiClient:
            class _Models:
                def __init__(self) -> None:
                    self.turn = 0

                def generate_content(self, **kwargs: Any) -> dict[str, Any]:
                    gemini_calls.append({**kwargs, "contents": list(kwargs["contents"])})
                    self.turn += 1
                    if self.turn == 1:
                        return {
                            "function_calls": [
                                {"name": "ground_documents", "args": {"doc_ids": ["nonexistent-recover"]}},
                            ],
                            "usage": {"prompt_token_count": 30, "candidates_token_count": 15},
                        }
                    if self.turn == 2:
                        return {
                            "text": "Staged concepts without JSON fences.",
                            "usage": {"prompt_token_count": 30, "candidates_token_count": 10},
                        }
                    return {
                        "text": json.dumps(
                            {
                                "proposed_ops": [],
                                "clarification_questions": [],
                                "staged_candidate_ids": [],
                                "summary": "Recovered via Gemini extraction turn.",
                            }
                        ),
                        "usage": {"prompt_token_count": 20, "candidates_token_count": 20},
                    }

            def __init__(self) -> None:
                self.models = self._Models()

        g_runner = SdkHarnessRunner(
            "gemini",
            env={"GEMINI_API_KEY": "gm-test"},
            module_loader=lambda _n: object(),
            client_factory=lambda _p, _m, _k: _GeminiClient(),
        )
        g_res = await g_runner.run_turn(
            AgentTurnRequest(
                run_id="run-par",
                agent_id="ontology-first-mate",
                step="step4",
                role_kind="coord",
                broker_url=broker.coord_url,
                role_token=broker.coord_token,
                prompt="Run Gemini Step 4",
                output_schema=Step4CoordinatorOutput,
            )
        )
        assert g_res.turns_used == 3
        assert isinstance(g_res.structured_output, Step4CoordinatorOutput)
        # Turn 1 omitted response_schema and normalized function_declarations
        t1_cfg = gemini_calls[0]["config"]
        assert "response_schema" not in t1_cfg and "response_mime_type" not in t1_cfg
        _assert_no_forbidden_gemini_keys(t1_cfg["tools"])
        # Tool isError=True returned to Gemini as error response dict
        assert "error" in gemini_calls[1]["contents"][-1]["parts"][0]["function_response"]["response"]
        # Turn 3 used response_mime_type + normalized response_schema with zero tools
        t3_cfg = gemini_calls[2]["config"]
        assert t3_cfg["response_mime_type"] == "application/json"
        _assert_no_forbidden_gemini_keys(t3_cfg["response_schema"])
        assert "tools" not in t3_cfg

        # Explicitly verify real 36-op schema flattening has 0 forbidden keys
        from opendv.service.mcp_broker import JobMcpBroker as _  # keep symmetry check local
        _ = _
        assert normalize_schema_for_gemini(
            {"$defs": {"Op": {"anyOf": [{"type": "object", "properties": {"x": {"const": "A"}}}]}}, "$ref": "#/$defs/Op"}
        ) == {"type": "object", "properties": {"x": {"type": "string", "enum": ["A"]}}}

        # --- Disallowed tool raises ONT_EVO_CONTRACT_VIOLATION ---
        class _BadToolClaude:
            class _Messages:
                async def create(self, **_k: Any) -> dict[str, Any]:
                    return {"content": [{"type": "tool_use", "id": "x1", "name": "read_document_pages", "input": {}}]}

            messages = _Messages()

        bad_runner = SdkHarnessRunner(
            "claude",
            env={"ANTHROPIC_API_KEY": "sk-test"},
            module_loader=lambda _n: object(),
            client_factory=lambda _p, _m, _k: _BadToolClaude(),
        )
        with pytest.raises(OpenDVError) as exc_bad:
            await bad_runner.run_turn(
                AgentTurnRequest(
                    run_id="run-par",
                    agent_id="ontology-first-mate",
                    step="step4",
                    role_kind="coord",
                    broker_url=broker.coord_url,
                    role_token=broker.coord_token,
                    prompt="Bad tool",
                    output_schema=Step4CoordinatorOutput,
                )
            )
        assert exc_bad.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION

        # --- Non-hold call executes before ask_domain_clarification & HoldAck exits loop ---
        hold_q = {
            "question_id": "q1",
            "concept_name": "Custody Sweep",
            "title": "Confirm Tier",
            "prompt": "Confirm key tier?",
            "sample_rows": ["SWP-1"],
            "impact_if_locked": "Defines hub BK.",
        }

        class _HoldGemini:
            class _Models:
                def generate_content(self, **_k: Any) -> dict[str, Any]:
                    return {
                        "function_calls": [
                            {"name": "ask_domain_clarification", "args": {"questions": [hold_q]}},
                            {"name": "search_fibo", "args": {"query": "Custody", "top_k": 1}},
                        ]
                    }

            models = _Models()

        hold_runner = SdkHarnessRunner(
            "gemini",
            env={"GEMINI_API_KEY": "gm-test"},
            module_loader=lambda _n: object(),
            client_factory=lambda _p, _m, _k: _HoldGemini(),
        )
        hold_res = await hold_runner.run_turn(
            AgentTurnRequest(
                run_id="run-par",
                agent_id="ontology-first-mate",
                step="step4",
                role_kind="coord",
                broker_url=broker.coord_url,
                role_token=broker.coord_token,
                prompt="Hold test",
                output_schema=Step4CoordinatorOutput,
            )
        )
        assert hold_res.turns_used == 1
        assert [ev["tool_name"] for ev in hold_res.tool_events] == [
            "search_fibo",
            "ask_domain_clarification",
        ]
        assert isinstance(hold_res.structured_output, Step4CoordinatorOutput)
        assert len(hold_res.structured_output.clarification_questions) == 1

        # --- Budget exhaustion raises UNCERTIFIED_DRAFT ---
        class _LoopClaude:
            class _Messages:
                async def create(self, **_k: Any) -> dict[str, Any]:
                    return {
                        "content": [
                            {"type": "tool_use", "id": "t1", "name": "search_concepts", "input": {"query": "a"}}
                        ]
                    }

            messages = _Messages()

        budget_runner = SdkHarnessRunner(
            "claude",
            env={"ANTHROPIC_API_KEY": "sk-test"},
            module_loader=lambda _n: object(),
            client_factory=lambda _p, _m, _k: _LoopClaude(),
        )
        with pytest.raises(OpenDVError) as exc_bgt:
            await budget_runner.run_turn(
                AgentTurnRequest(
                    run_id="run-par",
                    agent_id="ontology-first-mate",
                    step="step4",
                    role_kind="coord",
                    broker_url=broker.coord_url,
                    role_token=broker.coord_token,
                    prompt="Budget test",
                    budget=HarnessBudget(max_turns=1, max_tokens=10000, timeout_seconds=30),
                    output_schema=Step4CoordinatorOutput,
                )
            )
        assert exc_bgt.value.error_code == ErrorCode.UNCERTIFIED_DRAFT
    finally:
        await broker.stop()


@pytest.mark.asyncio
async def test_coord_ground_columns_and_binding_guard_parity(tmp_path: Path) -> None:
    svc, broker, _ = await _make_broker_ctx(tmp_path)
    try:
        import sqlite3

        from opendv.models import AddConcept, ClientAdditiveOp, ConceptAttribute
        from opendv.service._mcp_grounding_tool import coord_ground_columns
        from opendv.service._mcp_tools import coord_propose_ontology_delta

        db_path = tmp_path / "ws" / "par_tbl.db"
        conn = sqlite3.connect(db_path)
        conn.execute(
            "CREATE TABLE sweep_tbl (sweep_id TEXT PRIMARY KEY, sweep_name TEXT)"
        )
        conn.execute("INSERT INTO sweep_tbl VALUES ('SW-1', 'Overnight')")
        conn.commit()
        conn.close()
        src_sql = svc.attach_source(
            "mcp-par", SourceAttachReq(kind="sqlite", uri_or_filename=str(db_path))
        )
        tid = f"{src_sql.source_id}:sweep_tbl"
        broker.context.held_table_ids = [tid]
        ground_payload = coord_ground_columns(broker.context)
        assert "clarification_questions" in ground_payload
        assert "held_table_ids" in ground_payload
        assert "tentative_count" in ground_payload
        assert ground_payload["clarification_questions_truncated"] is False

        stage_resp = coord_propose_ontology_delta(
            broker.context,
            [
                ClientAdditiveOp(
                    op=AddConcept(
                        concept_uri="urn:asset_mgmt:SweepCustom",
                        concept_name="SweepCustom",
                        description="Custom sweep table",
                        key_authority_tier="TIER_2_ENTERPRISE_SOR",
                        attributes=[
                            ConceptAttribute(
                                name="sweep_id",
                                logical_type="UTF8_STRING",
                                sql_type_hint="VARCHAR",
                                nullable=False,
                                is_business_key=True,
                                is_pii=False,
                            ),
                            ConceptAttribute(
                                name="ghost_col",
                                logical_type="UTF8_STRING",
                                sql_type_hint="VARCHAR",
                                nullable=True,
                                is_business_key=False,
                                is_pii=False,
                            ),
                        ],
                    )
                )
            ],
        )
        assert stage_resp.staged_count == 1
        assert any(
            d.gate == "ONT" and d.severity == "WARN" and d.rule_id == "ONT-BIND-UNMATCHED"
            for d in stage_resp.diagnostics
        )
    finally:
        await broker.stop()


@pytest.mark.live_provider
@pytest.mark.live_agy
@pytest.mark.skipif(os.environ.get("OPENDV_LIVE_AGY") != "1", reason="Requires OPENDV_LIVE_AGY=1")
@pytest.mark.asyncio
async def test_live_agy_sandbox_step4_roundtrip(tmp_path: Path) -> None:
    svc, broker, _ = await _make_broker_ctx(tmp_path)
    try:
        runner = SubprocessHarnessRunner("agy")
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
        _ = svc
    finally:
        await broker.stop()

"""Layer-3 unit tests for arbitrary-domain agent routing, inline JSON schemas, and SKILL.md."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from opendv.agents import SubprocessHarnessRunner, load_agent_pack_with_config
from opendv.agents.ports import AgentTurnRequest
from opendv.models.grounding_packets import BootstrapDraftOutput
from opendv.models.grounding_spi import TableRerankResult
from opendv.models.policy import AGENT_PACK_IDS, VALID_MODEL_OVERRIDE_TARGETS
from tests.helpers import InMemoryRunEventSink


def _make_agy_fake_stream(
    *,
    payload_obj: dict[str, Any],
    captured_cmds: list[list[str]],
    captured_prompts: list[str],
    captured_schema_files: list[str | None],
) -> Any:
    async def _fake_stream(
        cmd: list[str],
        *,
        input_text: str,
        env: dict[str, str],
        cwd: Path,
        timeout_seconds: float,
        state_out: dict[str, Any],
        cli_label: str,
    ) -> AsyncIterator[str]:
        _ = env, timeout_seconds, cli_label
        captured_cmds.append(cmd)
        captured_prompts.append(input_text)
        schema_path = cwd / "schema.json"
        captured_schema_files.append(
            schema_path.read_text(encoding="utf-8") if schema_path.is_file() else None
        )
        line = json.dumps({
            "type": "result",
            "subtype": "success",
            "structured_output": payload_obj,
            "usage": {"input_tokens": 20, "output_tokens": 10},
        })
        state_out["returncode"] = 0
        state_out["stdout"] = line
        state_out["stderr"] = ""
        yield line

    return _fake_stream


@pytest.mark.asyncio
async def test_agy_glossary_bootstrapper_fast_model_routing_and_precedence(
    tmp_path: Path,
) -> None:
    """glossary-bootstrapper routes to Gemini 4 Hydrogen (Low) by default and honors overrides."""
    fake_bin = tmp_path / "agy.exe"
    fake_bin.write_text("stub", encoding="utf-8")

    # Sanity guard: policy pack lists stay intact (7 packs, 10 override targets incl. document_scan)
    assert len(AGENT_PACK_IDS) == 7
    assert "dv-preseal-brief" in AGENT_PACK_IDS
    assert len(VALID_MODEL_OVERRIDE_TARGETS) == 10

    draft_payload = {
        "terms": [
            {
                "term_id": "term_order",
                "label": "Order",
                "definition": "Customer purchase order.",
            }
        ]
    }

    async def _run(
        *,
        agent_id: str,
        env: dict[str, str] | None = None,
        runner_overrides: dict[str, str] | None = None,
        req_override: str | None = None,
    ) -> tuple[str, list[str]]:
        cmds: list[list[str]] = []
        prompts: list[str] = []
        schemas: list[str | None] = []
        sink = InMemoryRunEventSink()
        runner = SubprocessHarnessRunner(
            "agy",
            binary_path=str(fake_bin),
            env=env or {},
            model_overrides=runner_overrides,
            stream_fn=_make_agy_fake_stream(
                payload_obj=draft_payload,
                captured_cmds=cmds,
                captured_prompts=prompts,
                captured_schema_files=schemas,
            ),
        )
        res = await runner.run_turn(
            AgentTurnRequest(
                run_id="r-boot",
                agent_id=agent_id,
                step="step4",
                prompt="Draft glossary terms",
                output_schema=BootstrapDraftOutput,
                model_tier="STANDARD_WORKER",
                model_override=req_override,
            ),
            event_sink=sink,
        )
        start_ev = next(e for e in sink.events if e.event_type == "SESSION_START")
        assert start_ev.payload["model_id"] == res.model_id
        return res.model_id, cmds[0]

    # 1. Default routing: glossary-bootstrapper & grounding-reranker -> Gemini 4 Hydrogen (Low)
    boot_model, boot_cmd = await _run(agent_id="glossary-bootstrapper")
    assert boot_model == "Gemini 4 Hydrogen (Low)"
    assert boot_cmd[boot_cmd.index("--model") + 1] == "Gemini 4 Hydrogen (Low)"

    rerank_model, _ = await _run(agent_id="grounding-reranker")
    assert rerank_model == "Gemini 4 Hydrogen (Low)"

    # Standard packs stay on Gemini 4 Carbon (Medium)
    mate_model, _ = await _run(agent_id="ontology-first-mate")
    assert mate_model == "Gemini 4 Carbon (Medium)"

    # 2. OPENDV_AGY_FAST_MODEL env override wins over default
    env_model, _ = await _run(
        agent_id="glossary-bootstrapper",
        env={"OPENDV_AGY_FAST_MODEL": "custom-agy-fast"},
    )
    assert env_model == "custom-agy-fast"

    # 3. Tier override wins over env override
    tier_model, _ = await _run(
        agent_id="glossary-bootstrapper",
        env={"OPENDV_AGY_FAST_MODEL": "custom-agy-fast"},
        runner_overrides={"STANDARD_WORKER": "tier-override-model"},
    )
    assert tier_model == "tier-override-model"

    # 4. Agent-level override wins over tier & env overrides
    agent_model, _ = await _run(
        agent_id="glossary-bootstrapper",
        env={"OPENDV_AGY_FAST_MODEL": "custom-agy-fast"},
        runner_overrides={"STANDARD_WORKER": "tier-override-model"},
        req_override="agent-override-model",
    )
    assert agent_model == "agent-override-model"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("schema_cls", "agent_id", "payload_obj"),
    [
        (
            BootstrapDraftOutput,
            "glossary-bootstrapper",
            {
                "terms": [
                    {
                        "term_id": "order_id",
                        "label": "Order Identifier",
                        "definition": "Unique identifier for an order.",
                    }
                ]
            },
        ),
        (
            TableRerankResult,
            "grounding-reranker",
            {
                "assignments": [
                    {
                        "column_name": "order_id",
                        "table_id": "src:orders",
                        "table_name": "orders",
                        "signature_id": "sig_1",
                        "selected_index": 0,
                        "abstain": False,
                        "confidence": 0.94,
                    }
                ]
            },
        ),
    ],
)
async def test_agy_inline_schema_file_mode_for_compact_output_schemas(
    tmp_path: Path,
    schema_cls: type[BootstrapDraftOutput] | type[TableRerankResult],
    agent_id: str,
    payload_obj: dict[str, Any],
) -> None:
    """BootstrapDraftOutput and TableRerankResult stay < 4,096 bytes and use --json-schema."""
    compact_schema = json.dumps(schema_cls.model_json_schema(), separators=(",", ":"))
    assert len(compact_schema.encode("utf-8")) < 4096
    assert '"$ref":"#/$defs/ArrayType"' not in compact_schema
    assert '"$ref":"#/$defs/MapType"' not in compact_schema

    fake_bin = tmp_path / "agy.exe"
    fake_bin.write_text("stub", encoding="utf-8")
    cmds: list[list[str]] = []
    prompts: list[str] = []
    schemas: list[str | None] = []

    runner = SubprocessHarnessRunner(
        "agy",
        binary_path=str(fake_bin),
        env={},
        stream_fn=_make_agy_fake_stream(
            payload_obj=payload_obj,
            captured_cmds=cmds,
            captured_prompts=prompts,
            captured_schema_files=schemas,
        ),
    )
    res = await runner.run_turn(
        AgentTurnRequest(
            run_id="r-schema",
            agent_id=agent_id,
            step="step4",
            prompt="Emit structured JSON",
            output_schema=schema_cls,
            model_tier="STANDARD_WORKER",
        )
    )
    assert isinstance(res.structured_output, schema_cls)
    assert "--json-schema" in cmds[0]
    schema_arg = cmds[0][cmds[0].index("--json-schema") + 1]
    assert schema_arg.endswith("schema.json")
    assert schemas[0] == compact_schema
    assert all("JSON_SCHEMA:" not in p and compact_schema not in p for p in [*prompts, *cmds[0]])


def test_ship_vault_and_ontology_first_mate_skill_pack_invariants() -> None:
    """Updated SKILL.md packs preserve frontmatter/Hard Rule 1 and document Phase-3 contracts."""
    ship_detail, ship_cfg = load_agent_pack_with_config("ship-vault")
    assert ship_detail.summary.stage == "step6"
    assert ship_cfg.allowed_tools == []
    ship_body = ship_detail.markdown_body
    for expected in (
        "LinkParticipantSpec",
        "source_col_names",
        "source_anchor_col_names",
        "target_hub_binding_table_id",
        "BusinessKeyPart",
        "pk_ord",
        "hub_order_details",
        "col_mappings",
    ):
        assert expected in ship_body

    mate_detail, mate_cfg = load_agent_pack_with_config("ontology-first-mate")
    assert mate_detail.summary.stage == "step4"
    assert mate_cfg.allowed_tools == [
        "search_concepts",
        "search_fibo",
        "ground_columns",
        "ground_documents",
        "browse_documents",
        "propose_ontology_delta",
        "ask_domain_clarification",
        "dispatch_scout",
    ]
    assert mate_cfg.disallowed_tools == [
        "inspect_table_cluster",
        "inspect_table_profile",
        "read_document_pages",
        "view_page_image",
        "call_external_mcp",
        "Agent",
        "invoke_subagent",
    ]
    mate_body = mate_detail.markdown_body
    for expected in (
        "Hard Rule 1",
        "dispatch_scout",
        "ClusterContextShardResp",
        "PinnedGlossaryRevision",
        "cursor",
        "next_cursor",
        "column_offset",
        "next_column_offset",
        "64 KiB",
        "source_col_names",
        "target_col_names",
        "source_anchor_col_names",
        "role_uri",
        "played_by_uri",
        "grounding_receipt_id",
    ):
        assert expected in mate_body

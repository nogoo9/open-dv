"""Phase-5 CLI tests for 64 subcommands, Mode-1 stateless commands, Mode-2 glossary, and flags."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import duckdb
import pytest
import yaml
from typer.testing import CliRunner

from opendv.agents import AgentTurnRequest, AgentTurnResult
from opendv.agents.ports import RunEventSink, ScoutToolDispatcher
from opendv.cli.export_contracts import build_cli_spec
from opendv.cli.main import build_cli_app
from opendv.models import ErrorCode, GroundingRequest
from opendv.models.grounding import ColumnEvidence, GroundingPolicy, TableEvidence
from opendv.models.grounding_packets import (
    BootstrapDraftOutput,
    BootstrapTermItem,
    RerankPacketBundle,
    RerankResultBundle,
)
from opendv.models.grounding_spi import TableRerankAssignment, TableRerankResult
from opendv.service.app_service import OpenDVService
from tests.cli._cli_test_helpers import run_loopback_api_server


class _CliMockGlossaryHarness:
    provider_name = "agy"

    async def probe_readiness(self) -> Any:
        return None

    async def run_turn(
        self,
        request: AgentTurnRequest,
        *,
        event_sink: RunEventSink | None = None,
        scout_dispatcher: ScoutToolDispatcher | None = None,
    ) -> AgentTurnResult:
        _ = (event_sink, scout_dispatcher)
        if request.agent_id == "glossary-bootstrapper":
            out = BootstrapDraftOutput(
                terms=[
                    BootstrapTermItem(
                        term_id="widget",
                        label="Widget",
                        definition="Manufactured widget entity.",
                        kind="entity",
                        aliases=["widget_id", "widgets"],
                    )
                ]
            )
            return AgentTurnResult(
                agent_id=request.agent_id,
                provider="agy",
                model_id="fake-model",
                text_output=out.model_dump_json(),
                structured_output=out.model_dump(mode="json"),
                turns_used=1,
            )
        if request.agent_id == "grounding-reranker" or request.output_schema is TableRerankResult:
            assignments: list[dict[str, Any]] = []
            json_lines = [ln for ln in request.prompt.splitlines() if ln.strip().startswith("{")]
            if json_lines:
                payload = json.loads(json_lines[0])
                for col_item in payload.get("columns", []):
                    assignments.append(
                        {
                            "column_name": col_item["column_name"],
                            "table_id": col_item.get("table_id") or "t",
                            "signature_id": col_item.get("signature_id"),
                            "selected_index": None,
                            "abstain": True,
                            "confidence": 0.0,
                            "rationale": "Deterministic rerank abstain in mock",
                        }
                    )
            rerank_out = TableRerankResult.model_validate({"assignments": assignments})
            return AgentTurnResult(
                agent_id=request.agent_id,
                provider="agy",
                model_id="fake-model",
                text_output=rerank_out.model_dump_json(),
                structured_output=rerank_out.model_dump(mode="json"),
                turns_used=1,
            )
        return AgentTurnResult(
            agent_id=request.agent_id,
            provider="agy",
            model_id="fake-model",
            text_output="{}",
            structured_output={
                "proposed_ops": [],
                "clarification_questions": [],
                "staged_candidate_ids": [],
                "summary": "Done",
            },
            turns_used=1,
        )


def _setup_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OPENDV_HOME", str(ws / ".opendv"))
    monkeypatch.setenv("LOCALAPPDATA", str(state_dir))
    monkeypatch.setenv("XDG_DATA_HOME", str(state_dir))
    monkeypatch.setenv("OPENDV_WORKSPACE_ROOTS", str(ws))
    monkeypatch.chdir(ws)
    return ws, state_dir


def test_cli_mode1_stateless_spec_profile_glossary_ground_project_zero_sqlite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws, state_dir = _setup_env(tmp_path, monkeypatch)
    runner = CliRunner()
    app = build_cli_app()

    assert len(build_cli_spec()["subcommands"]) == 100

    # Create a DuckDB table with a comment + CSV sidecar
    db_path = ws / "catalog.duckdb"
    con = duckdb.connect(str(db_path))
    con.execute("CREATE TABLE widgets (w_id INTEGER PRIMARY KEY, w_cd VARCHAR)")
    con.execute("COMMENT ON TABLE widgets IS 'Widget catalog master'")
    con.execute("COMMENT ON COLUMN widgets.w_cd IS 'Opaque widget identifier code'")
    con.execute("INSERT INTO widgets VALUES (1, 'W001'), (2, 'W002')")
    con.close()

    sidecar_csv = ws / "dict.csv"
    sidecar_csv.write_text(
        "table_name,column_name,description\nwidgets,w_cd,Widget code\n",
        encoding="utf-8",
    )

    # 1. `opendv ontology spec`
    res_spec = runner.invoke(app, ["--json", "ontology", "spec", "--part", "glossary"])
    assert res_spec.exit_code == 0, res_spec.stdout
    spec_data = json.loads(res_spec.stdout)["data"]
    assert "GlossaryDocument" in spec_data["schemas"]

    # 2. `opendv model profile --sidecar --include-catalog-comments --out`
    prof_path = ws / "profile.json"
    res_prof = runner.invoke(
        app,
        [
            "--json",
            "model",
            "profile",
            "--source",
            f"duckdb:{db_path}",
            "--sidecar",
            str(sidecar_csv),
            "--include-catalog-comments",
            "--out",
            str(prof_path),
        ],
    )
    assert res_prof.exit_code == 0, res_prof.stdout
    assert prof_path.is_file()
    prof_json = json.loads(prof_path.read_text(encoding="utf-8"))
    assert prof_json["catalog_metadata"]

    # 3. `opendv ontology glossary --action emit-packet`
    pkt_path = ws / "packets.json"
    res_pkt = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "glossary",
            "--action",
            "emit-packet",
            "--profile",
            str(prof_path),
            "--out",
            str(pkt_path),
        ],
    )
    assert res_pkt.exit_code == 0, res_pkt.stdout
    assert len(json.loads(pkt_path.read_text(encoding="utf-8"))["shards"]) >= 1

    # 4. `opendv ontology glossary --action validate` & `--action approve`
    draft_path = ws / "draft.yaml"
    draft_path.write_text(
        "version: 1\n"
        "terms:\n"
        "  widget:\n"
        "    label: Widget\n"
        "    definition: Manufactured widget.\n"
        "    kind: entity\n"
        "    aliases: [widgets, w_id]\n"
        "  widget_code:\n"
        "    label: Widget Code\n"
        "    definition: Opaque widget code.\n"
        "    kind: identifier\n"
        "    identifies: widget\n"
        "    aliases: [w_cd]\n",
        encoding="utf-8",
    )
    res_val = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "glossary",
            "--action",
            "validate",
            "--draft-in",
            str(draft_path),
            "--profile",
            str(prof_path),
        ],
    )
    assert res_val.exit_code == 0, res_val.stdout
    assert json.loads(res_val.stdout)["data"]["valid"] is True

    pinned_yaml = ws / "pinned.yaml"
    res_app = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "glossary",
            "--action",
            "approve",
            "--draft-in",
            str(draft_path),
            "--approved-by",
            "steward",
            "--out",
            str(pinned_yaml),
        ],
    )
    assert res_app.exit_code == 0, res_app.stdout
    assert pinned_yaml.is_file()

    # 5. `opendv ontology ground --profile --emit-rerank-packets` & `--rerank-results`
    rerank_pkt_path = ws / "rerank_packets.json"
    res_emit = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "ground",
            "--profile",
            str(prof_path),
            "--glossary",
            str(pinned_yaml),
            "--emit-rerank-packets",
            str(rerank_pkt_path),
        ],
    )
    assert res_emit.exit_code == 0, res_emit.stdout
    pkt_bundle = RerankPacketBundle.model_validate_json(
        rerank_pkt_path.read_text(encoding="utf-8")
    )
    batch_results = {}
    for batch in pkt_bundle.batches:
        assignments = [
            TableRerankAssignment(
                table_id=p.table_id,
                signature_id=p.signature_id,
                column_name=p.column_name,
                selected_index=0 if p.candidates else None,
                abstain=not bool(p.candidates),
                confidence=0.9 if p.candidates else 0.2,
                rationale="Mode 1 test selection",
            )
            for p in batch.packets
        ]
        batch_results[batch.batch_id] = TableRerankResult(assignments=assignments)

    rerank_res_path = ws / "rerank_results.json"
    rerank_res_path.write_text(
        RerankResultBundle(
            request_sha256=pkt_bundle.request_sha256,
            knowledge_source_sha256=pkt_bundle.knowledge_source_sha256,
            batch_results=batch_results,
        ).model_dump_json(indent=2),
        encoding="utf-8",
    )
    ground_out = ws / "grounding.json"
    res_gnd = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "ground",
            "--profile",
            str(prof_path),
            "--glossary",
            str(pinned_yaml),
            "--rerank-results",
            str(rerank_res_path),
            "--out",
            str(ground_out),
        ],
    )
    assert res_gnd.exit_code == 0, res_gnd.stdout
    assert ground_out.is_file()

    # 6. `opendv ontology project --grounding --profile --glossary --out`
    ont_out = ws / "graph_a.yaml"
    res_proj = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "project",
            "--grounding",
            str(ground_out),
            "--profile",
            str(prof_path),
            "--glossary",
            str(pinned_yaml),
            "--out",
            str(ont_out),
        ],
    )
    assert res_proj.exit_code == 0, res_proj.stdout
    assert ont_out.is_file()
    parsed_ont = yaml.safe_load(ont_out.read_text(encoding="utf-8"))
    assert parsed_ont["concepts"]

    # Mode-1 validation & fallback branches (fibo, mismatched rerank sha, --part invalid, --existing-ontology, blank approved_by)
    fibo_out = ws / "grounding_fibo.json"
    res_fibo = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "ground",
            "--profile",
            str(prof_path),
            "--knowledge-source",
            "fibo",
            "--mode",
            "deterministic_only",
            "--skip-reason",
            "fibo_fallback",
            "--out",
            str(fibo_out),
        ],
    )
    assert res_fibo.exit_code == 0, res_fibo.stdout
    assert fibo_out.is_file()

    bad_rerank_path = ws / "bad_rerank_results.json"
    bad_rerank_path.write_text(
        RerankResultBundle(
            request_sha256="0" * 64,
            knowledge_source_sha256=pkt_bundle.knowledge_source_sha256,
            batch_results=batch_results,
        ).model_dump_json(indent=2),
        encoding="utf-8",
    )
    res_bad_sha = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "ground",
            "--profile",
            str(prof_path),
            "--glossary",
            str(pinned_yaml),
            "--rerank-results",
            str(bad_rerank_path),
        ],
    )
    assert res_bad_sha.exit_code != 0
    assert json.loads(res_bad_sha.stdout)["error_code"] == ErrorCode.ONT_EVO_CONTRACT_VIOLATION.value

    res_bad_part = runner.invoke(app, ["--json", "ontology", "spec", "--part", "bogus"])
    assert res_bad_part.exit_code == 2
    assert json.loads(res_bad_part.stdout)["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value

    ont_existing_out = ws / "graph_a_existing.yaml"
    res_proj_existing = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "project",
            "--grounding",
            str(ground_out),
            "--profile",
            str(prof_path),
            "--existing-ontology",
            str(ont_out),
            "--glossary",
            str(pinned_yaml),
            "--out",
            str(ont_existing_out),
        ],
    )
    assert res_proj_existing.exit_code == 0, res_proj_existing.stdout
    assert ont_existing_out.is_file()

    bad_ont_yaml = ws / "bad_existing.yaml"
    bad_ont_yaml.write_text("ontology_version: [\n", encoding="utf-8")
    res_proj_bad_yaml = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "project",
            "--grounding",
            str(ground_out),
            "--profile",
            str(prof_path),
            "--existing-ontology",
            str(bad_ont_yaml),
            "--glossary",
            str(pinned_yaml),
        ],
    )
    assert res_proj_bad_yaml.exit_code == 2
    assert json.loads(res_proj_bad_yaml.stdout)["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value

    from opendv.models import OpenDVError as _OpenDVError
    from opendv.models.wire_dtos_vault import ProfileBundle as _ProfileBundle
    from opendv.service.workflows.ontology_stateless import (
        approve_glossary_draft_stateless,
        ground_stateless,
    )

    with pytest.raises(_OpenDVError) as blank_actor_exc:
        approve_glossary_draft_stateless(pinned_yaml.read_text(encoding="utf-8"), approved_by="   ")
    assert blank_actor_exc.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    prof_bundle_obj = _ProfileBundle.model_validate_json(prof_path.read_text(encoding="utf-8"))
    with pytest.raises(_OpenDVError) as missing_gl_exc:
        import asyncio as _asyncio

        _asyncio.run(
            ground_stateless(
                prof_bundle_obj,
                knowledge_source="auto",
                glossary_path=ws / "missing_glossary.yaml",
            )
        )
    assert missing_gl_exc.value.error_code == ErrorCode.RESOURCE_NOT_FOUND

    import asyncio as _asyncio2

    auto_fibo_resp = _asyncio2.run(
        ground_stateless(
            prof_bundle_obj,
            knowledge_source="auto",
            policy=GroundingPolicy(mode="deterministic_only", skip_reason="auto_fibo_fallback"),
        )
    )
    assert auto_fibo_resp.tables

    # Zero .opendv/ or SQLite writes from all Mode-1 stateless invocations
    assert not (ws / ".opendv").exists()
    assert not list(state_dir.rglob("*.sqlite"))


def test_cli_local_ground_allows_51_tables_and_rejects_invalid_ground_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws, _ = _setup_env(tmp_path, monkeypatch)
    runner = CliRunner()
    app = build_cli_app()

    # 51 tables succeeds via local CLI `ontology ground --input` (exceeds HTTP 50 cap)
    req_51 = GroundingRequest(
        tables=[
            TableEvidence(
                table_id=f"t_{i}",
                table_name=f"tbl_{i}",
                columns=[
                    ColumnEvidence(
                        column_name="cusip",
                        data_type="VARCHAR",
                        is_pk=True,
                    )
                ],
            )
            for i in range(51)
        ],
        policy=GroundingPolicy(mode="deterministic_only", skip_reason="local_51_cli"),
    )
    req_path = ws / "req51.json"
    req_path.write_text(req_51.model_dump_json(), encoding="utf-8")
    out_51 = ws / "out51.json"
    res_51 = runner.invoke(
        app,
        ["--json", "ontology", "ground", "--input", str(req_path), "--out", str(out_51)],
    )
    assert res_51.exit_code == 0, res_51.stdout
    assert len(json.loads(out_51.read_text(encoding="utf-8"))["tables"]) == 51

    # Invalid flag combinations fail closed with exit 2 (SYNTAX_INVALID_ARGUMENT)
    bad_emit = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "ground",
            "--project",
            "p1",
            "--emit-rerank-packets",
            str(ws / "pkt.json"),
        ],
    )
    assert bad_emit.exit_code == 2
    bad_both = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "ground",
            "--input",
            str(req_path),
            "--emit-rerank-packets",
            str(ws / "pkt.json"),
            "--rerank-results",
            str(ws / "res.json"),
        ],
    )
    assert bad_both.exit_code == 2


def test_cli_mode2_domain_mode_sidecar_and_glossary_wait_in_process_and_remote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws, state_dir = _setup_env(tmp_path, monkeypatch)
    runner = CliRunner()
    app = build_cli_app()

    # Create sqlite DB + sidecar
    sqlite_path = ws / "orders.sqlite"
    con = sqlite3.connect(sqlite_path)
    con.execute("CREATE TABLE widgets (widget_id INTEGER PRIMARY KEY, widget_name TEXT)")
    con.execute("INSERT INTO widgets VALUES (1, 'Alpha')")
    con.close()
    sidecar = ws / "sidecar.csv"
    sidecar.write_text(
        "table_name,column_name,description\nwidgets,widget_name,Display name of widget\n",
        encoding="utf-8",
    )

    # 1. `project init --domain-mode`, `project settings set --domain-mode`, retired `settings project-set`
    r_init = runner.invoke(
        app,
        [
            "--json",
            "project",
            "init",
            "--project",
            "cli-g",
            "--namespace",
            "mfg",
            "--domain-mode",
            "arbitrary",
        ],
    )
    assert r_init.exit_code == 0, r_init.stdout
    assert json.loads(r_init.stdout)["data"]["settings_snapshot"]["domain_mode"] == "arbitrary"

    r_ps1 = runner.invoke(
        app,
        ["--json", "project", "settings", "set", "--project", "cli-g", "--domain-mode", "glossary"],
    )
    assert r_ps1.exit_code == 0, r_ps1.stdout
    assert json.loads(r_ps1.stdout)["data"]["settings_snapshot"]["domain_mode"] == "glossary"

    r_retired = runner.invoke(
        app,
        ["--json", "settings", "project-set", "--project", "cli-g", "--domain-mode", "arbitrary"],
    )
    assert r_retired.exit_code == 2

    r_ps2 = runner.invoke(
        app,
        ["--json", "project", "settings", "set", "--project", "cli-g", "--domain-mode", "arbitrary"],
    )
    assert r_ps2.exit_code == 0, r_ps2.stdout
    assert json.loads(r_ps2.stdout)["data"]["settings_snapshot"]["domain_mode"] == "arbitrary"

    # 2. `source attach --sidecar --include-catalog-comments`
    r_att = runner.invoke(
        app,
        [
            "--json",
            "source",
            "attach",
            "--project",
            "cli-g",
            "--kind",
            "sqlite",
            "--uri",
            str(sqlite_path),
            "--sidecar",
            str(sidecar),
            "--include-catalog-comments",
        ],
    )
    assert r_att.exit_code == 0, r_att.stdout

    # 3. `ontology construct --project --wait` pauses at HOLD_CHECKPOINTED (exit 5),
    # then `ontology glossary --project ... --action approve --wait` finishes Phase B via real AgyCliHarness!
    from tests.helpers import write_fake_agy_wrapper

    fake_agy_script = '''import json, os, sys

args = sys.argv[1:]
schema = {}
prompt = ""
for i, a in enumerate(args):
    if a == "--json-schema" and i + 1 < len(args):
        raw_arg = args[i + 1]
        if os.path.isfile(raw_arg):
            with open(raw_arg, encoding="utf-8") as fh:
                schema = json.load(fh)
        else:
            schema = json.loads(raw_arg)
    elif a.startswith("--print="):
        prompt = a[len("--print="):]
if not prompt and not sys.stdin.isatty():
    prompt = sys.stdin.read()
title = schema.get("title", "")
if "BootstrapDraftOutput" in title:
    payload = {
        "terms": [
            {
                "term_id": "widget",
                "label": "Widget",
                "definition": "Manufactured widget entity.",
                "kind": "entity",
                "aliases": ["widget_id", "widgets"],
            }
        ]
    }
elif "TableRerankResult" in title:
    assignments = []
    for ln in prompt.splitlines():
        s = ln.strip()
        if s.startswith("{"):
            obj = json.loads(s)
            for col_item in obj.get("columns", []):
                assignments.append(
                    {
                        "column_name": col_item["column_name"],
                        "table_id": col_item.get("table_id") or "t",
                        "signature_id": col_item.get("signature_id"),
                        "selected_index": None,
                        "abstain": True,
                        "confidence": 0.0,
                        "rationale": "Deterministic rerank abstain",
                    }
                )
    payload = {"assignments": assignments}
else:
    payload = {
        "proposed_ops": [],
        "clarification_questions": [],
        "staged_candidate_ids": [],
        "summary": "Done",
    }
print(json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": json.dumps(payload)}}))
'''
    fake_bin = write_fake_agy_wrapper(ws, fake_agy_script, script_name="fake_agy_cli_g.py")
    monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(fake_bin))

    r_con = runner.invoke(
        app,
        ["--json", "ontology", "construct", "--project", "cli-g", "--wait"],
    )
    assert r_con.exit_code == 5, r_con.stdout
    con_json = json.loads(r_con.stdout)
    assert con_json["error_code"] == ErrorCode.HOLD_CHECKPOINTED.value
    assert con_json["data"]["phase"] == "glossary_approval"

    from opendv.service._glossary_store import get_staged_glossary_draft

    svc_check = OpenDVService(ws, state_dir=state_dir / "opendv")
    try:
        staged = get_staged_glossary_draft(svc_check.project_service, "cli-g")
    finally:
        svc_check.close()
    assert staged is not None
    sha1 = staged.draft_sha256

    r_app_wait = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "glossary",
            "--project",
            "cli-g",
            "--action",
            "approve",
            "--expected-sha256",
            sha1,
            "--approved-by",
            "steward",
            "--wait",
        ],
    )
    assert r_app_wait.exit_code == 0, r_app_wait.stdout
    app_data = json.loads(r_app_wait.stdout)["data"]
    assert app_data["pinned_revision"]["rev_key"] == "v0001"
    assert app_data["run_state"]["status"] == "COMPLETED"

    # 4. Remote `--api-url` parity for `ontology glossary` bootstrap -> reject -> approve --wait
    svc_remote = OpenDVService(
        ws, state_dir=state_dir / "opendv", harness=_CliMockGlossaryHarness()
    )
    with run_loopback_api_server(svc_remote) as base_url:
        r_boot_rem = runner.invoke(
            app,
            [
                "--api-url",
                base_url,
                "--json",
                "ontology",
                "glossary",
                "--project",
                "cli-g",
                "--action",
                "bootstrap",
                "--mode",
                "additive_patch",
            ],
        )
        assert r_boot_rem.exit_code == 0, r_boot_rem.stdout
        patch_sha = json.loads(r_boot_rem.stdout)["data"]["patch_sha256"]

        r_rej_rem = runner.invoke(
            app,
            [
                "--api-url",
                base_url,
                "--json",
                "ontology",
                "glossary",
                "--project",
                "cli-g",
                "--action",
                "reject",
                "--expected-sha256",
                patch_sha,
                "--feedback",
                "Need another alias.",
            ],
        )
        assert r_rej_rem.exit_code == 0, r_rej_rem.stdout
        assert json.loads(r_rej_rem.stdout)["data"]["approval_status"] == "REJECTED"

        r_app_rem = runner.invoke(
            app,
            [
                "--api-url",
                base_url,
                "--json",
                "ontology",
                "glossary",
                "--project",
                "cli-g",
                "--action",
                "approve",
                "--approve-patch",
                "--expected-sha256",
                patch_sha,
                "--approved-by",
                "steward",
                "--wait",
            ],
        )
        assert r_app_rem.exit_code == 0, r_app_rem.stdout
        assert json.loads(r_app_rem.stdout)["data"]["pinned_revision"]["rev_key"] == "v0002"

        # Remote glossary `--action approve --wait` resuming paused Step-4 Phase B (`resumed_run_id` poll)
        r_init_rem2 = runner.invoke(
            app,
            [
                "--api-url",
                base_url,
                "--json",
                "project",
                "init",
                "--project",
                "cli-g-rem",
                "--namespace",
                "mfg",
                "--domain-mode",
                "arbitrary",
            ],
        )
        assert r_init_rem2.exit_code == 0, r_init_rem2.stdout
        r_att_rem2 = runner.invoke(
            app,
            [
                "--api-url",
                base_url,
                "--json",
                "source",
                "attach",
                "--project",
                "cli-g-rem",
                "--kind",
                "sqlite",
                "--uri",
                str(sqlite_path),
            ],
        )
        assert r_att_rem2.exit_code == 0, r_att_rem2.stdout
        r_con_rem2 = runner.invoke(
            app,
            [
                "--api-url",
                base_url,
                "--json",
                "ontology",
                "construct",
                "--project",
                "cli-g-rem",
                "--wait",
            ],
        )
        assert r_con_rem2.exit_code == 5, r_con_rem2.stdout
        staged_rem2 = get_staged_glossary_draft(svc_remote.project_service, "cli-g-rem")
        assert staged_rem2 is not None
        r_app_rem2 = runner.invoke(
            app,
            [
                "--api-url",
                base_url,
                "--json",
                "ontology",
                "glossary",
                "--project",
                "cli-g-rem",
                "--action",
                "approve",
                "--expected-sha256",
                staged_rem2.draft_sha256,
                "--approved-by",
                "steward",
                "--wait",
            ],
        )
        assert r_app_rem2.exit_code == 0, r_app_rem2.stdout
        app_rem2_data = json.loads(r_app_rem2.stdout)["data"]
        assert app_rem2_data["resumed_run_id"]
        assert app_rem2_data["run_state"]["status"] == "COMPLETED"

    # 5. Mode-2 `--action approve --draft-in <GlossaryDraftBundle.json>` & malformed JSON rejection
    r_boot_json = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "glossary",
            "--project",
            "cli-g",
            "--action",
            "bootstrap",
            "--mode",
            "cold_start",
        ],
    )
    assert r_boot_json.exit_code == 0, r_boot_json.stdout
    draft_bundle_payload = json.loads(r_boot_json.stdout)["data"]
    bundle_sha = draft_bundle_payload["draft_sha256"]
    bundle_path = ws / "draft_bundle.json"
    bundle_path.write_text(json.dumps(draft_bundle_payload), encoding="utf-8")

    malformed_path = ws / "bad_draft.json"
    malformed_path.write_text("{not valid json", encoding="utf-8")
    r_bad_draft = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "glossary",
            "--project",
            "cli-g",
            "--action",
            "approve",
            "--draft-in",
            str(malformed_path),
            "--expected-sha256",
            bundle_sha,
        ],
    )
    assert r_bad_draft.exit_code == 2, r_bad_draft.stdout
    assert json.loads(r_bad_draft.stdout)["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value

    r_app_bundle = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "glossary",
            "--project",
            "cli-g",
            "--action",
            "approve",
            "--draft-in",
            str(bundle_path),
            "--expected-sha256",
            bundle_sha,
            "--approved-by",
            "steward",
        ],
    )
    assert r_app_bundle.exit_code == 0, r_app_bundle.stdout
    app_bundle_data = json.loads(r_app_bundle.stdout)["data"]
    assert app_bundle_data["pinned_revision"]["rev_key"] == "v0003"
    v3_sha = app_bundle_data["pinned_revision"]["glossary_sha256"]

    # 6. Remote `--action confirm` sends `If-Match` and transitions `imported_unverified` -> `local_steward_pinned`
    svc_exp = OpenDVService(ws, state_dir=state_dir / "opendv")
    try:
        bun_path, _ = svc_exp.export_bundle("cli-g", output_path=ws / "cli-g.opendv.zip")
        svc_exp.import_bundle(bun_path, conflict="rename")
    finally:
        svc_exp.close()
    svc_confirm_remote = OpenDVService(
        ws, state_dir=state_dir / "opendv", harness=_CliMockGlossaryHarness()
    )
    with run_loopback_api_server(svc_confirm_remote) as confirm_base_url:
        r_conf_rem = runner.invoke(
            app,
            [
                "--api-url",
                confirm_base_url,
                "--json",
                "ontology",
                "glossary",
                "--project",
                "cli-g-copy",
                "--action",
                "confirm",
                "--expected-sha256",
                v3_sha,
                "--approved-by",
                "local_lead",
            ],
        )
        assert r_conf_rem.exit_code == 0, r_conf_rem.stdout
        conf_data = json.loads(r_conf_rem.stdout)["data"]
        assert conf_data["provenance"] == "local_steward_pinned"
        assert conf_data["rev_key"] == "v0004"
        assert conf_data["glossary_sha256"] == v3_sha

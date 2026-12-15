"""CLI parity tests across new visibility & glossary --action show commands."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from opendv.cli._client import CliClient
from opendv.cli._output import CliGlobalOptions
from opendv.cli.main import build_cli_app, main
from opendv.models import (
    CliEnvelope,
    CliExitCode,
    ErrorCode,
    ProjectInitReq,
    SampleProofReq,
    SourceAttachReq,
)
from opendv.models.grounding_ext import PinnedGlossaryRevision
from opendv.models.json_hasher import sha256_jcs
from opendv.models.modeling_decisions import ModelingDecisionCreateReq, ModelingDecisionPatchReq
from opendv.models.project import RevisionMetadata
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    ProjectHeadUpdate,
)
from opendv.models.wire_dtos_discovery import RunStateResp
from opendv.models.wire_dtos_vault import DraftPreviewRecord
from opendv.service._glossary_store import save_pinned_glossary
from opendv.service.app_service import OpenDVService
from opendv.service.workflows._run_telemetry import record_run_state
from tests.api.test_visibility_routes import _seed_project
from tests.cli._cli_test_helpers import (
    ScriptedCliHarness,
    build_account_ontology,
    run_loopback_api_server,
)


def _seed_preview_run(svc: OpenDVService, project_id: str, run_id: str) -> None:
    ir = svc.get_vault_ir(project_id)
    record_run_state(
        svc.runtime_store,
        project_id,
        RunStateResp(
            run_id=run_id,
            project_id=project_id,
            step="step6",
            status="RUNNING",
            policy="balanced",
            phase="gates",
            attempt=1,
            budget_turns_used=1,
            budget_tokens_used=100,
            last_seq=3,
        ),
    )
    rec = DraftPreviewRecord(
        run_id=run_id,
        wave_number=1,
        attempt=1,
        max_attempts=3,
        energy_e=2,
        v1_v6_fail_count=1,
        v6b_fail_count=0,
        v7_score=None,
        certified_ir=ir.model_dump(mode="json"),
        updated_at="2026-01-01T00:00:00Z",
    )
    svc.runtime_store.upsert_draft_preview(
        project_id,
        run_id,
        rec.model_dump_json(),
        updated_at=rec.updated_at,
    )


def test_cli_visibility_in_process_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_root = tmp_path / "user_state"
    state_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCALAPPDATA", str(state_root))
    monkeypatch.setenv("XDG_STATE_HOME", str(state_root))
    monkeypatch.setenv("HOME", str(state_root))
    svc, _, _ = _seed_project(tmp_path)
    yaml_txt = "version: 1\nterms:\n  customer:\n    label: Customer\n    definition: Buyer\n"
    save_pinned_glossary(
        svc.project_service,
        "proj-vis",
        PinnedGlossaryRevision(
            rev_key="v1",
            glossary_sha256=hashlib.sha256(yaml_txt.encode("utf-8")).hexdigest(),
            approved_by="steward",
            approved_at_utc="2026-01-01T00:00:00Z",
            yaml_text=yaml_txt,
            term_count=1,
        ),
        metadata=RevisionMetadata(actor="human", reason="cli pin"),
        parent_rev_id=None,
    )
    _seed_preview_run(svc, "proj-vis", "run-cli-preview")
    svc.close()

    monkeypatch.setenv("OPENDV_HOME", str(tmp_path / "ws"))
    runner = CliRunner()
    app = build_cli_app()
    base_args = ["--json"]

    cases = [
        ["ontology", "glossary", "--action", "show", "--project", "proj-vis"],
        ["ontology", "accountability", "--project", "proj-vis"],
        ["ontology", "concepts", "list", "--project", "proj-vis", "--limit", "10"],
        ["ontology", "concepts", "list", "--project", "proj-vis", "--layer", "all", "--limit", "10"],
        ["ontology", "concepts", "show", "urn:opendv:Customer", "--project", "proj-vis"],
        ["vault", "entities", "list", "--project", "proj-vis", "--zone", "Z2"],
        [
            "vault",
            "entities",
            "show",
            "hub_customer",
            "--project",
            "proj-vis",
            "--dialect",
            "duckdb",
        ],
        ["vault", "lineage", "--project", "proj-vis"],
        ["vault", "scorecard", "--project", "proj-vis"],
        ["constraints", "analyze", "--project", "proj-vis"],
        ["score", "evaluate", "--project", "proj-vis"],
        ["vault", "sample-proof", "--project", "proj-vis", "--mode", "synthetic"],
        ["vault", "preview", "--project", "proj-vis", "--run", "run-cli-preview"],
        [
            "vault",
            "preview",
            "--project",
            "proj-vis",
            "--run",
            "run-cli-preview",
            "--zone",
            "Z2",
            "--q",
            "hub_customer",
            "--limit",
            "10",
            "--offset",
            "0",
            "--focus-entity",
            "hub_customer",
        ],
    ]
    for sub_args in cases:
        res = runner.invoke(app, [*base_args, *sub_args])
        assert res.exit_code == 0, f"Command {sub_args} failed: {res.stdout}\n{res.stderr}"
        payload = json.loads(res.stdout)
        assert payload["ok"] is True


def test_cli_visibility_remote_http_parity(tmp_path: Path) -> None:
    svc, tc, _ = _seed_project(tmp_path)
    _seed_preview_run(svc, "proj-vis", "run-cli-preview")
    cli = CliClient(CliGlobalOptions(api_url="http://testserver", json_mode=True))
    cli._http = lambda method, path, **kw: tc.request(
        method, path, json=kw.get("json_body"), params=kw.get("params")
    )  # type: ignore[assignment,method-assign]
    assert cli.list_tables_index_page("proj-vis", limit=10, offset=0).page.total == 1
    assert cli.list_ontology_concepts("proj-vis", limit=10).page.total == 1
    assert (
        cli.get_ontology_concept_detail("proj-vis", "urn:opendv:Customer").summary.concept_name
        == "Customer"
    )
    assert cli.list_vault_entities("proj-vis", zone="Z2").page.total >= 2
    assert (
        cli.get_vault_entity_detail("proj-vis", "hub_customer").summary.entity_name
        == "hub_customer"
    )
    assert cli.get_vault_lineage("proj-vis").page.total >= 0
    assert cli.get_vault_scorecard("proj-vis").page.total >= 15
    assert len(cli.get_vault_constraints("proj-vis").report.evo_guarantees) == 8
    assert len(cli.get_vault_score("proj-vis").report.pillars) == 6
    assert (
        cli.run_sample_proof("proj-vis", SampleProofReq(sample_data_mode="synthetic")).cache_status
        == "COMPUTED"
    )
    preview = cli.get_vault_run_preview("proj-vis", "run-cli-preview", zone="Z2", limit=10)
    assert preview.is_preview is True
    assert preview.run_id == "run-cli-preview"
    assert preview.attempt == 1
    svc.close()


def test_cli_ontology_accountability_and_layer_all_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify `GET /ontology/accountability` & `--layer all` across CLI, HTTP, and CliClient."""
    state_root = tmp_path / "user_state"
    state_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCALAPPDATA", str(state_root))
    monkeypatch.setenv("XDG_STATE_HOME", str(state_root))
    monkeypatch.setenv("HOME", str(state_root))
    svc, _, _ = _seed_project(tmp_path)
    monkeypatch.setenv("OPENDV_HOME", str(tmp_path / "ws"))
    runner = CliRunner()
    app = build_cli_app()

    try:
        with run_loopback_api_server(svc) as api_url:
            # 1. Accountability parity: in-process CLI == --api-url CLI == CliClient HTTP
            res_acc_local = runner.invoke(
                app, ["--json", "ontology", "accountability", "--project", "proj-vis"]
            )
            res_acc_remote = runner.invoke(
                app,
                ["--api-url", api_url, "--json", "ontology", "accountability", "--project", "proj-vis"],
            )
            assert res_acc_local.exit_code == 0, res_acc_local.stdout
            assert res_acc_remote.exit_code == 0, res_acc_remote.stdout
            acc_local = json.loads(res_acc_local.stdout)["data"]
            acc_remote = json.loads(res_acc_remote.stdout)["data"]
            assert acc_local == acc_remote
            assert acc_local["commit_allowed"] is False
            assert acc_local["total_columns"] == 3
            assert acc_local["mapped_count"] == 1
            assert acc_local["unmapped_count"] == 2
            by_col = {e["col_name"]: e["state"] for e in acc_local["entries"]}
            assert by_col == {"cust_id": "MAPPED", "email": "UNMAPPED", "tier_code": "UNMAPPED"}

            plain_acc = runner.invoke(
                app, ["--api-url", api_url, "ontology", "accountability", "--project", "proj-vis"]
            )
            assert plain_acc.exit_code == 0, plain_acc.stdout
            assert "Column Accountability (commit_allowed=False" in plain_acc.stdout
            assert "UNMAPPED" in plain_acc.stdout

            remote_client = CliClient(CliGlobalOptions(api_url=api_url, json_mode=True))
            try:
                dto_acc = remote_client.get_ontology_accountability("proj-vis")
                assert dto_acc.model_dump(mode="json") == acc_remote

                # 2. Concepts --layer committed|staged|all parity
                for layer, expected_uris in (
                    ("committed", {"urn:opendv:Customer"}),
                    ("staged", {"urn:opendv:StagedAccount"}),
                    ("all", {"urn:opendv:Customer", "urn:opendv:StagedAccount"}),
                ):
                    r_local = runner.invoke(
                        app,
                        [
                            "--json",
                            "ontology",
                            "concepts",
                            "list",
                            "--project",
                            "proj-vis",
                            "--layer",
                            layer,
                        ],
                    )
                    r_remote = runner.invoke(
                        app,
                        [
                            "--api-url",
                            api_url,
                            "--json",
                            "ontology",
                            "concepts",
                            "list",
                            "--project",
                            "proj-vis",
                            "--layer",
                            layer,
                        ],
                    )
                    assert r_local.exit_code == 0, r_local.stdout
                    assert r_remote.exit_code == 0, r_remote.stdout
                    p_local = json.loads(r_local.stdout)["data"]
                    p_remote = json.loads(r_remote.stdout)["data"]
                    assert p_local == p_remote
                    assert {item["concept_uri"] for item in p_local["items"]} == expected_uris
                    dto_page = remote_client.list_ontology_concepts("proj-vis", layer=layer)
                    assert dto_page.model_dump(mode="json") == p_remote
            finally:
                remote_client.close()

            # 3. Invalid --layer rejected cleanly with SYNTAX_INVALID_ARGUMENT (exit 2)
            bad_layer = runner.invoke(
                app,
                ["--json", "ontology", "concepts", "list", "--project", "proj-vis", "--layer", "bogus"],
            )
            assert bad_layer.exit_code == 2
            assert json.loads(bad_layer.stdout)["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value
    finally:
        svc.close()


def test_cli_vault_preview_parity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify `opendv vault preview` parity across in-process CLI, --api-url CLI, and CliClient."""
    state_root = tmp_path / "user_state"
    state_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCALAPPDATA", str(state_root))
    monkeypatch.setenv("XDG_STATE_HOME", str(state_root))
    monkeypatch.setenv("HOME", str(state_root))
    svc, _, _ = _seed_project(tmp_path)
    _seed_preview_run(svc, "proj-vis", "run-cli-preview")
    monkeypatch.setenv("OPENDV_HOME", str(tmp_path / "ws"))
    runner = CliRunner()
    app = build_cli_app()

    try:
        with run_loopback_api_server(svc) as api_url:
            base_cmd = [
                "vault",
                "preview",
                "--project",
                "proj-vis",
                "--run",
                "run-cli-preview",
                "--zone",
                "Z2",
                "--q",
                "hub_customer",
                "--limit",
                "5",
                "--offset",
                "0",
                "--focus-entity",
                "hub_customer",
            ]
            r_local = runner.invoke(app, ["--json", *base_cmd])
            r_remote = runner.invoke(app, ["--api-url", api_url, "--json", *base_cmd])
            assert r_local.exit_code == 0, r_local.stdout
            assert r_remote.exit_code == 0, r_remote.stdout
            p_local = json.loads(r_local.stdout)["data"]
            p_remote = json.loads(r_remote.stdout)["data"]
            assert p_local == p_remote
            assert p_local["is_preview"] is True
            assert p_local["run_id"] == "run-cli-preview"
            assert [e["entity_name"] for e in p_local["entities"]] == [
                "hub_customer",
                "sat_customer_pii",
            ]

            r_plain = runner.invoke(app, ["--api-url", api_url, *base_cmd])
            assert r_plain.exit_code == 0, r_plain.stdout
            assert "Live Draft Preview | run=run-cli-preview | attempt=1/3" in r_plain.stdout
            assert "hub_customer" in r_plain.stdout

            remote_client = CliClient(CliGlobalOptions(api_url=api_url, json_mode=True))
            try:
                dto = remote_client.get_vault_run_preview(
                    "proj-vis",
                    "run-cli-preview",
                    zone="Z2",
                    q="hub_customer",
                    limit=5,
                    offset=0,
                    focus_entity="hub_customer",
                )
                assert dto.model_dump(mode="json") == p_remote
            finally:
                remote_client.close()

            bad_zone = runner.invoke(
                app,
                [
                    "--json",
                    "vault",
                    "preview",
                    "--project",
                    "proj-vis",
                    "--run",
                    "run-cli-preview",
                    "--zone",
                    "Z9",
                ],
            )
            assert bad_zone.exit_code == 2
            assert json.loads(bad_zone.stdout)["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value

            missing_run = runner.invoke(
                app,
                [
                    "--json",
                    "vault",
                    "preview",
                    "--project",
                    "proj-vis",
                    "--run",
                    "run-does-not-exist",
                ],
            )
            assert missing_run.exit_code == 3
            assert json.loads(missing_run.stdout)["error_code"] == ErrorCode.RESOURCE_NOT_FOUND.value
    finally:
        svc.close()


def _invoke_main_capture(args: list[str]) -> tuple[int, str, str]:
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
        rc = main(args)
    return rc, out_buf.getvalue(), err_buf.getvalue()


def test_cli_vault_decisions_and_no_interrupts_hold_formatting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify `vault decisions {list,create,revise,revoke}`, `vault build --no-interrupts`, and `HOLD_CHECKPOINTED` output."""
    state_root = tmp_path / "user_state"
    state_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCALAPPDATA", str(state_root))
    monkeypatch.setenv("XDG_STATE_HOME", str(state_root))
    monkeypatch.setenv("HOME", str(state_root))

    ws = tmp_path / "ws_cli_s3"
    ws.mkdir(parents=True, exist_ok=True)
    csv_path = ws / "accounts.csv"
    csv_path.write_text(
        "account_id,account_name,status\nACC1,Alpha,ACTIVE\nACC2,Beta,ACTIVE\n",
        encoding="utf-8",
    )
    harness = ScriptedCliHarness(project_id="proj-s3-cli", hold_step6_once=True)
    svc = OpenDVService(ws, state_dir=state_root, harness=harness)
    try:
        svc.init_project(ProjectInitReq(project_id="proj-s3-cli", domain_namespace="ibor"))
        src = svc.attach_source(
            "proj-s3-cli", SourceAttachReq(kind="csv", uri_or_filename="accounts.csv")
        )
        tid = svc.list_tables_index("proj-s3-cli")[0].table_id
        harness.bind_source(src.source_id, tid)
        ont = build_account_ontology(source_id=src.source_id, table_id=tid)
        ont_payload = ont.model_dump(mode="json")
        view = svc.project_service.get_project_view("proj-s3-cli")
        svc.project_service.commit_changeset(
            ProjectChangeSet(
                project_id="proj-s3-cli",
                required_lease_epoch=view.lease_fence_epoch,
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id="ont-s3-1",
                        kind=ArtifactKind.ONTOLOGY,
                        key="default",
                        wave_id=view.open_wave_id,
                        content_sha256=sha256_jcs(ont_payload),
                        payload=ont_payload,
                        metadata=RevisionMetadata(actor="human", reason="seed cli s3"),
                    )
                ],
                project_updates=ProjectHeadUpdate(active_ontology_rev_id="ont-s3-1"),
            )
        )
        monkeypatch.setenv("OPENDV_HOME", str(ws))
        runner = CliRunner()
        app = build_cli_app()

        with run_loopback_api_server(svc) as api_url:
            # 1. `opendv vault build --no-interrupts` downgrades hold to advisory and completes cleanly
            rc_ni, out_ni, err_ni = _invoke_main_capture(
                [
                    "--api-url",
                    api_url,
                    "--json",
                    "vault",
                    "build",
                    "--project",
                    "proj-s3-cli",
                    "--policy",
                    "balanced",
                    "--no-interrupts",
                    "--wait",
                ]
            )
            assert rc_ni == 0, err_ni
            ni_env = json.loads(out_ni)
            assert ni_env["ok"] is True
            assert ni_env["data"]["status"] == "COMPLETED"

            # 2. Without --no-interrupts: fresh run hits HOLD_CHECKPOINTED; compare human vs --json CliEnvelope
            harness._held_runs.clear()
            rc_human, _, err_human = _invoke_main_capture(
                [
                    "--api-url",
                    api_url,
                    "vault",
                    "build",
                    "--project",
                    "proj-s3-cli",
                    "--policy",
                    "balanced",
                    "--wait",
                ]
            )
            assert rc_human == int(CliExitCode.HOLD_OR_UNCERTIFIED)
            assert "Hold checkpoint: step=step6 phase=" in err_human
            assert "[q1] Confirm Account Key" in err_human
            assert "Impacted entities: Account" in err_human
            assert "Recommended answer: account_id [recommended]" in err_human
            assert "opendv vault hold" in err_human
            assert "--wait" in err_human

            harness._held_runs.clear()
            rc_json, out_json, _ = _invoke_main_capture(
                [
                    "--api-url",
                    api_url,
                    "--json",
                    "vault",
                    "build",
                    "--project",
                    "proj-s3-cli",
                    "--policy",
                    "balanced",
                    "--wait",
                ]
            )
            assert rc_json == int(CliExitCode.HOLD_OR_UNCERTIFIED)
            hold_env = CliEnvelope.model_validate_json(out_json)
            assert hold_env.ok is False
            assert hold_env.error_code == ErrorCode.HOLD_CHECKPOINTED
            assert hold_env.problem is not None and hold_env.problem.remediation is not None
            assert "opendv vault hold" in hold_env.problem.remediation.actions[0].command
            assert isinstance(hold_env.data, dict)
            assert [q["question_id"] for q in hold_env.data["pending_questions"]] == ["q1"]

            # 3. `opendv vault decisions {list,create,revise,revoke}` in-process vs --api-url vs CliClient parity
            r_create_local = runner.invoke(
                app,
                [
                    "--json",
                    "vault",
                    "decisions",
                    "create",
                    "--project",
                    "proj-s3-cli",
                    "--title",
                    "Account canonical key",
                    "--direction",
                    "Use account_id as canonical hub_account business key.",
                    "--rationale",
                    "Matches SOR identifier policy.",
                    "--scope-entity",
                    "hub_account",
                    "--scope-table",
                    tid,
                    "--scope-concept",
                    "Account",
                ],
            )
            assert r_create_local.exit_code == 0, r_create_local.stdout
            created_d1 = json.loads(r_create_local.stdout)["data"]
            d1_id = created_d1["decision_id"]
            assert created_d1["status"] == "ACTIVE"
            assert created_d1["scope_entities"] == ["hub_account"]

            r_list_local = runner.invoke(
                app, ["--json", "vault", "decisions", "list", "--project", "proj-s3-cli"]
            )
            r_list_remote = runner.invoke(
                app,
                ["--api-url", api_url, "--json", "vault", "decisions", "list", "--project", "proj-s3-cli"],
            )
            assert r_list_local.exit_code == 0 and r_list_remote.exit_code == 0
            assert json.loads(r_list_local.stdout)["data"] == json.loads(r_list_remote.stdout)["data"]

            r_revise_remote = runner.invoke(
                app,
                [
                    "--api-url",
                    api_url,
                    "--json",
                    "vault",
                    "decisions",
                    "revise",
                    d1_id,
                    "--project",
                    "proj-s3-cli",
                    "--direction",
                    "Use composite account_id+bkcc as canonical key.",
                    "--scope-entity",
                    "hub_account",
                ],
            )
            assert r_revise_remote.exit_code == 0, r_revise_remote.stdout
            revised_d2 = json.loads(r_revise_remote.stdout)["data"]
            d2_id = revised_d2["decision_id"]
            assert d2_id != d1_id
            assert revised_d2["status"] == "ACTIVE"

            r_plain_list = runner.invoke(
                app, ["--api-url", api_url, "vault", "decisions", "list", "--project", "proj-s3-cli"]
            )
            assert r_plain_list.exit_code == 0, r_plain_list.stdout
            assert "Modeling Decisions (" in r_plain_list.stdout
            assert f"[SUPERSEDED] {d1_id}" in r_plain_list.stdout
            assert f"Superseded by: {d2_id}" in r_plain_list.stdout

            r_revoke_local = runner.invoke(
                app,
                ["--json", "vault", "decisions", "revoke", d2_id, "--project", "proj-s3-cli"],
            )
            assert r_revoke_local.exit_code == 0, r_revoke_local.stdout
            assert json.loads(r_revoke_local.stdout)["data"]["status"] == "REVOKED"

            remote_client = CliClient(CliGlobalOptions(api_url=api_url, json_mode=True))
            try:
                lst_rev = remote_client.list_modeling_decisions("proj-s3-cli", status="REVOKED")
                assert [d.decision_id for d in lst_rev.items] == [d2_id]
                d3 = remote_client.create_modeling_decision(
                    "proj-s3-cli",
                    ModelingDecisionCreateReq(
                        title="Client decision",
                        custom_direction="Keep sat_account_core attributes separate.",
                    ),
                )
                d3_rev = remote_client.patch_modeling_decision(
                    "proj-s3-cli", d3.decision_id, ModelingDecisionPatchReq(action="revoke")
                )
                assert d3_rev.status == "REVOKED"

                # Horizon ratification without --run via CLI + --api-url + CliClient
                r_rat_local = runner.invoke(
                    app,
                    [
                        "--json",
                        "vault",
                        "horizon",
                        "--project",
                        "proj-s3-cli",
                        "--action",
                        "accept",
                        "--brk-code",
                        "BRK-03",
                        "--entity-names",
                        "hub_account,sat_account_core",
                        "--notes",
                        "Ratify via CLI",
                    ],
                )
                assert r_rat_local.exit_code == 0, r_rat_local.stdout
                rat_local = json.loads(r_rat_local.stdout)["data"]
                assert rat_local["brk_code"] == "BRK-03"
                assert rat_local["entity_names"] == ["hub_account", "sat_account_core"]

                r_rat_remote = runner.invoke(
                    app,
                    [
                        "--api-url",
                        api_url,
                        "--json",
                        "vault",
                        "horizon",
                        "--project",
                        "proj-s3-cli",
                        "--action",
                        "accept",
                        "--brk-code",
                        "BRK-04",
                        "--entity-names",
                        '["hub_account"]',
                    ],
                )
                assert r_rat_remote.exit_code == 0, r_rat_remote.stdout
                rat_remote = json.loads(r_rat_remote.stdout)["data"]
                assert rat_remote["brk_code"] == "BRK-04"
                assert rat_remote["entity_names"] == ["hub_account"]
            finally:
                remote_client.close()
    finally:
        svc.close()

"""CLI parity tests across new visibility & glossary --action show commands."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from opendv.cli._client import CliClient
from opendv.cli._output import CliGlobalOptions
from opendv.cli.main import build_cli_app
from opendv.models import ErrorCode, SampleProofReq
from opendv.models.grounding_ext import PinnedGlossaryRevision
from opendv.models.project import RevisionMetadata
from opendv.service._glossary_store import save_pinned_glossary
from tests.api.test_visibility_routes import _seed_project
from tests.cli._cli_test_helpers import run_loopback_api_server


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
        ["vault", "fragility", "--project", "proj-vis"],
        ["vault", "sample-proof", "--project", "proj-vis", "--mode", "synthetic"],
    ]
    for sub_args in cases:
        res = runner.invoke(app, [*base_args, *sub_args])
        assert res.exit_code == 0, f"Command {sub_args} failed: {res.stdout}\n{res.stderr}"
        payload = json.loads(res.stdout)
        assert payload["ok"] is True


def test_cli_visibility_remote_http_parity(tmp_path: Path) -> None:
    svc, tc, _ = _seed_project(tmp_path)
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
    assert len(cli.get_vault_fragility("proj-vis").safe_absorptions) == 8
    assert (
        cli.run_sample_proof("proj-vis", SampleProofReq(sample_data_mode="synthetic")).cache_status
        == "COMPUTED"
    )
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

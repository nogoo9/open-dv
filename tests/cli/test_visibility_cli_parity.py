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
from opendv.models import SampleProofReq
from opendv.models.grounding_ext import PinnedGlossaryRevision
from opendv.models.project import RevisionMetadata
from opendv.service._glossary_store import save_pinned_glossary
from tests.api.test_visibility_routes import _seed_project


def test_cli_visibility_in_process_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
        ["ontology", "concepts", "list", "--project", "proj-vis", "--limit", "10"],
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

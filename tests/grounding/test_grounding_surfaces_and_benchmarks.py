"""Consolidated CLI/REST/MCP grounding surfaces and arbitrary-domain benchmark/scale tests."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any
import httpx
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner
import opendv.service.bundles.zip_guard as zip_guard
from opendv.api.server import create_app
from opendv.cli.export_contracts import build_cli_spec
from opendv.cli.main import build_cli_app
from opendv.models import (
    AddConcept,
    ClientAdditiveOp,
    ColumnProfile,
    ConceptAttribute,
    ConceptTableBinding,
    ConnectorConfigPayload,
    ErrorCode,
    ExternalMapping,
    GroundingRequest,
    GroundingResponse,
    HarnessBudget,
    OntologyCommitReq,
    OntologyGroundReq,
    OpenDVError,
    ProjectInitReq,
    SourceAttachReq,
    SourceProfile,
    TableProfile,
)
from opendv.models.grounding import ColumnEvidence, GroundingPolicy, TableEvidence
from opendv.models.project import ProjectSettingsSnapshot, RevisionMetadata
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactPage,
    ProjectChangeSet,
    SourceMutation,
)
from opendv.models.sources import ColumnShapeStats
from opendv.project import ProjectService, SqliteProjectStore, SqliteRuntimeStore
from opendv.service._mcp_grounding_tool import coord_ground_columns
from opendv.service._mcp_ports import BrokerBudgetTracker, BrokerHoldCoordinator
from opendv.service._mcp_scout_tools import scout_inspect_table_profile
from opendv.service._mcp_tools import (
    BrokerToolContext,
    coord_propose_ontology_delta,
)
from opendv.service.app_service import OpenDVService
from opendv.service.workflows._discovery_wave_ops import make_json_write_op
from tests.cli._cli_test_helpers import run_loopback_api_server
from tests.helpers.fs_links import create_dir_link
from tests.helpers.mock_harness import DeterministicMockHarness, InMemoryRunEventSink, MockTurnScript
import ctypes
import hashlib
import io
import sqlite3
import time
import zipfile
import duckdb
import openpyxl  # type: ignore[import-untyped]
import yaml
from opendv.agents import AgentTurnRequest, AgentTurnResult
from tests.grounding._live_provider import live_provider, pinned_models, require_verified_provider
from opendv.agents.ports import RunEventSink, ScoutToolDispatcher
from opendv.grounding.providers.glossary import (
    MAX_GLOSSARY_BYTES,
    GlossaryKnowledgeSource,
    load_glossary,
    validate_glossary_references,
)
from opendv.grounding.structured import ColumnGroundingEngine
from opendv.modeling.models import VerifyDraftRequest
from opendv.models.events import GroundingReceipt
from opendv.models.grounding_ext import (
    CatalogDescriptionBundle,
    GlossaryCoverageStats,
    GlossaryDraftBundle,
    RawDescriptionEntry,
)
from opendv.models.grounding_packets import (
    BootstrapDraftOutput,
    BootstrapTermItem,
    RerankPacketBundle,
    RerankResultBundle,
)
from opendv.models.grounding_spi import (
    TableRerankAssignment,
    TableRerankResult,
)
from opendv.models.ontology import GraphAOntology
from opendv.models.policy import STEP4_DEFAULT_BUDGET
from opendv.models.vault_ir import (
    BusinessKeyPart,
    ColumnTriageEntry,
    DraftField,
    DraftHubSpec,
    DraftLinkSpec,
    DraftSatelliteSpec,
    DraftSourceBinding,
    DraftVaultIR,
    LinkParticipantSpec,
    map_sql_to_portable_type,
)
from opendv.models.wire_dtos_discovery import (
    GlossaryApproveReq,
    GlossaryBootstrapReq,
    GlossaryConfirmReq,
    HttpOntologyGroundReq,
    OntologyConstructReq,
)
from opendv.models.wire_dtos_vault import (
    StorageCompileReq,
    StorageTargetReq,
    VaultBuildReq,
)
from opendv.models import WorkspaceSettings
from opendv.service._glossary_store import get_staged_glossary_draft, list_pinned_glossaries
from opendv.service.bundles.exporter import export_project_bundle
from opendv.service.workflows._glossary_approval import (
    preview_glossary_coverage,
    validate_glossary_text_for_pin,
)
from opendv.service.workflows._glossary_bootstrap import bootstrap_glossary_phase_a
from opendv.service.workflows._glossary_packets import build_bootstrap_packets
from opendv.service.workflows._grounding_orchestrator import ground_columns_orchestrated
from opendv.service.workflows._grounding_projection import project_grounding_to_deltas
from opendv.service.workflows._ontology_deltas import compile_and_apply_deltas
from opendv.service.workflows.modeling_stateless import (
    profile_sources_stateless,
    verify_draft_stateless,
)
from opendv.service.workflows.ontology_stateless import (
    approve_glossary_draft_stateless,
    emit_bootstrap_packets_stateless,
    ground_stateless,
    project_stateless,
    validate_glossary_draft_stateless,
)
from opendv.sources._zip_xml_guard import validate_xlsx_source
from opendv.sources.containment import compute_pk_containment_overlaps_with_diagnostics
from opendv.sources.grounding_adapter import source_profiles_to_grounding_request
from opendv.sources.profiler import profile_source_with_metadata
from opendv.sources.sidecar_dict import parse_sidecar_dictionaries
from tests.api._api_test_helpers import wait_run_via_sse
from tests.grounding.benchmarks.arbitrary_domain_v1 import (
    DOMAIN_IDS,
    generate_all_domains,
    generate_domain_corpus,
    generate_scale_250_catalog,
)
from tests.parity._v2_parity_helpers import setup_isolated_env, snapshot_dir_mtimes

# ---------------------------------------------------------------------------
# Migrated from test_cli_rest_and_mcp_grounding.py
# ---------------------------------------------------------------------------

_FIBO_BASE = "https://spec.edmcouncil.org/fibo/ontology"

def _jcs_bytes(payload: dict[str, Any]) -> bytes:
    """Serialize dict as canonical RFC 8785 JCS UTF-8 bytes with zero trailing newline."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )

def _minimal_pack_dict(*, deprecated_bond: bool = False) -> dict[str, Any]:
    bond_uri = f"{_FIBO_BASE}/SEC/Debt/Bonds/Bond"
    acct_uri = f"{_FIBO_BASE}/FBC/Accounts/Account"
    return {
        "metadata": {
            "pack_id": "fibo-test-v2",
            "pack_schema_version": "2.0.0",
            "version": "2.0.0-test",
            "modules": ["BE", "FBC", "FND", "SEC"],
        },
        "classes": {
            bond_uri: {
                "uri": bond_uri,
                "label": "Bond",
                "definition": "A negotiable debt security obligation.",
                "module": "SEC",
                "synonyms": ["bond security", "fixed income bond", "bond_id"],
                "sub_class_of": [],
                "archetype": "entity",
                "deprecated": deprecated_bond,
                "replaced_by": acct_uri if deprecated_bond else None,
            },
            acct_uri: {
                "uri": acct_uri,
                "label": "Account",
                "definition": "A financial account maintaining balances.",
                "module": "FBC",
                "synonyms": ["account", "account_id"],
                "sub_class_of": [],
                "archetype": "entity",
                "deprecated": False,
                "replaced_by": None,
            },
        },
        "properties": {
            f"{_FIBO_BASE}/FBC/DebtAndEquities/Debt/hasMaturityDate": {
                "uri": f"{_FIBO_BASE}/FBC/DebtAndEquities/Debt/hasMaturityDate",
                "label": "maturity date",
                "definition": "Contractual date on which principal repayment is due.",
                "module": "FBC",
                "synonyms": ["maturity_date", "mat_dt"],
                "property_type": "DatatypeProperty",
                "domain": [bond_uri],
                "range": ["xsd:date"],
                "sub_property_of": [],
                "inverse_of": [],
                "is_functional": True,
                "is_inverse_functional": False,
                "deprecated": False,
            },
            f"{_FIBO_BASE}/SEC/Equities/EquityInstruments/hasCUSIP": {
                "uri": f"{_FIBO_BASE}/SEC/Equities/EquityInstruments/hasCUSIP",
                "label": "CUSIP identifier",
                "definition": "Nine-character North American security identifier.",
                "module": "SEC",
                "synonyms": ["cusip", "security_cusip"],
                "property_type": "DatatypeProperty",
                "domain": [bond_uri],
                "range": ["xsd:string"],
                "sub_property_of": [],
                "inverse_of": [],
                "is_functional": True,
                "is_inverse_functional": False,
                "deprecated": False,
            },
        },
        "relations": [],
        "individuals": {},
    }

def _sample_ground_req(
    table_name: str = "holdings",
    *,
    deterministic: bool = True,
) -> GroundingRequest:
    kwargs: dict[str, Any] = {
        "tables": [
            TableEvidence(
                table_id=f"tbl_{table_name}",
                table_name=table_name,
                columns=[
                    ColumnEvidence(
                        column_name="cusip",
                        data_type="VARCHAR",
                        is_pk=True,
                    ),
                    ColumnEvidence(
                        column_name="maturity_date",
                        data_type="DATE",
                    ),
                ],
            )
        ]
    }
    if deterministic:
        kwargs["policy"] = GroundingPolicy(mode="deterministic_only", skip_reason="nonlive_test")
    return GroundingRequest(**kwargs)

def _sample_table_profile(
    table_id: str,
    table_name: str,
    col_names: list[str],
    *,
    with_shape: bool = False,
) -> TableProfile:
    cols = []
    for idx, cname in enumerate(col_names):
        shape = (
            ColumnShapeStats(
                profiled_non_null_count=200 if cname == "cusip" else 20,
                distinct_ratio=0.95 if cname == "cusip" else 0.9,
                surrogate_kind="none",
                structural_patterns={"cusip": 1.0} if cname == "cusip" else {},
            )
            if with_shape
            else None
        )
        cols.append(
            ColumnProfile(
                col_name=cname,
                sql_type="DATE" if "date" in cname else "VARCHAR",
                nullable=False,
                null_ratio=0.0,
                is_pk=(idx == 0),
                distinct_count_est=20,
                sample_values=[],
                shape_stats=shape,
            )
        )
    return TableProfile(
        table_id=table_id,
        table_name=table_name,
        row_count_est=20,
        columns=cols,
    )

def _make_broker_ctx(
    tmp_path: Path,
    *,
    num_tables: int = 1,
    cols_per_table: int = 3,
    budget: HarnessBudget | None = None,
    with_shape: bool = False,
    discovery_mode: str = "incremental_new",
) -> tuple[BrokerToolContext, ProjectService]:
    opendv_home = tmp_path / ".opendv"
    rstore = SqliteRuntimeStore(opendv_home)
    psvc = ProjectService(SqliteProjectStore(opendv_home), rstore)
    view = psvc.init_project("p-gnd", "asset_management", ProjectSettingsSnapshot())
    src_muts: list[SourceMutation] = []
    art_writes = []
    for t_idx in range(num_tables):
        tid = f"tbl_{t_idx}"
        tname = "holdings" if t_idx == 0 else f"positions_{t_idx}"
        base_cols = ["cusip", "maturity_date", "account_id"]
        extra = [f"col_extra_{c}" for c in range(max(0, cols_per_table - len(base_cols)))]
        col_names = (base_cols + extra)[:cols_per_table]
        tbl = _sample_table_profile(tid, tname, col_names, with_shape=with_shape)
        src_muts.append(
            SourceMutation(
                action="upsert",
                source_id=f"src_{t_idx}",
                kind="csv",
                uri_or_filename=f"mem://{tname}.csv",
                connector_config={
                    "adapter_id": "csv",
                    "display_name": "csv",
                    "uri_or_path": f"mem://{tname}.csv",
                },
                status="READY_OFFLINE",
                table_count=1,
                page_count=0,
            )
        )
        art_writes.append(
            make_json_write_op(
                revision_id=f"sprof-src_{t_idx}",
                kind=ArtifactKind.SOURCE_PROFILE,
                key=f"src_{t_idx}",
                wave_id=view.open_wave_id,
                payload=SourceProfile(
                    source_id=f"src_{t_idx}",
                    schema_fingerprint=f"fp-{t_idx}-" + ("a" * 56),
                    table_count=1,
                    tables=[tbl],
                ),
                metadata=RevisionMetadata(actor="system", reason="seed broker test"),
            )
        )
    psvc.commit_changeset(
        ProjectChangeSet(
            project_id="p-gnd",
            required_lease_epoch=view.lease_fence_epoch,
            source_mutations=src_muts,
            artifact_writes=art_writes,
        )
    )
    sink = InMemoryRunEventSink()
    effective_budget = budget or HarnessBudget(
        max_turns=24, max_tokens=300_000, timeout_seconds=600, max_broker_calls=64
    )
    ctx = BrokerToolContext(
        project_id="p-gnd",
        run_id="run4-test-1",
        project_service=psvc,
        runtime_store=rstore,
        bm25_matcher=None,
        budget_tracker=BrokerBudgetTracker(budget=effective_budget),
        hold_coord=BrokerHoldCoordinator(
            project_id="p-gnd",
            run_id="run4-test-1",
            event_sink=sink,
        ),
        discovery_mode=discovery_mode,  # type: ignore[arg-type]
        wave_id=view.open_wave_id,
    )
    return ctx, psvc

def _make_service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> OpenDVService:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    local_app = tmp_path / "localapp"
    local_app.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OPENDV_HOME", str(ws / ".opendv"))
    monkeypatch.setenv("LOCALAPPDATA", str(local_app))
    monkeypatch.setenv("XDG_DATA_HOME", str(local_app))
    return OpenDVService(ws, state_dir=local_app / "opendv")

def test_cli_spec_has_75_subcommands_including_ground_and_fibo_sync() -> None:
    spec = build_cli_spec()
    subcommands = spec["subcommands"]
    assert len(subcommands) >= 90
    by_cmd = {" ".join(entry["path"]): entry for entry in subcommands}
    assert by_cmd["ontology ground"]["http_method"] == "POST"
    assert by_cmd["ontology ground"]["http_route"] == "/api/v1/ontology/ground"
    assert by_cmd["ontology fibo-sync"]["http_method"] is None
    assert by_cmd["ontology fibo-sync"]["http_route"] is None
    assert by_cmd["ontology spec"]["http_method"] is None
    assert by_cmd["ontology project"]["http_method"] is None
    assert by_cmd["ontology glossary"]["http_method"] == "POST"
    assert (
        by_cmd["ontology glossary"]["http_route"]
        == "/api/v1/projects/{project_id}/ontology/glossary/bootstrap"
    )
    assert by_cmd["ontology accountability"]["http_method"] == "GET"
    assert (
        by_cmd["ontology accountability"]["http_route"]
        == "/api/v1/projects/{project_id}/ontology/accountability"
    )

def test_cli_ontology_ground_input_glossary_plain_and_validation_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = _make_service(tmp_path, monkeypatch)
    req_path = svc.workspace_root / "ground_req.json"
    req_path.write_text(
        _sample_ground_req(deterministic=False).model_dump_json(exclude_defaults=True),
        encoding="utf-8",
    )
    glossary_path = svc.workspace_root / "glossary.yaml"
    glossary_path.write_text(
        "version: 1\n"
        "terms:\n"
        "  cusip:\n"
        "    label: CUSIP Security Identifier\n"
        "    definition: Unique security CUSIP code.\n"
        "    aliases: [cusip]\n",
        encoding="utf-8",
    )

    runner = CliRunner()
    app = build_cli_app()

    # Plain-text table output + glossary knowledge source
    res_plain = runner.invoke(
        app,
        [
            "ontology",
            "ground",
            "--input",
            str(req_path),
            "--knowledge-source",
            "glossary",
            "--glossary",
            str(glossary_path),
            "--mode",
            "deterministic_only",
            "--skip-reason",
            "plain_table_smoke",
        ],
    )
    assert res_plain.exit_code == 0, res_plain.stdout
    assert "cusip" in res_plain.stdout
    assert "Top Match" in res_plain.stdout
    assert "\x1b[" not in res_plain.stdout

    # --json deterministic_only with --skip-reason
    res_json = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "ground",
            "--input",
            str(req_path),
            "--mode",
            "deterministic_only",
            "--skip-reason",
            "ci_smoke_check",
        ],
    )
    assert res_json.exit_code == 0, res_json.stdout
    envelope = json.loads(res_json.stdout)
    assert envelope["ok"] is True
    assert envelope["data"]["mode_used"] == "deterministic_only"
    assert len(envelope["data"]["tables"]) == 1

    # XOR errors: neither --project nor --input, or both
    res_neither = runner.invoke(app, ["--json", "ontology", "ground"])
    assert res_neither.exit_code != 0
    assert json.loads(res_neither.stdout)["error_code"] == "SYNTAX_INVALID_ARGUMENT"

    res_both = runner.invoke(
        app,
        ["--json", "ontology", "ground", "--project", "p1", "--input", str(req_path)],
    )
    assert res_both.exit_code != 0
    assert json.loads(res_both.stdout)["error_code"] == "SYNTAX_INVALID_ARGUMENT"

    # Missing input file -> RESOURCE_NOT_FOUND
    res_missing = runner.invoke(
        app, ["--json", "ontology", "ground", "--input", str(svc.workspace_root / "missing.json")]
    )
    assert res_missing.exit_code != 0
    assert json.loads(res_missing.stdout)["error_code"] == "RESOURCE_NOT_FOUND"

    # Blank --skip-reason under deterministic_only -> SYNTAX_INVALID_ARGUMENT
    res_blank_skip = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "ground",
            "--input",
            str(req_path),
            "--mode",
            "deterministic_only",
            "--skip-reason",
            "   ",
        ],
    )
    assert res_blank_skip.exit_code != 0
    assert json.loads(res_blank_skip.stdout)["error_code"] == "SYNTAX_INVALID_ARGUMENT"

    # Non-empty --skip-reason under agentic -> SYNTAX_INVALID_ARGUMENT
    res_conflict_mode = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "ground",
            "--input",
            str(req_path),
            "--mode",
            "agentic",
            "--skip-reason",
            "should_not_be_set",
        ],
    )
    assert res_conflict_mode.exit_code != 0
    assert json.loads(res_conflict_mode.stdout)["error_code"] == "SYNTAX_INVALID_ARGUMENT"

def test_cli_ontology_ground_project_and_remote_loopback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # httpx 0.28.x rejects bracketed IPv6 entries like "[::1]" inside NO_PROXY
    raw_no_proxy = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
    clean_hosts = [
        h.strip() for h in raw_no_proxy.split(",") if h.strip() and h.strip() != "[::1]"
    ]
    for required_host in ("127.0.0.1", "localhost", "::1"):
        if required_host not in clean_hosts:
            clean_hosts.append(required_host)
    clean_no_proxy = ",".join(clean_hosts)
    monkeypatch.setenv("NO_PROXY", clean_no_proxy)
    monkeypatch.setenv("no_proxy", clean_no_proxy)

    svc = _make_service(tmp_path, monkeypatch)
    monkeypatch.chdir(svc.workspace_root)
    proj = svc.init_project(
        ProjectInitReq(project_id="cli-gnd-proj", domain_namespace="asset_management")
    )
    csv_path = svc.workspace_root / "bond_book.csv"
    csv_path.write_text(
        "cusip,maturity_date\n037833100,2030-05-15\n594918104,2031-06-01\n",
        encoding="utf-8",
    )
    svc.attach_source(
        proj.project_id, SourceAttachReq(kind="csv", uri_or_filename="bond_book.csv")
    )

    runner = CliRunner()
    app = build_cli_app()
    with run_loopback_api_server(svc) as base_url:
        res_remote = runner.invoke(
            app,
            [
                "--json",
                "--api-url",
                base_url,
                "ontology",
                "ground",
                "--project",
                proj.project_id,
                "--mode",
                "deterministic_only",
                "--skip-reason",
                "remote_loopback_test",
            ],
        )
        assert res_remote.exit_code == 0, res_remote.stdout
        data = json.loads(res_remote.stdout)["data"]
        assert data["tables"][0]["columns"][0]["column_name"] == "cusip"

def test_execute_ground_ontology_bumps_and_restores_remote_timeout() -> None:
    from opendv.cli._client_grounding import execute_ground_ontology

    seen_timeouts: list[float] = []

    class _FakeResp:
        def __init__(self, body: dict[str, Any]) -> None:
            self._body = body

        def json(self) -> dict[str, Any]:
            return self._body

    class _FakeRemoteClient:
        is_remote = True
        timeout_seconds = 120.0

        def service(self) -> Any:
            raise AssertionError("service() should not be called in remote mode")

        def _http(
            self,
            method: str,
            path: str,
            *,
            json_body: Any = None,
        ) -> _FakeResp:
            assert method == "POST"
            assert path == "/api/v1/ontology/ground"
            seen_timeouts.append(self.timeout_seconds)
            if json_body.get("project_id") == "fail":
                raise RuntimeError("boom")
            return _FakeResp(
                {
                    "knowledge_source_id": "fibo",
                    "knowledge_source_version": "2.0.0",
                    "knowledge_source_sha256": "a" * 64,
                    "engine_version": "2.0.0",
                    "mode_used": "deterministic_only",
                    "skip_reason": "unit",
                    "tables": [],
                }
            )

    client = _FakeRemoteClient()
    req = OntologyGroundReq(project_id="ok")
    resp = execute_ground_ontology(client, req)
    assert resp.knowledge_source_id == "fibo"
    assert seen_timeouts == [900.0]
    assert client.timeout_seconds == 120.0

    with pytest.raises(RuntimeError, match="boom"):
        execute_ground_ontology(client, OntologyGroundReq(project_id="fail"))
    assert seen_timeouts == [900.0, 900.0]
    assert client.timeout_seconds == 120.0

def test_cli_ontology_ground_input_does_not_create_workspace_opendv_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    local_app = tmp_path / "localapp"
    local_app.mkdir(parents=True, exist_ok=True)
    opendv_home = ws / ".opendv"
    monkeypatch.setenv("OPENDV_HOME", str(opendv_home))
    monkeypatch.setenv("LOCALAPPDATA", str(local_app))
    monkeypatch.setenv("XDG_DATA_HOME", str(local_app))
    monkeypatch.setenv("XDG_STATE_HOME", str(local_app))
    monkeypatch.chdir(ws)

    req_path = ws / "ground_req.json"
    req_path.write_text(_sample_ground_req().model_dump_json(), encoding="utf-8")

    runner = CliRunner()
    app = build_cli_app()
    res = runner.invoke(
        app,
        ["--json", "ontology", "ground", "--input", str(req_path)],
    )
    assert res.exit_code == 0, res.stdout
    payload = json.loads(res.stdout)
    assert payload["ok"] is True
    assert payload["data"]["mode_used"] == "deterministic_only"
    assert not opendv_home.exists()

def test_cli_ontology_fibo_sync_local_drift_repin_and_remote_reject(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = _make_service(tmp_path, monkeypatch)
    monkeypatch.chdir(svc.workspace_root)
    proj = svc.init_project(
        ProjectInitReq(project_id="sync-proj", domain_namespace="asset_management")
    )
    bond_uri = f"{_FIBO_BASE}/SEC/Debt/Bonds/Bond"
    acct_uri = f"{_FIBO_BASE}/FBC/Accounts/Account"

    pack_v1 = tmp_path / "pack_v1.json"
    pack_v1.write_bytes(_jcs_bytes(_minimal_pack_dict(deprecated_bond=False)))

    runner = CliRunner()
    app = build_cli_app()
    res_install = runner.invoke(
        app,
        ["--json", "ontology", "fibo-sync", "--pack-file", str(pack_v1), "--tag", "v2026q1"],
    )
    assert res_install.exit_code == 0, res_install.stdout
    sha_v1 = json.loads(res_install.stdout)["data"]["pack_sha256"]

    svc.commit_ontology(
        proj.project_id,
        OntologyCommitReq(
            operations=[
                AddConcept(
                    concept_uri="urn:opendv:asset_management:bond",
                    concept_name="Bond",
                    description="Debt security",
                    key_authority_tier="TIER_1_GLOBAL_STANDARD",
                    external_mappings=[
                        ExternalMapping(
                            standard_uri=bond_uri,
                            reference_pack_id="fibo-test-v2",
                            reference_pack_sha256=sha_v1,
                            mapping_type="skos:exactMatch",
                            confidence=Decimal("0.9000"),
                        )
                    ],
                    table_bindings=[
                        ConceptTableBinding(
                            source_id="src_1",
                            table_id="tbl_1",
                            col_name="cusip",
                        )
                    ],
                    attributes=[
                        ConceptAttribute(
                            name="cusip",
                            logical_type="UTF8_STRING",
                            sql_type_hint="VARCHAR",
                            nullable=False,
                            is_business_key=True,
                            is_pii=False,
                        )
                    ],
                )
            ],
            base_revision_id=proj.active_ontology_rev_id,
            rationale="seed for fibo-sync",
        ),
    )

    pack_v2 = tmp_path / "pack_v2.json"
    pack_v2.write_bytes(_jcs_bytes(_minimal_pack_dict(deprecated_bond=True)))
    res_repin = runner.invoke(
        app,
        [
            "ontology",
            "fibo-sync",
            "--pack-file",
            str(pack_v2),
            "--tag",
            "v2026q2",
            "--check-project",
            proj.project_id,
            "--apply-repin",
        ],
    )
    assert res_repin.exit_code == 0, res_repin.stdout
    assert "deprecated_with_replacement" in res_repin.stdout
    assert "repin_deltas_applied=1" in res_repin.stdout

    bundle = svc.get_ontology_bundle(proj.project_id)
    assert bundle.ontology.concepts[0].external_mappings[0].standard_uri == acct_uri

    res_empty = runner.invoke(app, ["--json", "ontology", "fibo-sync"])
    assert res_empty.exit_code != 0
    assert json.loads(res_empty.stdout)["error_code"] == "SYNTAX_INVALID_ARGUMENT"

    res_repin_only = runner.invoke(app, ["--json", "ontology", "fibo-sync", "--apply-repin"])
    assert res_repin_only.exit_code != 0
    assert json.loads(res_repin_only.stdout)["error_code"] == "SYNTAX_INVALID_ARGUMENT"

    res_remote = runner.invoke(
        app,
        [
            "--json",
            "--api-url",
            "http://127.0.0.1:9999",
            "ontology",
            "fibo-sync",
            "--check-project",
            "p",
        ],
    )
    assert res_remote.exit_code != 0
    assert json.loads(res_remote.stdout)["error_code"] == "SYNTAX_INVALID_ARGUMENT"

def test_rest_ground_asset_path_security_and_pre_read_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = _make_service(tmp_path, monkeypatch)
    app = create_app(service=svc)
    client = TestClient(app)

    outside_file = tmp_path / "outside_pack.json"
    outside_file.write_bytes(_jcs_bytes(_minimal_pack_dict()))
    ws_pack = svc.workspace_root / "custom_pack.json"
    ws_pack.write_bytes(_jcs_bytes(_minimal_pack_dict()))

    expected_pack_sha = hashlib.sha256(ws_pack.read_bytes()).hexdigest()
    ok_resp = client.post(
        "/api/v1/ontology/ground",
        json={
            "request": _sample_ground_req().model_dump(mode="json"),
            "fibo_pack": str(ws_pack),
        },
    )
    assert ok_resp.status_code == 200, ok_resp.text
    assert ok_resp.json()["knowledge_source_sha256"] == expected_pack_sha

    # Remote Host header with non-null asset path -> 403 LOOPBACK_ORIGIN_FORBIDDEN
    remote_resp = client.post(
        "/api/v1/ontology/ground",
        headers={"Host": "example.com"},
        json={
            "request": _sample_ground_req().model_dump(mode="json"),
            "fibo_pack": str(ws_pack),
        },
    )
    assert remote_resp.status_code == 403
    assert remote_resp.json()["error_code"] == "LOOPBACK_ORIGIN_FORBIDDEN"

    # Loopback outside workspace/packs root -> 403 LOOPBACK_ORIGIN_FORBIDDEN
    outside_resp = client.post(
        "/api/v1/ontology/ground",
        json={
            "request": _sample_ground_req().model_dump(mode="json"),
            "fibo_pack": str(outside_file),
        },
    )
    assert outside_resp.status_code == 403
    assert outside_resp.json()["error_code"] == "LOOPBACK_ORIGIN_FORBIDDEN"

    # Missing file inside workspace -> 404 RESOURCE_NOT_FOUND
    missing_resp = client.post(
        "/api/v1/ontology/ground",
        json={
            "request": _sample_ground_req().model_dump(mode="json"),
            "knowledge_source": "glossary",
            "glossary_path": str(svc.workspace_root / "nope.yaml"),
        },
    )
    assert missing_resp.status_code == 404, missing_resp.text
    assert missing_resp.json()["error_code"] == "RESOURCE_NOT_FOUND"

    # Syntax-forbidden paths (UNC, ADS, drive-relative, .., Windows reserved COM1, control char) -> 400
    for bad_path in (
        r"\\server\share\pack.json",
        str(ws_pack) + ":stream",
        "C:rel.json",
        "C:",
        "../outside_pack.json",
        "COM1.json",
        "bad\x07.json",
    ):
        r = client.post(
            "/api/v1/ontology/ground",
            json={
                "request": _sample_ground_req().model_dump(mode="json"),
                "fibo_pack": bad_path,
            },
        )
        assert r.status_code == 400, (bad_path, r.text)
        assert r.json()["error_code"] == "SYNTAX_INVALID_ARGUMENT"

    # Symlink/junction INSIDE workspace root (target also inside workspace) -> 400 SYNTAX_INVALID_ARGUMENT
    sym_target = svc.workspace_root / "sym_inside_target"
    sym_target.mkdir(parents=True, exist_ok=True)
    (sym_target / "pack.json").write_bytes(_jcs_bytes(_minimal_pack_dict()))
    sym_dir = svc.workspace_root / "sym_inside_link"
    create_dir_link(sym_dir, sym_target)
    sym_inside = client.post(
        "/api/v1/ontology/ground",
        json={
            "request": _sample_ground_req().model_dump(mode="json"),
            "fibo_pack": str(sym_dir / "pack.json"),
        },
    )
    assert sym_inside.status_code == 400
    assert sym_inside.json()["error_code"] == "SYNTAX_INVALID_ARGUMENT"

    # Oversized glossary (> 2 MB) -> 400 SYNTAX_INVALID_ARGUMENT
    big_glossary = svc.workspace_root / "big_glossary.yaml"
    big_glossary.write_bytes(b"a" * (2 * 1024 * 1024 + 10))
    big_resp = client.post(
        "/api/v1/ontology/ground",
        json={
            "request": _sample_ground_req().model_dump(mode="json"),
            "knowledge_source": "glossary",
            "glossary_path": str(big_glossary),
        },
    )
    assert big_resp.status_code == 400, big_resp.text
    assert big_resp.json()["error_code"] == "SYNTAX_INVALID_ARGUMENT"

def test_rest_ground_allows_symlink_above_workspace_root_r5_m1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R5-M1: A symlinked/junction parent directory ABOVE workspace_root must not fail containment."""
    alias_parent = tmp_path / "alias_root"
    real_parent = tmp_path / "real_root"
    ws_real = real_parent / "ws"
    ws_real.mkdir(parents=True, exist_ok=True)
    create_dir_link(alias_parent, real_parent)
    ws_alias = alias_parent / "ws"
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OPENDV_HOME", str(state_dir))

    pack_real = ws_real / "pack.json"
    pack_real.write_bytes(_jcs_bytes(_minimal_pack_dict()))

    svc = OpenDVService(ws_alias, state_dir=state_dir)
    monkeypatch.setenv("OPENDV_WORKSPACE_ROOTS", str(ws_alias))
    app = create_app(service=svc)
    client = TestClient(app)

    resp = client.post(
        "/api/v1/ontology/ground",
        json={
            "request": _sample_ground_req().model_dump(mode="json"),
            "fibo_pack": str(ws_alias / "pack.json"),
        },
    )
    assert resp.status_code == 200, resp.text

@pytest.mark.asyncio
async def test_rest_ground_default_env_raw_workspace_root_and_defensive_hardening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R5-M1 default-env symlink-above-root via raw_workspace_root + inside-root 400 + hardening."""
    from opendv.models.grounding import (
        CandidateMapping,
        ColumnGroundingResult,
        ConfidenceInterval,
        InferredValueProfile,
        SemanticContext,
        TableGroundingResult,
    )
    from opendv.service._mcp_grounding_tool import _mint_receipts_for_response
    from opendv.service._mcp_tools import _derive_grounding_path

    alias_parent = tmp_path / "alias_default"
    real_parent = tmp_path / "real_default"
    ws_real = real_parent / "ws"
    (ws_real / "inside_real").mkdir(parents=True, exist_ok=True)
    create_dir_link(alias_parent, real_parent)
    ws_alias = alias_parent / "ws"
    inside_junc = ws_real / "inside_junc"
    create_dir_link(inside_junc, ws_real / "inside_real")
    state_dir = tmp_path / "state_default"
    state_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OPENDV_HOME", str(state_dir))
    monkeypatch.delenv("OPENDV_WORKSPACE_ROOTS", raising=False)

    (ws_real / "pack.json").write_bytes(_jcs_bytes(_minimal_pack_dict()))
    (ws_real / "inside_real" / "pack.json").write_bytes(_jcs_bytes(_minimal_pack_dict()))

    svc = OpenDVService(ws_alias, state_dir=state_dir)
    assert svc.raw_workspace_root == ws_alias
    assert svc.workspace_root == ws_real.resolve()
    client = TestClient(create_app(service=svc))

    ok_above = client.post(
        "/api/v1/ontology/ground",
        json={
            "request": _sample_ground_req().model_dump(mode="json"),
            "fibo_pack": str(ws_alias / "pack.json"),
        },
    )
    assert ok_above.status_code == 200, ok_above.text

    bad_inside = client.post(
        "/api/v1/ontology/ground",
        json={
            "request": _sample_ground_req().model_dump(mode="json"),
            "fibo_pack": str(ws_alias / "inside_junc" / "pack.json"),
        },
    )
    assert bad_inside.status_code == 400, bad_inside.text
    assert bad_inside.json()["error_code"] == "SYNTAX_INVALID_ARGUMENT"

    # Hardening 1: _mint_receipts_for_response must not mint receipts on AMBIGUOUS/unverified_masked_values
    ctx, _ = _make_broker_ctx(tmp_path / "ambig_broker", num_tables=1, cols_per_table=1)
    ambig_resp = GroundingResponse(
        knowledge_source_id="fibo-core",
        knowledge_source_version="2.0.0",
        knowledge_source_sha256="a" * 64,
        engine_version="2.0",
        mode_used="symbolic_only",
        tables=[
            TableGroundingResult(
                table_id="tbl_0",
                table_name="holdings",
                columns=[
                    ColumnGroundingResult(
                        table_name="holdings",
                        column_name="cusip",
                        status="AMBIGUOUS",
                        review_reason="unverified_masked_values",
                        no_match_probability=0.1,
                        steward_summary="Masked values require review",
                        execution_mode_used="symbolic_only",
                        selection_rule_applied="calibrator_top1",
                        inferred_value_profile=InferredValueProfile(
                            observed_sample_count=10,
                            non_null_count=10,
                            masked_count=10,
                            declared_logical_type="UTF8_STRING",
                            inferred_logical_type="UTF8_STRING",
                            type_confidence=1.0,
                            shape=ColumnShapeStats(profiled_non_null_count=0, distinct_ratio=0.0),
                        ),
                        choices=[
                            CandidateMapping(
                                rank=1,
                                entry_id=f"{_FIBO_BASE}/SEC/Debt/Bonds/Bond",
                                label="Bond",
                                entry_kind="class",
                                origin_kind="reference_standard",
                                suggested_predicate="skos:exactMatch",
                                confidence=ConfidenceInterval(
                                    point=0.82,
                                    lower=0.40,
                                    upper=0.96,
                                    level=0.90,
                                    calibration_mode="analytic_logit_normal",
                                ),
                                semantic_context=SemanticContext(archetype="entity"),
                            )
                        ],
                    )
                ],
            )
        ],
    )
    minted_resp, minted_rcpts = _mint_receipts_for_response(
        ctx,
        ambig_resp,
        table_id_map={"tbl_0": "tbl_0"},
        table_fp_map={"tbl_0": "fp-0-" + ("a" * 56)},
        wave_id="wave-1",
    )
    assert minted_resp.tables[0].columns[0].grounding_receipt_id is None
    assert minted_rcpts == {}

    # Hardening 2: _derive_grounding_path prefers PATH_A1 over PATH_A2 regardless of mapping order
    op_mixed = AddConcept(
        concept_uri="urn:opendv:am:Mixed",
        concept_name="Mixed",
        description="Mixed mappings",
        key_authority_tier="TIER_1_GLOBAL_STANDARD",
        external_mappings=[
            ExternalMapping(
                standard_uri=f"{_FIBO_BASE}/FBC/Accounts/Account",
                reference_pack_id="fibo-core",
                reference_pack_sha256="a" * 64,
                mapping_type="skos:closeMatch",
                confidence=Decimal("0.7000"),
            ),
            ExternalMapping(
                standard_uri=f"{_FIBO_BASE}/SEC/Debt/Bonds/Bond",
                reference_pack_id="fibo-core",
                reference_pack_sha256="a" * 64,
                mapping_type="skos:exactMatch",
                confidence=Decimal("0.9000"),
            ),
        ],
    )
    assert _derive_grounding_path(op_mixed) == "PATH_A1"

    # Hardening 3: DiscoveryService.ground_ontology handles mixed structured CSV + markdown sources
    svc2 = _make_service(tmp_path / "doc_none", monkeypatch)
    p2 = svc2.init_project(ProjectInitReq(project_id="doc-none", domain_namespace="am"))
    csv_f = svc2.workspace_root / "t.csv"
    csv_f.write_text("cusip\n037833100\n", encoding="utf-8")
    svc2.attach_source(p2.project_id, SourceAttachReq(kind="csv", uri_or_filename="t.csv"))
    doc_f = svc2.workspace_root / "notes.md"
    doc_f.write_text("# Domain Notes\nBond identifiers.\n", encoding="utf-8")
    svc2.attach_source(
        p2.project_id, SourceAttachReq(kind="markdown", uri_or_filename="notes.md")
    )
    doc_none_resp = await svc2.ground_ontology(
        OntologyGroundReq(
            project_id=p2.project_id,
            policy=GroundingPolicy(mode="deterministic_only", skip_reason="profile_none_guard"),
        )
    )
    assert len(doc_none_resp.tables) == 1
    assert len(doc_none_resp.documents) == 1

@pytest.mark.asyncio
async def test_rest_ground_caps_tables_columns_and_semaphore_concurrency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = _make_service(tmp_path, monkeypatch)
    monkeypatch.chdir(svc.workspace_root)
    proj = svc.init_project(
        ProjectInitReq(project_id="cap-proj", domain_namespace="asset_management")
    )
    tables = [_sample_table_profile(f"t_{i}", f"table_{i}", ["cusip"]) for i in range(51)]
    cap_view = svc.project_service.get_project_view(proj.project_id)
    cap_cfg = ConnectorConfigPayload(
        adapter_id="csv",
        display_name="csv",
        uri_or_path="mem://many.csv",
        options={},
    )
    cap_prof = SourceProfile(
        source_id="src_many",
        schema_fingerprint="c" * 64,
        table_count=51,
        tables=tables,
    )
    svc.project_service.commit_changeset(
        ProjectChangeSet(
            project_id=proj.project_id,
            required_lease_epoch=cap_view.lease_fence_epoch,
            source_mutations=[
                SourceMutation(
                    action="upsert",
                    source_id="src_many",
                    kind="csv",
                    uri_or_filename="mem://many.csv",
                    binary_sha256="b" * 64,
                    connector_config=cap_cfg.model_dump(mode="json"),
                    status="READY_OFFLINE",
                    table_count=51,
                    page_count=0,
                    tables_index=[],
                    approved_scan_pages=[],
                )
            ],
            artifact_writes=[
                make_json_write_op(
                    revision_id="sprof-src_many-1",
                    kind=ArtifactKind.SOURCE_PROFILE,
                    key="src_many",
                    wave_id=cap_view.open_wave_id,
                    payload=cap_prof,
                    metadata=RevisionMetadata(actor="system", reason="seed 51 tables"),
                )
            ],
        )
    )
    ok_51 = await svc.ground_ontology(
        OntologyGroundReq(
            project_id=proj.project_id,
            policy=GroundingPolicy(mode="deterministic_only", skip_reason="cap_check_51"),
        )
    )
    assert len(ok_51.tables) == 51

    too_many_tables = [_sample_table_profile(f"t_{i}", f"table_{i}", ["cusip"]) for i in range(1001)]
    too_many_prof = SourceProfile(
        source_id="src_too_many",
        schema_fingerprint="e" * 64,
        table_count=1001,
        tables=too_many_tables,
    )
    cap_view_2 = svc.project_service.get_project_view(proj.project_id)
    svc.project_service.commit_changeset(
        ProjectChangeSet(
            project_id=proj.project_id,
            required_lease_epoch=cap_view_2.lease_fence_epoch,
            source_mutations=[
                SourceMutation(
                    action="upsert",
                    source_id="src_too_many",
                    kind="csv",
                    uri_or_filename="mem://too_many.csv",
                    binary_sha256="d" * 64,
                    connector_config=ConnectorConfigPayload(
                        adapter_id="csv",
                        display_name="csv",
                        uri_or_path="mem://too_many.csv",
                        options={},
                    ).model_dump(mode="json"),
                    status="READY_OFFLINE",
                    table_count=1001,
                    page_count=0,
                    tables_index=[],
                    approved_scan_pages=[],
                )
            ],
            artifact_writes=[
                make_json_write_op(
                    revision_id="sprof-src_too_many-1",
                    kind=ArtifactKind.SOURCE_PROFILE,
                    key="src_too_many",
                    wave_id=cap_view_2.open_wave_id,
                    payload=too_many_prof,
                    metadata=RevisionMetadata(actor="system", reason="seed 1001 tables"),
                )
            ],
        )
    )
    with pytest.raises(OpenDVError) as exc_info:
        await svc.ground_ontology(OntologyGroundReq(project_id=proj.project_id))
    assert exc_info.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    active = 0
    max_active = 0

    async def _slow_turn(_req: Any) -> None:
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.05)
        active -= 1

    def _abstain_rerank(req: Any) -> MockTurnScript:
        from opendv.models.grounding_spi import TableRerankAssignment, TableRerankResult

        assignments: list[TableRerankAssignment] = []
        for ln in req.prompt.splitlines():
            s = ln.strip()
            if s.startswith("{"):
                payload = json.loads(s)
                for col_item in payload.get("columns", []):
                    assignments.append(
                        TableRerankAssignment(
                            column_name=col_item["column_name"],
                            table_id=col_item.get("table_id") or "tbl_holdings",
                            signature_id=col_item.get("signature_id"),
                            selected_index=None,
                            abstain=True,
                            confidence=0.0,
                            rationale="semaphore concurrency check",
                        )
                    )
        return MockTurnScript(structured_output=TableRerankResult(assignments=assignments))

    sem_ws = tmp_path / "sem_ws"
    sem_ws.mkdir(parents=True, exist_ok=True)
    sem_svc = OpenDVService(
        sem_ws,
        state_dir=tmp_path / "sem_state",
        harness=DeterministicMockHarness(on_turn=_slow_turn, selector=_abstain_rerank),
    )
    try:
        sem_app = create_app(service=sem_svc)
        transport = httpx.ASGITransport(app=sem_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as ac:
            body = {"request": _sample_ground_req(deterministic=False).model_dump(mode="json")}
            responses = await asyncio.gather(
                *[ac.post("/api/v1/ontology/ground", json=body) for _ in range(8)]
            )
        assert all(r.status_code == 200 for r in responses), [
            (r.status_code, r.text) for r in responses
        ]
        assert 1 <= max_active <= 4
    finally:
        sem_svc.close()

def test_mcp_ground_columns_receipts_offset_cascade_and_budget(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx, psvc = _make_broker_ctx(
        tmp_path / "b_main", num_tables=2, cols_per_table=3, with_shape=True
    )
    res = coord_ground_columns(
        ctx,
        table_ids=["tbl_0"],
        steward_notes={"tbl_0.cusip": "North American CUSIP security identifier"},
        max_choices=3,
    )
    assert len(res["tables"]) == 1
    tbl = res["tables"][0]
    assert tbl["table_id"] == "tbl_0"
    assert tbl["columns"][0]["execution_mode_used"] in {"symbolic_fast_path", "symbolic_only"}
    receipt_id = tbl["columns"][0]["grounding_receipt_id"]
    assert receipt_id

    # Receipts are minted server-side as GROUNDING_RECEIPT artifacts with provenance="server_verified"
    receipts = psvc.list_artifacts(
        "p-gnd", kind=ArtifactKind.GROUNDING_RECEIPT, include_payload=True
    ).items
    assert len(receipts) >= 1
    assert all((r.payload or {})["provenance"] == "server_verified" for r in receipts)
    matching = [
        r.payload for r in receipts if r.payload is not None and r.payload["receipt_id"] == receipt_id
    ]
    assert len(matching) == 1 and matching[0] is not None

    # Propose ontology delta referencing minted receipt + verify grounding_path derived
    delta_resp = coord_propose_ontology_delta(
        ctx,
        [
            ClientAdditiveOp(
                op=AddConcept(
                    concept_uri="urn:opendv:asset_management:bond_holding",
                    concept_name="Bond Holding",
                    description="Holding mapped via FIBO ground_columns",
                    key_authority_tier="TIER_2_ENTERPRISE_SOR",
                    external_mappings=[
                        ExternalMapping(
                            standard_uri=matching[0]["standard_uri"],
                            reference_pack_id=matching[0]["reference_pack_id"],
                            reference_pack_sha256=matching[0]["reference_pack_sha256"],
                            mapping_type=matching[0]["mapping_type"],
                            confidence=Decimal(str(matching[0]["confidence"])),
                            grounding_receipt_id=receipt_id,
                        )
                    ],
                    table_bindings=[
                        ConceptTableBinding(
                            source_id="src_0",
                            table_id="tbl_0",
                            col_name="cusip",
                        )
                    ],
                    attributes=[
                        ConceptAttribute(
                            name="cusip",
                            logical_type="UTF8_STRING",
                            sql_type_hint="VARCHAR",
                            nullable=False,
                            is_business_key=True,
                            is_pii=False,
                        )
                    ],
                )
            )
        ],
    )
    assert delta_resp.staged_count == 1
    staged_revs = psvc.list_artifacts(
        "p-gnd", kind=ArtifactKind.STAGED_CANDIDATE, include_payload=True
    ).items
    assert (staged_revs[-1].payload or {})["grounding_path"] in {
        "PATH_A1",
        "PATH_A2",
        "PATH_B1",
        "PATH_B2",
    }

    # column_offset > 0 on multi-table scope -> SYNTAX_INVALID_ARGUMENT
    with pytest.raises(OpenDVError) as exc_multi:
        coord_ground_columns(ctx, table_ids=None, column_offset=1)
    assert exc_multi.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    # column_offset > 0 on single table slices cleanly while still grounding all columns
    sliced = coord_ground_columns(ctx, table_ids=["tbl_0"], column_offset=1)
    assert [c["column_name"] for c in sliced["tables"][0]["columns"]] == [
        "maturity_date",
        "account_id",
    ]

    # 5-stage <= 64 KB cascade (test with tighter max_tool_payload_bytes to exercise all stages)
    tight_budget = HarnessBudget(
        max_turns=24,
        max_tokens=300_000,
        timeout_seconds=600,
        max_broker_calls=64,
        max_tool_payload_bytes=2200,
    )
    ctx_tight, _ = _make_broker_ctx(
        tmp_path / "b_tight", num_tables=2, cols_per_table=8, budget=tight_budget
    )
    cascaded = coord_ground_columns(ctx_tight)
    encoded_bytes = len(json.dumps(cascaded, default=str, separators=(",", ":")).encode("utf-8"))
    assert encoded_bytes <= 2200
    assert len(cascaded["tables"]) == 1
    assert cascaded["truncated_table_ids"] == ["tbl_1"]
    assert cascaded["tables"][0]["next_column_offset"] == len(cascaded["tables"][0]["columns"])

    # Exceeding budget.max_broker_calls -> UNCERTIFIED_DRAFT
    exhausted_ctx, _ = _make_broker_ctx(
        tmp_path / "b_exh",
        num_tables=1,
        cols_per_table=2,
        budget=HarnessBudget(
            max_turns=24, max_tokens=300_000, timeout_seconds=600, max_broker_calls=1
        ),
    )
    coord_ground_columns(exhausted_ctx, table_ids=["tbl_0"])
    with pytest.raises(OpenDVError) as exc_budget:
        coord_ground_columns(exhausted_ctx, table_ids=["tbl_0"])
    assert exc_budget.value.error_code == ErrorCode.UNCERTIFIED_DRAFT

def test_scout_inspect_table_profile_strips_shape_stats(tmp_path: Path) -> None:
    ctx, _ = _make_broker_ctx(
        tmp_path / "b_scout", num_tables=1, cols_per_table=3, with_shape=True
    )
    prof = scout_inspect_table_profile(ctx, "tbl_0")
    assert all(col.shape_stats is None for col in prof.columns)

def test_subprocess_cli_canary_offline_grounding_json(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    req_path = ws / "req.json"
    req_path.write_text(_sample_ground_req().model_dump_json(), encoding="utf-8")
    env = {
        **os.environ,
        "OPENDV_HOME": str(tmp_path / "state"),
        "OPENDV_WORKSPACE_ROOTS": str(ws),
    }
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            "from opendv.cli.main import main; raise SystemExit(main())",
            "--json",
            "ontology",
            "ground",
            "--input",
            str(req_path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(ws),
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert payload["data"]["mode_used"] == "deterministic_only"

# ---------------------------------------------------------------------------
# Migrated from test_arbitrary_domain_benchmark_and_scale.py
# ---------------------------------------------------------------------------

def _process_rss_mib() -> float:
    """Measure live process RSS in MiB using stdlib (ctypes on Windows, resource on POSIX)."""
    if sys.platform == "win32":
        class _ProcessMemoryCounters(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_ulong),
                ("PageFaultCount", ctypes.c_ulong),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.K32GetProcessMemoryInfo.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_ProcessMemoryCounters),
            ctypes.c_ulong,
        ]
        kernel32.K32GetProcessMemoryInfo.restype = ctypes.c_int
        pmc = _ProcessMemoryCounters()
        pmc.cb = ctypes.sizeof(_ProcessMemoryCounters)
        ok = kernel32.K32GetProcessMemoryInfo(
            kernel32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb
        )
        assert ok != 0
        return pmc.WorkingSetSize / (1024.0 * 1024.0)

    import resource

    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    divisor = 1024.0 * 1024.0 if sys.platform == "darwin" else 1024.0
    return rss / divisor

def _f1(tp: int, fp: int, fn: int) -> float:
    denom = 2 * tp + fp + fn
    return (2.0 * tp / denom) if denom > 0 else 0.0

def _mint_test_receipts(
    resp: Any,
    source: GlossaryKnowledgeSource,
    tmap: dict[str, str],
    schema_fp: str = "a" * 64,
) -> dict[str, GroundingReceipt]:
    receipts: dict[str, GroundingReceipt] = {}
    idx = 0
    for tbl in resp.tables:
        tid = tmap.get(tbl.table_id or "") or tbl.table_id or tbl.table_name
        for col in tbl.columns:
            if col.choices and col.status != "NO_MATCH":
                ch = col.choices[0]
                idx += 1
                rid = f"rcpt_bench_{idx:04d}"
                receipts[rid] = GroundingReceipt(
                    receipt_id=rid,
                    target_kind="column",
                    table_id=tid,
                    source_column=col.column_name,
                    schema_fingerprint=schema_fp,
                    standard_uri=ch.entry_id,
                    reference_pack_id=source.metadata.source_id,
                    reference_pack_sha256=source.pack_sha256,
                    confidence=Decimal(f"{ch.confidence.point:.4f}"),
                    mapping_type=ch.suggested_predicate or "skos:closeMatch",
                    provenance="server_verified",
                    knowledge_source_kind="pinned_glossary",
                )
    return receipts

def test_four_domain_accuracy_roles_and_glossary_validity(tmp_path: Path) -> None:
    """CUJ/NFR §4: 4-domain zero-FK FK F1>=0.85, hierarchy P>=0.90/R>=0.80, surrogate FP<=5%, role>=0.88, Row6/9>=0.95, 100% glossary validity."""
    domains = generate_all_domains(tmp_path / "corpus")

    fk_tp = fk_fp = fk_fn = 0
    sh_tp = sh_fp = sh_fn = 0
    surr_fp = 0
    surr_total = 0
    role_ok = 0
    role_total = 0
    row_ok = 0
    row_total = 0
    glossary_valid_count = 0
    int_seq_suppressed_total = 0

    for did in DOMAIN_IDS:
        fx = domains[did]
        # 1. Glossary validity
        loaded = load_glossary(glossary_text=fx.glossary_yaml)
        validate_glossary_references(loaded.document)
        validate_glossary_text_for_pin(fx.glossary_yaml)
        glossary_valid_count += 1

        # 2. Zero-FK profiling + containment
        profs: list[SourceProfile] = []
        rows: dict[str, list[dict[str, Any]]] = {}
        flags: dict[str, bool] = {}
        digs: dict[str, dict[str, list[int]]] = {}
        cats: dict[str, CatalogDescriptionBundle] = {}
        for sid, skind, spath in fx.zero_fk_sources:
            res = profile_source_with_metadata(
                sid,
                skind,
                str(spath),
                sidecar_paths=list(fx.sidecar_paths),
            )
            profs.append(res.profile)
            rows.update(res.rows_by_table)
            flags.update(res.sample_flags)
            digs.update(res.table_target_key_digests)
            if res.catalog_description_bundle is not None:
                cats[sid] = res.catalog_description_bundle

        ovs, diag = compute_pk_containment_overlaps_with_diagnostics(
            profs, rows, table_sample_flags=flags, target_key_digests_by_table=digs
        )
        int_seq_suppressed_total += diag.suppression_counts_by_reason.get("int_seq_coincidence", 0)

        t_profiles = [t for p in profs for t in p.tables]
        t_id_map: dict[str, str] = {}
        id_to_tname: dict[str, str] = {}
        for tp in t_profiles:
            t_id_map[tp.table_id] = tp.table_id
            t_id_map.setdefault(tp.table_name, tp.table_id)
            id_to_tname[tp.table_id] = tp.table_name

        # FK F1 & Self-Hierarchy P/R & Surrogate Trap FP
        pred_fks: set[tuple[str, tuple[str, ...], str, tuple[str, ...]]] = set()
        pred_sh: set[tuple[str, str, str]] = set()
        for o in ovs:
            if o.confidence_tier == "LOW_SUPPRESSED":
                continue
            lt = id_to_tname[o.left_table_id]
            rt = id_to_tname[o.right_table_id]
            lcols = tuple(o.left_cols or [o.left_col])
            rcols = tuple(o.right_cols or [o.right_col])
            if o.edge_kind == "self_table_hierarchy":
                pred_sh.add((lt, lcols[0], rcols[0]))
            else:
                pred_fks.add((lt, lcols, rt, rcols))

        # Remove single-col sub-edges covered by predicted composite FKs on same table pair
        comp_sub_edges: set[tuple[str, tuple[str, ...], str, tuple[str, ...]]] = set()
        for lt, lc, rt, rc in pred_fks:
            if len(lc) >= 2:
                for l_one, r_one in zip(lc, rc, strict=True):
                    comp_sub_edges.add((lt, (l_one,), rt, (r_one,)))
        pred_fks_norm = pred_fks - comp_sub_edges
        gold_fk_set = set(fx.gold_fks)
        fk_tp += len(pred_fks_norm & gold_fk_set)
        fk_fp += len(pred_fks_norm - gold_fk_set)
        fk_fn += len(gold_fk_set - pred_fks_norm)

        gold_sh_set = set(fx.gold_self_hierarchies)
        sh_tp += len(pred_sh & gold_sh_set)
        sh_fp += len(pred_sh - gold_sh_set)
        sh_fn += len(gold_sh_set - pred_sh)

        for trap_tbl, trap_col in fx.gold_surrogate_traps:
            surr_total += 1
            if any(lt == trap_tbl and trap_col in lc for lt, lc, _, _ in pred_fks_norm):
                surr_fp += 1

        # 3. Grounding + 4-Step Projection Role & Row6/Row9/AP-12 Accuracy
        ks = GlossaryKnowledgeSource(glossary_text=fx.glossary_yaml)
        req = source_profiles_to_grounding_request(
            profs,
            policy=GroundingPolicy(mode="agentic"),
            catalog_metadata=cats,
            containment_overlaps=ovs,
        )
        eng = ColumnGroundingEngine(ks)
        draft = eng.ground_symbolic(req)
        rerank_map = {
            tk: TableRerankResult(
                assignments=[
                    TableRerankAssignment(
                        column_name=p.column_name,
                        table_id=p.table_id,
                        table_name=p.table_name,
                        selected_index=0 if p.candidates else None,
                        abstain=not bool(p.candidates),
                        confidence=0.90 if p.candidates else 0.0,
                        rationale="Benchmark Phase-B top-1 selection.",
                    )
                    for p in pkts
                ]
            )
            for tk, pkts in draft.rerank_packets.items()
            if pkts
        }
        resp = eng.finalize(req, draft, rerank_results=rerank_map)
        rcpts = _mint_test_receipts(resp, ks, t_id_map)
        ont = GraphAOntology(ontology_version="0.0.0", domain_namespace=did)
        proj = project_grounding_to_deltas(
            resp,
            table_profiles=t_profiles,
            existing_ontology=ont,
            table_id_map=t_id_map,
            receipts_by_id=rcpts,
            containment_overlaps=ovs,
        )
        ont = compile_and_apply_deltas(
            ont,
            proj.suggested_deltas,
            actor="agent",
            receipts_by_id=rcpts,
        )

        # Inspect projected roles per table
        mas_tables: set[str] = set()
        hub_tables: set[str] = set()
        party_role_tables: set[str] = set()
        for op in proj.suggested_deltas:
            if op.op_type == "AddConcept":
                mas_list = op.governance_constraints.get("mas_cdks", [])
                if mas_list:
                    for cdk_ref in mas_list:
                        tid_ref = cdk_ref.rsplit(":", 1)[0]
                        mas_tables.add(id_to_tname.get(tid_ref, tid_ref))
                for b in op.table_bindings:
                    tname_b = id_to_tname.get(b.table_id, b.table_id)
                    if tname_b not in mas_tables:
                        hub_tables.add(tname_b)
                    if "owner" in tname_b:
                        party_role_tables.add(tname_b)
            elif op.op_type == "SetConceptGovernanceTags" and op.governance_constraints.get("mas_cdks"):
                for cdk_ref in op.governance_constraints["mas_cdks"]:
                    tid_ref = cdk_ref.rsplit(":", 1)[0]
                    mas_tables.add(id_to_tname.get(tid_ref, tid_ref))
            elif op.op_type == "AddTableBinding":
                tname_b = id_to_tname.get(op.binding.table_id, op.binding.table_id)
                if "owner" in tname_b:
                    party_role_tables.add(tname_b)
                elif tname_b not in mas_tables:
                    hub_tables.add(tname_b)

        junction_tables: set[str] = set()
        for op in proj.suggested_deltas:
            if op.op_type == "AddRelationship":
                for tid_b in t_id_map.values():
                    tn_b = id_to_tname.get(tid_b, "")
                    if tn_b and op.relationship.source_table_id == tid_b and tn_b not in hub_tables and tn_b not in mas_tables:
                        junction_tables.add(tn_b)

        enum_names = {e.enumeration_name.lower() for e in ont.enumerations}
        for tname_g, gold_role in fx.gold_projection_roles.items():
            role_total += 1
            matched_role = (
                (gold_role == "ap12" and tname_g.replace("_", "") in enum_names)
                or (gold_role == "mas" and tname_g in mas_tables)
                or (gold_role == "party_role" and tname_g in party_role_tables)
                or (
                    gold_role == "junction"
                    and (tname_g in junction_tables or tname_g not in hub_tables)
                )
                or (gold_role == "hub" and tname_g in hub_tables)
            )
            if matched_role:
                role_ok += 1

        # Row 6 vs Row 9 vs AP-12
        bk_cols = {
            (id_to_tname.get(b.table_id, b.table_id), b.col_name)
            for c in ont.concepts
            for b in c.table_bindings
        }
        attr_cols = {
            (id_to_tname.get(b.table_id, b.table_id), a.name)
            for c in ont.concepts
            for b in c.table_bindings
            for a in c.attributes
            if not a.is_business_key
        }
        for (rtbl, rcol), rcls in fx.gold_row_classifications.items():
            row_total += 1
            matched_row = (
                (rcls == "row6_bk" and (rtbl, rcol) in bk_cols)
                or (rcls == "row9_attr" and (rtbl, rcol) in attr_cols)
                or (rcls == "ap12_enum" and rtbl.replace("_", "") in enum_names)
            )
            if matched_row:
                row_ok += 1

    # Also verify [Order Details] space-named table projection
    od_fx = domains["ecommerce_fulfillment"]
    assert od_fx.order_details_db_path is not None
    od_res = profile_source_with_metadata("od", "sqlite", str(od_fx.order_details_db_path))
    od_ks = GlossaryKnowledgeSource(glossary_text=od_fx.glossary_yaml)
    od_req = source_profiles_to_grounding_request(
        [od_res.profile],
        policy=GroundingPolicy(mode="agentic"),
        containment_overlaps=od_res.profile.pk_containment_overlaps,
    )
    od_eng = ColumnGroundingEngine(od_ks)
    od_draft = od_eng.ground_symbolic(od_req)
    od_rerank = {
        tk: TableRerankResult(
            assignments=[
                TableRerankAssignment(
                    column_name=p.column_name,
                    table_id=p.table_id,
                    table_name=p.table_name,
                    selected_index=0 if p.candidates else None,
                    abstain=not bool(p.candidates),
                    confidence=0.90 if p.candidates else 0.0,
                    rationale="Select top glossary term.",
                )
                for p in pkts
            ]
        )
        for tk, pkts in od_draft.rerank_packets.items()
        if pkts
    }
    od_resp = od_eng.finalize(od_req, od_draft, rerank_results=od_rerank)
    od_tmap = {t.table_id: t.table_id for t in od_res.profile.tables}
    od_rcpts = _mint_test_receipts(od_resp, od_ks, od_tmap)
    od_proj = project_grounding_to_deltas(
        od_resp,
        table_profiles=od_res.profile.tables,
        existing_ontology=GraphAOntology(ontology_version="0.0.0", domain_namespace="od"),
        table_id_map=od_tmap,
        receipts_by_id=od_rcpts,
        containment_overlaps=od_res.profile.pk_containment_overlaps,
    )
    assert any(
        op.op_type == "AddRelationship" and "Order Details" in (op.relationship.source_table_id or "")
        for op in od_proj.suggested_deltas
    ) or any(
        op.op_type == "AddConcept" and any("Order Details" in b.table_id for b in op.table_bindings)
        for op in od_proj.suggested_deltas
    )

    fk_f1 = _f1(fk_tp, fk_fp, fk_fn)
    sh_prec = sh_tp / max(1, sh_tp + sh_fp)
    sh_rec = sh_tp / max(1, sh_tp + sh_fn)
    surr_fp_rate = surr_fp / max(1, surr_total)
    role_acc = role_ok / max(1, role_total)
    row_acc = row_ok / max(1, row_total)

    assert fk_f1 >= 0.85, f"FK F1={fk_f1:.3f} (tp={fk_tp}, fp={fk_fp}, fn={fk_fn})"
    assert sh_prec >= 0.90, f"Self-hierarchy precision={sh_prec:.3f}"
    assert sh_rec >= 0.80, f"Self-hierarchy recall={sh_rec:.3f}"
    assert surr_fp_rate <= 0.05, f"Surrogate trap FP={surr_fp_rate:.3f}"
    assert int_seq_suppressed_total >= 1
    assert role_acc >= 0.88, f"Projection role accuracy={role_acc:.3f} ({role_ok}/{role_total})"
    assert row_acc >= 0.95, f"Row 6/9/AP-12 accuracy={row_acc:.3f} ({row_ok}/{row_total})"
    assert glossary_valid_count == len(DOMAIN_IDS)

def test_opaque_header_top1_top3_lift_ablation(tmp_path: Path) -> None:
    """NFR §4: Opaque-header Top-1 lift >= +15 pp and Top-3 lift >= +20 pp with desc_only_rescue vetoes."""
    domains = generate_all_domains(tmp_path / "opaque")
    top1_base = top3_base = 0
    top1_desc = top3_desc = 0
    total = 0
    rescued_count = 0

    for did in ("healthcare_ehr", "manufacturing_erp"):
        fx = domains[did]
        profs: list[SourceProfile] = []
        cats: dict[str, CatalogDescriptionBundle] = {}
        for sid, skind, spath in fx.zero_fk_sources:
            res = profile_source_with_metadata(
                sid, skind, str(spath), sidecar_paths=list(fx.sidecar_paths)
            )
            profs.append(res.profile)
            if res.catalog_description_bundle is not None:
                cats[sid] = res.catalog_description_bundle

        ks = GlossaryKnowledgeSource(glossary_text=fx.glossary_yaml)
        engine = ColumnGroundingEngine(ks)

        req_no_desc = source_profiles_to_grounding_request(
            profs,
            policy=GroundingPolicy(
                mode="deterministic_only",
                skip_reason="ablation_no_desc",
                enable_description_recall=False,
            ),
            catalog_metadata=cats,
        )
        req_with_desc = source_profiles_to_grounding_request(
            profs,
            policy=GroundingPolicy(
                mode="deterministic_only",
                skip_reason="ablation_with_desc",
                enable_description_recall=True,
            ),
            catalog_metadata=cats,
        )
        resp_no_desc = engine.ground(req_no_desc)
        draft_with_desc = engine.ground_symbolic(req_with_desc)
        resp_with_desc = engine.finalize(req_with_desc, draft_with_desc, rerank_results=None)

        gold_map = {(t, c): f"urn:opendv:glossary:{term}" for t, c, term in fx.opaque_column_gold}
        for tbl_b, tbl_d in zip(resp_no_desc.tables, resp_with_desc.tables, strict=True):
            for col_b, col_d in zip(tbl_b.columns, tbl_d.columns, strict=True):
                key = (tbl_b.table_name, col_b.column_name)
                if key not in gold_map:
                    continue
                total += 1
                g_uri = gold_map[key]
                b_top1 = col_b.choices[0].entry_id if (col_b.status != "NO_MATCH" and col_b.choices) else None
                b_top3 = [c.entry_id for c in col_b.choices[:3]]
                if b_top1 == g_uri:
                    top1_base += 1
                if g_uri in b_top3:
                    top3_base += 1

                d_top1 = col_d.choices[0].entry_id if (col_d.status != "NO_MATCH" and col_d.choices) else None
                d_top3 = [c.entry_id for c in col_d.choices[:3]]
                if d_top1 == g_uri:
                    top1_desc += 1
                if g_uri in d_top3:
                    top3_desc += 1
                if col_d.choices and col_d.choices[0].suggested_predicate != "skos:exactMatch":
                    rescued_count += 1

    assert total >= 6
    top1_lift = (top1_desc - top1_base) / total
    top3_lift = (top3_desc - top3_base) / total
    assert top1_lift >= 0.15, f"Top-1 lift={top1_lift:.3f} ({top1_base}->{top1_desc}/{total})"
    assert top3_lift >= 0.20, f"Top-3 lift={top3_lift:.3f} ({top3_base}->{top3_desc}/{total})"
    assert rescued_count >= 1

def test_scale_250_tables_5000_columns_latency_and_rss() -> None:
    """NFR §4: 250-table / 5,000-column containment + posting-list BM25 runs < 5 s and < 512 MiB RSS."""
    script = """
import ctypes, json, sys, time, tracemalloc
from pathlib import Path
import tempfile
from opendv.grounding.providers.glossary import GlossaryKnowledgeSource
from opendv.grounding.structured import ColumnGroundingEngine
from opendv.models.grounding import GroundingPolicy
from opendv.sources.containment import compute_pk_containment_overlaps_with_diagnostics
from opendv.sources.grounding_adapter import source_profiles_to_grounding_request
from tests.grounding.benchmarks.arbitrary_domain_v1 import generate_scale_250_catalog

def _rss_mib():
    if sys.platform == "win32":
        class _PMC(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong),
                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
            ]
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        k32.K32GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PMC), ctypes.c_ulong]
        k32.K32GetProcessMemoryInfo.restype = ctypes.c_int
        p = _PMC()
        p.cb = ctypes.sizeof(_PMC)
        assert k32.K32GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(p), p.cb) != 0
        return p.WorkingSetSize / (1024.0 * 1024.0)
    if sys.platform.startswith("linux"):
        status_text = Path("/proc/self/status").read_text(encoding="utf-8")
        for key in ("VmHWM:", "VmRSS:"):
            for line in status_text.splitlines():
                if line.startswith(key):
                    return int(line.split()[1]) / 1024.0
    import resource
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return rss / (1024.0 * 1024.0 if sys.platform == "darwin" else 1024.0)

profs, rows, flags, digs, cats, gyaml = generate_scale_250_catalog(table_count=250, cols_per_table=20)
ks = GlossaryKnowledgeSource(glossary_text=gyaml)
engine = ColumnGroundingEngine(ks)
t0 = time.perf_counter()
ovs, _ = compute_pk_containment_overlaps_with_diagnostics(
    profs, rows, table_sample_flags=flags, target_key_digests_by_table=digs
)
req = source_profiles_to_grounding_request(
    profs,
    policy=GroundingPolicy(mode="deterministic_only", skip_reason="scale_250"),
    catalog_metadata=cats,
    containment_overlaps=ovs,
    max_tables=1000,
    max_columns=20000,
)
draft = engine.ground_symbolic(req)
elapsed = time.perf_counter() - t0
rss_mib = _rss_mib()
tracemalloc.start()
compute_pk_containment_overlaps_with_diagnostics(
    profs, rows, table_sample_flags=flags, target_key_digests_by_table=digs
)
engine.ground_symbolic(req)
_, peak_bytes = tracemalloc.get_traced_memory()
tracemalloc.stop()
print(json.dumps({
    "tables": len(draft.table_drafts),
    "cols": sum(len(td.column_drafts) for td in draft.table_drafts.values()),
    "overlaps": len(ovs),
    "elapsed": elapsed,
    "rss_mib": rss_mib,
    "tracemalloc_peak_mib": peak_bytes / (1024.0 * 1024.0),
}))
"""
    repo_root = Path(__file__).resolve().parents[2]
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    metrics = json.loads(proc.stdout.strip().splitlines()[-1])
    assert metrics["tables"] == 250
    assert metrics["cols"] == 5000
    assert metrics["overlaps"] >= 200
    assert metrics["elapsed"] < 5.0, f"250-table containment + BM25 took {metrics['elapsed']:.3f}s (>= 5.0s)"
    assert metrics["rss_mib"] < 512.0, f"Clean subprocess RSS {metrics['rss_mib']:.1f} MiB (>= 512 MiB)"
    assert metrics["tracemalloc_peak_mib"] < 512.0, (
        f"Tracemalloc peak {metrics['tracemalloc_peak_mib']:.1f} MiB (>= 512 MiB)"
    )

class _BenchmarkLifecycleHarness:
    """Non-live AgentHarnessPort double passed explicitly to OpenDVService (zero monkeypatching)."""

    provider_name = "agy"

    def __init__(self, *, fail_first_phase_a: bool = False, fail_first_phase_b: bool = False) -> None:
        self.fail_first_phase_a = fail_first_phase_a
        self.fail_first_phase_b = fail_first_phase_b
        self.phase_a_calls = 0
        self.phase_b_calls = 0

    async def probe_readiness(self) -> Any:
        raise NotImplementedError

    async def run_turn(
        self,
        request: AgentTurnRequest,
        *,
        event_sink: RunEventSink | None = None,
        scout_dispatcher: ScoutToolDispatcher | None = None,
    ) -> AgentTurnResult:
        _ = (event_sink, scout_dispatcher)
        if request.agent_id == "glossary-bootstrapper":
            self.phase_a_calls += 1
            if request.metadata.get("mode") == "additive_patch":
                return AgentTurnResult(
                    agent_id=request.agent_id,
                    provider="agy",
                    model_id="gemini-3.8-flash-low",
                    structured_output={
                        "patch_sha256": "0" * 64,
                        "base_glossary_sha256": "0" * 64,
                        "approval_status": "PENDING_STEWARD_APPROVAL",
                        "operations": [
                            {
                                "op": "add_term",
                                "term_id": "crm_contact",
                                "term_spec": {
                                    "label": "CRM Contact",
                                    "definition": "Billing contact person linked to SaaS account.",
                                    "aliases": ["crm_contacts", "contact_id"],
                                    "kind": "entity",
                                },
                            }
                        ],
                    },
                    text_output="",
                    turns_used=1,
                )
            return AgentTurnResult(
                agent_id=request.agent_id,
                provider="agy",
                model_id="gemini-3.8-flash-low",
                structured_output=BootstrapDraftOutput(
                    terms=[
                        BootstrapTermItem(
                            term_id="account",
                            label="Account",
                            definition="SaaS customer organization account.",
                            aliases=["accounts", "account_id"],
                            kind="entity",
                        ),
                        BootstrapTermItem(
                            term_id="subscription",
                            label="Subscription",
                            definition="Recurring billing subscription agreement.",
                            aliases=["subscriptions", "sub_id"],
                            kind="agreement",
                        ),
                        BootstrapTermItem(
                            term_id="created_at",
                            label="Created At",
                            definition="Row 10 ETL timestamp to prune.",
                            kind="temporal",
                        ),
                    ]
                ),
                text_output="",
                turns_used=1,
            )

        if request.agent_id == "grounding-reranker":
            self.phase_b_calls += 1
            assignments: list[TableRerankAssignment] = []
            import re as _re

            m = _re.search(r"<<<UNTRUSTED_TABLE_DATA_[0-9a-f]+>>>\s*(\{.*?\})\s*<<<END_UNTRUSTED_TABLE_DATA_", request.prompt, _re.DOTALL)
            if m:
                payload = json.loads(m.group(1))
                for col_item in payload.get("columns", []):
                    assignments.append(
                        TableRerankAssignment(
                            column_name=col_item["column_name"],
                            table_id=col_item.get("table_id"),
                            table_name=col_item.get("table_name"),
                            signature_id=col_item.get("signature_id"),
                            abstain=True,
                            selected_index=None,
                            confidence=0.0,
                            rationale="Abstain cleanly in test double.",
                        )
                    )
            return AgentTurnResult(
                agent_id=request.agent_id,
                provider="agy",
                model_id="gemini-3.8-flash-low",
                structured_output=TableRerankResult(assignments=assignments),
                text_output="",
                turns_used=1,
            )

        return AgentTurnResult(
            agent_id=request.agent_id,
            provider="agy",
            model_id="gemini-3.8-flash-high",
            structured_output={"summary": "Step 4 completed."},
            text_output="Step 4 completed.",
            turns_used=1,
        )

@pytest.mark.asyncio
async def test_cuj_lifecycle_quarantine_checkpoint_resume_and_wave2_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CUJ 1/2/5/7: zero-LLM preview (0 receipts), HOLD fail-closed, Phase A/B UNCERTIFIED_DRAFT resume, Wave-2 <= 8 MiB."""
    env = setup_isolated_env(tmp_path, monkeypatch)
    fx = generate_domain_corpus("saas_billing", env.ws / "corpus")
    harness = _BenchmarkLifecycleHarness()
    svc = env.make_service(harness=harness)
    svc.update_settings(WorkspaceSettings(harness_provider="agy"))

    proj = svc.init_project(
        ProjectInitReq(project_id="cuj-lifecycle", domain_mode="arbitrary", domain_namespace="saas")
    )
    svc.attach_source(
        proj.project_id,
        SourceAttachReq(
            kind="sqlite",
            uri_or_filename=str(fx.zero_fk_db_path.relative_to(env.ws)),
            sidecar_paths=[str(fx.sidecar_paths[0].relative_to(env.ws))],
        ),
    )

    # Zero-LLM symbolic preview produces 0 receipts
    res_prof = profile_source_with_metadata(
        "saas", "sqlite", str(fx.zero_fk_db_path), sidecar_paths=list(fx.sidecar_paths)
    )
    t0 = time.perf_counter()
    cov = preview_glossary_coverage(
        fx.glossary_yaml,
        res_prof.profile.tables,
        source_profiles=[res_prof.profile],
    )
    assert time.perf_counter() - t0 < 2.0
    assert cov.total_tables == 4
    assert svc.project_service.list_artifacts(
        proj.project_id, kind=ArtifactKind.GROUNDING_RECEIPT
    ).items == []

    # Step 4 Phase A -> HOLD_CHECKPOINTED (0 receipts, commit fails closed)
    run_row = await svc.start_ontology_construction(
        proj.project_id, OntologyConstructReq(discovery_mode="incremental_new")
    )
    run_id = run_row.run_id
    assert run_row.status == "HOLD_CHECKPOINTED"
    assert svc.project_service.list_artifacts(
        proj.project_id, kind=ArtifactKind.GROUNDING_RECEIPT
    ).items == []

    with pytest.raises(OpenDVError) as hold_exc:
        svc.commit_ontology(
            proj.project_id,
            OntologyCommitReq(
                operations=[
                    AddConcept(
                        concept_uri="urn:saas:Blocked",
                        concept_name="Blocked",
                        description="Blocked while hold active.",
                    )
                ],
                base_revision_id=svc.get_project(proj.project_id).active_ontology_rev_id or "rev_0",
                rationale="Must fail during glossary_approval hold.",
            ),
        )
    assert hold_exc.value.error_code in {ErrorCode.HOLD_CHECKPOINTED, ErrorCode.UNGROUNDED_CANDIDATE_QUARANTINED}

    # Phase A tight budget -> UNCERTIFIED_DRAFT checkpoint + resume
    # Build 2 shards cleanly via multi-cluster profiles
    t_a = res_prof.profile.tables[0].model_copy(update={"cluster_id": "c_0"})
    t_b = res_prof.profile.tables[1].model_copy(update={"cluster_id": "c_1"})
    sub_prof = res_prof.profile.model_copy(update={"tables": [t_a, t_b], "table_count": 2})
    pkts_ab = build_bootstrap_packets([t_a, t_b])
    proj_pa = svc.init_project(
        ProjectInitReq(project_id="cuj-pa-ckpt", domain_mode="arbitrary", domain_namespace="saas")
    )
    with pytest.raises(OpenDVError) as pa_exc:
        await bootstrap_glossary_phase_a(
            svc.project_service,
            proj_pa.project_id,
            harness=harness,
            packets=pkts_ab,
            table_profiles=[t_a, t_b],
            source_profiles=[sub_prof],
            budget=HarnessBudget(max_turns=1, max_tokens=50_000, timeout_seconds=120),
        )
    assert pa_exc.value.error_code == ErrorCode.UNCERTIFIED_DRAFT
    ckpt = get_staged_glossary_draft(svc.project_service, proj_pa.project_id)
    assert ckpt is not None
    assert len(ckpt.completed_cluster_shards) == 1

    resumed_draft = await bootstrap_glossary_phase_a(
        svc.project_service,
        proj_pa.project_id,
        harness=harness,
        packets=pkts_ab,
        table_profiles=[t_a, t_b],
        source_profiles=[sub_prof],
        budget=STEP4_DEFAULT_BUDGET,
    )
    assert isinstance(resumed_draft, GlossaryDraftBundle)
    # Row 10 audit term pruned from auto-draft
    parsed_doc = yaml.safe_load(resumed_draft.draft_glossary_yaml)
    assert "created_at" not in parsed_doc.get("terms", {})
    assert len(resumed_draft.draft_glossary_yaml.encode("utf-8")) <= MAX_GLOSSARY_BYTES

    # Phase B tight budget -> UNCERTIFIED_DRAFT checkpoint + resume (ecommerce has >= 2 rerank batches)
    ecom_fx = generate_domain_corpus("ecommerce_fulfillment", env.ws / "corpus_pb")
    ecom_prof = profile_source_with_metadata(
        "ecom_pb", "sqlite", str(ecom_fx.zero_fk_db_path)
    )
    ks = GlossaryKnowledgeSource(glossary_text=ecom_fx.glossary_yaml)
    gnd_req = source_profiles_to_grounding_request(
        [ecom_prof.profile],
        policy=GroundingPolicy(mode="agentic"),
    )
    pb_ckpt: dict[str, TableRerankResult] = {}
    with pytest.raises(OpenDVError) as pb_exc:
        await ground_columns_orchestrated(
            gnd_req,
            source=ks,
            harness=harness,
            budget=HarnessBudget(max_turns=1, max_tokens=50_000, timeout_seconds=120),
            checkpoint_fn=lambda bmap, _ids: pb_ckpt.update(bmap),
            checkpoint_on_budget_exhausted=True,
        )
    assert pb_exc.value.error_code == ErrorCode.UNCERTIFIED_DRAFT
    assert len(pb_ckpt) >= 1
    gnd_resumed = await ground_columns_orchestrated(
        gnd_req,
        source=ks,
        harness=harness,
        budget=STEP4_DEFAULT_BUDGET,
        prior_batch_results=pb_ckpt,
        checkpoint_on_budget_exhausted=True,
    )
    assert len(gnd_resumed.tables) == 8

    # Approve v0001 -> resume Phase B -> Wave-2 patch <= 8 MiB -> v0002
    draft = get_staged_glossary_draft(svc.project_service, proj.project_id)
    assert draft is not None
    draft_sha = draft.draft_sha256
    app_v1 = svc.approve_glossary(
        proj.project_id,
        GlossaryApproveReq(
            draft_yaml=fx.glossary_yaml,
            expected_draft_sha256=draft_sha,
            approved_by="steward_test",
        ),
    )
    assert app_v1.pinned_revision.rev_key == "v0001"
    await svc.resume_glossary_approved_run(proj.project_id, run_id)
    assert svc.get_run(proj.project_id, run_id).status == "COMPLETED"

    svc.attach_source(
        proj.project_id,
        SourceAttachReq(kind="csv", uri_or_filename=str(fx.wave2_paths[0].relative_to(env.ws))),
    )
    patch = await svc.bootstrap_glossary(
        proj.project_id, GlossaryBootstrapReq(mode="additive_patch")
    )
    assert patch.approval_status == "PENDING_STEWARD_APPROVAL"
    assert patch.base_glossary_sha256 == app_v1.pinned_revision.glossary_sha256
    app_v2 = svc.approve_glossary(
        proj.project_id,
        GlossaryApproveReq(
            approve_patch=True,
            expected_draft_sha256=patch.patch_sha256,
            approved_by="steward_test",
        ),
    )
    assert app_v2.pinned_revision.rev_key == "v0002"
    assert app_v2.pinned_revision.parent_sha256 == app_v1.pinned_revision.glossary_sha256
    assert len(app_v2.pinned_revision.yaml_text.encode("utf-8")) <= MAX_GLOSSARY_BYTES

@pytest.mark.asyncio
async def test_mode1_certified_fast_parity_and_http_50_500_edge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CUJ 3 & CUJ 7: Mode-1 reaches CERTIFIED_FAST with 0 bytes in .opendv/; HTTP edge rejects >50/>500."""
    iso_cwd = tmp_path / "mode1_zero"
    iso_cwd.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(iso_cwd)

    fx = generate_domain_corpus("saas_billing", tmp_path / "saas_m1")
    pb = profile_sources_stateless(
        sources=[f"sqlite:{fx.zero_fk_db_path}"],
        sidecar_paths=[str(fx.sidecar_paths[0])],
        workspace_root=tmp_path,
    )
    pkts = emit_bootstrap_packets_stateless(pb)
    assert len(pkts.shards) >= 1
    val = validate_glossary_draft_stateless(fx.glossary_yaml, profile_bundle=pb)
    assert val["valid"] is True
    _, canonical_yaml = approve_glossary_draft_stateless(fx.glossary_yaml, approved_by="mode1")

    rerank_pkts = await ground_stateless(
        pb, glossary_bytes=canonical_yaml.encode("utf-8"), emit_rerank_packets=True
    )
    assert isinstance(rerank_pkts, RerankPacketBundle)
    batch_results: dict[str, TableRerankResult] = {}
    for b in rerank_pkts.batches:
        batch_results[b.batch_id] = TableRerankResult(
            assignments=[
                TableRerankAssignment(
                    column_name=p.column_name,
                    table_id=p.table_id,
                    table_name=p.table_name,
                    signature_id=p.signature_id,
                    selected_index=0 if p.candidates else None,
                    abstain=not bool(p.candidates),
                    confidence=0.88 if p.candidates else 0.0,
                    rationale="mode1",
                )
                for p in b.packets
            ]
        )
    rerank_res = RerankResultBundle(
        request_sha256=rerank_pkts.request_sha256,
        knowledge_source_sha256=rerank_pkts.knowledge_source_sha256,
        batch_results=batch_results,
    )
    g_resp = await ground_stateless(
        pb, glossary_bytes=canonical_yaml.encode("utf-8"), rerank_results=rerank_res
    )
    ont, _ = project_stateless(g_resp, pb, glossary_bytes=canonical_yaml.encode("utf-8"))

    # Build minimal valid DraftVaultIR from projected ontology for Mode-1 verify_draft_stateless -> CERTIFIED_FAST
    hubs: list[DraftHubSpec] = []
    sats: list[DraftSatelliteSpec] = []
    triage: list[ColumnTriageEntry] = []
    hub_by_concept: dict[str, str] = {}
    tbl_by_id = {t.table_id: t for p in pb.profiles for t in p.tables}
    src_id_by_tid = {t.table_id: p.source_id for p in pb.profiles for t in p.tables}
    modeled_cols: set[tuple[str, str]] = set()

    hub_primary_tid: dict[str, str] = {}
    hub_bk_cols: dict[str, list[str]] = {}
    for c in ont.concepts:
        if not c.table_bindings:
            continue
        slug = "".join(ch if ch.isalnum() else "_" for ch in c.concept_name.lower()).strip("_")
        hname = f"hub_{slug}"
        primary_tid = c.table_bindings[0].table_id
        bk_names = {a.name for a in c.attributes if a.is_business_key}
        b_cols = list(
            dict.fromkeys(
                b.col_name
                for b in c.table_bindings
                if b.table_id == primary_tid
                and (b.attribute_name is None or b.attribute_name in bk_names)
            )
        )
        s_id = src_id_by_tid.get(primary_tid, pb.profiles[0].source_id)
        bkcc_lit = "GLOBAL" if c.key_authority_tier == "TIER_1_GLOBAL_STANDARD" else "SAAS_DEFAULT"
        hubs.append(
            DraftHubSpec(
                hub_name=hname,
                key_tier=c.key_authority_tier,
                business_keys=[
                    BusinessKeyPart(
                        table_id=primary_tid,
                        col_name=bkc,
                        source_id=s_id,
                        key_tier=c.key_authority_tier,
                        bkcc_value=bkcc_lit,
                    )
                    for bkc in b_cols
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id=s_id,
                        table_id=primary_tid,
                        col_mappings={bkc: bkc for bkc in b_cols},
                    )
                ],
            )
        )
        for bkc in b_cols:
            modeled_cols.add((primary_tid, bkc))
            triage.append(
                ColumnTriageEntry(
                    table_id=primary_tid, col_name=bkc, disposition="MODELED", target_ref=hname
                )
            )
        hub_by_concept[c.concept_uri] = hname
        hub_primary_tid[hname] = primary_tid
        hub_bk_cols[hname] = b_cols

        tbl_prof = tbl_by_id.get(primary_tid)
        attr_names_set = {a.name for a in c.attributes if not a.is_business_key}
        valid_attrs = (
            [
                cp.col_name
                for cp in tbl_prof.columns
                if cp.col_name in attr_names_set and (primary_tid, cp.col_name) not in modeled_cols
            ]
            if tbl_prof
            else []
        )
        if valid_attrs:
            col_type_map = {cp.col_name: cp for cp in tbl_prof.columns} if tbl_prof else {}
            sname = f"sat_{slug}"
            sats.append(
                DraftSatelliteSpec(
                    sat_name=sname,
                    sat_kind="STANDARD",
                    parent_name=hname,
                    source_bindings=[
                        DraftSourceBinding(
                            source_id=s_id,
                            table_id=primary_tid,
                            col_mappings={an: an for an in valid_attrs},
                        )
                    ],
                    attributes=[
                        DraftField(
                            name=an,
                            logical_type=map_sql_to_portable_type(col_type_map[an].sql_type),
                            nullable=col_type_map[an].nullable,
                            is_pii=bool(col_type_map[an].pii_tags),
                        )
                        for an in valid_attrs
                    ],
                )
            )
            for an in valid_attrs:
                modeled_cols.add((primary_tid, an))
                triage.append(
                    ColumnTriageEntry(
                        table_id=primary_tid, col_name=an, disposition="MODELED", target_ref=sname
                    )
                )

    links: list[DraftLinkSpec] = []
    seen_links: set[str] = set()
    for rel in ont.relationships:
        sh = hub_by_concept.get(rel.source_concept_uri)
        th = hub_by_concept.get(rel.target_concept_uri)
        if sh and th and sh != th:
            lname = f"lnk_{sh[4:]}_{th[4:]}"
            if lname in seen_links:
                continue
            t_id = rel.source_table_id or hub_primary_tid[sh]
            if t_id != hub_primary_tid[sh]:
                continue
            seen_links.add(lname)
            s_cols = rel.source_col_names or ([rel.source_col_name] if rel.source_col_name else [])
            sh_bks = hub_bk_cols[sh]
            if not s_cols or not sh_bks:
                continue
            s_id = src_id_by_tid.get(t_id, pb.profiles[0].source_id)
            all_link_cols = list(dict.fromkeys([*sh_bks, *s_cols]))
            links.append(
                DraftLinkSpec(
                    link_name=lname,
                    link_kind="STANDARD",
                    participants=[
                        LinkParticipantSpec(
                            hub_name=sh,
                            role_name="source",
                            fk_col_name=f"hk_{sh[4:]}",
                            source_col_names=sh_bks,
                            target_hub_binding_table_id=hub_primary_tid[sh],
                        ),
                        LinkParticipantSpec(
                            hub_name=th,
                            role_name="target",
                            fk_col_name=f"hk_{th[4:]}",
                            source_col_names=s_cols,
                            target_hub_binding_table_id=hub_primary_tid[th],
                        ),
                    ],
                    source_bindings=[
                        DraftSourceBinding(
                            source_id=s_id,
                            table_id=t_id,
                            col_mappings={lc: lc for lc in all_link_cols},
                        )
                    ],
                )
            )
            for sc in s_cols:
                if (t_id, sc) not in modeled_cols:
                    modeled_cols.add((t_id, sc))
                    triage.append(
                        ColumnTriageEntry(
                            table_id=t_id, col_name=sc, disposition="MODELED", target_ref=lname
                        )
                    )

    for p in pb.profiles:
        for t in p.tables:
            for col in t.columns:
                if (t.table_id, col.col_name) not in modeled_cols:
                    triage.append(
                        ColumnTriageEntry(
                            table_id=t.table_id,
                            col_name=col.col_name,
                            disposition="OMITTED_INTENTIONALLY",
                            rationale="Lookup/auxiliary column intentionally omitted in minimal Mode-1 check.",
                        )
                    )

    draft_ir = DraftVaultIR(
        project_id="mode1-saas",
        ontology_version=ont.ontology_version,
        wave_number=1,
        hubs=hubs,
        links=links,
        satellites=sats,
        column_triage=triage,
    )
    verify_req = VerifyDraftRequest(
        draft_ir=draft_ir,
        ontology=ont,
        profiles=pb.profiles,
        policy="fast",
    )
    ver_res = verify_draft_stateless(verify_req, draft_ir, profile_bundle=pb)
    assert ver_res.status == "CERTIFIED_FAST", ver_res.verifier_report.all_diagnostics
    assert not (iso_cwd / ".opendv").exists()

    # HTTP 50/500 edge enforcement vs local 1000/20000
    from pydantic import ValidationError

    too_many_tables = [{"table_name": f"t_{i}", "columns": [{"column_name": "c", "data_type": "TEXT"}]} for i in range(51)]
    with pytest.raises(ValidationError):
        HttpOntologyGroundReq(request=GroundingRequest(tables=too_many_tables))

    too_many_cols = [
        {"table_name": "wide_tbl", "columns": [{"column_name": f"c_{i}", "data_type": "TEXT"} for i in range(501)]}
    ]
    with pytest.raises(ValidationError):
        HttpOntologyGroundReq(request=GroundingRequest(tables=too_many_cols))

    env = setup_isolated_env(tmp_path / "http_env", monkeypatch)
    svc = env.make_service()
    with run_loopback_api_server(svc) as base_url:
        async with httpx.AsyncClient(base_url=base_url, timeout=30.0) as client:
            r_err = await client.post("/api/v1/ontology/ground", json={"request": {"tables": too_many_tables}})
            assert r_err.status_code in {400, 422}

@pytest.mark.asyncio
async def test_cuj8_adversarial_pii_xxe_and_imported_unverified_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CUJ 8: 0 seeded PII leaks, UTF-16 XXE blocked, .opendv.zip import requires --action confirm."""
    # 1. Seeded entity-obfuscated PII + placeholder stripping across sidecar, profile, rerank, draft
    adv_csv = tmp_path / "adv.csv"
    adv_csv.write_text(
        "table_name,column_name,description\n"
        'orders,order_id,"Order key; owner jane&#64;example.com SSN 123-<span>45</span>-6789 [REDACTED_BY_DBA]"\n',
        encoding="utf-8",
    )
    tbl_prof = TableProfile(
        table_id="s:orders",
        table_name="orders",
        row_count_est=10,
        columns=[
            ColumnProfile(
                col_name="order_id",
                sql_type="VARCHAR",
                nullable=False,
                is_pk=True,
                pk_ord=1,
                null_ratio=0.0,
                distinct_count_est=10,
                sample_values=["ORD-1", "ORD-2"],
            )
        ],
    )
    bundle, report = parse_sidecar_dictionaries([adv_csv], [tbl_prof], source_id="s")
    assert report.matched_columns == 1
    raw_txt = bundle.entries[0].raw_text
    for forbidden in ("jane@example.com", "123-45-6789", "REDACTED"):
        assert forbidden not in raw_txt

    ks = GlossaryKnowledgeSource(
        glossary_text=(
            "version: 1\nterms:\n  order:\n    label: Order\n"
            "    definition: Commercial order.\n    kind: event\n"
        )
    )
    req = source_profiles_to_grounding_request(
        [SourceProfile(source_id="s", schema_fingerprint="a" * 64, table_count=1, tables=[tbl_prof])],
        catalog_metadata={"s": bundle},
    )
    draft = ColumnGroundingEngine(ks).ground_symbolic(req)
    pkt_json = json.dumps([p.model_dump() for pkts in draft.rerank_packets.values() for p in pkts])
    for forbidden in ("jane@example.com", "123-45-6789", "REDACTED"):
        assert forbidden not in pkt_json

    # 2. UTF-16 XXE .xlsx blocked
    buf = io.BytesIO()
    wb = openpyxl.Workbook()
    wb.active.append(["table", "column", "description"])
    wb.save(buf)
    wb.close()
    xxe = '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE foo [<!ENTITY x "1">]><workbook/>'.encode("utf-16")
    out_zip = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(buf.getvalue()), "r") as zin, zipfile.ZipFile(out_zip, "w") as zout:
        for item in zin.infolist():
            if item.filename == "xl/workbook.xml":
                zout.writestr(item.filename, xxe)
            else:
                zout.writestr(item, zin.read(item.filename))
    with pytest.raises(OpenDVError) as xxe_exc:
        validate_xlsx_source(out_zip.getvalue(), filename="evil_utf16.xlsx")
    assert xxe_exc.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    # 3. .opendv.zip import preserves imported_unverified until --action confirm
    env_a = setup_isolated_env(tmp_path / "env_a", monkeypatch)
    fx = generate_domain_corpus("saas_billing", env_a.ws / "corpus")
    svc_a = env_a.make_service(harness=_BenchmarkLifecycleHarness())
    svc_a.update_settings(WorkspaceSettings(harness_provider="agy"))
    proj_a = svc_a.init_project(ProjectInitReq(project_id="exp-p", domain_mode="arbitrary", domain_namespace="saas"))
    svc_a.attach_source(
        proj_a.project_id,
        SourceAttachReq(kind="sqlite", uri_or_filename=str(fx.zero_fk_db_path.relative_to(env_a.ws))),
    )
    draft_a = await svc_a.bootstrap_glossary(
        proj_a.project_id, GlossaryBootstrapReq(mode="cold_start")
    )
    pin_a = svc_a.approve_glossary(
        proj_a.project_id,
        GlossaryApproveReq(
            draft_yaml=fx.glossary_yaml,
            expected_draft_sha256=draft_a.draft_sha256,
            approved_by="steward_a",
        ),
    )
    zpath = tmp_path / "exp_p.opendv.zip"
    export_project_bundle(
        svc_a.project_service, svc_a.runtime_store, project_id=proj_a.project_id, output_path=zpath
    )

    env_b = setup_isolated_env(tmp_path / "env_b", monkeypatch)
    svc_b = env_b.make_service()
    imp = svc_b.import_bundle(zpath, conflict="fail", enforce_workspace_containment=False)
    pinned_revs = list_pinned_glossaries(svc_b.project_service, imp.project_id)
    assert pinned_revs[-1].provenance == "imported_unverified"

    with pytest.raises(OpenDVError) as imp_exc:
        svc_b.commit_ontology(
            imp.project_id,
            OntologyCommitReq(
                operations=[AddConcept(concept_uri="urn:saas:X", concept_name="X", description="X")],
                base_revision_id=svc_b.get_project(imp.project_id).active_ontology_rev_id or "rev_0",
                rationale="Blocked until confirm",
                waive_quarantine=True,
            ),
        )
    assert imp_exc.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION

    confirmed = svc_b.confirm_imported_glossary(
        imp.project_id,
        GlossaryConfirmReq(
            expected_glossary_sha256=pin_a.pinned_revision.glossary_sha256,
            confirmed_by="steward_b",
        ),
    )
    assert confirmed.rev_key == "v0002"
    assert confirmed.provenance == "local_steward_pinned"

@pytest.mark.live_provider
@pytest.mark.asyncio
async def test_live_agy_construct_step6_step7_benchmark_ecommerce(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Live agy UAT on ecommerce_fulfillment benchmark: Phase A -> Pin -> Phase B -> Step 5 -> Step 6 -> Step 7 DuckDB."""
    await require_verified_provider()

    env = setup_isolated_env(tmp_path, monkeypatch, preserve_live_auth=True)
    pre_mtimes = snapshot_dir_mtimes(env.host_local_opendv)
    monkeypatch.setenv("OPENDV_TEST_CANARY", "CANARY-BENCH-LIVE-7F2B")

    fx = generate_domain_corpus("ecommerce_fulfillment", env.ws / "corpus")
    svc = env.make_service()
    svc.update_settings(
        WorkspaceSettings(
            harness_provider=live_provider(),
            timeout_seconds=600,
            max_turns=30,
            model_overrides=pinned_models(),
        )
    )
    proj = svc.init_project(
        ProjectInitReq(project_id="live-bench-ecom", domain_mode="arbitrary", domain_namespace="ecom")
    )
    svc.attach_source(
        proj.project_id,
        SourceAttachReq(
            kind="sqlite",
            uri_or_filename=str(fx.zero_fk_db_path.relative_to(env.ws)),
            sidecar_paths=[str(fx.sidecar_paths[0].relative_to(env.ws))],
        ),
    )

    with run_loopback_api_server(svc) as base_url:
        async with httpx.AsyncClient(base_url=base_url, timeout=900.0) as client:
            r4 = await client.post(
                f"/api/v1/projects/{proj.project_id}/ontology/construct",
                json={"discovery_mode": "incremental_new"},
            )
            assert r4.status_code == 202, r4.text
            rid4 = r4.json()["run_id"]
            await wait_run_via_sse(client, f"/api/v1/projects/{proj.project_id}/ontology/runs/{rid4}/events")
            run4 = (await client.get(f"/api/v1/projects/{proj.project_id}/ontology/runs/{rid4}")).json()
            assert run4["status"] == "HOLD_CHECKPOINTED", run4
            assert svc.project_service.list_artifacts(
                proj.project_id, kind=ArtifactKind.GROUNDING_RECEIPT
            ).items == []

            draft = get_staged_glossary_draft(svc.project_service, proj.project_id)
            assert draft is not None
            draft_sha = draft.draft_sha256
            app_r = await client.post(
                f"/api/v1/projects/{proj.project_id}/ontology/glossary/approve",
                json={
                    "draft_yaml": fx.glossary_yaml,
                    "expected_draft_sha256": draft_sha,
                    "approved_by": "bench_steward",
                },
            )
            assert app_r.status_code == 202, app_r.text
            sse4 = await wait_run_via_sse(client, f"/api/v1/projects/{proj.project_id}/ontology/runs/{rid4}/events")
            run4_done = (await client.get(f"/api/v1/projects/{proj.project_id}/ontology/runs/{rid4}")).json()
            for _ in range(6):
                if run4_done["status"] != "HOLD_CHECKPOINTED":
                    break
                answers = {
                    q["question_id"]: (
                        q.get("recommended_answer")
                        or "Confirm attribute mapping and keep composite natural business keys."
                    )
                    for q in run4_done.get("pending_questions", [])
                }
                if not answers:
                    break
                ans_r = await client.post(
                    f"/api/v1/projects/{proj.project_id}/ontology/runs/{rid4}/answers",
                    json={"answers": answers},
                )
                assert ans_r.status_code == 202, ans_r.text
                sse4 = await wait_run_via_sse(client, f"/api/v1/projects/{proj.project_id}/ontology/runs/{rid4}/events")
                run4_done = (await client.get(f"/api/v1/projects/{proj.project_id}/ontology/runs/{rid4}")).json()
            assert run4_done["status"] == "COMPLETED", (run4_done, sse4)

    rcpts = [
        r
        for r in svc.project_service.list_artifacts(
            proj.project_id, kind=ArtifactKind.GROUNDING_RECEIPT, include_payload=True
        ).items
        if r.run_id == rid4 and r.payload is not None
    ]
    assert len(rcpts) >= 1
    assert all((r.payload or {})["provenance"] == "server_verified" for r in rcpts)
    assert all((r.payload or {})["knowledge_source_kind"] == "pinned_glossary" for r in rcpts)

    # Step 5 commit directly from live agy run's staged_candidates (no local re-grounding or waive_quarantine)
    bundle = svc.get_ontology_bundle(proj.project_id)
    assert len(bundle.staged_candidates) >= 1
    _op_order = {
        "AddConcept": 0,
        "AddEnumeration": 1,
        "AddEnumerationCode": 2,
        "AddTableBinding": 3,
        "AddAttribute": 4,
        "UpdateAttributeMetadata": 5,
        "SetConceptKeyAuthority": 6,
        "AddKeyAuthorityPattern": 7,
        "AddRelationship": 8,
        "SetConceptGovernanceTags": 9,
    }
    raw_ops = [
        op
        for sc in bundle.staged_candidates
        if sc.status != "PROMOTED"
        for op in sc.staged_ops
    ]
    raw_ops.sort(key=lambda o: _op_order.get(o.op_type, 10))
    commit_ops: list[Any] = []
    seen_c: set[str] = set()
    seen_r: set[str] = set()
    seen_e: set[str] = set()
    seen_b: set[tuple[str, str, str]] = set()
    seen_a: set[tuple[str, str]] = set()
    for op in raw_ops:
        if op.op_type == "AddConcept":
            if op.concept_uri in seen_c:
                continue
            seen_c.add(op.concept_uri)
            for b in op.table_bindings:
                seen_b.add((op.concept_uri, b.table_id, b.col_name))
            for a in op.attributes:
                seen_a.add((op.concept_uri, a.name))
        elif op.op_type == "AddTableBinding":
            bk = (op.concept_uri, op.binding.table_id, op.binding.col_name)
            if bk in seen_b:
                continue
            seen_b.add(bk)
        elif op.op_type == "AddAttribute":
            ak = (op.concept_uri, op.attribute.name)
            if ak in seen_a:
                continue
            seen_a.add(ak)
        elif op.op_type == "AddRelationship":
            if op.relationship.relationship_uri in seen_r:
                continue
            seen_r.add(op.relationship.relationship_uri)
        elif op.op_type == "AddEnumeration":
            if op.enumeration.enum_uri in seen_e:
                continue
            seen_e.add(op.enumeration.enum_uri)
        commit_ops.append(op)
    assert commit_ops, "Expected non-empty staged_ops from live agy Phase-B run"
    base_rev = svc.get_project(proj.project_id).active_ontology_rev_id or "rev_0"
    svc.commit_ontology(
        proj.project_id,
        OntologyCommitReq(
            operations=commit_ops,
            base_revision_id=base_rev,
            rationale="Commit ecommerce benchmark Step 5 from live agy staged_candidates.",
            committed_proposal_ids=[sc.candidate_id for sc in bundle.staged_candidates],
        ),
    )

    # Step 6 vault build + Step 7 DuckDB compile & migrate
    with run_loopback_api_server(svc) as base_url:
        async with httpx.AsyncClient(base_url=base_url, timeout=900.0) as client:
            r6 = await client.post(f"/api/v1/projects/{proj.project_id}/runs", json={"policy": "fast"})
            assert r6.status_code == 202, r6.text
            rid6 = r6.json()["run_id"]
            sse6 = await wait_run_via_sse(client, f"/api/v1/projects/{proj.project_id}/runs/{rid6}/events")
            run6 = (await client.get(f"/api/v1/projects/{proj.project_id}/runs/{rid6}")).json()
            for _ in range(6):
                if run6["status"] != "HOLD_CHECKPOINTED":
                    break
                answers6 = {
                    q["question_id"]: (
                        q.get("recommended_answer")
                        or "Proceed with standard Data Vault 2.0 Hub/Link/Satellite decomposition."
                    )
                    for q in run6.get("pending_questions", [])
                }
                if not answers6:
                    break
                dec_r = await client.post(
                    f"/api/v1/projects/{proj.project_id}/runs/{rid6}/decisions",
                    json={"answers": answers6},
                )
                assert dec_r.status_code == 202, dec_r.text
                sse6 = await wait_run_via_sse(client, f"/api/v1/projects/{proj.project_id}/runs/{rid6}/events")
                run6 = (await client.get(f"/api/v1/projects/{proj.project_id}/runs/{rid6}")).json()
            assert run6["status"] == "COMPLETED", (run6, sse6)

    svc.compile_target(proj.project_id, StorageCompileReq(target_id="duckdb_local"))
    mig = svc.migrate_target(proj.project_id, StorageTargetReq(target_id="duckdb_local"))
    assert mig.verified is True
    assert mig.rows_loaded >= 1
    db_files = list((env.opendv_home / "projects" / proj.project_id / "targets" / "duckdb_local").glob("*.duckdb"))
    assert db_files
    dconn = duckdb.connect(str(db_files[0]), read_only=True)
    try:
        hub_tbls = [
            (r[0], r[1])
            for r in dconn.execute(
                "SELECT table_schema, table_name FROM information_schema.tables "
                "WHERE table_schema IN ('raw_vault', 'main') AND table_name LIKE 'hub_%'"
            ).fetchall()
        ]
        assert hub_tbls
        row_cnt = dconn.execute(f'SELECT COUNT(*) FROM "{hub_tbls[0][0]}"."{hub_tbls[0][1]}"').fetchone()[0]
        assert int(row_cnt) >= 1
    finally:
        dconn.close()

    assert snapshot_dir_mtimes(env.host_local_opendv) == pre_mtimes

def test_step4_raw_op_normalizer_wraps_flat_table_binding_and_external_mapping() -> None:
    """Flat AddTableBinding / AddExternalMapping LLM dicts normalize into strict OntologyDelta ops."""
    from pydantic import TypeAdapter

    from opendv.models.ontology_deltas import OntologyDelta
    from opendv.service.workflows._discovery_run_ctx import normalize_step4_raw_op

    adapter: TypeAdapter[OntologyDelta] = TypeAdapter(OntologyDelta)
    flat_tb = normalize_step4_raw_op(
        {
            "op_type": "AddTableBinding",
            "concept_uri": "urn:asset_management:Security",
            "source_id": "src-6513d50cdc",
            "table_id": "src-6513d50cdc:adv_securities",
            "col_name": "cusip",
            "description": "Bind adv_securities.cusip to Security",
        }
    )
    tb_delta = adapter.validate_python(flat_tb)
    assert tb_delta.op_type == "AddTableBinding"
    assert tb_delta.binding.table_id == "src-6513d50cdc:adv_securities"
    assert tb_delta.binding.col_name == "cusip"

    flat_em = normalize_step4_raw_op(
        {
            "op_type": "AddExternalMapping",
            "concept_uri": "urn:asset_management:Security",
            "standard_uri": "https://spec.edmcouncil.org/fibo/ontology/SEC/Securities/SecuritiesIdentification/Security",
            "mapping_type": "skos:closeMatch",
        }
    )
    em_delta = adapter.validate_python(flat_em)
    assert em_delta.op_type == "AddExternalMapping"
    assert em_delta.mapping.reference_pack_id == "fibo-core"

    ac_raw = normalize_step4_raw_op(
        {
            "op_type": "AddConcept",
            "candidate_id": "cand_issuer",
            "concept_uri": "urn:asset_management:Issuer",
            "concept_name": "Issuer",
            "attributes": [{"name": "cik", "logical_type": "STRING", "is_business_key": True}],
        }
    )
    ac_delta = adapter.validate_python(ac_raw)
    assert ac_delta.op_type == "AddConcept"
    assert ac_delta.attributes[0].logical_type == "UTF8_STRING"

def test_project_bronze_pii_for_downstream_date_cast() -> None:
    """Tokenized/masked PII in UTF8 Bronze projects deterministically when cast downstream."""
    from datetime import date

    from opendv.storage.prover._row_insert import project_bronze_pii_for_downstream

    d1 = project_bronze_pii_for_downstream("<PII:6749cf9984e1a2a0>", "UTF8_STRING", "DATE32")
    d2 = project_bronze_pii_for_downstream("<PII:6749cf9984e1a2a0>", "UTF8_STRING", "DATE32")
    d3 = project_bronze_pii_for_downstream("<MASKED_PII_#1>", "UTF8_STRING", "DATE32")
    assert d1 == d2
    assert isinstance(d1, str) and date.fromisoformat(d1)
    assert isinstance(d3, str) and date.fromisoformat(d3)
    assert project_bronze_pii_for_downstream("<PII:6749cf9984e1a2a0>", "UTF8_STRING", "UTF8_STRING") == "<PII:6749cf9984e1a2a0>"

def test_prune_post_llm_terms_folds_orphan_id_into_anchor() -> None:
    """Orphan *_id identifiers fold into owning anchor concepts; explicit identifies are kept."""
    from opendv.models.grounding_ext import GlossaryTermSpec
    from opendv.service.workflows._glossary_bootstrap import _prune_post_llm_terms

    raw = {
        "term_customer": GlossaryTermSpec(
            label="Customer",
            definition="Customer account entity.",
            aliases=["Customers"],
            kind="party_role",
        ),
        "term_customer_id": GlossaryTermSpec(
            label="Customer Identifier",
            definition="Primary customer key.",
            aliases=["CustomerID"],
            kind="identifier",
        ),
        "term_order": GlossaryTermSpec(
            label="Order",
            definition="Sales order entity.",
            aliases=["Orders"],
            kind="entity",
        ),
        "term_order_id": GlossaryTermSpec(
            label="Order Identifier",
            definition="Explicitly linked order key.",
            aliases=["OrderID"],
            kind="identifier",
            identifies="term_order",
        ),
    }
    pruned = _prune_post_llm_terms(raw)
    assert "term_customer_id" not in pruned
    assert pruned["term_customer"].aliases == ["Customers", "CustomerID"]
    assert "term_order_id" in pruned

def test_step4_hold_helpers_accumulate_answers_and_filter_repeats() -> None:
    """Consecutive Steward Hold turns accumulate prior answers and filter repeated question_ids."""
    from opendv.models.diagnostics import ClarificationQuestion
    from opendv.models.events import RunCheckpointRecord
    from opendv.service.workflows._discovery_run_post import (
        build_hold_resume_payload,
        filter_unanswered_questions,
        merge_steward_answers,
    )

    p1 = build_hold_resume_payload(
        {"phase": "glossary_approval", "draft_sha256": "abc", "phase_b_batch_results_json": "{}"},
        "incremental_new",
        {"q1": "A1"},
    )
    assert p1["phase"] == "steward_hold"
    assert "draft_sha256" not in p1
    merged = merge_steward_answers(p1, {"q2": "A2"})
    assert merged == {"q1": "A1", "q2": "A2"}

    p2 = build_hold_resume_payload(p1, "incremental_new", merged)
    assert p2["phase_b_batch_results_json"] == "{}"
    assert p2["steward_answers"] == ["q1=A1", "q2=A2"]
    ckpt = RunCheckpointRecord(
        run_id="run4-test",
        step="step4",
        phase="steward_hold",
        status="HOLD_CHECKPOINTED",
        last_seq=1,
        sources_fingerprint="fp",
        budget_turns_used=1,
        budget_tokens_used=100,
        token_count_source="estimated",
        resume_payload=p2,
    )
    assert merge_steward_answers(ckpt.resume_payload, None) == {"q1": "A1", "q2": "A2"}

    qs = [
        ClarificationQuestion(
            question_id="q1",
            concept_name="C1",
            title="T1",
            prompt="Confirm C1",
            sample_rows=[],
            impact_if_locked="L1",
        ),
        ClarificationQuestion(
            question_id="q3",
            concept_name="C3",
            title="T3",
            prompt="Confirm C3",
            sample_rows=[],
            impact_if_locked="L3",
        ),
    ]
    unanswered = filter_unanswered_questions(qs, merged)
    assert [q.question_id for q in unanswered] == ["q3"]
    assert filter_unanswered_questions([qs[0]], merged) == []

def test_alg_a2_skips_high_cardinality_entity_hub_and_reparents_dissolved_link_sats() -> None:
    """Alg A.2 preserves >50-row PK hubs and reparents/prunes satellites on dissolved links."""
    from opendv.models.ontology import GraphAOntology, OntologyEnumeration
    from opendv.verifier._l1_alg_a2 import apply_alg_a2_ref_demotion

    prof = SourceProfile(
        source_id="s",
        schema_fingerprint="a2_reparent",
        table_count=1,
        tables=[
            TableProfile(
                table_id="s:t",
                table_name="t",
                row_count_est=100,
                columns=[
                    ColumnProfile(col_name="order_id", sql_type="INTEGER", nullable=False, is_pk=True, null_ratio=0.0, distinct_count_est=100),
                    ColumnProfile(col_name="product_id", sql_type="INTEGER", nullable=False, is_pk=True, null_ratio=0.0, distinct_count_est=77),
                    ColumnProfile(col_name="status_code", sql_type="VARCHAR", nullable=False, is_pk=False, null_ratio=0.0, distinct_count_est=4, sample_values=["OPEN", "CLOSED"]),
                    ColumnProfile(col_name="qty", sql_type="INTEGER", nullable=False, is_pk=False, null_ratio=0.0, distinct_count_est=10),
                ],
            )
        ],
    )
    ont = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="shop",
        enumerations=[
            OntologyEnumeration(
                enum_uri="urn:opendv:enum:product",
                enumeration_name="Product",
                target_reference_table="ref_product",
                description="Product discontinued enum.",
                codes={"0": "Active", "1": "Discontinued"},
            )
        ],
    )
    draft = DraftVaultIR(
        project_id="a2_reparent",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[
            DraftHubSpec(hub_name="hub_order", key_tier="TIER_3_LOCAL_SCOPED", business_keys=[BusinessKeyPart(table_id="s:t", col_name="order_id", source_id="s", key_tier="TIER_3_LOCAL_SCOPED", bkcc_value="S")], source_bindings=[DraftSourceBinding(source_id="s", table_id="s:t", col_mappings={"order_id": "order_id"})]),
            DraftHubSpec(hub_name="hub_product", key_tier="TIER_3_LOCAL_SCOPED", business_keys=[BusinessKeyPart(table_id="s:t", col_name="product_id", source_id="s", key_tier="TIER_3_LOCAL_SCOPED", bkcc_value="S")], source_bindings=[DraftSourceBinding(source_id="s", table_id="s:t", col_mappings={"product_id": "product_id"})]),
            DraftHubSpec(hub_name="hub_status_code", key_tier="TIER_3_LOCAL_SCOPED", business_keys=[BusinessKeyPart(table_id="s:t", col_name="status_code", source_id="s", key_tier="TIER_3_LOCAL_SCOPED", bkcc_value="S")], source_bindings=[DraftSourceBinding(source_id="s", table_id="s:t", col_mappings={"status_code": "status_code"})]),
        ],
        links=[
            DraftLinkSpec(
                link_name="lnk_order_status",
                link_kind="STANDARD",
                participants=[
                    LinkParticipantSpec(hub_name="hub_order", role_name="O", fk_col_name="hk_order", source_col_names=["order_id"]),
                    LinkParticipantSpec(hub_name="hub_status_code", role_name="ST", fk_col_name="hk_status_code", source_col_names=["status_code"]),
                ],
                source_bindings=[DraftSourceBinding(source_id="s", table_id="s:t", col_mappings={"order_id": "order_id", "status_code": "status_code"})],
            ),
        ],
        satellites=[
            DraftSatelliteSpec(
                sat_name="sat_order_status",
                sat_kind="STANDARD",
                parent_name="lnk_order_status",
                source_bindings=[DraftSourceBinding(source_id="s", table_id="s:t", col_mappings={"qty": "qty"})],
                attributes=[DraftField(name="qty", logical_type="INT64", nullable=False, is_pii=False)],
            ),
            DraftSatelliteSpec(
                sat_name="esat_order_status",
                sat_kind="ESAT",
                parent_name="lnk_order_status",
                source_bindings=[DraftSourceBinding(source_id="s", table_id="s:t", col_mappings={})],
                attributes=[],
            ),
        ],
    )
    out, refs = apply_alg_a2_ref_demotion(draft, [prof], ont)
    assert any(h.hub_name == "hub_product" for h in out.hubs)
    assert all(r.ref_name != "ref_product" for r in refs)
    assert any(r.ref_name == "ref_status_code" for r in refs)
    assert out.links == []
    assert [s.sat_name for s in out.satellites] == ["sat_order_status"]
    assert out.satellites[0].parent_name == "hub_order"
    assert any(a.name == "status_code" for a in out.satellites[0].attributes)

def test_alg_a2_multi_binding_dissolved_link_preserves_all_source_rows_in_step7_duckdb(
    tmp_path: Path,
) -> None:
    """Multi-binding dissolved Link covers all source_bindings and loads all t2 rows into Step-7 DuckDB."""
    from opendv.modeling.models import VerifyDraftRequest
    from opendv.service.workflows.modeling_stateless import verify_draft_stateless
    from opendv.sources.profiler import profile_source
    from opendv.storage.local_runner import SourceAttachment, materialize_duckdb_local

    db1 = tmp_path / "src1.sqlite"
    c1 = sqlite3.connect(db1)
    try:
        c1.executescript(
            """
            CREATE TABLE t1 (order_id INTEGER PRIMARY KEY, status_code TEXT NOT NULL);
            INSERT INTO t1 VALUES (1, 'A'), (2, 'B');
            """
        )
        c1.commit()
    finally:
        c1.close()

    db2 = tmp_path / "src2.sqlite"
    c2 = sqlite3.connect(db2)
    try:
        c2.executescript(
            """
            CREATE TABLE t2 (order_id INTEGER PRIMARY KEY, status_code TEXT NOT NULL);
            INSERT INTO t2 VALUES (10, 'C'), (11, 'A');
            """
        )
        c2.commit()
    finally:
        c2.close()

    p1 = profile_source("s1", "sqlite", str(db1))
    p2 = profile_source("s2", "sqlite", str(db2))
    draft = DraftVaultIR(
        project_id="a2_multi_bind",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[
            DraftHubSpec(
                hub_name="hub_order",
                key_tier="TIER_3_LOCAL_SCOPED",
                business_keys=[
                    BusinessKeyPart(table_id="s1:t1", col_name="order_id", source_id="s1", key_tier="TIER_3_LOCAL_SCOPED", bkcc_value="S1"),
                    BusinessKeyPart(table_id="s2:t2", col_name="order_id", source_id="s2", key_tier="TIER_3_LOCAL_SCOPED", bkcc_value="S2"),
                ],
                source_bindings=[
                    DraftSourceBinding(source_id="s1", table_id="s1:t1", col_mappings={"order_id": "order_id"}),
                    DraftSourceBinding(source_id="s2", table_id="s2:t2", col_mappings={"order_id": "order_id"}),
                ],
            ),
            DraftHubSpec(
                hub_name="hub_status_code",
                key_tier="TIER_3_LOCAL_SCOPED",
                business_keys=[
                    BusinessKeyPart(table_id="s1:t1", col_name="status_code", source_id="s1", key_tier="TIER_3_LOCAL_SCOPED", bkcc_value="S1"),
                    BusinessKeyPart(table_id="s2:t2", col_name="status_code", source_id="s2", key_tier="TIER_3_LOCAL_SCOPED", bkcc_value="S2"),
                ],
                source_bindings=[
                    DraftSourceBinding(source_id="s1", table_id="s1:t1", col_mappings={"status_code": "status_code"}),
                    DraftSourceBinding(source_id="s2", table_id="s2:t2", col_mappings={"status_code": "status_code"}),
                ],
            ),
        ],
        links=[
            DraftLinkSpec(
                link_name="lnk_order_status",
                link_kind="STANDARD",
                participants=[
                    LinkParticipantSpec(hub_name="hub_order", role_name="O", fk_col_name="hk_order", source_col_names=["order_id"]),
                    LinkParticipantSpec(hub_name="hub_status_code", role_name="ST", fk_col_name="hk_status_code", source_col_names=["status_code"]),
                ],
                source_bindings=[
                    DraftSourceBinding(source_id="s1", table_id="s1:t1", col_mappings={"order_id": "order_id", "status_code": "status_code"}),
                    DraftSourceBinding(source_id="s2", table_id="s2:t2", col_mappings={"order_id": "order_id", "status_code": "status_code"}),
                ],
            ),
        ],
        satellites=[
            DraftSatelliteSpec(
                sat_name="sat_order_t1",
                sat_kind="STANDARD",
                parent_name="hub_order",
                source_bindings=[DraftSourceBinding(source_id="s1", table_id="s1:t1", col_mappings={})],
                attributes=[],
            ),
        ],
        column_triage=[
            ColumnTriageEntry(table_id="s1:t1", col_name="order_id", disposition="MODELED", target_ref="hub_order"),
            ColumnTriageEntry(table_id="s1:t1", col_name="status_code", disposition="MODELED", target_ref="lnk_order_status"),
            ColumnTriageEntry(table_id="s2:t2", col_name="order_id", disposition="MODELED", target_ref="hub_order"),
            ColumnTriageEntry(table_id="s2:t2", col_name="status_code", disposition="MODELED", target_ref="lnk_order_status"),
        ],
    )
    ver = verify_draft_stateless(VerifyDraftRequest(draft_ir=draft, profiles=[p1, p2], policy="fast"))
    assert ver.status == "CERTIFIED_FAST", ver.diagnostics
    assert ver.certified_ir is not None

    target_dir = tmp_path / "duckdb_out"
    mig = materialize_duckdb_local(
        ver.certified_ir,
        target_dir,
        attachments=[
            SourceAttachment(source_id="s1", kind="sqlite", path=db1),
            SourceAttachment(source_id="s2", kind="sqlite", path=db2),
        ],
    )
    assert mig.verified is True
    db_files = list(target_dir.glob("*.duckdb"))
    assert db_files
    dconn = duckdb.connect(str(db_files[0]), read_only=True)
    try:
        sat_names = [
            r[0]
            for r in dconn.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'raw_vault' AND table_name LIKE 'sat_%'"
            ).fetchall()
        ]
        all_sat_vals: set[str] = set()
        for sn in sat_names:
            rows_q = dconn.execute(f'SELECT status_code FROM raw_vault."{sn}" WHERE status_code IS NOT NULL').fetchall()
            all_sat_vals.update(str(r[0]) for r in rows_q)
        assert {"A", "B", "C"}.issubset(all_sat_vals), f"Missing t2 values; got {all_sat_vals} across {sat_names}"
    finally:
        dconn.close()

def test_merge_steward_answers_handles_malformed_json_gracefully() -> None:
    """Malformed steward_answers_json starting with '{' must not raise uncaught JSONDecodeError."""
    from opendv.service.workflows._discovery_run_post import merge_steward_answers

    merged = merge_steward_answers(
        {"steward_answers_json": "{not valid json", "steward_answers": ["q1=from_list"]},
        {"q2": "from_new"},
    )
    assert merged == {"q1": "from_list", "q2": "from_new"}

def test_containment_records_pii_asymmetry_when_left_pii_and_right_non_pii_target() -> None:
    """PII-tokenized left column vs non-PII target (has_pii_targets=False) records pii_asymmetry."""
    from opendv.models.pii_tokenizer import tokenize_pii_scalar

    salt = b"unit-test-pii-salt"
    emails = [f"u{i}@example.com" for i in range(1, 8)]
    p_left = SourceProfile(
        source_id="s_l",
        schema_fingerprint="fp_l",
        table_count=1,
        tables=[
            TableProfile(
                table_id="s_l:users",
                table_name="users",
                row_count_est=14,
                columns=[
                    ColumnProfile(col_name="id", sql_type="INTEGER", nullable=False, is_pk=True, null_ratio=0.0, distinct_count_est=14),
                    ColumnProfile(col_name="email", sql_type="VARCHAR", nullable=False, is_pk=False, null_ratio=0.0, distinct_count_est=7, pii_tags=["EMAIL"]),
                ],
            )
        ],
    )
    p_right = SourceProfile(
        source_id="s_r",
        schema_fingerprint="fp_r",
        table_count=1,
        tables=[
            TableProfile(
                table_id="s_r:contacts",
                table_name="contacts",
                row_count_est=7,
                columns=[
                    ColumnProfile(col_name="contact_ref", sql_type="VARCHAR", nullable=False, is_pk=True, null_ratio=0.0, distinct_count_est=7, pii_tags=[]),
                ],
            )
        ],
    )
    rows = {
        "s_l:users": [
            {"id": i + 1, "email": tokenize_pii_scalar(emails[i % len(emails)], salt=salt)}
            for i in range(14)
        ],
        "s_r:contacts": [{"contact_ref": em} for em in emails],
    }
    ovs, diag = compute_pk_containment_overlaps_with_diagnostics(
        [p_left, p_right],
        rows,
        table_sample_flags={"s_l:users": True, "s_r:contacts": True},
        digest_salt=salt,
    )
    assert ovs == []
    assert diag.pii_asymmetry_pairs == ["s_l:users.email->s_r:contacts.contact_ref"]
    assert diag.suppression_counts_by_reason.get("pii_asymmetry") == 1

def test_fetch_real_datasets_offline_preserves_live_northwind_and_verifies_cached_sha256(
    tmp_path: Path,
) -> None:
    """fetch_real_datasets --mode offline must not overwrite existing northwind_original.sqlite and verifies SHA-256."""
    from tests.fixtures.arbitrary_real.fetch_real_datasets import RealDatasetFetcher, sha256_file

    cache = tmp_path / "uat_cache"
    d1_dir = cache / "D1_northwind"
    d1_dir.mkdir(parents=True, exist_ok=True)
    orig = d1_dir / "northwind_original.sqlite"
    conn = sqlite3.connect(orig)
    try:
        conn.execute("CREATE TABLE CustomLiveMarker (id INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO CustomLiveMarker VALUES (42)")
        conn.commit()
    finally:
        conn.close()
    pre_sha = sha256_file(orig)

    fetcher = RealDatasetFetcher(cache_dir=cache, mode="offline")
    res = fetcher.fetch_all(("D1_northwind", "D4_tpcds"))
    assert sha256_file(res["D1_northwind"]["original"]) == pre_sha

    tpcds_db = res["D4_tpcds"]["duckdb"]
    mtime_1 = tpcds_db.stat().st_mtime_ns
    res2 = fetcher.fetch_all(("D4_tpcds",))
    assert res2["D4_tpcds"]["duckdb"].stat().st_mtime_ns == mtime_1

    manifest_path = tmp_path / "bad_sha_manifest.yaml"
    manifest_data = yaml.safe_load(
        (Path(__file__).resolve().parents[2] / "tests/fixtures/arbitrary_real/real_dataset_manifest.yaml").read_text(encoding="utf-8")
    )
    manifest_data["datasets"]["D1_northwind"]["sources"]["northwind_db"]["sha256"] = "0" * 64
    manifest_path.write_text(yaml.safe_dump(manifest_data), encoding="utf-8")
    bad_fetcher = RealDatasetFetcher(cache_dir=cache, mode="offline", manifest_path=manifest_path)
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        bad_fetcher.fetch_all(("D1_northwind",))

"""Cross-surface REST API, D18 loopback, Typer CLI, and MCP tests for WP-1C.5."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path
from typing import Any

import duckdb
import pytest
from fastapi.testclient import TestClient
from mcp.server.mcpserver.exceptions import ToolError
from typer.testing import CliRunner

from opendv.api.server import create_app
from opendv.cli.main import app as cli_app
from opendv.cli.mcp_stdio import create_mcp_stdio_server
from opendv.models import (
    ErrorCode,
    ProjectInitReq,
    SourceAttachReq,
    StorageCompileReq,
    StorageTargetReq,
)
from opendv.models.conformance import (
    CrosswalkBindingSpec,
    EnterpriseCrosswalkContractSpec,
    EnterpriseHubContractSpec,
    LogicalPortContractSpec,
    PublishedDomainContract,
    WitnessVectorSpec,
)
from opendv.models.evolution_lock import LockedHubGrainSpec
from opendv.models.grounding_ext import GlossaryTermSpec
from opendv.models.ir_kernel import execute_hash_recipe
from opendv.models.json_hasher import dumps_jcs_bytes, sha256_jcs
from opendv.models.project import RevisionMetadata
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    WaveMutation,
)
from opendv.models.vault_ir import BusinessKeyPart, DraftField
from opendv.models.vault_ir_certified import (
    BronzeTableSpec,
    CertifiedHubSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    HashRecipeSpec,
    IRField,
    LoadSemanticsSpec,
    PhysicalLayoutHints,
    SourceBindingSpec,
    StagingViewSpec,
)
from opendv.service.app_service import OpenDVService
from opendv.service.workflows._conformance_registry_io import compute_contract_sha256
from tests.cli._cli_test_helpers import run_loopback_api_server
from tests.helpers import InMemoryKeyringBackend


def _compute_real_hk_hex(recipe: HashRecipeSpec, inputs: dict[str, str]) -> str:
    return execute_hash_recipe(recipe, inputs, key_tier="TIER_1_GLOBAL_STANDARD")


def _hub_contract(
    hub_name: str = "hub_instrument",
    *,
    epoch: int = 1,
    owner: str = "equities",
    bk_col: str = "isin",
    bkcc: str = "EQ",
    ports: list[LogicalPortContractSpec] | None = None,
) -> EnterpriseHubContractSpec:
    recipe = HashRecipeSpec(
        target_col=f"hk_{hub_name.removeprefix('hub_')}",
        recipe_kind="HUB_HK",
        bkcc_literal=bkcc,
        source_columns=[bk_col],
        sort_alphabetically=False,
        key_columns=[bk_col],
    )
    vector = WitnessVectorSpec(
        inputs={bk_col: "US0378331005"},
        bkcc_literal=bkcc,
        expected_hk_hex=_compute_real_hk_hex(recipe, {bk_col: "US0378331005"}),
    )
    return EnterpriseHubContractSpec(
        hub_name=hub_name,
        concept_uri=f"https://spec.edmcouncil.org/fibo/ontology/SEC/{hub_name}",
        glossary_term=GlossaryTermSpec(
            label="Financial Instrument",
            definition="Tradable security identifier.",
            aliases=["security", "isin"],
            kind="entity",
        ),
        contract_epoch=epoch,
        grain_lock=LockedHubGrainSpec(
            canonical_bk_tuple=(bk_col,),
            key_tier="TIER_1_GLOBAL_STANDARD",
            bkcc_literals={owner: bkcc},
            bkcc_cols={},
            bk_types={bk_col: "UTF8_STRING"},
        ),
        hash_recipe=recipe,
        witness_vectors=[vector],
        exported_ports=ports or [],
        owner_project_id=owner,
        target_schema_hint="vault_core",
        status="ACTIVE",
    )


def _published_contract(
    *,
    project_id: str = "equities",
    wave_number: int = 1,
    epoch: int = 1,
    hub_name: str = "hub_instrument",
) -> PublishedDomainContract:
    hc = _hub_contract(hub_name=hub_name, epoch=epoch, owner=project_id)
    unsigned = PublishedDomainContract(
        project_id=project_id,
        wave_number=wave_number,
        contract_epoch=epoch,
        hub_contracts=[hc],
        logical_ports=[],
        contract_sha256="0" * 64,
    )
    digest = compute_contract_sha256(unsigned.model_dump(mode="json"))
    return unsigned.model_copy(update={"contract_sha256": digest})


def _setup_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[OpenDVService, Path, dict[str, str]]:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OPENDV_HOME", str(ws / ".opendv"))
    monkeypatch.setenv("LOCALAPPDATA", str(state_dir))
    monkeypatch.setenv("XDG_DATA_HOME", str(state_dir))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(state_dir))
    monkeypatch.setenv("OPENDV_WORKSPACE_ROOTS", str(ws))
    env = {
        "OPENDV_HOME": str(ws / ".opendv"),
        "LOCALAPPDATA": str(state_dir),
        "XDG_DATA_HOME": str(state_dir),
        "XDG_CONFIG_HOME": str(state_dir),
        "OPENDV_WORKSPACE_ROOTS": str(ws),
    }
    svc = OpenDVService(
        ws,
        state_dir=state_dir / "opendv",
        keyring_backend=InMemoryKeyringBackend(),
    )
    return svc, ws, env


def _seed_project_with_ir(svc: OpenDVService, ws: Path, project_id: str) -> str:
    db_path = ws / f"{project_id}.sqlite"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "CREATE TABLE instruments (isin TEXT PRIMARY KEY, ticker TEXT NOT NULL)"
        )
        conn.execute("INSERT INTO instruments VALUES ('US0378331005', 'AAPL')")
        conn.commit()
    finally:
        conn.close()

    svc.init_project(ProjectInitReq(project_id=project_id, domain_namespace="equities"))
    src = svc.attach_source(
        project_id,
        SourceAttachReq(kind="sqlite", uri_or_filename=f"{project_id}.sqlite"),
    )
    prof_env = svc.project_service.get_artifact(
        project_id,
        kind=ArtifactKind.SOURCE_PROFILE,
        key=src.source_id,
        include_payload=True,
    )
    assert isinstance(prof_env.payload, dict)
    tbl = prof_env.payload["tables"][0]
    table_id = str(tbl["table_id"])

    def _f(fid: int, name: str, ltype: str, *, nullable: bool = False) -> IRField:
        return IRField(
            field_id=fid,
            name=name,
            logical_type=ltype,  # type: ignore[arg-type]
            nullable=nullable,
            is_pii=False,
        )

    recipe = HashRecipeSpec(
        target_col="hk_instrument",
        recipe_kind="HUB_HK",
        bkcc_literal="EQ",
        source_columns=["isin"],
        sort_alphabetically=False,
        key_columns=["isin"],
    )
    sat_recipe = HashRecipeSpec(
        target_col="hd_instrument",
        recipe_kind="SAT_HASH_DIFF",
        source_columns=["ticker"],
        sort_alphabetically=True,
    )
    hints = PhysicalLayoutHints(cluster_by_cols=["hk_instrument"])
    ir = CertifiedVaultIR(
        project_id=project_id,
        ontology_version="1.0.0",
        wave_number=1,
        bronze_tables=[
            BronzeTableSpec(
                table_name="instruments",
                source_id=src.source_id,
                source_table_id=table_id,
                columns=[
                    _f(1, "isin", "UTF8_STRING"),
                    _f(2, "ticker", "UTF8_STRING"),
                ],
            )
        ],
        staging_views=[
            StagingViewSpec(
                view_name="stg_instruments",
                source_id=src.source_id,
                source_table_id=table_id,
                col_lineage_mappings={"isin": "isin", "ticker": "ticker"},
                projected_fields=[
                    _f(1, "hk_instrument", "FIXED_BINARY_32"),
                    _f(2, "isin", "UTF8_STRING"),
                    _f(3, "ticker", "UTF8_STRING"),
                ],
                hash_recipes=[recipe, sat_recipe],
            )
        ],
        hubs=[
            CertifiedHubSpec(
                hub_name="hub_instrument",
                concept_uri="https://spec.edmcouncil.org/fibo/ontology/SEC/hub_instrument",
                business_keys=[
                    BusinessKeyPart(
                        source_id=src.source_id,
                        table_id=table_id,
                        col_name="isin",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="EQ",
                    )
                ],
                key_tier="TIER_1_GLOBAL_STANDARD",
                source_bindings=[
                    SourceBindingSpec(
                        source_id=src.source_id,
                        table_id=table_id,
                        col_mappings={"isin": "isin"},
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        hash_recipe=recipe,
                        load_semantics=LoadSemanticsSpec(source_table_id=table_id),
                    )
                ],
                columns=[
                    _f(1, "hk_instrument", "FIXED_BINARY_32"),
                    _f(2, "isin", "UTF8_STRING"),
                    _f(3, "load_dts", "TIMESTAMP_UTC_US"),
                    _f(4, "rec_src", "UTF8_STRING"),
                ],
                hash_recipe=recipe,
                physical_hints=hints,
            )
        ],
        satellites=[
            CertifiedSatelliteSpec(
                sat_name="sat_instrument",
                parent_name="hub_instrument",
                source_id=src.source_id,
                source_table_id=table_id,
                sat_kind="STANDARD",
                source_bindings=[
                    SourceBindingSpec(
                        source_id=src.source_id,
                        table_id=table_id,
                        col_mappings={"isin": "isin", "ticker": "ticker"},
                        hash_recipe=sat_recipe,
                        load_semantics=LoadSemanticsSpec(source_table_id=table_id),
                    )
                ],
                attributes=[
                    DraftField(name="ticker", logical_type="UTF8_STRING", nullable=False, is_pii=False)
                ],
                hash_recipe=sat_recipe,
                columns=[
                    _f(1, "hk_instrument", "FIXED_BINARY_32"),
                    _f(2, "load_dts", "TIMESTAMP_UTC_US"),
                    _f(3, "hash_diff", "FIXED_BINARY_32"),
                    _f(4, "ticker", "UTF8_STRING"),
                    _f(5, "rec_src", "UTF8_STRING"),
                ],
                physical_hints=hints,
            )
        ],
    )
    payload = ir.model_dump(mode="json")
    rev_id = "rev-ir-1"
    view = svc.project_service.get_project_view(project_id)
    with svc.project_service.project_lock(project_id):
        assert view.open_wave_id is not None
        svc.project_service.commit_changeset(
            ProjectChangeSet(
                project_id=project_id,
                required_lease_epoch=view.lease_fence_epoch,
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id=rev_id,
                        kind=ArtifactKind.VAULT_IR,
                        key="default",
                        wave_id=view.open_wave_id,
                        content_sha256=sha256_jcs(payload),
                        payload=payload,
                        metadata=RevisionMetadata(actor="human", reason="test_seed"),
                        deactivate_prior_active=True,
                    )
                ],
                wave_mutations=[
                    WaveMutation(
                        action="update",
                        wave_id=view.open_wave_id,
                        active_vault_ir_rev_id=rev_id,
                        certification_status="CERTIFIED",
                    )
                ],
                project_updates={"active_vault_ir_rev_id": rev_id},
            )
        )
    return table_id


def test_rest_conformance_registry_mounts_explain_and_estate_with_d18_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise REST registry, mounts, explain-scope, estate-tests, 409/422, and D18 guards."""
    svc, ws, _env = _setup_workspace(tmp_path, monkeypatch)
    try:
        _seed_project_with_ir(svc, ws, "equities")
        svc.init_project(ProjectInitReq(project_id="consumer-z3", domain_namespace="risk"))

        reg_dir = ws / "conformance_reg"
        c_v1_path = ws / "eq_v1.json"
        c_v2_path = ws / "eq_v2.json"
        c_v1 = _published_contract(epoch=1, wave_number=1)
        c_v2 = _published_contract(epoch=2, wave_number=2)
        c_v1_path.write_bytes(dumps_jcs_bytes(c_v1.model_dump(mode="json")))
        c_v2_path.write_bytes(dumps_jcs_bytes(c_v2.model_dump(mode="json")))

        app = create_app(service=svc)
        with TestClient(app) as client:
            # 1. Registry init, publish, status, list, verify, propose, snapshot, diff
            r_init = client.post(
                "/api/v1/conformance/registry/init",
                json={"registry_path": str(reg_dir)},
            )
            assert r_init.status_code == 200, r_init.text
            assert r_init.json()["initialized"] is True

            hc_v1 = _hub_contract(epoch=1)
            r_pub = client.post(
                "/api/v1/conformance/registry/publish",
                json={
                    "registry_path": str(reg_dir),
                    "contract": hc_v1.model_dump(mode="json"),
                },
            )
            assert r_pub.status_code == 200, r_pub.text
            assert r_pub.json()["contract_epoch"] == 1

            r_stat = client.get(
                "/api/v1/conformance/registry/status",
                params={"registry_path": str(reg_dir)},
            )
            assert r_stat.status_code == 200
            assert r_stat.json()["hub_count"] == 1

            r_list = client.get(
                "/api/v1/conformance/registry/list",
                params={"registry_path": str(reg_dir)},
            )
            assert r_list.status_code == 200
            assert len(r_list.json()["hubs"]) == 1

            r_ver = client.post(
                "/api/v1/conformance/registry/verify",
                json={"registry_path": str(reg_dir)},
            )
            assert r_ver.status_code == 200
            assert r_ver.json()["valid"] is True
            assert r_ver.json()["witness_checks_passed"] >= 1

            prop_reg = ws / "propose_reg"
            assert (
                client.post(
                    "/api/v1/conformance/registry/init",
                    json={"registry_path": str(prop_reg)},
                ).status_code
                == 200
            )
            r_prop = client.post(
                "/api/v1/conformance/registry/propose",
                json={
                    "registry_path": str(prop_reg),
                    "project_id": "equities",
                    "hub_name": "hub_instrument",
                },
            )
            assert r_prop.status_code == 200, r_prop.text
            assert r_prop.json()["project_id"] == "equities"

            r_snap = client.post(
                "/api/v1/projects/consumer-z3/conformance/snapshot",
                json={"registry_path": str(reg_dir)},
            )
            assert r_snap.status_code == 200, r_snap.text
            assert r_snap.json()["registry_sha256"]

            hc_v2 = _hub_contract(epoch=2)
            r_diff = client.post(
                "/api/v1/conformance/registry/diff",
                json={
                    "old_contract": hc_v1.model_dump(mode="json"),
                    "new_contract": hc_v2.model_dump(mode="json"),
                },
            )
            assert r_diff.status_code == 200
            assert r_diff.json()["epoch_delta"] == 1
            assert r_diff.json()["is_breaking"] is False

            # Publish v2 to registry so mounts show UPSTREAM_WAVE_AVAILABLE
            r_pub2 = client.post(
                "/api/v1/conformance/registry/publish",
                json={
                    "registry_path": str(reg_dir),
                    "contract": hc_v2.model_dump(mode="json"),
                },
            )
            assert r_pub2.status_code == 200

            # 2. Mounts add, list (UPSTREAM_WAVE_AVAILABLE), diff, upgrade, and 409/422 errors
            r_add = client.post(
                "/api/v1/projects/consumer-z3/mounts/add",
                json={"role": "EXTERNAL_READ_ONLY", "contract_file": str(c_v1_path)},
            )
            assert r_add.status_code == 200, r_add.text
            assert r_add.json()[0]["entity_name"] == "hub_instrument"

            r_mlist = client.get(
                "/api/v1/projects/consumer-z3/mounts",
                params={"registry_path": str(reg_dir)},
            )
            assert r_mlist.status_code == 200, r_mlist.text
            assert "UPSTREAM_WAVE_AVAILABLE" in r_mlist.json()[0]["advisories"]

            r_mdiff = client.get(
                "/api/v1/projects/consumer-z3/mounts/diff",
                params={"registry_path": str(reg_dir)},
            )
            assert r_mdiff.status_code == 200
            assert r_mdiff.json()[0]["available_epoch"] == 2

            r_upg = client.post(
                "/api/v1/projects/consumer-z3/mounts/upgrade",
                json={"contract_file": str(c_v2_path), "entity_name": "hub_instrument"},
            )
            assert r_upg.status_code == 200, r_upg.text
            assert r_upg.json()[0]["contract_epoch"] == 2

            # Downgrade attempt -> 409 REVISION_CONFLICT (reason=mounted_epoch_superseded)
            r_409 = client.post(
                "/api/v1/projects/consumer-z3/mounts/upgrade",
                json={"contract_file": str(c_v1_path), "entity_name": "hub_instrument"},
            )
            assert r_409.status_code == 409, r_409.text
            assert r_409.json()["error_code"] == ErrorCode.REVISION_CONFLICT.value
            assert r_409.json()["context"]["reason"] == "mounted_epoch_superseded"

            # Witness vector mismatch -> 422 VERIFICATION_GATE_FAILED
            bad_hc = hc_v2.model_copy(
                update={
                    "contract_epoch": 3,
                    "witness_vectors": [
                        WitnessVectorSpec(
                            inputs={"isin": "US0378331005"},
                            bkcc_literal="EQ",
                            expected_hk_hex="f" * 64,
                        )
                    ],
                }
            )
            r_422 = client.post(
                "/api/v1/conformance/registry/publish",
                json={
                    "registry_path": str(reg_dir),
                    "contract": bad_hc.model_dump(mode="json"),
                },
            )
            assert r_422.status_code == 422, r_422.text
            assert r_422.json()["error_code"] == ErrorCode.VERIFICATION_GATE_FAILED.value
            assert r_422.json()["context"]["reason"] == "conformance_contract_violation"

            # 3. explain-scope on both /vault/explain-scope and /runs/explain-scope
            r_exp = client.post(
                "/api/v1/projects/equities/vault/explain-scope",
                json={"full_rebuild": True},
            )
            assert r_exp.status_code == 200, r_exp.text
            assert r_exp.json()["full_rebuild"] is True
            assert len(r_exp.json()["dirty_tables"]) == 1

            r_exp_alias = client.post(
                "/api/v1/projects/consumer-z3/runs/explain-scope",
                json={"registry_path": str(reg_dir)},
            )
            assert r_exp_alias.status_code == 200, r_exp_alias.text
            assert r_exp_alias.json()["has_zone3_consumer"] is True
            assert r_exp_alias.json()["skip_stage3a"] is True

            # POST /runs rejects explain_scope=True to keep response_model=RunStateResp
            r_runs_bad = client.post(
                "/api/v1/projects/equities/runs",
                json={"explain_scope": True},
            )
            assert r_runs_bad.status_code == 400
            assert r_runs_bad.json()["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value

            # 4. Storage compile with target_id='all' + execute_estate_tests=True fails before compile_all_targets
            r_all_exec = client.post(
                "/api/v1/projects/equities/storage/compile",
                json={"target_id": "all", "execute_estate_tests": True},
            )
            assert r_all_exec.status_code == 400, r_all_exec.text
            assert r_all_exec.json()["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value
            assert r_all_exec.json()["context"]["reason"] == "estate_execution_emit_only"

            # Estate-tests endpoint emits verification SQL pack cleanly
            r_est = client.post(
                "/api/v1/projects/equities/storage/estate-tests",
                json={"target_id": "duckdb_local", "execute_estate_tests": False},
            )
            assert r_est.status_code == 200, r_est.text
            assert r_est.json()["target_id"] == "duckdb_local"
            assert r_est.json()["estate_sql_pack_sha256"]
            assert "verification/estate_verification_pack.sql" in r_est.json()["files"]

            # /conformance/mounts* alias routes
            r_alias_add = client.post(
                "/api/v1/projects/consumer-z3/conformance/mounts",
                json={"role": "EXTERNAL_READ_ONLY", "contract_file": str(c_v2_path)},
            )
            assert r_alias_add.status_code == 200, r_alias_add.text
            r_alias_list = client.get(
                "/api/v1/projects/consumer-z3/conformance/mounts",
                params={"registry_path": str(reg_dir)},
            )
            assert r_alias_list.status_code == 200, r_alias_list.text
            r_alias_diff = client.get(
                "/api/v1/projects/consumer-z3/conformance/mounts/diff",
                params={"registry_path": str(reg_dir)},
            )
            assert r_alias_diff.status_code == 200, r_alias_diff.text
            r_alias_upg = client.post(
                "/api/v1/projects/consumer-z3/conformance/mounts/upgrade",
                json={"contract_file": str(c_v2_path), "entity_name": "hub_instrument"},
            )
            assert r_alias_upg.status_code == 200, r_alias_upg.text

            # from_bundle mount / diff / upgrade using real .opendv.zip export
            bundle_path, _ = svc.export_bundle(
                "equities", mode="full_demo", output_path=ws / "equities.opendv.zip"
            )
            svc.init_project(ProjectInitReq(project_id="consumer-bnd", domain_namespace="risk"))
            r_badd = client.post(
                "/api/v1/projects/consumer-bnd/mounts/add",
                json={"role": "EXTERNAL_READ_ONLY", "from_bundle": str(bundle_path)},
            )
            assert r_badd.status_code == 200, r_badd.text
            assert r_badd.json()[0]["entity_name"] == "hub_instrument"
            r_bdiff = client.get(
                "/api/v1/projects/consumer-bnd/mounts/diff",
                params={"from_bundle": str(bundle_path)},
            )
            assert r_bdiff.status_code == 200, r_bdiff.text
            r_bupg = client.post(
                "/api/v1/projects/consumer-bnd/mounts/upgrade",
                json={"from_bundle": str(bundle_path), "entity_name": "hub_instrument"},
            )
            assert r_bupg.status_code == 200, r_bupg.text

            # OPENDV_WORKSPACE_ROOTS traversal / '../' rejection
            r_trav = client.post(
                "/api/v1/conformance/registry/init",
                json={"registry_path": str(ws / ".." / "escape_reg")},
            )
            assert r_trav.status_code in (400, 422), r_trav.text
            assert r_trav.json()["error_code"] in (
                ErrorCode.ARCHIVE_SECURITY_VIOLATION.value,
                ErrorCode.SYNTAX_INVALID_ARGUMENT.value,
            )

            # Resolved registry_path consistency across status / list / verify
            assert Path(r_stat.json()["registry_path"]) == reg_dir.resolve()
            assert Path(r_list.json()["registry_path"]) == reg_dir.resolve()
            assert Path(r_ver.json()["registry_path"]) == reg_dir.resolve()

            # Proxy forwarding headers rejected with 403 LOOPBACK_ORIGIN_FORBIDDEN
            for hdr_name, hdr_val in (
                ("X-Forwarded-For", "203.0.113.9"),
                ("Via", "1.1 proxy.example"),
                ("CF-Connecting-IP", "203.0.113.9"),
                ("X-Forwarded-Proto", "https"),
                ("X-Forwarded-Port", "443"),
                ("True-Client-IP", "203.0.113.9"),
                ("X-Client-IP", "203.0.113.9"),
            ):
                r_px = client.get(
                    "/api/v1/conformance/registry/status",
                    params={"registry_path": str(reg_dir)},
                    headers={hdr_name: hdr_val},
                )
                assert r_px.status_code == 403, f"{hdr_name}: {r_px.text}"
                assert r_px.json()["error_code"] == ErrorCode.LOOPBACK_ORIGIN_FORBIDDEN.value

            # Migrate duckdb_local -> execute_estate_tests=True passes (200), then duplicate HK -> 422
            r_mig = client.post(
                "/api/v1/projects/equities/storage/migrate",
                json={"target_id": "duckdb_local"},
            )
            assert r_mig.status_code == 200, r_mig.text
            r_est_ok = client.post(
                "/api/v1/projects/equities/storage/estate-tests",
                json={"target_id": "duckdb_local", "execute_estate_tests": True},
            )
            assert r_est_ok.status_code == 200, r_est_ok.text
            assert r_est_ok.json()["executed"] is True
            assert r_est_ok.json()["proof_scope"] == "ESTATE_WAREHOUSE_PUSHDOWN"
            assert r_est_ok.json()["results"]
            assert "violation_count" in r_est_ok.json()["results"][0]["columns"]

            # Inject orphan row into sat_instrument (non-existent hk_instrument) -> 422 estate_verification_failed
            db_file = (
                svc.runtime_store.runtime_project_dir("equities")
                / "targets"
                / "duckdb_local"
                / "equities.duckdb"
            )
            dconn = duckdb.connect(str(db_file))
            try:
                sat_tbl = dconn.execute(
                    "SELECT table_schema, table_name FROM information_schema.tables "
                    "WHERE table_name LIKE '%sat_instrument%' LIMIT 1"
                ).fetchone()
                assert sat_tbl is not None
                fq = f'"{sat_tbl[0]}"."{sat_tbl[1]}"'
                cols_info = dconn.execute(f"DESCRIBE {fq}").fetchall()
                hk_expr = (
                    "from_hex(repeat('ab', 32))"
                    if "BLOB" in str(cols_info[0][1]).upper()
                    else "repeat('ab', 32)"
                )
                rest_cols = ", ".join(
                    "TIMESTAMP '2026-12-01 00:00:00+00'" if c[0] == "load_dts" else f'"{c[0]}"'
                    for c in cols_info[1:]
                )
                dconn.execute(f"INSERT INTO {fq} SELECT {hk_expr}, {rest_cols} FROM {fq} LIMIT 1")
            finally:
                dconn.close()
            r_est_bad = client.post(
                "/api/v1/projects/equities/storage/estate-tests",
                json={"target_id": "duckdb_local", "execute_estate_tests": True},
            )
            assert r_est_bad.status_code == 422, r_est_bad.text
            assert r_est_bad.json()["error_code"] == ErrorCode.VERIFICATION_GATE_FAILED.value
            assert r_est_bad.json()["context"]["reason"] == "estate_verification_failed"

        # 5. D18 Loopback Guards on ALL remote-forbidden endpoints
        remote_app = create_app(
            service=svc, allow_remote_unauthenticated=True, bound_host="0.0.0.0"
        )
        with TestClient(remote_app) as remote_client:
            hdrs = {"host": "10.0.0.9:8420"}
            remote_cases: list[tuple[str, str, dict[str, Any] | None, dict[str, Any] | None]] = [
                ("POST", "/api/v1/conformance/registry/init", {"registry_path": str(reg_dir)}, None),
                ("GET", "/api/v1/conformance/registry/status", None, {"registry_path": str(reg_dir)}),
                ("POST", "/api/v1/conformance/registry/verify", {"registry_path": str(reg_dir)}, None),
                ("GET", "/api/v1/conformance/registry/list", None, {"registry_path": str(reg_dir)}),
                (
                    "POST",
                    "/api/v1/conformance/registry/publish",
                    {"registry_path": str(reg_dir), "contract": hc_v1.model_dump(mode="json")},
                    None,
                ),
                (
                    "POST",
                    "/api/v1/conformance/registry/propose",
                    {"registry_path": str(prop_reg), "project_id": "equities"},
                    None,
                ),
                (
                    "POST",
                    "/api/v1/projects/consumer-z3/conformance/snapshot",
                    {"registry_path": str(reg_dir)},
                    None,
                ),
                (
                    "GET",
                    "/api/v1/projects/consumer-z3/mounts",
                    None,
                    {"registry_path": str(reg_dir)},
                ),
                (
                    "POST",
                    "/api/v1/projects/consumer-z3/mounts/add",
                    {"role": "EXTERNAL_READ_ONLY", "contract_file": str(c_v1_path)},
                    None,
                ),
                (
                    "POST",
                    "/api/v1/projects/consumer-z3/mounts/upgrade",
                    {"contract_file": str(c_v2_path)},
                    None,
                ),
                (
                    "POST",
                    "/api/v1/projects/consumer-z3/mounts/upgrade",
                    {"from_bundle": str(bundle_path)},
                    None,
                ),
                (
                    "POST",
                    "/api/v1/projects/consumer-z3/mounts/upgrade",
                    {"registry_path": str(reg_dir)},
                    None,
                ),
                (
                    "GET",
                    "/api/v1/projects/consumer-z3/mounts/diff",
                    None,
                    {"contract_file": str(c_v1_path)},
                ),
                (
                    "GET",
                    "/api/v1/projects/consumer-z3/mounts/diff",
                    None,
                    {"from_bundle": str(bundle_path)},
                ),
                (
                    "GET",
                    "/api/v1/projects/consumer-z3/mounts/diff",
                    None,
                    {"registry_path": str(reg_dir)},
                ),
                (
                    "POST",
                    "/api/v1/projects/consumer-z3/vault/explain-scope",
                    {"registry_path": str(reg_dir)},
                    None,
                ),
                (
                    "POST",
                    "/api/v1/projects/consumer-z3/runs/explain-scope",
                    {"registry_path": str(reg_dir)},
                    None,
                ),
                (
                    "POST",
                    "/api/v1/projects/equities/storage/compile",
                    {"target_id": "duckdb_local", "execute_estate_tests": True},
                    None,
                ),
                (
                    "POST",
                    "/api/v1/projects/equities/storage/migrate",
                    {"target_id": "duckdb_local", "execute_estate_tests": True},
                    None,
                ),
                (
                    "POST",
                    "/api/v1/projects/equities/storage/regenerate",
                    {"target_id": "duckdb_local", "execute_estate_tests": True},
                    None,
                ),
                (
                    "POST",
                    "/api/v1/projects/equities/storage/estate-tests",
                    {"target_id": "duckdb_local", "execute_estate_tests": True},
                    None,
                ),
            ]
            for method, path, body, params in remote_cases:
                resp = remote_client.request(
                    method, path, json=body, params=params, headers=hdrs
                )
                assert resp.status_code == 403, f"{method} {path}: {resp.status_code} {resp.text}"
                assert resp.json()["error_code"] == ErrorCode.LOOPBACK_ORIGIN_FORBIDDEN.value
    finally:
        svc.close()


def _cli_json(
    runner: CliRunner, args: list[str], env: dict[str, str], expected_exit: int = 0
) -> dict[str, Any]:
    res = runner.invoke(cli_app, ["--json", *args], env=env)
    assert res.exit_code == expected_exit, f"{args} exit={res.exit_code}: {res.output}"
    return json.loads(res.stdout)


def test_cli_and_mcp_conformance_parity_and_capability_gating(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise opendv registry / mount / explain-scope / estate-tests CLI and MCP gating."""
    svc, ws, env = _setup_workspace(tmp_path, monkeypatch)
    _seed_project_with_ir(svc, ws, "equities")
    svc.init_project(ProjectInitReq(project_id="consumer-z3", domain_namespace="risk"))
    reg_dir = ws / "cli_reg"
    c_v1_path = ws / "cli_v1.json"
    c_v1_path.write_bytes(
        dumps_jcs_bytes(_published_contract(epoch=1, wave_number=1).model_dump(mode="json"))
    )
    hc_v2_path = ws / "hc_v2.json"
    hc_v2_path.write_bytes(dumps_jcs_bytes(_hub_contract(epoch=2).model_dump(mode="json")))
    svc.close()

    runner = CliRunner()
    init_env = _cli_json(runner, ["registry", "init", "--registry-path", str(reg_dir)], env)
    assert init_env["data"]["initialized"] is True

    pub_env = _cli_json(
        runner,
        [
            "registry",
            "publish",
            "--registry-path",
            str(reg_dir),
            "--contract-file",
            str(hc_v2_path),
        ],
        env,
    )
    assert pub_env["data"]["contract_epoch"] == 2

    stat_env = _cli_json(
        runner, ["registry", "status", "--registry-path", str(reg_dir)], env
    )
    assert stat_env["data"]["hub_count"] == 1

    ver_env = _cli_json(
        runner, ["registry", "verify", "--registry-path", str(reg_dir)], env
    )
    assert ver_env["data"]["valid"] is True

    mnt_add = _cli_json(
        runner,
        [
            "project",
            "mount",
            "add",
            "--project",
            "consumer-z3",
            "--role",
            "EXTERNAL_READ_ONLY",
            "--contract-file",
            str(c_v1_path),
        ],
        env,
    )
    assert mnt_add["data"][0]["entity_name"] == "hub_instrument"

    mnt_list = _cli_json(
        runner,
        [
            "project",
            "mount",
            "list",
            "--project",
            "consumer-z3",
            "--registry-path",
            str(reg_dir),
        ],
        env,
    )
    assert "UPSTREAM_WAVE_AVAILABLE" in mnt_list["data"][0]["advisories"]

    mnt_upg = _cli_json(
        runner,
        [
            "project",
            "mount",
            "upgrade",
            "--project",
            "consumer-z3",
            "--entity",
            "hub_instrument",
            "--registry-path",
            str(reg_dir),
        ],
        env,
    )
    assert mnt_upg["data"][0]["contract_epoch"] == 2

    exp_env = _cli_json(
        runner,
        [
            "vault",
            "build",
            "--project",
            "equities",
            "--full-rebuild",
            "--explain-scope",
            "--registry-path",
            str(reg_dir),
        ],
        env,
    )
    assert exp_env["data"]["full_rebuild"] is True
    assert len(exp_env["data"]["dirty_tables"]) == 1

    cw_spec = EnterpriseCrosswalkContractSpec(
        sal_name="sal_inst_eq",
        left_hub="hub_instrument",
        right_hub="hub_instrument",
        contract_epoch=1,
        crosswalk_bindings=[
            CrosswalkBindingSpec(
                source_entity="sal_inst_eq",
                left_key_cols=["isin"],
                right_key_cols=["isin"],
            )
        ],
        status="ACTIVE",
    )
    comp_env = _cli_json(
        runner,
        [
            "storage",
            "compile",
            "--project",
            "equities",
            "--target",
            "duckdb_local",
            "--include-estate-tests",
            "--high-water-mark",
            "2020-01-01T00:00:00Z",
            "--prefix-len",
            "12",
            "--crosswalk",
            cw_spec.model_dump_json(),
        ],
        env,
    )
    assert comp_env["data"]["manifest"]["estate_sql_pack_sha256"]

    # Explicit default high_water_mark="1970-01-01T00:00:00Z" / prefix_len=8 accepted
    svc_chk = OpenDVService(
        ws,
        state_dir=tmp_path / "state" / "opendv",
        keyring_backend=InMemoryKeyringBackend(),
    )
    try:
        res_def = svc_chk.compile_target(
            "equities",
            StorageCompileReq(
                target_id="duckdb_local",
                include_estate_tests=True,
                high_water_mark="2025-01-01T00:00:00Z",
                prefix_len=16,
            ),
            high_water_mark="1970-01-01T00:00:00Z",
            prefix_len=8,
        )
        assert not isinstance(res_def, list)
        pack_txt = (
            svc_chk.runtime_store.runtime_project_dir("equities")
            / "targets"
            / "duckdb_local"
            / "verification"
            / "estate_verification_pack.sql"
        ).read_text(encoding="utf-8")
        assert "1970-01-01" in pack_txt
        assert "1, 8)" in pack_txt
        res_mig_chk = svc_chk.migrate_target(
            "equities",
            StorageTargetReq(
                target_id="duckdb_local",
                include_estate_tests=True,
                high_water_mark="2025-01-01T00:00:00Z",
                prefix_len=16,
            ),
            high_water_mark="1970-01-01T00:00:00Z",
            prefix_len=8,
        )
        assert res_mig_chk.verified is True
        pack_mig = (
            svc_chk.runtime_store.runtime_project_dir("equities")
            / "targets"
            / "duckdb_local"
            / "verification"
            / "estate_verification_pack.sql"
        ).read_text(encoding="utf-8")
        assert "1970-01-01" in pack_mig
        assert "1, 8)" in pack_mig
    finally:
        svc_chk.close()

    est_env = _cli_json(
        runner,
        ["storage", "estate-tests", "--project", "equities", "--target", "duckdb_local"],
        env,
    )
    assert est_env["data"]["estate_sql_pack_sha256"]

    # MCP capability gating
    async def _check_mcp() -> None:
        ro_srv = create_mcp_stdio_server(
            profile="project",
            capability="read_only",
            project_id="consumer-z3",
            workspace_root=ws,
            state_dir=tmp_path / "state" / "opendv",
        )
        try:
            ro_names = {t.name for t in await ro_srv.list_tools()}
            assert {
                "registry_status",
                "registry_verify",
                "project_mount_list",
                "project_mount_diff",
                "vault_explain_scope",
            }.issubset(ro_names)
            assert not (
                {
                    "registry_init",
                    "registry_propose",
                    "project_mount_add",
                    "project_mount_upgrade",
                }
                & ro_names
            )
            res_stat = await ro_srv.call_tool(
                "registry_status", {"registry_path": str(reg_dir)}
            )
            assert json.loads(res_stat.content[0].text)["hub_count"] == 1  # type: ignore[union-attr]
            for denied_tool, denied_args in (
                ("registry_init", {"registry_path": str(ws / "denied_reg")}),
                ("registry_propose", {"registry_path": str(reg_dir)}),
                (
                    "project_mount_add",
                    {"role": "EXTERNAL_READ_ONLY", "contract_file": str(c_v1_path)},
                ),
                ("project_mount_upgrade", {"contract_file": str(c_v1_path)}),
            ):
                with pytest.raises(ToolError) as exc_info:
                    await ro_srv.call_tool(denied_tool, denied_args)
                assert ErrorCode.CAPABILITY_DENIED.value in str(exc_info.value), denied_tool
        finally:
            if ro_srv._resource_service is not None:
                ro_srv._resource_service.close()

        ag_srv = create_mcp_stdio_server(
            profile="project",
            capability="agent_stage",
            project_id="equities",
            workspace_root=ws,
            state_dir=tmp_path / "state" / "opendv",
        )
        try:
            ag_names = {t.name for t in await ag_srv.list_tools()}
            assert {
                "registry_init",
                "registry_status",
                "registry_verify",
                "registry_propose",
                "project_mount_add",
                "project_mount_list",
                "project_mount_upgrade",
                "project_mount_diff",
                "vault_explain_scope",
            }.issubset(ag_names)
            res_exp = await ag_srv.call_tool(
                "vault_explain_scope", {"full_rebuild": True}
            )
            assert json.loads(res_exp.content[0].text)["full_rebuild"] is True  # type: ignore[union-attr]
        finally:
            if ag_srv._resource_service is not None:
                ag_srv._resource_service.close()

        all_srv = create_mcp_stdio_server(
            profile="all",
            capability="steward_full",
            project_id="equities",
            workspace_root=ws,
            state_dir=tmp_path / "state" / "opendv",
        )
        try:
            all_names = {t.name for t in await all_srv.list_tools()}
            assert {
                "registry_init",
                "registry_status",
                "registry_verify",
                "registry_propose",
                "project_mount_add",
                "project_mount_list",
                "project_mount_upgrade",
                "project_mount_diff",
                "vault_explain_scope",
            }.issubset(all_names)
        finally:
            if all_srv._resource_service is not None:
                all_srv._resource_service.close()

    asyncio.run(_check_mcp())

    # CLI --api-url remote proxy denial (real forwarding HTTP proxy injecting X-Forwarded-For)
    import http.server
    import threading
    import urllib.error
    import urllib.request

    svc_srv = OpenDVService(
        ws,
        state_dir=tmp_path / "state" / "opendv",
        keyring_backend=InMemoryKeyringBackend(),
    )
    try:
        with run_loopback_api_server(svc_srv) as upstream_url:

            class _ProxyHandler(http.server.BaseHTTPRequestHandler):
                def log_message(self, format: str, *args: Any) -> None:
                    pass

                def do_POST(self) -> None:
                    length = int(self.headers.get("Content-Length", "0"))
                    body = self.rfile.read(length)
                    req = urllib.request.Request(
                        f"{upstream_url}{self.path}",
                        data=body,
                        headers={
                            "Content-Type": self.headers.get("Content-Type", "application/json"),
                            "X-Forwarded-For": "203.0.113.9",
                        },
                        method="POST",
                    )
                    try:
                        with urllib.request.urlopen(req, timeout=10) as resp:
                            status, data = resp.status, resp.read()
                            ctype = resp.headers.get("Content-Type", "application/json")
                    except urllib.error.HTTPError as err:
                        status, data = err.code, err.read()
                        ctype = err.headers.get("Content-Type", "application/problem+json")
                    self.send_response(status)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)

            proxy = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _ProxyHandler)
            px_thread = threading.Thread(target=proxy.serve_forever, daemon=True)
            px_thread.start()
            try:
                px_url = f"http://127.0.0.1:{proxy.server_address[1]}"
                px_res = runner.invoke(
                    cli_app,
                    [
                        "--api-url",
                        px_url,
                        "--json",
                        "registry",
                        "init",
                        "--registry-path",
                        str(ws / "px_reg"),
                    ],
                    env=env,
                )
                assert px_res.exit_code != 0
                assert ErrorCode.LOOPBACK_ORIGIN_FORBIDDEN.value in px_res.stdout
            finally:
                proxy.shutdown()
                proxy.server_close()
    finally:
        svc_srv.close()

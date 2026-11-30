"""Tier 4 realistic multi-feature E2E application workflows (Part 1: E2E-W1..W3)."""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any

import anyio
import pytest

from opendv.models.errors import CliExitCode, ErrorCode
from tests.e2e_project._e2e_harness import (
    build_account_draft_ir_dict,
    build_account_ontology_yaml,
    call_mcp_json,
    copy_public_am_file,
    create_csv_fixture,
    create_scanned_pdf,
    loopback_server,
    open_mcp,
    run_cli_subproc,
    update_fake_agy_wave,
    write_fake_agy_bin,
)
from tests.e2e_project.conftest import E2EProjectWorkspace


@pytest.mark.slow
def test_e2e_w1_two_wave_financial_custody_evolution_and_schema_drift(
    e2e_ws: E2EProjectWorkspace,
) -> None:
    """E2E-W1: Two-Wave Financial Custody Evolution & Schema Drift Recovery."""
    baseline_path = e2e_ws.workspace / "custody_ont.yaml"
    baseline_path.write_text(build_account_ontology_yaml(), encoding="utf-8")

    assert (
        run_cli_subproc(
            e2e_ws,
            [
                "project",
                "init",
                "--project",
                "w1-custody",
                "--namespace",
                "ibor",
                "--baseline",
                str(baseline_path),
            ],
        ).returncode
        == 0
    )

    csv_w1 = create_csv_fixture(e2e_ws.workspace / "custody_w1.csv")
    pdf_scan = create_scanned_pdf(e2e_ws.workspace / "custody_scan.pdf", num_pages=2)
    notes_md = copy_public_am_file(e2e_ws, "am_stewardship_domain_notes.md")

    src_csv = run_cli_subproc(
        e2e_ws, ["source", "attach", "--project", "w1-custody", "--kind", "csv", "--uri", str(csv_w1)]
    )
    assert src_csv.returncode == 0, src_csv.stdout
    sid_w1 = src_csv.data["source_id"]

    src_pdf = run_cli_subproc(
        e2e_ws,
        ["source", "attach", "--project", "w1-custody", "--kind", "pdf", "--uri", str(pdf_scan)],
    )
    assert src_pdf.returncode == 0, src_pdf.stdout
    doc_id = src_pdf.data["source_id"]

    assert (
        run_cli_subproc(
            e2e_ws, ["source", "note", "--project", "w1-custody", "--path", str(notes_md)]
        ).returncode
        == 0
    )
    assert (
        run_cli_subproc(
            e2e_ws,
            [
                "source",
                "approve-scan",
                "--project",
                "w1-custody",
                "--doc",
                doc_id,
                "--pages",
                "1",
                "--rationale",
                "Approve page 1 custody summary for wave-1",
            ],
        ).returncode
        == 0
    )

    # Query table_id via MCP read_only so fake agy emits matching DraftVaultIR
    tids: list[str] = []

    async def _fetch_tid() -> None:
        async with open_mcp(
            e2e_ws, profile="project", capability="read_only", project="w1-custody"
        ) as (sess, _tools):
            err, tbls, _ = await call_mcp_json(
                sess, "evidence_tables_index", {"source_id": sid_w1}
            )
            assert not err and tbls
            tids.append(tbls[0]["table_id"])

    anyio.run(_fetch_tid)
    tid_w1 = tids[0]

    w1_ir = build_account_draft_ir_dict("w1-custody", sid_w1, tid_w1, wave_number=1)
    w1_ir["hubs"][0]["business_keys"][0]["bkcc_value"] = "GLOBAL"
    w2_ir = build_account_draft_ir_dict("w1-custody", sid_w1, tid_w1, wave_number=2)
    w2_ir["hubs"][0]["business_keys"][0]["bkcc_value"] = "GLOBAL"
    agy_dir = e2e_ws.root / "agy_w1"
    agy = write_fake_agy_bin(agy_dir, draft_ir=w1_ir, w2_draft_ir=w2_ir, step4_ops=[])
    agy_env = {"OPENDV_AGY_CLI_BIN": str(agy)}

    ont_run = run_cli_subproc(
        e2e_ws, ["ontology", "construct", "--project", "w1-custody", "--wait"], env_extra=agy_env
    )
    assert ont_run.returncode == 0, ont_run.stdout

    v1_build = run_cli_subproc(
        e2e_ws, ["vault", "build", "--project", "w1-custody", "--seal", "--wait"], env_extra=agy_env
    )
    assert v1_build.returncode == 0, v1_build.stdout

    mig1 = run_cli_subproc(
        e2e_ws,
        ["storage", "migrate", "--project", "w1-custody", "--target", "duckdb_local", "--wave", "wave-1"],
    )
    assert mig1.returncode == 0, mig1.stdout
    q1 = run_cli_subproc(
        e2e_ws,
        [
            "storage",
            "query",
            "--project",
            "w1-custody",
            "--sql",
            "SELECT COUNT(*) AS cnt FROM raw_vault.hub_account WHERE account_id LIKE 'ACC-%'",
        ],
    )
    assert q1.returncode == 0 and q1.data["rows"][0][0] == 2

    # Wave 2: attach drifted CSV -> auto-opens wave-2, wave-1 remains frozen
    csv_w2 = create_csv_fixture(e2e_ws.workspace / "custody_w2.csv", extra_col="custody_tier")
    src_w2 = run_cli_subproc(
        e2e_ws, ["source", "attach", "--project", "w1-custody", "--kind", "csv", "--uri", str(csv_w2)]
    )
    assert src_w2.returncode == 0
    sid_w2 = src_w2.data["source_id"]

    tids_w2: list[str] = []

    async def _fetch_tid2() -> None:
        async with open_mcp(
            e2e_ws, profile="project", capability="read_only", project="w1-custody"
        ) as (sess, _tools):
            err, tbls, _ = await call_mcp_json(
                sess, "evidence_tables_index", {"source_id": sid_w2}
            )
            assert not err and tbls
            tids_w2.append(tbls[0]["table_id"])

    anyio.run(_fetch_tid2)
    tid_w2 = tids_w2[0]

    w2_ir["column_triage"].extend(
        [
            {
                "table_id": tid_w2,
                "col_name": "account_id",
                "disposition": "OMITTED_INTENTIONALLY",
                "target_ref": None,
                "rationale": "Duplicate account_id covered by wave-1 source",
            },
            {
                "table_id": tid_w2,
                "col_name": "account_name",
                "disposition": "OMITTED_INTENTIONALLY",
                "target_ref": None,
                "rationale": "Duplicate account_name covered by wave-1 source",
            },
            {
                "table_id": tid_w2,
                "col_name": "status",
                "disposition": "OMITTED_INTENTIONALLY",
                "target_ref": None,
                "rationale": "Duplicate status covered by wave-1 source",
            },
            {
                "table_id": tid_w2,
                "col_name": "custody_tier",
                "disposition": "OMITTED_INTENTIONALLY",
                "target_ref": None,
                "rationale": "Drifted custody_tier deferred with steward waiver",
            },
        ]
    )
    write_fake_agy_bin(agy_dir, draft_ir=w1_ir, w2_draft_ir=w2_ir, step4_ops=[])
    update_fake_agy_wave(agy_dir, active_wave=2)

    waive = run_cli_subproc(
        e2e_ws,
        [
            "vault",
            "waive",
            "--project",
            "w1-custody",
            "--rule",
            "V6B-01",
            "--entity",
            "sat_account_core",
            "--rationale",
            "Steward reviewed custody_tier drift for wave-2 audit compliance.",
        ],
    )
    assert waive.returncode == 0, waive.stdout

    v2_build = run_cli_subproc(
        e2e_ws, ["vault", "build", "--project", "w1-custody", "--seal", "--wait"], env_extra=agy_env
    )
    assert v2_build.returncode == 0, v2_build.stdout

    waves = run_cli_subproc(e2e_ws, ["project", "wave", "list", "--project", "w1-custody"]).data
    assert [(w["wave_id"], w["status"]) for w in waves] == [("wave-1", "SEALED"), ("wave-2", "SEALED")]

    ver = run_cli_subproc(e2e_ws, ["project", "verify", "--project", "w1-custody"])
    assert ver.returncode == 0 and ver.data["ok"] is True


def test_e2e_w2_portable_full_demo_distribution_across_isolated_workspaces(
    e2e_ws: E2EProjectWorkspace,
) -> None:
    """E2E-W2: Portable Demo Distribution (--full-demo) Across Isolated Workspaces."""
    baseline = e2e_ws.workspace / "w2_ont.yaml"
    baseline.write_text(build_account_ontology_yaml(), encoding="utf-8")
    assert (
        run_cli_subproc(
            e2e_ws,
            ["project", "init", "--project", "w2-demo", "--namespace", "ibor", "--baseline", str(baseline)],
        ).returncode
        == 0
    )

    csv_path = create_csv_fixture(e2e_ws.workspace / "w2_accounts.csv")
    pdf_path = copy_public_am_file(e2e_ws, "am_custody_and_voting_guide.pdf")
    sid = run_cli_subproc(
        e2e_ws, ["source", "attach", "--project", "w2-demo", "--kind", "csv", "--uri", str(csv_path)]
    ).data["source_id"]
    assert (
        run_cli_subproc(
            e2e_ws, ["source", "attach", "--project", "w2-demo", "--kind", "pdf", "--uri", str(pdf_path)]
        ).returncode
        == 0
    )

    tids: list[str] = []

    async def _seed_and_tid() -> None:
        async with open_mcp(
            e2e_ws, profile="all", capability="steward_full", project="w2-demo"
        ) as (sess, _tools):
            err, tbls, _ = await call_mcp_json(sess, "evidence_tables_index", {"source_id": sid})
            assert not err and tbls
            tids.append(tbls[0]["table_id"])
            g_err, _, _ = await call_mcp_json(
                sess,
                "artifact_put",
                {
                    "kind": "core.grounding_receipt",
                    "key": "w2-grnd",
                    "wave_id": "wave-1",
                    "payload": {
                        "receipt_id": "w2-grnd",
                        "target_kind": "table_anchor",
                        "table_id": tbls[0]["table_id"],
                        "schema_fingerprint": "fp-w2",
                        "standard_uri": "https://spec.edmcouncil.org/fibo/Account",
                        "reference_pack_id": "fibo-core-v2",
                        "reference_pack_sha256": hashlib.sha256(b"pack").hexdigest(),
                        "confidence": "0.95",
                        "mapping_type": "skos:exactMatch",
                        "provenance": "server_verified",
                    },
                },
            )
            assert not g_err
            m_err, _, _ = await call_mcp_json(
                sess,
                "artifact_put",
                {
                    "kind": "core.mcp_receipt",
                    "key": "w2-mcpr",
                    "payload": {
                        "receipt_id": "w2-mcpr",
                        "server_id": "fibo-ext",
                        "tool_name": "resolve",
                        "args_sha256": hashlib.sha256(b"{}").hexdigest(),
                        "content_sha256": hashlib.sha256(b"res").hexdigest(),
                        "masked_excerpt": "Custody account anchor",
                    },
                },
            )
            assert not m_err

    anyio.run(_seed_and_tid)
    agy = write_fake_agy_bin(
        e2e_ws.root / "agy_w2",
        draft_ir=build_account_draft_ir_dict("w2-demo", sid, tids[0], wave_number=1),
    )
    assert (
        run_cli_subproc(
            e2e_ws,
            ["vault", "build", "--project", "w2-demo", "--wait"],
            env_extra={"OPENDV_AGY_CLI_BIN": str(agy)},
        ).returncode
        == 0
    )
    assert (
        run_cli_subproc(
            e2e_ws,
            [
                "storage",
                "migrate",
                "--project",
                "w2-demo",
                "--target",
                "duckdb_local",
                "--wave",
                "wave-1",
                "--seal",
            ],
        ).returncode
        == 0
    )

    bundle_path = e2e_ws.workspace / "w2-demo.full_demo.opendv.zip"
    exp = run_cli_subproc(
        e2e_ws,
        ["project", "export", "--project", "w2-demo", "--full-demo", "--out", str(bundle_path)],
    )
    assert exp.returncode == 0

    # Import into a fresh isolated workspace & OPENDV_HOME
    import shutil

    ws2_dir = e2e_ws.root / "ws2"
    ws2_dir.mkdir(parents=True, exist_ok=True)
    ws2_bundle = ws2_dir / bundle_path.name
    shutil.copy2(bundle_path, ws2_bundle)
    ws2_env = {"OPENDV_HOME": str(ws2_dir / ".opendv")}

    imp_ok = run_cli_subproc(
        e2e_ws, ["project", "import", str(ws2_bundle)], cwd=ws2_dir, env_extra=ws2_env
    )
    assert imp_ok.returncode == 0, imp_ok.stdout
    assert imp_ok.data["project_id"] == "w2-demo"
    assert imp_ok.data["resolved_conflict"] == "none"
    assert set(imp_ok.data["unverified_receipt_ids"]) >= {"w2-grnd", "w2-mcpr"}

    imp_fail = run_cli_subproc(
        e2e_ws,
        ["project", "import", str(ws2_bundle), "--conflict", "fail"],
        cwd=ws2_dir,
        env_extra=ws2_env,
    )
    assert imp_fail.returncode == CliExitCode.CONFLICT_OR_LOCKED
    assert imp_fail.error_code == ErrorCode.PROJECT_ID_CONFLICT

    imp_c1 = run_cli_subproc(
        e2e_ws,
        ["project", "import", str(ws2_bundle), "--conflict", "rename"],
        cwd=ws2_dir,
        env_extra=ws2_env,
    )
    assert imp_c1.returncode == 0 and imp_c1.data["project_id"] == "w2-demo-copy"

    imp_c2 = run_cli_subproc(
        e2e_ws,
        ["project", "import", str(ws2_bundle), "--conflict", "rename"],
        cwd=ws2_dir,
        env_extra=ws2_env,
    )
    assert imp_c2.returncode == 0 and imp_c2.data["project_id"] == "w2-demo-copy-1"

    q_copy = run_cli_subproc(
        e2e_ws,
        [
            "storage",
            "query",
            "--project",
            "w2-demo-copy-1",
            "--sql",
            "SELECT COUNT(*) AS cnt FROM raw_vault.hub_account WHERE account_id LIKE 'ACC-%'",
        ],
        cwd=ws2_dir,
        env_extra=ws2_env,
    )
    assert q_copy.returncode == 0 and q_copy.data["rows"][0][0] == 2

    ver_copy = run_cli_subproc(
        e2e_ws, ["project", "verify", "--project", "w2-demo-copy-1"], cwd=ws2_dir, env_extra=ws2_env
    )
    assert ver_copy.returncode == 0 and ver_copy.data["ok"] is True


def test_e2e_w3_multi_client_governance_parity_rest_cli_and_mcp(
    e2e_ws: E2EProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E2E-W3: Multi-Client Governance Parity (REST + --api-url CLI + Stdio MCP)."""
    agy_dir = e2e_ws.root / "agy_w3"
    monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(write_fake_agy_bin(agy_dir, draft_ir={})))

    with loopback_server(e2e_ws) as srv, srv.client() as http:
        assert (
            http.post(
                "/api/v1/projects",
                json={
                    "project_id": "w3-gov",
                    "domain_namespace": "ibor",
                    "baseline_content": build_account_ontology_yaml(),
                    "baseline_format": "yaml",
                },
            ).status_code
            == 200
        )
        csv_path = create_csv_fixture(e2e_ws.workspace / "w3.csv")
        sid = http.post(
            "/api/v1/projects/w3-gov/sources",
            json={"kind": "csv", "uri_or_filename": str(csv_path)},
        ).json()["source_id"]
        tid = http.get("/api/v1/projects/w3-gov/evidence/tables/index").json()[0]["table_id"]
        write_fake_agy_bin(
            agy_dir, draft_ir=build_account_draft_ir_dict("w3-gov", sid, tid, wave_number=1)
        )

        async def _agent_stage_mcp() -> None:
            async with open_mcp(
                e2e_ws, profile="all", capability="agent_stage", project="w3-gov"
            ) as (sess, tools):
                assert {"project_get", "ontology_construct", "vault_build", "storage_compile"} <= set(
                    tools
                )
                assert "wave_seal" not in tools
                assert "artifact_put" not in tools
                seal_err, seal_res, _ = await call_mcp_json(
                    sess, "vault_build", {"policy": "balanced", "seal": True}
                )
                assert seal_err and seal_res["error_code"] == ErrorCode.CAPABILITY_DENIED

        anyio.run(_agent_stage_mcp)

        build_cli = run_cli_subproc(
            e2e_ws, ["vault", "build", "--project", "w3-gov", "--wait"], api_url=srv.url
        )
        assert build_cli.returncode == 0, build_cli.stdout

        seal_cli = run_cli_subproc(
            e2e_ws, ["project", "wave", "seal", "--project", "w3-gov"], api_url=srv.url
        )
        assert seal_cli.returncode == 0
        assert seal_cli.data["wave_id"] == "wave-1"

        async def _steward_full_mcp() -> None:
            async with open_mcp(
                e2e_ws, profile="all", capability="steward_full", project="w3-gov"
            ) as (sess, tools):
                assert "wave_seal" in tools and "artifact_put" in tools
                frz_err, frz_res, _ = await call_mcp_json(
                    sess,
                    "artifact_put",
                    {
                        "kind": "core.concept_memory",
                        "key": "mem-sealed",
                        "wave_id": "wave-1",
                        "payload": {"term": "Account", "state": "PINNED"},
                    },
                )
                assert frz_err and frz_res["error_code"] == ErrorCode.WAVE_SEALED

                ok_err, _, _ = await call_mcp_json(
                    sess,
                    "artifact_put",
                    {
                        "kind": "core.target_config",
                        "key": "duckdb_local",
                        "wave_id": "wave-1",
                        "payload": {"threads": 2},
                    },
                )
                assert not ok_err

        anyio.run(_steward_full_mcp)

    db_file = e2e_ws.project_sqlite("w3-gov")
    renamed = db_file.with_suffix(".sqlite.closed")
    db_file.rename(renamed)
    renamed.rename(db_file)

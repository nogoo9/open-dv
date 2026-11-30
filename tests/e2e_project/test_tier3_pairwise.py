"""Tier 3 pairwise cross-feature E2E tests (Part 1: Scenarios 1-6)."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import anyio
import pytest

from opendv.models.errors import ErrorCode
from tests.e2e_project._e2e_harness import (
    build_account_draft_ir_dict,
    build_account_ontology_yaml,
    call_mcp_json,
    create_csv_fixture,
    create_scanned_pdf,
    loopback_server,
    open_mcp,
    open_rest_client,
    run_cli_subproc,
    write_fake_agy_bin,
)
from tests.e2e_project.conftest import E2EProjectWorkspace


def _init_and_attach_csv(
    client: Any,
    ws: E2EProjectWorkspace,
    project_id: str,
    *,
    csv_name: str = "accounts.csv",
    include_pii: bool = False,
) -> tuple[str, str, Path]:
    resp = client.post(
        "/api/v1/projects",
        json={
            "project_id": project_id,
            "domain_namespace": "ibor",
            "baseline_content": build_account_ontology_yaml(),
            "baseline_format": "yaml",
        },
    )
    assert resp.status_code == 200, resp.text
    csv_path = create_csv_fixture(ws.workspace / csv_name, include_pii=include_pii)
    src_resp = client.post(
        f"/api/v1/projects/{project_id}/sources",
        json={"kind": "csv", "uri_or_filename": str(csv_path)},
    )
    assert src_resp.status_code == 200, src_resp.text
    source_id = src_resp.json()["source_id"]
    tbl_resp = client.get(f"/api/v1/projects/{project_id}/evidence/tables/index")
    assert tbl_resp.status_code == 200
    tables = [t for t in tbl_resp.json() if t["source_id"] == source_id]
    assert tables
    return source_id, tables[0]["table_id"], csv_path


def _poll_run(client: Any, project_id: str, run_id: str, *, timeout: float = 20.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = client.get(f"/api/v1/projects/{project_id}/runs/{run_id}")
        assert r.status_code == 200
        data = r.json()
        if data["status"] in ("COMPLETED", "FAILED", "HOLD_CHECKPOINTED", "UNCERTIFIED_DRAFT"):
            return data
        time.sleep(0.05)
    raise TimeoutError(f"Run {run_id} did not finish within {timeout}s")


def _wait_for_file(path: Path, *, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(0.05)
    raise TimeoutError(f"Timed out waiting for {path}")


def test_t3_01_wave_seal_bundle_export_rename_and_duckdb_query(
    e2e_ws: E2EProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pair 1: Wave Seal x Bundle Export/Import x Rename (-copy -> -copy-1, JCS re-hash, DuckDB)."""
    with open_rest_client(e2e_ws) as client:
        sid, tid, _ = _init_and_attach_csv(client, e2e_ws, "t3-seal")
        agy = write_fake_agy_bin(
            e2e_ws.root / "agy_t3_01",
            draft_ir=build_account_draft_ir_dict("t3-seal", sid, tid, wave_number=1),
        )
        monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(agy))
        run = client.post("/api/v1/projects/t3-seal/runs", json={"policy": "balanced", "seal": True})
        assert run.status_code == 202, run.text
        assert _poll_run(client, "t3-seal", run.json()["run_id"])["status"] == "COMPLETED"

        mig = client.post(
            "/api/v1/projects/t3-seal/storage/migrate",
            json={"target_id": "duckdb_local", "wave_id": "wave-1"},
        )
        assert mig.status_code == 200, mig.text
        assert mig.json()["verified"] is True

        proj = client.get("/api/v1/projects/t3-seal").json()
        assert proj["latest_sealed_wave_id"] == "wave-1"
        assert proj["open_wave_id"] is None
        assert client.get("/api/v1/projects/t3-seal/sources").json()[0]["locked_in_wave"] == "wave-1"

        bundle_path = e2e_ws.workspace / "t3-seal.opendv.zip"
        dl = client.get("/api/v1/projects/t3-seal/bundle?mode=full_demo")
        assert dl.status_code == 200
        bundle_path.write_bytes(dl.content)

        imp1 = client.post(
            "/api/v1/projects/import",
            json={"bundle_path": str(bundle_path), "conflict": "rename"},
        )
        assert imp1.status_code == 200, imp1.text
        assert imp1.json()["project_id"] == "t3-seal-copy"

        imp2 = client.post(
            "/api/v1/projects/import",
            json={"bundle_path": str(bundle_path), "conflict": "rename"},
        )
        assert imp2.status_code == 200, imp2.text
        assert imp2.json()["project_id"] == "t3-seal-copy-1"
        assert imp2.json()["resolved_conflict"] == "renamed"

        verify = client.post("/api/v1/projects/t3-seal-copy-1/verify")
        assert verify.status_code == 200
        assert verify.json()["ok"] is True
        assert verify.json()["integrity_ok"] is True

        w_detail = client.get("/api/v1/projects/t3-seal-copy-1/waves/wave-1").json()
        assert w_detail["wave"]["status"] == "SEALED"
        assert w_detail["wave"]["certification_status"] == "CERTIFIED"
        assert (
            client.get("/api/v1/projects/t3-seal-copy-1/sources").json()[0]["locked_in_wave"]
            == "wave-1"
        )

        q_res = client.post(
            "/api/v1/projects/t3-seal-copy-1/storage/query",
            json={"sql": "SELECT COUNT(*) AS cnt FROM raw_vault.hub_account WHERE account_id LIKE 'ACC-%'"},
        )
        assert q_res.status_code == 200, q_res.text
        assert q_res.json()["rows"][0][0] == 2


def test_t3_02_active_lease_blocks_delete_and_migrate_while_export_coexists(
    e2e_ws: E2EProjectWorkspace,
) -> None:
    """Pair 2: Leases (active_job_lease / duckdb_write / duckdb_export_read) x Export x Delete."""
    sig = e2e_ws.root / "t3_02_started.txt"
    barrier = e2e_ws.root / "t3_02_barrier.txt"

    with open_rest_client(e2e_ws) as client:
        sid, tid, _ = _init_and_attach_csv(client, e2e_ws, "t3-lease")
        agy_fast = write_fake_agy_bin(
            e2e_ws.root / "agy_t3_02_fast",
            draft_ir=build_account_draft_ir_dict("t3-lease", sid, tid, wave_number=1),
        )
        init_res = run_cli_subproc(
            e2e_ws,
            ["vault", "build", "--project", "t3-lease", "--wait"],
            env_extra={"OPENDV_AGY_CLI_BIN": str(agy_fast)},
        )
        assert init_res.returncode == 0, init_res.stdout

        agy_hold = write_fake_agy_bin(
            e2e_ws.root / "agy_t3_02_hold",
            draft_ir=build_account_draft_ir_dict("t3-lease", sid, tid, wave_number=1),
            signal_started_file=sig,
            barrier_file=barrier,
        )
        worker = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "opendv.cli",
                "--json",
                "vault",
                "build",
                "--project",
                "t3-lease",
                "--wait",
            ],
            cwd=str(e2e_ws.workspace),
            env=e2e_ws.subprocess_env(agy_bin=agy_hold),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        try:
            _wait_for_file(sig)
            leases = client.get("/api/v1/projects/t3-lease/leases").json()
            assert any(item["lease_kind"] == "active_job_lease" for item in leases)

            del_blocked = client.delete("/api/v1/projects/t3-lease")
            assert del_blocked.status_code == 409
            assert del_blocked.json()["error_code"] == ErrorCode.PROJECT_JOB_ACTIVE

            mig_blocked = client.post(
                "/api/v1/projects/t3-lease/storage/migrate",
                json={"target_id": "duckdb_local", "wave_id": "wave-1"},
            )
            assert mig_blocked.status_code == 409
            assert mig_blocked.json()["error_code"] == ErrorCode.PROJECT_JOB_ACTIVE

            export_ok = client.get("/api/v1/projects/t3-lease/bundle?mode=core_project_state")
            assert export_ok.status_code == 200
            assert len(export_ok.content) > 100
        finally:
            barrier.write_text("go", encoding="utf-8")
            stdout, _ = worker.communicate(timeout=30)
            assert worker.returncode == 0, stdout

        assert (
            client.post(
                "/api/v1/projects/t3-lease/storage/migrate",
                json={"target_id": "duckdb_local", "wave_id": "wave-1"},
            ).status_code
            == 200
        )
        assert client.delete("/api/v1/projects/t3-lease").status_code == 204


def test_t3_03_mcp_profile_capability_ocr_masking_and_wave_consent_freeze(
    e2e_ws: E2EProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pair 3: MCP Profile/Capability x OCR Masking x Wave Consent Freeze (wave-1 vs wave-2)."""
    with open_rest_client(e2e_ws) as client:
        sid, tid, _ = _init_and_attach_csv(client, e2e_ws, "t3-consent", include_pii=True)
        pdf_path = create_scanned_pdf(e2e_ws.workspace / "scan_2p.pdf", num_pages=2)
        doc_resp = client.post(
            "/api/v1/projects/t3-consent/sources",
            json={"kind": "pdf", "uri_or_filename": str(pdf_path)},
        )
        assert doc_resp.status_code == 200, doc_resp.text
        doc_id = doc_resp.json()["source_id"]

        assert (
            client.post(
                f"/api/v1/projects/t3-consent/evidence/documents/{doc_id}/approve-scan",
                json={"page_numbers": [1], "rationale": "Approve page 1 for wave-1"},
            ).status_code
            == 200
        )

        draft = build_account_draft_ir_dict("t3-consent", sid, tid, wave_number=1)
        draft["column_triage"].extend(
            [
                {
                    "table_id": tid,
                    "col_name": "customer_email",
                    "disposition": "OMITTED_INTENTIONALLY",
                    "target_ref": None,
                    "rationale": "PII excluded in wave 1",
                },
                {
                    "table_id": tid,
                    "col_name": "ssn",
                    "disposition": "OMITTED_INTENTIONALLY",
                    "target_ref": None,
                    "rationale": "PII excluded in wave 1",
                },
            ]
        )
        agy = write_fake_agy_bin(e2e_ws.root / "agy_t3_03", draft_ir=draft)
        monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(agy))
        run = client.post("/api/v1/projects/t3-consent/runs", json={"policy": "balanced", "seal": True})
        assert run.status_code == 202
        assert _poll_run(client, "t3-consent", run.json()["run_id"])["status"] == "COMPLETED"

        csv2 = create_csv_fixture(e2e_ws.workspace / "accounts_w2.csv")
        assert (
            client.post(
                "/api/v1/projects/t3-consent/sources",
                json={"kind": "csv", "uri_or_filename": str(csv2)},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/projects/t3-consent/evidence/documents/{doc_id}/approve-scan",
                json={"page_numbers": [1, 2], "rationale": "Approve page 2 in wave-2"},
            ).status_code
            == 200
        )

        w1 = client.get("/api/v1/projects/t3-consent/waves/wave-1").json()
        assert w1["wave"]["frozen_source_consent"][doc_id] == [1]
        dm_pin = next(p for p in w1["pinned_revisions"] if p["role"] == "document_map")

    async def _exercise_mcp() -> None:
        async with open_mcp(
            e2e_ws, profile="project", capability="read_only", project="t3-consent"
        ) as (_sess, proj_tools):
            assert "wave_seal" not in proj_tools
            assert "ontology_commit" not in proj_tools

        async with open_mcp(
            e2e_ws, profile="state", capability="steward_full", project="t3-consent"
        ) as (sess, _tools):
            prof_err, prof_data, _ = await call_mcp_json(
                sess, "artifact_get", {"kind": "core.source_profile", "key": sid}
            )
            assert not prof_err
            assert "alice@example.com" not in json.dumps(prof_data)
            assert "123-45-6789" not in json.dumps(prof_data)

            dm_err, dm_data, _ = await call_mcp_json(
                sess, "artifact_get", {"revision_id": dm_pin["revision_id"]}
            )
            assert not dm_err
            assert dm_data["payload"]["approved_scan_pages"] == [1]

            ocr_p2_text = "Confidential ssn 123-45-6789 email alice@example.com"
            digest = hashlib.sha256(ocr_p2_text.encode("utf-8")).hexdigest()
            put_w1_err, put_w1_res, _ = await call_mcp_json(
                sess,
                "artifact_put",
                {
                    "kind": "core.ocr_receipt",
                    "key": f"{doc_id}:p2:w1",
                    "wave_id": "wave-1",
                    "payload": {
                        "receipt_id": "ocr-w1-p2",
                        "doc_id": doc_id,
                        "page_number": 2,
                        "ocr_text_masked": ocr_p2_text,
                        "content_sha256": digest,
                        "ocr_box_count": 2,
                    },
                },
            )
            assert put_w1_err and put_w1_res["error_code"] == ErrorCode.UNREDACTED_SCAN_BLOCKED

            put_w2_err, put_w2_res, _ = await call_mcp_json(
                sess,
                "artifact_put",
                {
                    "kind": "core.ocr_receipt",
                    "key": f"{doc_id}:p2:w2",
                    "wave_id": "wave-2",
                    "payload": {
                        "receipt_id": "ocr-w2-p2",
                        "doc_id": doc_id,
                        "page_number": 2,
                        "ocr_text_masked": ocr_p2_text,
                        "content_sha256": digest,
                        "ocr_box_count": 2,
                    },
                },
            )
            assert not put_w2_err
            assert "alice@example.com" not in json.dumps(put_w2_res)
            assert "123-45-6789" not in json.dumps(put_w2_res)

    anyio.run(_exercise_mcp)


def test_t3_04_cli_rest_mcp_three_way_state_parity(
    e2e_ws: E2EProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pair 4: CLI (--json & --api-url) <-> REST <-> Stdio MCP 3-way state parity."""
    agy_dir = e2e_ws.root / "agy_t3_04"
    agy_placeholder = write_fake_agy_bin(agy_dir, draft_ir={})
    monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(agy_placeholder))

    with loopback_server(e2e_ws) as srv, srv.client() as http:
        r_init = http.post(
            "/api/v1/projects",
            json={
                "project_id": "t3-parity",
                "domain_namespace": "ibor",
                "baseline_content": build_account_ontology_yaml(),
                "baseline_format": "yaml",
            },
        )
        assert r_init.status_code == 200

        csv_path = create_csv_fixture(e2e_ws.workspace / "parity.csv")
        cli_attach = run_cli_subproc(
            e2e_ws,
            ["source", "attach", "--project", "t3-parity", "--kind", "csv", "--uri", str(csv_path)],
            api_url=srv.url,
        )
        assert cli_attach.returncode == 0, cli_attach.stdout
        sid = cli_attach.data["source_id"]

        cli_patch = run_cli_subproc(
            e2e_ws,
            [
                "project",
                "settings",
                "set",
                "--project",
                "t3-parity",
                "--hints-text",
                "Parity check hint",
                "--proving-sample-rows",
                "120",
            ],
            api_url=srv.url,
        )
        assert cli_patch.returncode == 0

        tid = http.get("/api/v1/projects/t3-parity/evidence/tables/index").json()[0]["table_id"]
        write_fake_agy_bin(
            agy_dir,
            draft_ir=build_account_draft_ir_dict("t3-parity", sid, tid, wave_number=1),
        )
        cli_build = run_cli_subproc(
            e2e_ws,
            ["vault", "build", "--project", "t3-parity", "--seal", "--wait"],
            api_url=srv.url,
        )
        assert cli_build.returncode == 0, cli_build.stdout

        rest_proj = http.get("/api/v1/projects/t3-parity").json()
        rest_waves = http.get("/api/v1/projects/t3-parity/waves").json()
        cli_proj = run_cli_subproc(
            e2e_ws, ["project", "show", "--project", "t3-parity"], api_url=srv.url
        ).data
        cli_waves = run_cli_subproc(
            e2e_ws, ["project", "wave", "list", "--project", "t3-parity"], api_url=srv.url
        ).data
        assert cli_proj == rest_proj
        assert cli_waves == rest_waves

    async def _check_mcp_parity() -> None:
        async with open_mcp(
            e2e_ws, profile="all", capability="steward_full", project="t3-parity"
        ) as (sess, _tools):
            e1, mcp_proj, _ = await call_mcp_json(sess, "project_get")
            e2, mcp_waves, _ = await call_mcp_json(sess, "wave_list")
            assert not e1 and not e2
            assert mcp_proj == rest_proj
            assert mcp_waves == rest_waves

    anyio.run(_check_mcp_parity)


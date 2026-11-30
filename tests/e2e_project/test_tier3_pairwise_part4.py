"""Tier 3 pairwise cross-feature E2E tests (Part 4: Scenarios 5-6)."""

from __future__ import annotations

import os
import time
from typing import Any

import pytest

from opendv.models.errors import CliExitCode, ErrorCode
from tests.e2e_project._e2e_harness import (
    build_account_draft_ir_dict,
    build_account_ontology_yaml,
    create_csv_fixture,
    open_rest_client,
    run_cli_subproc,
    write_fake_agy_bin,
)
from tests.e2e_project.conftest import E2EProjectWorkspace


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


def test_t3_05_settings_drift_resets_certification_before_explicit_seal(
    e2e_ws: E2EProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pair 5: Settings/Consent Drift x VaultStatusResp.certification_status reset x Explicit Seal."""
    with open_rest_client(e2e_ws) as client:
        assert (
            client.post(
                "/api/v1/projects",
                json={
                    "project_id": "t3-drift",
                    "domain_namespace": "ibor",
                    "baseline_content": build_account_ontology_yaml(),
                    "baseline_format": "yaml",
                },
            ).status_code
            == 200
        )
        csv_path = create_csv_fixture(e2e_ws.workspace / "drift.csv")
        sid = client.post(
            "/api/v1/projects/t3-drift/sources",
            json={"kind": "csv", "uri_or_filename": str(csv_path)},
        ).json()["source_id"]
        tid = client.get("/api/v1/projects/t3-drift/evidence/tables/index").json()[0]["table_id"]
        agy = write_fake_agy_bin(
            e2e_ws.root / "agy_t3_05",
            draft_ir=build_account_draft_ir_dict("t3-drift", sid, tid, wave_number=1),
        )
        monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(agy))
        run = client.post("/api/v1/projects/t3-drift/runs", json={"policy": "balanced", "seal": False})
        assert run.status_code == 202
        assert _poll_run(client, "t3-drift", run.json()["run_id"])["status"] == "COMPLETED"

        ir_rev = client.get("/api/v1/projects/t3-drift").json()["active_vault_ir_rev_id"]
        assert ir_rev is not None

        assert (
            run_cli_subproc(
                e2e_ws,
                ["project", "settings", "set", "--project", "t3-drift", "--proving-sample-rows", "75"],
            ).returncode
            == 0
        )
        status_res = run_cli_subproc(e2e_ws, ["vault", "status", "--project", "t3-drift"])
        assert status_res.returncode == 0
        assert status_res.data["certification_status"] is None
        assert status_res.data["active_vault_ir_rev_id"] == ir_rev

        seal_fail = client.post("/api/v1/projects/t3-drift/waves/wave-1/seal")
        assert seal_fail.status_code == 422
        assert seal_fail.json()["error_code"] == ErrorCode.VERIFICATION_GATE_FAILED

        run2 = client.post("/api/v1/projects/t3-drift/runs", json={"policy": "balanced", "seal": False})
        assert run2.status_code == 202
        assert _poll_run(client, "t3-drift", run2.json()["run_id"])["status"] == "COMPLETED"
        assert client.post("/api/v1/projects/t3-drift/waves/wave-1/seal").status_code == 200


def test_t3_06_corrupt_project_doctor_quarantine_and_startup_sweep(
    e2e_ws: E2EProjectWorkspace,
) -> None:
    """Pair 6: Corrupt Project x doctor StoreDiagnostics x delete --allow-corrupt x Startup >1h Sweep."""
    with open_rest_client(e2e_ws) as client:
        assert (
            client.post(
                "/api/v1/projects", json={"project_id": "t3-healthy", "domain_namespace": "ibor"}
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/projects", json={"project_id": "t3-corrupt", "domain_namespace": "ibor"}
            ).status_code
            == 200
        )

    e2e_ws.project_sqlite("t3-corrupt").write_bytes(b"NOT_A_SQLITE_DATABASE_HEADER" * 16)

    doc_res = run_cli_subproc(e2e_ws, ["doctor"])
    assert doc_res.returncode == 0
    assert any(
        d["project_id"] == "t3-corrupt" for d in doc_res.data["project_store"]["degraded_projects"]
    )
    assert run_cli_subproc(e2e_ws, ["project", "show", "--project", "t3-healthy"]).returncode == 0
    del_fail = run_cli_subproc(e2e_ws, ["project", "delete", "--project", "t3-corrupt"])
    assert del_fail.returncode == CliExitCode.EXECUTION_ERROR
    assert del_fail.error_code == ErrorCode.INTERNAL_SERVER_ERROR
    assert (
        run_cli_subproc(
            e2e_ws, ["project", "delete", "--project", "t3-corrupt", "--allow-corrupt"]
        ).returncode
        == 0
    )
    assert not e2e_ws.project_dir("t3-corrupt").exists()

    stale_trash = e2e_ws.opendv_home / "projects" / ".trash-simulated-old"
    stale_trash.mkdir(parents=True, exist_ok=True)
    (stale_trash / "marker.txt").write_text("stale", encoding="utf-8")
    old_ts = time.time() - 7200.0
    os.utime(stale_trash / "marker.txt", (old_ts, old_ts))
    os.utime(stale_trash, (old_ts, old_ts))

    doc_after = run_cli_subproc(e2e_ws, ["doctor"])
    assert doc_after.returncode == 0
    assert not stale_trash.exists()
    assert doc_after.data["project_store"]["leftover_trash_dirs"] == []

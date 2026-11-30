"""Tier 4 realistic multi-feature E2E application workflows (Part 2: E2E-W4..W6)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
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


def _wait_for_file(path: Path, *, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(0.05)
    raise TimeoutError(f"Timed out waiting for {path}")


def test_e2e_w4_crash_recovery_lease_fencing_corrupt_quarantine_and_sweep(
    e2e_ws: E2EProjectWorkspace,
) -> None:
    """E2E-W4: Crash Recovery, Lease Fencing, Corrupt DB Quarantine & Doctor Sweep."""
    sig = e2e_ws.root / "w4_started.txt"
    barrier = e2e_ws.root / "w4_barrier.txt"

    with open_rest_client(e2e_ws) as client:
        assert (
            client.post(
                "/api/v1/projects",
                json={
                    "project_id": "w4-primary",
                    "domain_namespace": "ibor",
                    "baseline_content": build_account_ontology_yaml(),
                    "baseline_format": "yaml",
                },
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/projects", json={"project_id": "w4-corrupt", "domain_namespace": "ibor"}
            ).status_code
            == 200
        )
        csv_path = create_csv_fixture(e2e_ws.workspace / "w4.csv")
        sid = client.post(
            "/api/v1/projects/w4-primary/sources",
            json={"kind": "csv", "uri_or_filename": str(csv_path)},
        ).json()["source_id"]
        tid = client.get("/api/v1/projects/w4-primary/evidence/tables/index").json()[0]["table_id"]
        agy = write_fake_agy_bin(
            e2e_ws.root / "agy_w4",
            draft_ir=build_account_draft_ir_dict("w4-primary", sid, tid, wave_number=1),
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
                "w4-primary",
                "--wait",
            ],
            cwd=str(e2e_ws.workspace),
            env=e2e_ws.subprocess_env(agy_bin=agy),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        try:
            _wait_for_file(sig)
            doc_active = client.get("/api/v1/system/doctor").json()
            leases = doc_active["project_store"]["active_leases"]
            assert any(
                item["project_id"] == "w4-primary" and item["lease_kind"] == "active_job_lease"
                for item in leases
            )
            lease_key = next(
                item["lease_key"] for item in leases if item["project_id"] == "w4-primary"
            )

            del_blocked = client.delete("/api/v1/projects/w4-primary")
            assert del_blocked.status_code == 409
            assert del_blocked.json()["error_code"] == ErrorCode.PROJECT_JOB_ACTIVE

            rel = client.delete(
                f"/api/v1/projects/w4-primary/leases/{lease_key}?reason=stalled_crash_recovery"
            )
            assert rel.status_code == 200 and rel.json()["released"] is True
            assert rel.json()["audit_revision_id"] is not None
        finally:
            barrier.write_text("go", encoding="utf-8")
            stdout, _ = worker.communicate(timeout=30)

        assert worker.returncode != 0
        assert "stale_lease_epoch" in stdout or ErrorCode.PROJECT_JOB_ACTIVE in stdout

    # Corrupt second project DB while primary remains healthy
    e2e_ws.project_sqlite("w4-corrupt").write_bytes(b"CORRUPT_HEADER_BYTES" * 16)
    doc_deg = run_cli_subproc(e2e_ws, ["doctor"])
    assert doc_deg.returncode == 0
    assert any(
        d["project_id"] == "w4-corrupt" for d in doc_deg.data["project_store"]["degraded_projects"]
    )
    assert run_cli_subproc(e2e_ws, ["project", "show", "--project", "w4-primary"]).returncode == 0

    assert (
        run_cli_subproc(
            e2e_ws, ["project", "delete", "--project", "w4-corrupt", "--allow-corrupt"]
        ).returncode
        == 0
    )
    assert not e2e_ws.project_dir("w4-corrupt").exists()

    # Aged .trash-* directory (> 1h) is swept on startup
    aged_trash = e2e_ws.opendv_home / "projects" / ".trash-w4-aged"
    aged_trash.mkdir(parents=True, exist_ok=True)
    (aged_trash / "orphan.bin").write_bytes(b"old")
    old_ts = time.time() - 7200.0
    os.utime(aged_trash / "orphan.bin", (old_ts, old_ts))
    os.utime(aged_trash, (old_ts, old_ts))

    doc_clean = run_cli_subproc(e2e_ws, ["doctor"])
    assert doc_clean.returncode == 0
    assert not aged_trash.exists()


def test_e2e_w5_pii_and_scanned_pdf_consent_governance_across_waves_and_mcp(
    e2e_ws: E2EProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E2E-W5: PII & Scanned PDF Consent Governance Across Wave Seal & MCP Profiles."""
    assert (
        run_cli_subproc(
            e2e_ws, ["settings", "set", "--secret-backend", "user_state_file"]
        ).returncode
        == 0
    )

    with open_rest_client(e2e_ws) as client:
        assert (
            client.post(
                "/api/v1/projects",
                json={
                    "project_id": "w5-pii",
                    "domain_namespace": "ibor",
                    "baseline_content": build_account_ontology_yaml(),
                    "baseline_format": "yaml",
                },
            ).status_code
            == 200
        )
        csv_pii = create_csv_fixture(e2e_ws.workspace / "w5_pii.csv", include_pii=True)
        sid = client.post(
            "/api/v1/projects/w5-pii/sources",
            json={"kind": "csv", "uri_or_filename": str(csv_pii)},
        ).json()["source_id"]
        tid = client.get("/api/v1/projects/w5-pii/evidence/tables/index").json()[0]["table_id"]

        pdf_scan = create_scanned_pdf(e2e_ws.workspace / "w5_scan.pdf", num_pages=2)
        doc_id = client.post(
            "/api/v1/projects/w5-pii/sources",
            json={"kind": "pdf", "uri_or_filename": str(pdf_scan)},
        ).json()["source_id"]
        assert (
            client.post(
                f"/api/v1/projects/w5-pii/evidence/documents/{doc_id}/approve-scan",
                json={"page_numbers": [1], "rationale": "Approve page 1 for wave-1"},
            ).status_code
            == 200
        )

        draft = build_account_draft_ir_dict("w5-pii", sid, tid, wave_number=1)
        draft["column_triage"].extend(
            [
                {
                    "table_id": tid,
                    "col_name": "customer_email",
                    "disposition": "OMITTED_INTENTIONALLY",
                    "target_ref": None,
                    "rationale": "PII excluded from raw vault by steward",
                },
                {
                    "table_id": tid,
                    "col_name": "ssn",
                    "disposition": "OMITTED_INTENTIONALLY",
                    "target_ref": None,
                    "rationale": "PII excluded from raw vault by steward",
                },
            ]
        )
        agy = write_fake_agy_bin(e2e_ws.root / "agy_w5", draft_ir=draft)
        monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(agy))
        run = client.post("/api/v1/projects/w5-pii/runs", json={"policy": "balanced", "seal": True})
        assert run.status_code == 202
        rid = run.json()["run_id"]
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            st = client.get(f"/api/v1/projects/w5-pii/runs/{rid}").json()
            if st["status"] in ("COMPLETED", "FAILED"):
                assert st["status"] == "COMPLETED"
                break
            time.sleep(0.05)

        # Auto-open wave-2 and approve pages [1, 2]
        csv2 = create_csv_fixture(e2e_ws.workspace / "w5_w2.csv")
        assert (
            client.post(
                "/api/v1/projects/w5-pii/sources",
                json={"kind": "csv", "uri_or_filename": str(csv2)},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/projects/w5-pii/evidence/documents/{doc_id}/approve-scan",
                json={"page_numbers": [1, 2], "rationale": "Approve page 2 in wave-2"},
            ).status_code
            == 200
        )
        w1 = client.get("/api/v1/projects/w5-pii/waves/wave-1").json()
        dm_w1_rev = next(p["revision_id"] for p in w1["pinned_revisions"] if p["role"] == "document_map")

    async def _check_mcp_profiles() -> None:
        async with open_mcp(
            e2e_ws, profile="state", capability="read_only", project="w5-pii"
        ) as (sess, _tools):
            p_err, prof, _ = await call_mcp_json(
                sess, "artifact_get", {"kind": "core.source_profile", "key": sid}
            )
            assert not p_err
            assert "alice@example.com" not in json.dumps(prof)
            assert "123-45-6789" not in json.dumps(prof)

            d_err, dm_w1, _ = await call_mcp_json(sess, "artifact_get", {"revision_id": dm_w1_rev})
            assert not d_err
            assert dm_w1["payload"]["approved_scan_pages"] == [1]

            d2_err, srcs_cur, _ = await call_mcp_json(sess, "source_list")
            assert not d2_err
            pdf_src = next(s for s in srcs_cur if s["source_id"] == doc_id)
            assert pdf_src["approved_scan_pages"] == [1, 2]

        async with open_mcp(
            e2e_ws,
            profile="parsing",
            capability="read_only",
            allow_roots=[e2e_ws.workspace],
        ) as (psess, _ptools):
            blk_err, blk_res, _ = await call_mcp_json(
                psess,
                "parse_render_page",
                {"uri": str(pdf_scan), "page_number": 1, "approve_scan": False},
            )
            assert blk_err and blk_res["error_code"] == ErrorCode.UNREDACTED_SCAN_BLOCKED

        async with open_mcp(
            e2e_ws,
            profile="parsing",
            capability="steward_full",
            allow_roots=[e2e_ws.workspace],
            allow_unredacted=True,
        ) as (psess_full, _ptools):
            ex_err, ex_res, _ = await call_mcp_json(
                psess_full,
                "parse_extract",
                {"uri": str(pdf_scan), "redact": False},
            )
            assert not ex_err
            assert ex_res["provenance"]["redacted"] is False

    anyio.run(_check_mcp_profiles)

    salt_before = run_cli_subproc(
        e2e_ws, ["secrets", "list", "--keys", "PROVING_SALT_w5-pii"]
    ).data[0]["present"]
    assert salt_before is True

    assert run_cli_subproc(e2e_ws, ["project", "delete", "--project", "w5-pii"]).returncode == 0
    salt_after = run_cli_subproc(
        e2e_ws, ["secrets", "list", "--keys", "PROVING_SALT_w5-pii"]
    ).data[0]["present"]
    assert salt_after is False


def test_e2e_w6_concurrent_readers_duckdb_export_and_job_lease_pipeline(
    e2e_ws: E2EProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E2E-W6: Concurrent Multi-Reader DuckDB & Bundle Export + Lease Blocking + Disjoint Writes."""
    agy_dir = e2e_ws.root / "agy_w6"
    sig = e2e_ws.root / "w6_started.txt"
    barrier = e2e_ws.root / "w6_barrier.txt"

    with open_rest_client(e2e_ws) as client:
        assert (
            client.post(
                "/api/v1/projects",
                json={
                    "project_id": "w6-conc",
                    "domain_namespace": "ibor",
                    "baseline_content": build_account_ontology_yaml(),
                    "baseline_format": "yaml",
                },
            ).status_code
            == 200
        )
        csv_path = create_csv_fixture(e2e_ws.workspace / "w6.csv")
        sid = client.post(
            "/api/v1/projects/w6-conc/sources",
            json={"kind": "csv", "uri_or_filename": str(csv_path)},
        ).json()["source_id"]
        tid = client.get("/api/v1/projects/w6-conc/evidence/tables/index").json()[0]["table_id"]
        agy_fast = write_fake_agy_bin(
            agy_dir, draft_ir=build_account_draft_ir_dict("w6-conc", sid, tid, wave_number=1)
        )
        monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(agy_fast))
        r1 = client.post("/api/v1/projects/w6-conc/runs", json={"policy": "balanced"})
        assert r1.status_code == 202
        rid1 = r1.json()["run_id"]
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            if client.get(f"/api/v1/projects/w6-conc/runs/{rid1}").json()["status"] == "COMPLETED":
                break
            time.sleep(0.05)
        assert (
            client.post(
                "/api/v1/projects/w6-conc/storage/migrate",
                json={"target_id": "duckdb_local", "wave_id": "wave-1"},
            ).status_code
            == 200
        )

    # Concurrent shared readers (storage query + bundle export) over loopback server
    with loopback_server(e2e_ws) as srv:

        def _query() -> int:
            with srv.client() as c:
                r = c.post(
                    "/api/v1/projects/w6-conc/storage/query",
                    json={"sql": "SELECT COUNT(*) FROM raw_vault.hub_account"},
                )
                return r.status_code

        def _export() -> int:
            with srv.client() as c:
                return c.get("/api/v1/projects/w6-conc/bundle?mode=core_project_state").status_code

        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = [pool.submit(_query), pool.submit(_export), pool.submit(_query), pool.submit(_export)]
            assert [f.result() for f in futs] == [200, 200, 200, 200]

        # Hold active_job_lease while migrate & delete are blocked 409
        agy_hold = write_fake_agy_bin(
            e2e_ws.root / "agy_w6_hold",
            draft_ir=build_account_draft_ir_dict("w6-conc", sid, tid, wave_number=1),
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
                "w6-conc",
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
            with srv.client() as c:
                mig_blk = c.post(
                    "/api/v1/projects/w6-conc/storage/migrate",
                    json={"target_id": "duckdb_local", "wave_id": "wave-1"},
                )
                assert mig_blk.status_code == 409
                assert mig_blk.json()["error_code"] == ErrorCode.PROJECT_JOB_ACTIVE

                del_blk = c.delete("/api/v1/projects/w6-conc")
                assert del_blk.status_code == 409
                assert del_blk.json()["error_code"] == ErrorCode.PROJECT_JOB_ACTIVE
        finally:
            barrier.write_text("release", encoding="utf-8")
            stdout, _ = worker.communicate(timeout=30)
            assert worker.returncode == 0, stdout

        # After lease release: concurrent unleased disjoint commits succeed cleanly
        with srv.client() as c, ThreadPoolExecutor(max_workers=2) as pool:
            f_set = pool.submit(
                c.patch,
                "/api/v1/projects/w6-conc/settings",
                json={"business_context_hints": "Post-lease hint"},
            )
            f_cm = pool.submit(
                c.post,
                "/api/v1/projects/w6-conc/evidence/concept-memory",
                json={"term": "Account", "state": "PINNED", "concept_uri": "urn:ibor:Account"},
            )
            assert f_set.result().status_code == 200
            assert f_cm.result().status_code == 200

        # Rebuild after hints change & complete migration + export
        assert (
            run_cli_subproc(
                e2e_ws,
                ["vault", "build", "--project", "w6-conc", "--seal", "--wait"],
                api_url=srv.url,
            ).returncode
            == 0
        )
        with srv.client() as c:
            mig_ok = c.post(
                "/api/v1/projects/w6-conc/storage/migrate",
                json={"target_id": "duckdb_local", "wave_id": "wave-1"},
            )
            assert mig_ok.status_code == 200 and mig_ok.json()["verified"] is True
            assert c.get("/api/v1/projects/w6-conc/bundle?mode=full_demo").status_code == 200

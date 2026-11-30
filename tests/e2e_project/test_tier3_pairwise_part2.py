"""Tier 3 pairwise cross-feature E2E tests (Part 2: Scenarios 7-12)."""

from __future__ import annotations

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
    build_minimal_bundle_v2,
    call_mcp_json,
    create_csv_fixture,
    create_digital_pdf,
    open_mcp,
    open_rest_client,
    run_cli_subproc,
    write_fake_agy_bin,
)
from tests.e2e_project.conftest import E2EProjectWorkspace


def _setup_sealed_wave1(
    client: Any,
    ws: E2EProjectWorkspace,
    monkeypatch: pytest.MonkeyPatch,
    project_id: str,
    *,
    agy_dir_name: str,
) -> tuple[str, str, str]:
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
    csv_path = create_csv_fixture(ws.workspace / f"{project_id}_w1.csv")
    src = client.post(
        f"/api/v1/projects/{project_id}/sources",
        json={"kind": "csv", "uri_or_filename": str(csv_path)},
    )
    assert src.status_code == 200, src.text
    sid = src.json()["source_id"]
    tid = client.get(f"/api/v1/projects/{project_id}/evidence/tables/index").json()[0]["table_id"]
    agy = write_fake_agy_bin(
        ws.root / agy_dir_name,
        draft_ir=build_account_draft_ir_dict(project_id, sid, tid, wave_number=1),
    )
    monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(agy))
    run = client.post(f"/api/v1/projects/{project_id}/runs", json={"policy": "balanced", "seal": True})
    assert run.status_code == 202, run.text
    run_id = run.json()["run_id"]
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        cur = client.get(f"/api/v1/projects/{project_id}/runs/{run_id}").json()
        if cur["status"] in ("COMPLETED", "FAILED"):
            assert cur["status"] == "COMPLETED"
            return sid, tid, run_id
        time.sleep(0.05)
    raise TimeoutError(f"Run {run_id} did not finish")


def _wait_for_file(path: Path, *, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(0.05)
    raise TimeoutError(f"Timed out waiting for {path}")


def test_t3_07_stale_lease_epoch_blocks_delayed_worker_while_unleased_disjoint_succeeds(
    e2e_ws: E2EProjectWorkspace,
) -> None:
    """Pair 7: Active Job Lease Epoch x Delayed Worker (stale_lease_epoch) x Unleased Disjoint Commits."""
    sig = e2e_ws.root / "t3_07_started.txt"
    barrier = e2e_ws.root / "t3_07_barrier.txt"

    with open_rest_client(e2e_ws) as client:
        assert (
            client.post(
                "/api/v1/projects",
                json={
                    "project_id": "t3-epoch",
                    "domain_namespace": "ibor",
                    "baseline_content": build_account_ontology_yaml(),
                    "baseline_format": "yaml",
                },
            ).status_code
            == 200
        )
        csv_path = create_csv_fixture(e2e_ws.workspace / "epoch.csv")
        sid = client.post(
            "/api/v1/projects/t3-epoch/sources",
            json={"kind": "csv", "uri_or_filename": str(csv_path)},
        ).json()["source_id"]
        tid = client.get("/api/v1/projects/t3-epoch/evidence/tables/index").json()[0]["table_id"]
        agy = write_fake_agy_bin(
            e2e_ws.root / "agy_t3_07",
            draft_ir=build_account_draft_ir_dict("t3-epoch", sid, tid, wave_number=1),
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
                "t3-epoch",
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
            leases = client.get("/api/v1/projects/t3-epoch/leases").json()
            job_lease = next(item for item in leases if item["lease_kind"] == "active_job_lease")

            # Active job lease blocks unleased writes (409 PROJECT_JOB_ACTIVE)
            guarded = client.patch(
                "/api/v1/projects/t3-epoch/settings",
                json={"business_context_hints": "Blocked while job active"},
            )
            assert guarded.status_code == 409
            assert guarded.json()["error_code"] == ErrorCode.PROJECT_JOB_ACTIVE

            rel = client.delete(
                f"/api/v1/projects/t3-epoch/leases/{job_lease['lease_key']}?reason=stalled_worker"
            )
            assert rel.status_code == 200
            assert rel.json()["released"] is True
            assert rel.json()["lease_fence_epoch"] > job_lease["lease_epoch"]
        finally:
            barrier.write_text("resume", encoding="utf-8")
            stdout, _ = worker.communicate(timeout=30)

        assert worker.returncode != 0
        assert "stale_lease_epoch" in stdout or ErrorCode.PROJECT_JOB_ACTIVE in stdout
        assert client.get("/api/v1/projects/t3-epoch").json()["active_vault_ir_rev_id"] is None

        # Once unleased, disjoint commits (settings + concept-memory) succeed cleanly
        assert (
            client.patch(
                "/api/v1/projects/t3-epoch/settings",
                json={"business_context_hints": "Unleased disjoint update"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/projects/t3-epoch/evidence/concept-memory",
                json={"term": "Account", "state": "PINNED", "concept_uri": "urn:ibor:Account"},
            ).status_code
            == 200
        )


def test_t3_08_bundle_target_manifest_validation_and_replace_runtime_purge(
    e2e_ws: E2EProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pair 8: Bundle Security x target_manifest.json exemption & validation x conflict='replace' purge."""
    with open_rest_client(e2e_ws) as client:
        assert (
            client.post(
                "/api/v1/projects",
                json={
                    "project_id": "t3-replace",
                    "domain_namespace": "ibor",
                    "baseline_content": build_account_ontology_yaml(),
                    "baseline_format": "yaml",
                },
            ).status_code
            == 200
        )
        csv_path = create_csv_fixture(e2e_ws.workspace / "replace.csv")
        sid = client.post(
            "/api/v1/projects/t3-replace/sources",
            json={"kind": "csv", "uri_or_filename": str(csv_path)},
        ).json()["source_id"]
        tid = client.get("/api/v1/projects/t3-replace/evidence/tables/index").json()[0]["table_id"]
        agy = write_fake_agy_bin(
            e2e_ws.root / "agy_t3_08",
            draft_ir=build_account_draft_ir_dict("t3-replace", sid, tid, wave_number=1),
        )
        monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(agy))
        run = client.post("/api/v1/projects/t3-replace/runs", json={"policy": "balanced"})
        assert run.status_code == 202
        rid = run.json()["run_id"]
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            if client.get(f"/api/v1/projects/t3-replace/runs/{rid}").json()["status"] == "COMPLETED":
                break
            time.sleep(0.05)
        assert len(client.get("/api/v1/projects/t3-replace/runs").json()) == 1

        bad_tm_zip = build_minimal_bundle_v2(
            e2e_ws.workspace / "bad_tm.opendv.zip",
            project_id="t3-replace",
            target_manifest_override={"invalid": True},
        )
        bad_imp = client.post(
            "/api/v1/projects/import",
            json={"bundle_path": str(bad_tm_zip), "conflict": "replace"},
        )
        assert bad_imp.status_code == 422
        assert bad_imp.json()["error_code"] == ErrorCode.ARCHIVE_SECURITY_VIOLATION
        assert len(client.get("/api/v1/projects/t3-replace/runs").json()) == 1

        good_zip = build_minimal_bundle_v2(
            e2e_ws.workspace / "good_tm.opendv.zip",
            project_id="t3-replace",
            mode="full_demo",
            include_target_manifest=True,
        )
        good_imp = client.post(
            "/api/v1/projects/import",
            json={"bundle_path": str(good_zip), "conflict": "replace"},
        )
        assert good_imp.status_code == 200, good_imp.text
        assert good_imp.json()["resolved_conflict"] == "replaced"
        assert client.get("/api/v1/projects/t3-replace/runs").json() == []


def test_t3_09_mcp_profile_all_spillover_ref_and_startup_parse_spill_sweep(
    e2e_ws: E2EProjectWorkspace,
) -> None:
    """Pair 9: MCP parsing + state (--profile all) x SpilloverRef x Startup parse_spill sweep."""
    with open_rest_client(e2e_ws) as client:
        assert (
            client.post(
                "/api/v1/projects", json={"project_id": "t3-spill", "domain_namespace": "ibor"}
            ).status_code
            == 200
        )

    pdf_path = create_digital_pdf(
        e2e_ws.workspace / "spill_doc.pdf",
        pages=[
            "Page 1: Custody Agreement " + ("Governance terms and clauses. " * 20),
            "Page 2: Fee Schedule " + ("Settlement tolerances and schedules. " * 20),
        ],
    )
    spill_dir = e2e_ws.state_dir / "parse_spill"
    spill_paths: list[Path] = []

    async def _run_all_profile() -> None:
        async with open_mcp(
            e2e_ws,
            profile="all",
            capability="read_only",
            project="t3-spill",
            allow_roots=[e2e_ws.workspace],
            max_inline_bytes=256,
            spill_dir=spill_dir,
        ) as (sess, tools):
            assert "parse_extract" in tools
            assert "project_get" in tools
            assert "artifact_list" in tools
            err, proj_data, _ = await call_mcp_json(sess, "project_get")
            assert not err and proj_data["project_id"] == "t3-spill"

            p_err, p_data, _ = await call_mcp_json(
                sess, "parse_extract", {"uri": str(pdf_path), "redact": True}
            )
            assert not p_err
            assert p_data["spilled"] is True
            sp = Path(p_data["spill_path"])
            assert sp.is_file()
            spill_paths.append(sp)

    anyio.run(_run_all_profile)
    old_ts = time.time() - 7200.0
    for sp in spill_paths:
        os.utime(sp, (old_ts, old_ts))

    assert run_cli_subproc(e2e_ws, ["doctor"]).returncode == 0
    for sp in spill_paths:
        assert not sp.exists()


def test_t3_10_storage_compile_vs_migrate_multi_wave_fallback_and_guard(
    e2e_ws: E2EProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pair 10: storage compile vs storage migrate x Multi-Wave (latest_sealed fallback vs --wave)."""
    with open_rest_client(e2e_ws) as client:
        _setup_sealed_wave1(client, e2e_ws, monkeypatch, "t3-stor", agy_dir_name="agy_t3_10")

        # When open_wave_id is None, migrate without --wave fails 422 VERIFICATION_GATE_FAILED
        mig_no_open = client.post(
            "/api/v1/projects/t3-stor/storage/migrate",
            json={"target_id": "duckdb_local"},
        )
        assert mig_no_open.status_code == 422
        assert mig_no_open.json()["error_code"] == ErrorCode.VERIFICATION_GATE_FAILED

        # Auto-open wave-2 without any wave-2 VaultIR
        csv2 = create_csv_fixture(e2e_ws.workspace / "t3_stor_w2.csv")
        assert (
            client.post(
                "/api/v1/projects/t3-stor/sources",
                json={"kind": "csv", "uri_or_filename": str(csv2)},
            ).status_code
            == 200
        )
        proj = client.get("/api/v1/projects/t3-stor").json()
        assert proj["open_wave_id"] == "wave-2"
        assert proj["latest_sealed_wave_id"] == "wave-1"

        # Non-sealing compile falls back to latest_sealed_wave (wave-1)
        comp = client.post(
            "/api/v1/projects/t3-stor/storage/compile",
            json={"target_id": "duckdb_local", "dbt_sql_dialect": "duckdb"},
        )
        assert comp.status_code == 200, comp.text
        assert comp.json()["manifest"]["last_compiled_wave"] == 1

        # Migrate without --wave fails 404 because open wave-2 has no VaultIR
        mig_unbuilt_w2 = client.post(
            "/api/v1/projects/t3-stor/storage/migrate",
            json={"target_id": "duckdb_local"},
        )
        assert mig_unbuilt_w2.status_code == 404
        assert mig_unbuilt_w2.json()["error_code"] == ErrorCode.RESOURCE_NOT_FOUND

        # Migrate with explicit --wave wave-1 succeeds
        mig_w1 = client.post(
            "/api/v1/projects/t3-stor/storage/migrate",
            json={"target_id": "duckdb_local", "wave_id": "wave-1"},
        )
        assert mig_w1.status_code == 200, mig_w1.text
        assert mig_w1.json()["verified"] is True
        assert mig_w1.json()["wave_number"] == 1


def test_t3_11_five_modeling_flags_vault_seal_preflight_and_certification_status(
    e2e_ws: E2EProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pair 11: Ported 5 Modeling Flags (project settings set) x VaultBuildReq(seal=True) preflight."""
    with open_rest_client(e2e_ws) as client:
        assert (
            client.post(
                "/api/v1/projects",
                json={
                    "project_id": "t3-flags",
                    "domain_namespace": "ibor",
                    "baseline_content": build_account_ontology_yaml(),
                    "baseline_format": "yaml",
                },
            ).status_code
            == 200
        )
        csv_path = create_csv_fixture(e2e_ws.workspace / "flags.csv")
        sid = client.post(
            "/api/v1/projects/t3-flags/sources",
            json={"kind": "csv", "uri_or_filename": str(csv_path)},
        ).json()["source_id"]
        tid = client.get("/api/v1/projects/t3-flags/evidence/tables/index").json()[0]["table_id"]

    hints_file = e2e_ws.workspace / "hints.txt"
    hints_file.write_text("Prefer immutable natural account keys.", encoding="utf-8")
    set_res = run_cli_subproc(
        e2e_ws,
        [
            "project",
            "settings",
            "set",
            "--project",
            "t3-flags",
            "--cegar-policy",
            "fast",
            "--pref",
            "max_survey_questions=15",
            "--hints-file",
            str(hints_file),
            "--proving-sample-rows",
            "50",
            "--no-real-row-proving",
        ],
    )
    assert set_res.returncode == 0, set_res.stdout
    snap = set_res.data["settings_snapshot"]
    assert snap["cegar_policy"] == "fast"
    assert snap["modeling_preferences"]["max_survey_questions"] == 15
    assert "immutable natural account keys" in snap["business_context_hints"]
    assert snap["proving_sample_rows"] == 50
    assert snap["real_row_proving"] is False

    with open_rest_client(e2e_ws) as client:
        agy = write_fake_agy_bin(
            e2e_ws.root / "agy_t3_11",
            draft_ir=build_account_draft_ir_dict("t3-flags", sid, tid, wave_number=1),
        )
        monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(agy))

        preflight = client.post("/api/v1/projects/t3-flags/runs", json={"seal": True})
        assert preflight.status_code == 422
        assert preflight.json()["error_code"] == ErrorCode.VERIFICATION_GATE_FAILED
        assert client.get("/api/v1/projects/t3-flags/runs").json() == []

        fast_run = client.post("/api/v1/projects/t3-flags/runs", json={"policy": "fast", "seal": False})
        assert fast_run.status_code == 202
        rid = fast_run.json()["run_id"]
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            st = client.get(f"/api/v1/projects/t3-flags/runs/{rid}").json()
            if st["status"] in ("COMPLETED", "FAILED"):
                assert st["status"] == "COMPLETED"
                break
            time.sleep(0.05)

        v_stat = run_cli_subproc(e2e_ws, ["vault", "status", "--project", "t3-flags"])
        assert v_stat.returncode == 0
        assert v_stat.data["certification_status"] == "CERTIFIED_FAST"

        seal_fast = client.post("/api/v1/projects/t3-flags/waves/wave-1/seal")
        assert seal_fast.status_code == 422
        assert seal_fast.json()["error_code"] == ErrorCode.VERIFICATION_GATE_FAILED

        assert (
            client.patch(
                "/api/v1/projects/t3-flags/settings", json={"cegar_policy": "balanced"}
            ).status_code
            == 200
        )
        cert_run = client.post("/api/v1/projects/t3-flags/runs", json={"seal": True})
        assert cert_run.status_code == 202
        rid2 = cert_run.json()["run_id"]
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            st = client.get(f"/api/v1/projects/t3-flags/runs/{rid2}").json()
            if st["status"] in ("COMPLETED", "FAILED"):
                assert st["status"] == "COMPLETED"
                break
            time.sleep(0.05)
        assert client.get("/api/v1/projects/t3-flags/waves/wave-1").json()["wave"]["status"] == "SEALED"


def test_t3_12_wave_n_plus_1_auto_open_and_source_detach_lock_guard(
    e2e_ws: E2EProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pair 12: wave-N+1 lazy auto-open x source detach (409 SOURCE_COMMITTED_IN_VAULT vs OPEN clean)."""
    with open_rest_client(e2e_ws) as client:
        sid1, _, _ = _setup_sealed_wave1(
            client, e2e_ws, monkeypatch, "t3-detach", agy_dir_name="agy_t3_12"
        )
        csv2 = create_csv_fixture(e2e_ws.workspace / "detach_w2.csv")
        src2 = client.post(
            "/api/v1/projects/t3-detach/sources",
            json={"kind": "csv", "uri_or_filename": str(csv2)},
        )
        assert src2.status_code == 200
        sid2 = src2.json()["source_id"]
        assert client.get("/api/v1/projects/t3-detach").json()["open_wave_id"] == "wave-2"

        det_locked = client.delete(f"/api/v1/projects/t3-detach/sources/{sid1}")
        assert det_locked.status_code == 409
        assert det_locked.json()["error_code"] == ErrorCode.SOURCE_COMMITTED_IN_VAULT

        assert client.delete(f"/api/v1/projects/t3-detach/sources/{sid2}").status_code == 204
        remaining = [s["source_id"] for s in client.get("/api/v1/projects/t3-detach/sources").json()]
        assert remaining == [sid1]

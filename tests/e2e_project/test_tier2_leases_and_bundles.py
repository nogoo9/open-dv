"""Tier 2 opaque-box boundary/corner/error E2E tests for Features 9-10 (Leases & CAS)."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from opendv.models.errors import CliExitCode, ErrorCode
from tests.e2e_project._e2e_harness import (
    CliRunResult,
    build_account_draft_ir_dict,
    build_account_ontology_yaml,
    build_minimal_bundle_v2,
    create_csv_fixture,
    loopback_server,
    write_fake_agy_bin,
)
from tests.e2e_project.conftest import E2EProjectWorkspace


def _wait_file(path: Path, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while not path.exists():
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Timed out waiting for {path}")
        time.sleep(0.05)


def _wait_run_done(
    client: httpx.Client | TestClient, pid: str, rid: str, timeout: float = 30.0
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        resp = client.get(f"/api/v1/projects/{pid}/runs/{rid}")
        assert resp.status_code == 200
        body = resp.json()
        if body["status"] in ("COMPLETED", "FAILED", "CANCELLED"):
            return body
        time.sleep(0.1)
    raise TimeoutError(f"Run {rid} did not finish within {timeout}s")


def _setup_account_project(
    ws: E2EProjectWorkspace,
    client: httpx.Client | TestClient,
    monkeypatch: pytest.MonkeyPatch,
    pid: str,
    *,
    signal_started: Path | None = None,
    barrier: Path | None = None,
) -> tuple[str, str, str]:
    init_r = client.post(
        "/api/v1/projects", json={"project_id": pid, "domain_namespace": "ibor"}
    )
    assert init_r.status_code == 200
    base_rev = init_r.json()["active_ontology_rev_id"]
    csv_path = create_csv_fixture(ws.workspace / pid / "accounts.csv")
    att = client.post(
        f"/api/v1/projects/{pid}/sources",
        json={"kind": "csv", "uri_or_filename": str(csv_path)},
    )
    assert att.status_code == 200
    sid = att.json()["source_id"]
    tid = client.get(f"/api/v1/projects/{pid}/evidence/tables/index").json()[0]["table_id"]
    ont_r = client.post(
        f"/api/v1/projects/{pid}/ontology/commit",
        json={
            "yaml_text": build_account_ontology_yaml(source_id=sid, table_id=tid),
            "base_revision_id": base_rev,
            "rationale": "Commit baseline ontology for Tier 2 lease/concurrency tests.",
            "waive_quarantine": True,
        },
    )
    assert ont_r.status_code == 200
    agy = write_fake_agy_bin(
        ws.root / f"agy_{pid}",
        draft_ir=build_account_draft_ir_dict(pid, sid, tid),
        signal_started_file=signal_started,
        barrier_file=barrier,
    )
    monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(agy))
    return sid, tid, ont_r.json()["revision_id"]


def _read_lease_row(ws: E2EProjectWorkspace, lease_key: str) -> tuple[Any, ...]:
    conn = sqlite3.connect(ws.runtime_sqlite())
    try:
        row = conn.execute(
            "SELECT lease_key, project_id, lease_kind, target_id, holder_run_id, holder_pid, "
            "process_start_ts, host_id, lease_epoch, harness_provider, step, heartbeat_at, expires_at "
            "FROM leases WHERE lease_key = ?",
            (lease_key,),
        ).fetchone()
        assert row is not None
        return row
    finally:
        conn.close()


def _seed_lease_row(
    ws: E2EProjectWorkspace,
    *,
    lease_key: str,
    project_id: str,
    lease_kind: str,
    target_id: str | None,
    holder_run_id: str,
    holder_pid: int,
    process_start_ts: int,
    host_id: str,
    lease_epoch: int,
    expires_at: str,
) -> None:
    now_iso = datetime.now(tz=UTC).isoformat()
    conn = sqlite3.connect(ws.runtime_sqlite())
    try:
        conn.execute(
            """
            INSERT INTO leases (
                lease_key, project_id, lease_kind, target_id, holder_run_id,
                holder_pid, process_start_ts, host_id, lease_epoch,
                harness_provider, step, heartbeat_at, expires_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(lease_key) DO UPDATE SET
                project_id=excluded.project_id, lease_kind=excluded.lease_kind,
                target_id=excluded.target_id, holder_run_id=excluded.holder_run_id,
                holder_pid=excluded.holder_pid, process_start_ts=excluded.process_start_ts,
                host_id=excluded.host_id, lease_epoch=excluded.lease_epoch,
                heartbeat_at=excluded.heartbeat_at, expires_at=excluded.expires_at
            """,
            (
                lease_key,
                project_id,
                lease_kind,
                target_id,
                holder_run_id,
                holder_pid,
                process_start_ts,
                host_id,
                lease_epoch,
                "agy",
                "step6",
                now_iso,
                expires_at,
            ),
        )
        conn.commit()
    finally:
        conn.close()


# ---- Feature 9 Tier 2: Lease conflicts, absent/missing 404, stale epoch, dead vs live PID ----


def test_f9_t2_active_lease_blocks_delete_and_second_run_with_409_context(
    e2e_ws: E2EProjectWorkspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sig = e2e_ws.root / "f9_t2_sig.txt"
    barrier = e2e_ws.root / "f9_t2_bar.flag"
    with loopback_server(e2e_ws) as srv, srv.client() as client:
        _setup_account_project(
            e2e_ws, client, monkeypatch, "f9-blk", signal_started=sig, barrier=barrier
        )
        r1 = client.post("/api/v1/projects/f9-blk/runs", json={"policy": "balanced"})
        assert r1.status_code == 202
        rid = r1.json()["run_id"]
        _wait_file(sig)
        try:
            del_r = client.delete("/api/v1/projects/f9-blk")
            assert del_r.status_code == 409
            del_body = del_r.json()
            assert del_body["error_code"] == ErrorCode.PROJECT_JOB_ACTIVE
            ctx = del_body["context"]
            assert ctx["lease_key"] == "active_job_lease:f9-blk"
            assert ctx["holder_run_id"] == rid
            assert isinstance(ctx["holder_pid"], int) and ctx["host_id"]
            assert ctx["heartbeat_at"] and ctx["expires_at"] and ctx["reason"]

            r2 = client.post("/api/v1/projects/f9-blk/runs", json={"policy": "balanced"})
            assert r2.status_code == 409
            assert r2.json()["error_code"] == ErrorCode.PROJECT_JOB_ACTIVE
            assert r2.json()["context"]["holder_run_id"] == rid
        finally:
            barrier.write_text("go", encoding="utf-8")
            _wait_run_done(client, "f9-blk", rid)


def test_f9_t2_active_lease_blocks_import_replace_409(
    e2e_ws: E2EProjectWorkspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sig = e2e_ws.root / "f9_rep_sig.txt"
    barrier = e2e_ws.root / "f9_rep_bar.flag"
    bpath = build_minimal_bundle_v2(
        e2e_ws.workspace / "f9_rep.opendv.zip", project_id="f9-rep2", domain_namespace="wealth"
    )
    with loopback_server(e2e_ws) as srv, srv.client() as client:
        _setup_account_project(
            e2e_ws, client, monkeypatch, "f9-rep2", signal_started=sig, barrier=barrier
        )
        r1 = client.post("/api/v1/projects/f9-rep2/runs", json={"policy": "balanced"})
        assert r1.status_code == 202
        rid = r1.json()["run_id"]
        _wait_file(sig)
        try:
            imp = client.post(
                "/api/v1/projects/import",
                json={"bundle_path": str(bpath), "conflict": "replace"},
            )
            assert imp.status_code == 409
            assert imp.json()["error_code"] == ErrorCode.PROJECT_JOB_ACTIVE
        finally:
            barrier.write_text("go", encoding="utf-8")
            _wait_run_done(client, "f9-rep2", rid)


def test_f9_t2_force_release_absent_lease_idempotent_and_missing_project_404(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
    cli_fast: Callable[..., CliRunResult],
) -> None:
    assert (
        rest_client.post(
            "/api/v1/projects", json={"project_id": "f9-404", "domain_namespace": "ibor"}
        ).status_code
        == 200
    )
    r = rest_client.delete("/api/v1/projects/f9-404/leases/active_job_lease:missing")
    assert r.status_code == 200
    body = r.json()
    assert body["released"] is False and body["audit_revision_id"] is None

    r_miss = rest_client.delete("/api/v1/projects/missing-proj/leases/active_job_lease:missing")
    assert r_miss.status_code == 404
    assert r_miss.json()["error_code"] == ErrorCode.RESOURCE_NOT_FOUND
    cli_r = cli_fast(
        ["project", "lease", "release", "--project", "missing-proj", "--lease-key", "missing"]
    )
    assert cli_r.returncode == CliExitCode.NOT_FOUND
    assert cli_r.error_code == ErrorCode.RESOURCE_NOT_FOUND


def test_f9_t2_stale_lease_epoch_fences_delayed_worker(
    e2e_ws: E2EProjectWorkspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sig = e2e_ws.root / "f9_stale_sig.txt"
    barrier = e2e_ws.root / "f9_stale_bar.flag"
    with loopback_server(e2e_ws) as srv, srv.client() as client:
        _setup_account_project(
            e2e_ws, client, monkeypatch, "f9-stale", signal_started=sig, barrier=barrier
        )
        r1 = client.post("/api/v1/projects/f9-stale/runs", json={"policy": "balanced"})
        assert r1.status_code == 202
        rid = r1.json()["run_id"]
        _wait_file(sig)
        rel = client.delete(
            "/api/v1/projects/f9-stale/leases/active_job_lease:f9-stale",
            params={"reason": "fence delayed worker"},
        )
        assert rel.status_code == 200
        barrier.write_text("go", encoding="utf-8")
        done = _wait_run_done(client, "f9-stale", rid)
        assert done["status"] == "FAILED"
        logs_resp = client.get(f"/api/v1/projects/f9-stale/runs/{rid}/logs")
        assert logs_resp.status_code == 200
        failed_events = [
            ev for ev in logs_resp.json()["events"] if ev["event_type"] == "RUN_FAILED"
        ]
        assert failed_events
        assert failed_events[-1]["payload"]["error_code"] == ErrorCode.PROJECT_JOB_ACTIVE
        assert client.get("/api/v1/projects/f9-stale").json()["active_vault_ir_rev_id"] is None


def test_f9_t2_dead_pid_lease_reclaimed_automatically(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sig = e2e_ws.root / "f9_dead_sig.txt"
    barrier = e2e_ws.root / "f9_dead_bar.flag"
    _setup_account_project(
        e2e_ws, rest_client, monkeypatch, "f9-dead", signal_started=sig, barrier=barrier
    )
    sub_env = e2e_ws.subprocess_env(extra={"OPENDV_AGY_CLI_BIN": os.environ["OPENDV_AGY_CLI_BIN"]})
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "opendv.cli",
            "--json",
            "vault",
            "build",
            "--project",
            "f9-dead",
            "--policy",
            "balanced",
            "--wait",
        ],
        cwd=str(e2e_ws.workspace),
        env=sub_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        _wait_file(sig)
        row = _read_lease_row(e2e_ws, "active_job_lease:f9-dead")
        dead_pid = int(row[5])
        assert dead_pid != os.getpid()
    finally:
        barrier.write_text("go", encoding="utf-8")
        _out, _err = proc.communicate(timeout=30)
    assert proc.returncode == 0

    # `dead_pid` has now genuinely exited; re-seed with future TTL and verify eviction
    future = (datetime.now(tz=UTC) + timedelta(minutes=10)).isoformat()
    _seed_lease_row(
        e2e_ws,
        lease_key="active_job_lease:f9-dead",
        project_id="f9-dead",
        lease_kind="active_job_lease",
        target_id=None,
        holder_run_id="run6-crashed",
        holder_pid=dead_pid,
        process_start_ts=int(row[6]),
        host_id=str(row[7]),
        lease_epoch=int(row[8]),
        expires_at=future,
    )
    patch = rest_client.patch("/api/v1/projects/f9-dead/settings", json={"max_turns": 22})
    assert patch.status_code == 200
    assert rest_client.get("/api/v1/projects/f9-dead/leases").json() == []


# ---- Feature 10 Tier 2: Conflicting revisions & drift ----


def test_f10_t2_ontology_commit_stale_base_revision_returns_409(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    init_r = rest_client.post(
        "/api/v1/projects", json={"project_id": "f10-stale", "domain_namespace": "ibor"}
    )
    base0 = init_r.json()["active_ontology_rev_id"]
    c1 = rest_client.post(
        "/api/v1/projects/f10-stale/ontology/commit",
        json={
            "yaml_text": build_account_ontology_yaml(),
            "base_revision_id": base0,
            "rationale": "Advance ontology head past initial revision.",
            "waive_quarantine": True,
        },
    )
    assert c1.status_code == 200
    stale = rest_client.post(
        "/api/v1/projects/f10-stale/ontology/commit",
        json={
            "yaml_text": build_account_ontology_yaml(extra_concept="Custodian"),
            "base_revision_id": base0,
            "rationale": "Attempt commit using stale base revision.",
            "waive_quarantine": True,
        },
    )
    assert stale.status_code == 409
    assert stale.json()["error_code"] == ErrorCode.REVISION_CONFLICT


def test_f10_t2_ontology_commit_nonexistent_base_revision_returns_409(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    assert (
        rest_client.post(
            "/api/v1/projects", json={"project_id": "f10-badrev", "domain_namespace": "ibor"}
        ).status_code
        == 200
    )
    r = rest_client.post(
        "/api/v1/projects/f10-badrev/ontology/commit",
        json={
            "yaml_text": build_account_ontology_yaml(),
            "base_revision_id": "rev-does-not-exist",
            "rationale": "Commit with nonexistent base_revision_id.",
            "waive_quarantine": True,
        },
    )
    assert r.status_code == 409 and r.json()["error_code"] == ErrorCode.REVISION_CONFLICT


def test_f10_t2_ontology_validate_stale_base_revision_returns_409(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    assert (
        rest_client.post(
            "/api/v1/projects", json={"project_id": "f10-val", "domain_namespace": "ibor"}
        ).status_code
        == 200
    )
    r = rest_client.post(
        "/api/v1/projects/f10-val/ontology/validate",
        json={"yaml_text": build_account_ontology_yaml(), "base_revision_id": "rev-stale"},
    )
    assert r.status_code == 409 and r.json()["error_code"] == ErrorCode.REVISION_CONFLICT


def test_f10_t2_concurrent_ontology_commits_same_base_one_wins_one_409(
    e2e_ws: E2EProjectWorkspace,
) -> None:
    with loopback_server(e2e_ws) as srv, srv.client() as client:
        base0 = client.post(
            "/api/v1/projects", json={"project_id": "f10-race", "domain_namespace": "ibor"}
        ).json()["active_ontology_rev_id"]

        def _commit(extra: str) -> tuple[int, str | None]:
            with srv.client() as c:
                r = c.post(
                    "/api/v1/projects/f10-race/ontology/commit",
                    json={
                        "yaml_text": build_account_ontology_yaml(extra_concept=extra),
                        "base_revision_id": base0,
                        "rationale": f"Concurrent commit adding {extra} concept.",
                        "waive_quarantine": True,
                    },
                )
                return r.status_code, (r.json().get("error_code") if r.status_code != 200 else None)

        with ThreadPoolExecutor(max_workers=2) as pool:
            res = sorted(
                [pool.submit(_commit, "Alpha").result(), pool.submit(_commit, "Beta").result()]
            )
        assert res == [(200, None), (409, ErrorCode.REVISION_CONFLICT)]


def test_f10_t2_settings_drift_clears_certification_and_blocks_wave_seal(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup_account_project(e2e_ws, rest_client, monkeypatch, "f10-drift")
    r1 = rest_client.post("/api/v1/projects/f10-drift/runs", json={"policy": "balanced"})
    assert r1.status_code == 202
    assert _wait_run_done(rest_client, "f10-drift", r1.json()["run_id"])["status"] == "COMPLETED"
    assert (
        rest_client.patch(
            "/api/v1/projects/f10-drift/settings", json={"cegar_policy": "strict"}
        ).status_code
        == 200
    )
    seal = rest_client.post("/api/v1/projects/f10-drift/waves/wave-1/seal")
    assert seal.status_code == 422
    assert seal.json()["error_code"] == ErrorCode.VERIFICATION_GATE_FAILED

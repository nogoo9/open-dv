"""Tier 2 opaque-box boundary/corner/error E2E tests for Feature 11 (DuckDB & host/PID leases)."""

from __future__ import annotations

import os
import sqlite3
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from opendv.models.errors import ErrorCode
from tests.e2e_project._e2e_harness import (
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
            "rationale": "Commit baseline ontology for Tier 2 DuckDB lease tests.",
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


# ---- Feature 11 Tier 2: DuckDB lock exclusivity, cross-host TTL, process_start_ts <= 0 ----


def test_f11_t2_duckdb_export_read_blocks_delete_and_replace_409(
    e2e_ws: E2EProjectWorkspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sig = e2e_ws.root / "f11_aux_sig.txt"
    barrier = e2e_ws.root / "f11_aux_bar.flag"
    bpath = build_minimal_bundle_v2(
        e2e_ws.workspace / "f11_rep.opendv.zip", project_id="f11-blk", domain_namespace="wealth"
    )
    with loopback_server(e2e_ws) as srv, srv.client() as client:
        _setup_account_project(
            e2e_ws, client, monkeypatch, "f11-aux", signal_started=sig, barrier=barrier
        )
        assert (
            client.post(
                "/api/v1/projects", json={"project_id": "f11-blk", "domain_namespace": "ibor"}
            ).status_code
            == 200
        )
        r_aux = client.post("/api/v1/projects/f11-aux/runs", json={"policy": "balanced"})
        assert r_aux.status_code == 202
        _wait_file(sig)
        try:
            row = _read_lease_row(e2e_ws, "active_job_lease:f11-aux")
            future = (datetime.now(tz=UTC) + timedelta(minutes=10)).isoformat()
            _seed_lease_row(
                e2e_ws,
                lease_key="duckdb_export_read:f11-blk:duckdb_local:r1",
                project_id="f11-blk",
                lease_kind="duckdb_export_read",
                target_id="duckdb_local",
                holder_run_id="qry-live",
                holder_pid=int(row[5]),
                process_start_ts=int(row[6]),
                host_id=str(row[7]),
                lease_epoch=0,
                expires_at=future,
            )
            del_r = client.delete("/api/v1/projects/f11-blk")
            assert del_r.status_code == 409
            assert del_r.json()["error_code"] == ErrorCode.PROJECT_JOB_ACTIVE
            rep_r = client.post(
                "/api/v1/projects/import",
                json={"bundle_path": str(bpath), "conflict": "replace"},
            )
            assert rep_r.status_code == 409
            assert rep_r.json()["error_code"] == ErrorCode.PROJECT_JOB_ACTIVE
        finally:
            barrier.write_text("go", encoding="utf-8")
            _wait_run_done(client, "f11-aux", r_aux.json()["run_id"])


def test_f11_t2_duckdb_write_blocks_query_full_demo_export_and_second_migrate(
    e2e_ws: E2EProjectWorkspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sig = e2e_ws.root / "f11_w_sig.txt"
    barrier = e2e_ws.root / "f11_w_bar.flag"
    with loopback_server(e2e_ws) as srv, srv.client() as client:
        waux_sid, waux_tid, _ = _setup_account_project(
            e2e_ws, client, monkeypatch, "f11-waux", signal_started=sig, barrier=barrier
        )
        _setup_account_project(e2e_ws, client, monkeypatch, "f11-wmain")
        r_m = client.post("/api/v1/projects/f11-wmain/runs", json={"policy": "balanced"})
        assert _wait_run_done(client, "f11-wmain", r_m.json()["run_id"])["status"] == "COMPLETED"

        # Restore aux agy binary with f11-waux's real source/table IDs + signal/barrier
        agy_aux = write_fake_agy_bin(
            e2e_ws.root / "agy_f11-waux",
            draft_ir=build_account_draft_ir_dict("f11-waux", waux_sid, waux_tid),
            signal_started_file=sig,
            barrier_file=barrier,
        )
        monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(agy_aux))
        r_aux = client.post("/api/v1/projects/f11-waux/runs", json={"policy": "balanced"})
        assert r_aux.status_code == 202
        _wait_file(sig)
        try:
            row = _read_lease_row(e2e_ws, "active_job_lease:f11-waux")
            future = (datetime.now(tz=UTC) + timedelta(minutes=10)).isoformat()
            _seed_lease_row(
                e2e_ws,
                lease_key="duckdb_write:f11-wmain:duckdb_local",
                project_id="f11-wmain",
                lease_kind="duckdb_write",
                target_id="duckdb_local",
                holder_run_id="mig-live",
                holder_pid=int(row[5]),
                process_start_ts=int(row[6]),
                host_id=str(row[7]),
                lease_epoch=0,
                expires_at=future,
            )
            q = client.post(
                "/api/v1/projects/f11-wmain/storage/query",
                json={"sql": "SELECT 1", "limit": 5},
            )
            assert q.status_code == 409 and q.json()["error_code"] == ErrorCode.PROJECT_JOB_ACTIVE
            exp = client.get("/api/v1/projects/f11-wmain/bundle?mode=full_demo")
            assert exp.status_code == 409 and exp.json()["error_code"] == ErrorCode.PROJECT_JOB_ACTIVE
            mig = client.post(
                "/api/v1/projects/f11-wmain/storage/migrate",
                json={"target_id": "duckdb_local", "wave_id": "wave-1"},
            )
            assert mig.status_code == 409 and mig.json()["error_code"] == ErrorCode.PROJECT_JOB_ACTIVE
        finally:
            barrier.write_text("go", encoding="utf-8")
            _wait_run_done(client, "f11-waux", r_aux.json()["run_id"])


def test_f11_t2_duckdb_export_read_blocks_duckdb_write_409(
    e2e_ws: E2EProjectWorkspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sig = e2e_ws.root / "f11_r_sig.txt"
    barrier = e2e_ws.root / "f11_r_bar.flag"
    with loopback_server(e2e_ws) as srv, srv.client() as client:
        _setup_account_project(e2e_ws, client, monkeypatch, "f11-rmain")
        r_m = client.post("/api/v1/projects/f11-rmain/runs", json={"policy": "balanced"})
        assert _wait_run_done(client, "f11-rmain", r_m.json()["run_id"])["status"] == "COMPLETED"
        _setup_account_project(
            e2e_ws, client, monkeypatch, "f11-raux", signal_started=sig, barrier=barrier
        )
        r_aux = client.post("/api/v1/projects/f11-raux/runs", json={"policy": "balanced"})
        assert r_aux.status_code == 202
        _wait_file(sig)
        try:
            row = _read_lease_row(e2e_ws, "active_job_lease:f11-raux")
            future = (datetime.now(tz=UTC) + timedelta(minutes=10)).isoformat()
            _seed_lease_row(
                e2e_ws,
                lease_key="duckdb_export_read:f11-rmain:duckdb_local:reader1",
                project_id="f11-rmain",
                lease_kind="duckdb_export_read",
                target_id="duckdb_local",
                holder_run_id="qry-live-2",
                holder_pid=int(row[5]),
                process_start_ts=int(row[6]),
                host_id=str(row[7]),
                lease_epoch=0,
                expires_at=future,
            )
            mig = client.post(
                "/api/v1/projects/f11-rmain/storage/migrate",
                json={"target_id": "duckdb_local", "wave_id": "wave-1"},
            )
            assert mig.status_code == 409 and mig.json()["error_code"] == ErrorCode.PROJECT_JOB_ACTIVE
        finally:
            barrier.write_text("go", encoding="utf-8")
            _wait_run_done(client, "f11-raux", r_aux.json()["run_id"])


def test_f11_t2_cross_host_lease_ignores_local_pid_probe_until_ttl(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    assert (
        rest_client.post(
            "/api/v1/projects", json={"project_id": "f11-xhost", "domain_namespace": "ibor"}
        ).status_code
        == 200
    )
    # Initialize runtime.sqlite cleanly via full_demo export
    assert rest_client.get("/api/v1/projects/f11-xhost/bundle?mode=full_demo").status_code == 200
    future = (datetime.now(tz=UTC) + timedelta(minutes=10)).isoformat()
    _seed_lease_row(
        e2e_ws,
        lease_key="active_job_lease:f11-xhost",
        project_id="f11-xhost",
        lease_kind="active_job_lease",
        target_id=None,
        holder_run_id="remote-run-1",
        holder_pid=999999,
        process_start_ts=12345,
        host_id="remote-host-other",
        lease_epoch=0,
        expires_at=future,
    )
    blk = rest_client.delete("/api/v1/projects/f11-xhost")
    assert blk.status_code == 409 and blk.json()["error_code"] == ErrorCode.PROJECT_JOB_ACTIVE
    past = (datetime.now(tz=UTC) - timedelta(seconds=5)).isoformat()
    _seed_lease_row(
        e2e_ws,
        lease_key="active_job_lease:f11-xhost",
        project_id="f11-xhost",
        lease_kind="active_job_lease",
        target_id=None,
        holder_run_id="remote-run-1",
        holder_pid=999999,
        process_start_ts=12345,
        host_id="remote-host-other",
        lease_epoch=0,
        expires_at=past,
    )
    assert rest_client.delete("/api/v1/projects/f11-xhost").status_code == 204


def test_f11_t2_zero_or_negative_process_start_ts_invalidates_local_lease(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    assert (
        rest_client.post(
            "/api/v1/projects", json={"project_id": "f11-zts", "domain_namespace": "ibor"}
        ).status_code
        == 200
    )
    assert rest_client.get("/api/v1/projects/f11-zts/bundle?mode=full_demo").status_code == 200
    local_host = (e2e_ws.state_dir / "host_id").read_text(encoding="utf-8").strip()
    future = (datetime.now(tz=UTC) + timedelta(minutes=10)).isoformat()
    _seed_lease_row(
        e2e_ws,
        lease_key="active_job_lease:f11-zts",
        project_id="f11-zts",
        lease_kind="active_job_lease",
        target_id=None,
        holder_run_id="run-bad-ts",
        holder_pid=os.getpid(),
        process_start_ts=0,
        host_id=local_host,
        lease_epoch=0,
        expires_at=future,
    )
    assert rest_client.delete("/api/v1/projects/f11-zts").status_code == 204

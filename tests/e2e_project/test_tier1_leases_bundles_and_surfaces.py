"""Tier 1 opaque-box happy-path E2E tests for Features 9-10 (Leases & Disjoint Concurrency)."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
import zipfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.e2e_project._e2e_harness import (
    CliRunResult,
    build_account_draft_ir_dict,
    build_account_ontology_yaml,
    call_mcp_json,
    create_csv_fixture,
    loopback_server,
    open_mcp,
    write_fake_agy_bin,
)
from tests.e2e_project.conftest import E2EProjectWorkspace


def _read_project_epoch(ws: E2EProjectWorkspace, pid: str) -> int:
    conn = sqlite3.connect(ws.project_sqlite(pid))
    try:
        row = conn.execute(
            "SELECT lease_fence_epoch FROM projects WHERE project_id = ?", (pid,)
        ).fetchone()
        assert row is not None
        return int(row[0])
    finally:
        conn.close()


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
            while client.get(f"/api/v1/projects/{pid}/leases").json() and time.monotonic() < deadline:
                time.sleep(0.05)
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
) -> None:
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
    assert (
        client.post(
            f"/api/v1/projects/{pid}/ontology/commit",
            json={
                "yaml_text": build_account_ontology_yaml(source_id=sid, table_id=tid),
                "base_revision_id": base_rev,
                "rationale": "Commit initial account ontology for E2E verification.",
                "waive_quarantine": True,
            },
        ).status_code
        == 200
    )
    agy = write_fake_agy_bin(
        ws.root / f"agy_{pid}",
        draft_ir=build_account_draft_ir_dict(pid, sid, tid),
        signal_started_file=signal_started,
        barrier_file=barrier,
    )
    monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(agy))


# ---- Feature 9: active_job_lease, lease list/release, epoch, audit_log ----


def test_f9_t1_lease_list_empty_on_new_project(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
    cli_fast: Callable[..., CliRunResult],
) -> None:
    assert (
        rest_client.post(
            "/api/v1/projects", json={"project_id": "f9-empty", "domain_namespace": "ibor"}
        ).status_code
        == 200
    )
    resp = rest_client.get("/api/v1/projects/f9-empty/leases")
    assert resp.status_code == 200 and resp.json() == []
    cli_res = cli_fast(["project", "lease", "list", "--project", "f9-empty"])
    assert cli_res.returncode == 0 and cli_res.data == []


def test_f9_t1_active_job_lease_visible_while_running_and_cleared_on_done(
    e2e_ws: E2EProjectWorkspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sig = e2e_ws.root / "started.txt"
    barrier = e2e_ws.root / "release.flag"
    with loopback_server(e2e_ws) as srv, srv.client() as client:
        _setup_account_project(
            e2e_ws, client, monkeypatch, "f9-live", signal_started=sig, barrier=barrier
        )
        run_resp = client.post("/api/v1/projects/f9-live/runs", json={"policy": "balanced"})
        assert run_resp.status_code == 202
        rid = run_resp.json()["run_id"]
        _wait_file(sig)
        leases = client.get("/api/v1/projects/f9-live/leases").json()
        assert len(leases) == 1
        assert leases[0]["lease_key"] == "active_job_lease:f9-live"
        assert leases[0]["lease_kind"] == "active_job_lease"
        assert leases[0]["holder_run_id"] == rid
        assert leases[0]["lease_epoch"] >= 1
        barrier.write_text("go", encoding="utf-8")
        assert _wait_run_done(client, "f9-live", rid)["status"] == "COMPLETED"
        assert client.get("/api/v1/projects/f9-live/leases").json() == []


def test_f9_t1_force_release_lease_records_audit_and_bumps_epoch(
    e2e_ws: E2EProjectWorkspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sig = e2e_ws.root / "started_rel.txt"
    barrier = e2e_ws.root / "barrier_rel.flag"
    with loopback_server(e2e_ws) as srv, srv.client() as client:
        _setup_account_project(
            e2e_ws, client, monkeypatch, "f9-rel", signal_started=sig, barrier=barrier
        )
        run_resp = client.post("/api/v1/projects/f9-rel/runs", json={"policy": "balanced"})
        assert run_resp.status_code == 202
        rid = run_resp.json()["run_id"]
        _wait_file(sig)
        rel = client.delete(
            "/api/v1/projects/f9-rel/leases/active_job_lease:f9-rel",
            params={"reason": "operator recovery"},
        )
        assert rel.status_code == 200
        body = rel.json()
        assert body["released"] is True
        assert body["lease_key"] == "active_job_lease:f9-rel"
        assert body["lease_fence_epoch"] >= 2
        assert client.get("/api/v1/projects/f9-rel/leases").json() == []
        barrier.write_text("go", encoding="utf-8")
        _wait_run_done(client, "f9-rel", rid)
        z_resp = client.get("/api/v1/projects/f9-rel/bundle")
        assert z_resp.status_code == 200
        exp_path = e2e_ws.workspace / "f9_rel.opendv.zip"
        exp_path.write_bytes(z_resp.content)
    with zipfile.ZipFile(exp_path, "r") as zf:
        audit_lines = [
            json.loads(line)
            for line in zf.read("artifacts/audit.jsonl").decode("utf-8").splitlines()
            if line.strip()
        ]
    assert any("operator recovery" in json.dumps(a) for a in audit_lines)


def test_f9_t1_lease_list_and_release_cli_subcommands(
    e2e_ws: E2EProjectWorkspace,
    monkeypatch: pytest.MonkeyPatch,
    cli_fast: Callable[..., CliRunResult],
) -> None:
    sig = e2e_ws.root / "started_cli.txt"
    barrier = e2e_ws.root / "barrier_cli.flag"
    with loopback_server(e2e_ws) as srv, srv.client() as client:
        _setup_account_project(
            e2e_ws, client, monkeypatch, "f9-cli", signal_started=sig, barrier=barrier
        )
        r = client.post("/api/v1/projects/f9-cli/runs", json={"policy": "balanced"})
        assert r.status_code == 202
        rid = r.json()["run_id"]
        _wait_file(sig)
        listed = cli_fast(["project", "lease", "list", "--project", "f9-cli"])
        assert listed.returncode == 0 and len(listed.data) == 1
        released = cli_fast(
            [
                "project",
                "lease",
                "release",
                "--project",
                "f9-cli",
                "--lease-key",
                "active_job_lease:f9-cli",
                "--reason",
                "cli release",
            ]
        )
        assert released.returncode == 0
        assert released.data["released"] is True
        assert released.data["lease_fence_epoch"] >= 2
        barrier.write_text("go", encoding="utf-8")
        _wait_run_done(client, "f9-cli", rid)


def test_f9_t1_sequential_leased_runs_advance_epoch_and_verify_clean(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup_account_project(e2e_ws, rest_client, monkeypatch, "f9-seq")
    r1 = rest_client.post("/api/v1/projects/f9-seq/runs", json={"policy": "balanced"})
    assert r1.status_code == 202
    assert _wait_run_done(rest_client, "f9-seq", r1.json()["run_id"])["status"] == "COMPLETED"
    epoch1 = _read_project_epoch(e2e_ws, "f9-seq")
    assert epoch1 >= 2
    r2 = rest_client.post("/api/v1/projects/f9-seq/runs", json={"policy": "balanced"})
    assert r2.status_code == 202
    assert _wait_run_done(rest_client, "f9-seq", r2.json()["run_id"])["status"] == "COMPLETED"
    assert _read_project_epoch(e2e_ws, "f9-seq") > epoch1
    ver = rest_client.post("/api/v1/projects/f9-seq/verify")
    assert ver.status_code == 200 and ver.json()["ok"] is True


# ---- Feature 10: Concurrent unleased disjoint commits ----


def test_f10_t1_unleased_settings_patch_does_not_bump_epoch(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    assert (
        rest_client.post(
            "/api/v1/projects", json={"project_id": "f10-ep", "domain_namespace": "ibor"}
        ).status_code
        == 200
    )
    assert _read_project_epoch(e2e_ws, "f10-ep") == 0
    for turns in (10, 12, 15):
        assert (
            rest_client.patch(
                "/api/v1/projects/f10-ep/settings", json={"max_turns": turns}
            ).status_code
            == 200
        )
    assert _read_project_epoch(e2e_ws, "f10-ep") == 0


def test_f10_t1_concurrent_unleased_settings_and_concept_memory_succeed(
    e2e_ws: E2EProjectWorkspace,
) -> None:
    with loopback_server(e2e_ws) as srv, srv.client() as client:
        assert (
            client.post(
                "/api/v1/projects", json={"project_id": "f10-conc", "domain_namespace": "ibor"}
            ).status_code
            == 200
        )

        def _patch() -> int:
            with srv.client() as c:
                return c.patch(
                    "/api/v1/projects/f10-conc/settings", json={"max_turns": 20}
                ).status_code

        def _post(term: str) -> int:
            with srv.client() as c:
                return c.post(
                    "/api/v1/projects/f10-conc/evidence/concept-memory",
                    json={"term": term, "state": "PINNED", "concept_uri": f"urn:ibor:{term}"},
                ).status_code

        with ThreadPoolExecutor(max_workers=4) as pool:
            statuses = [
                f.result()
                for f in [
                    pool.submit(_patch),
                    pool.submit(_post, "Custodian"),
                    pool.submit(_post, "Portfolio"),
                    pool.submit(_post, "Settlement"),
                ]
            ]
        assert statuses == [200, 200, 200, 200]
        assert _read_project_epoch(e2e_ws, "f10-conc") == 0
        mem = client.get("/api/v1/projects/f10-conc/evidence/concept-memory").json()
        assert {m["term"] for m in mem} == {"Custodian", "Portfolio", "Settlement"}


def test_f10_t1_disjoint_concept_memory_via_mcp_does_not_bump_epoch(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    assert (
        rest_client.post(
            "/api/v1/projects", json={"project_id": "f10-mcp", "domain_namespace": "ibor"}
        ).status_code
        == 200
    )

    async def _call() -> None:
        async with open_mcp(
            e2e_ws, profile="project", capability="agent_stage", project="f10-mcp"
        ) as (session, _):
            err, payload, _ = await call_mcp_json(
                session,
                "concept_memory_update",
                {"term": "Fund", "state": "PINNED", "concept_uri": "urn:ibor:Fund"},
            )
            assert not err and payload["term"] == "Fund"

    asyncio.run(_call())
    assert _read_project_epoch(e2e_ws, "f10-mcp") == 0


def test_f10_t1_unleased_ontology_commits_sequential_base_revisions(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    init_r = rest_client.post(
        "/api/v1/projects", json={"project_id": "f10-ont", "domain_namespace": "ibor"}
    )
    assert init_r.status_code == 200
    base0 = init_r.json()["active_ontology_rev_id"]
    r1 = rest_client.post(
        "/api/v1/projects/f10-ont/ontology/commit",
        json={
            "yaml_text": build_account_ontology_yaml(version="1.0.0"),
            "base_revision_id": base0,
            "rationale": "Commit baseline ontology revision 1.0.0 for testing.",
            "waive_quarantine": True,
        },
    )
    assert r1.status_code == 200
    rev1 = r1.json()["revision_id"]
    r2 = rest_client.post(
        "/api/v1/projects/f10-ont/ontology/commit",
        json={
            "yaml_text": build_account_ontology_yaml(version="1.0.0", extra_concept="Portfolio"),
            "base_revision_id": rev1,
            "rationale": "Add Portfolio concept in sequential unleased commit.",
            "waive_quarantine": True,
        },
    )
    assert r2.status_code == 200 and r2.json()["revision_id"] != rev1
    assert _read_project_epoch(e2e_ws, "f10-ont") == 0


def test_f10_t1_concurrent_settings_and_domain_note_disjoint_commits(
    e2e_ws: E2EProjectWorkspace,
) -> None:
    with loopback_server(e2e_ws) as srv, srv.client() as client:
        assert (
            client.post(
                "/api/v1/projects", json={"project_id": "f10-note", "domain_namespace": "ibor"}
            ).status_code
            == 200
        )
        note_path = e2e_ws.workspace / "domain_note.md"
        note_path.write_text("Account domain note.", encoding="utf-8")

        def _patch() -> int:
            with srv.client() as c:
                return c.patch(
                    "/api/v1/projects/f10-note/settings", json={"proving_sample_rows": 25}
                ).status_code

        def _attach() -> int:
            with srv.client() as c:
                return c.post(
                    "/api/v1/projects/f10-note/sources",
                    json={"kind": "domain_note", "uri_or_filename": str(note_path)},
                ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_patch)
            f2 = pool.submit(_attach)
            assert f1.result() == 200 and f2.result() == 200
        assert _read_project_epoch(e2e_ws, "f10-note") == 0

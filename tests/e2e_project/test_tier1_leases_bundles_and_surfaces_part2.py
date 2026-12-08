"""Tier 1 opaque-box happy-path E2E tests for Features 11-12 (DuckDB Locks & Bundle Export)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import zipfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.e2e_project._e2e_harness import (
    CliRunResult,
    build_account_draft_ir_dict,
    build_account_ontology_yaml,
    create_csv_fixture,
    create_scanned_pdf,
    loopback_server,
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


def _run_certified_build(
    ws: E2EProjectWorkspace,
    client: httpx.Client | TestClient,
    monkeypatch: pytest.MonkeyPatch,
    pid: str,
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
        ws.root / f"agy_{pid}", draft_ir=build_account_draft_ir_dict(pid, sid, tid)
    )
    monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(agy))
    r = client.post(f"/api/v1/projects/{pid}/runs", json={"policy": "balanced"})
    assert r.status_code == 202
    assert _wait_run_done(client, pid, r.json()["run_id"])["status"] == "COMPLETED"
    deadline = time.monotonic() + 5.0
    while client.get(f"/api/v1/projects/{pid}/leases").json() and time.monotonic() < deadline:
        time.sleep(0.05)


# ---- Feature 11: duckdb_write vs shared duckdb_export_read locks ----


def test_f11_t1_duckdb_migrate_and_query_release_leases(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _run_certified_build(e2e_ws, rest_client, monkeypatch, "f11-mig")
    mig = rest_client.post(
        "/api/v1/projects/f11-mig/storage/migrate",
        json={"target_id": "duckdb_local", "wave_id": "wave-1"},
    )
    assert mig.status_code == 200 and mig.json()["rows_loaded"] >= 2
    qry = rest_client.post(
        "/api/v1/projects/f11-mig/storage/query",
        json={"sql": "SELECT COUNT(*) AS cnt FROM raw_vault.hub_account", "limit": 10},
    )
    assert qry.status_code == 200 and qry.json()["rows"][0][0] >= 2
    assert rest_client.get("/api/v1/projects/f11-mig/leases").json() == []


def test_f11_t1_concurrent_duckdb_export_read_queries_coexist(
    e2e_ws: E2EProjectWorkspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with loopback_server(e2e_ws) as srv, srv.client() as client:
        _run_certified_build(e2e_ws, client, monkeypatch, "f11-q")
        assert (
            client.post(
                "/api/v1/projects/f11-q/storage/migrate",
                json={"target_id": "duckdb_local", "wave_id": "wave-1"},
            ).status_code
            == 200
        )

        def _query() -> int:
            with srv.client() as c:
                return c.post(
                    "/api/v1/projects/f11-q/storage/query",
                    json={"sql": "SELECT COUNT(*) FROM raw_vault.hub_account", "limit": 10},
                ).status_code

        with ThreadPoolExecutor(max_workers=4) as pool:
            codes = [f.result() for f in [pool.submit(_query) for _ in range(4)]]
        assert codes == [200, 200, 200, 200]


def test_f11_t1_concurrent_query_and_full_demo_export_coexist(
    e2e_ws: E2EProjectWorkspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with loopback_server(e2e_ws) as srv, srv.client() as client:
        _run_certified_build(e2e_ws, client, monkeypatch, "f11-exp")
        assert (
            client.post(
                "/api/v1/projects/f11-exp/storage/migrate",
                json={"target_id": "duckdb_local", "wave_id": "wave-1"},
            ).status_code
            == 200
        )

        def _export() -> int:
            with srv.client() as c:
                return c.get("/api/v1/projects/f11-exp/bundle?mode=full_demo").status_code

        def _query() -> int:
            with srv.client() as c:
                return c.post(
                    "/api/v1/projects/f11-exp/storage/query",
                    json={"sql": "SELECT COUNT(*) FROM raw_vault.hub_account", "limit": 10},
                ).status_code

        with ThreadPoolExecutor(max_workers=3) as pool:
            res = [
                f.result()
                for f in [pool.submit(_export), pool.submit(_query), pool.submit(_query)]
            ]
        assert res == [200, 200, 200]


def test_f11_t1_duckdb_write_without_seal_preserves_lease_fence_epoch(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _run_certified_build(e2e_ws, rest_client, monkeypatch, "f11-noep")
    before_epoch = _read_project_epoch(e2e_ws, "f11-noep")
    assert (
        rest_client.post(
            "/api/v1/projects/f11-noep/storage/migrate",
            json={"target_id": "duckdb_local", "wave_id": "wave-1", "seal": False},
        ).status_code
        == 200
    )
    assert _read_project_epoch(e2e_ws, "f11-noep") == before_epoch


def test_f11_t1_storage_migrate_with_seal_acquires_and_releases_cleanly(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _run_certified_build(e2e_ws, rest_client, monkeypatch, "f11-seal")
    before_epoch = _read_project_epoch(e2e_ws, "f11-seal")
    mig = rest_client.post(
        "/api/v1/projects/f11-seal/storage/migrate",
        json={"target_id": "duckdb_local", "wave_id": "wave-1", "seal": True},
    )
    assert mig.status_code == 200
    assert rest_client.get("/api/v1/projects/f11-seal/leases").json() == []
    assert _read_project_epoch(e2e_ws, "f11-seal") > before_epoch
    proj = rest_client.get("/api/v1/projects/f11-seal").json()
    assert proj["latest_sealed_wave_id"] == "wave-1" and proj["open_wave_id"] is None


# ---- Feature 12: Streaming .opendv.zip v2 export ----


def test_f12_t1_export_core_project_state_manifest_and_wave_pointers(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _run_certified_build(e2e_ws, rest_client, monkeypatch, "f12-core")
    resp = rest_client.get("/api/v1/projects/f12-core/bundle?mode=core_project_state")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/zip")
    zpath = e2e_ws.workspace / "f12_core.opendv.zip"
    zpath.write_bytes(resp.content)
    with zipfile.ZipFile(zpath, "r") as zf:
        names = set(zf.namelist())
        manifest = json.loads(zf.read("manifest.json"))
        proj = json.loads(zf.read("project.json"))
        waves = json.loads(zf.read("waves.json"))
        sources = json.loads(zf.read("sources.json"))
    assert manifest["bundle_version"] == "2.0" and manifest["mode"] == "core_project_state"
    assert "active_wave_id" not in proj and proj["open_wave_id"] == "wave-1"
    assert len(waves) == 1 and len(sources) == 1
    assert not any(n.startswith("sources/") or n.startswith("targets/") for n in names)


def test_f12_t1_export_full_demo_includes_attachments_and_duckdb(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    cli_fast: Callable[..., CliRunResult],
) -> None:
    _run_certified_build(e2e_ws, rest_client, monkeypatch, "f12-full")
    assert (
        rest_client.post(
            "/api/v1/projects/f12-full/storage/migrate",
            json={"target_id": "duckdb_local", "wave_id": "wave-1"},
        ).status_code
        == 200
    )
    out_zip = e2e_ws.workspace / "f12_full.opendv.zip"
    res = cli_fast(["project", "export", "--project", "f12-full", "--out", str(out_zip), "--full-demo"])
    assert res.returncode == 0
    with zipfile.ZipFile(out_zip, "r") as zf:
        names = zf.namelist()
        manifest = json.loads(zf.read("manifest.json"))
    assert manifest["mode"] == "full_demo"
    assert any(n.startswith("sources/") for n in names)
    assert "targets/duckdb_local/f12-full.duckdb" in names
    assert "targets/duckdb_local/target_manifest.json" in names


def test_f12_t1_export_streams_large_20mb_attachment_faithfully(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    assert (
        rest_client.post(
            "/api/v1/projects", json={"project_id": "f12-20mb", "domain_namespace": "ibor"}
        ).status_code
        == 200
    )
    big_csv = e2e_ws.workspace / "big_20mb.csv"
    row_block = b"ACC001,Alpha Custody Asset Management Holding Row,ACTIVE\n" * 400_000
    raw_bytes = b"account_id,account_name,status\n" + row_block
    assert len(raw_bytes) >= 20 * 1024 * 1024
    big_csv.write_bytes(raw_bytes)
    expected_sha = hashlib.sha256(raw_bytes).hexdigest()
    assert (
        rest_client.post(
            "/api/v1/projects/f12-20mb/sources",
            json={"kind": "csv", "uri_or_filename": str(big_csv)},
        ).status_code
        == 200
    )
    resp = rest_client.get("/api/v1/projects/f12-20mb/bundle?mode=full_demo")
    assert resp.status_code == 200
    assert int(resp.headers["content-length"]) == len(resp.content)
    zpath = e2e_ws.workspace / "f12_20mb.opendv.zip"
    zpath.write_bytes(resp.content)
    with zipfile.ZipFile(zpath, "r") as zf:
        src_files = [n for n in zf.namelist() if n.startswith("sources/")]
        assert len(src_files) == 1
        assert hashlib.sha256(zf.read(src_files[0])).hexdigest() == expected_sha


def test_f12_t1_export_cli_core_project_state_roundtrip(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
    cli_fast: Callable[..., CliRunResult],
) -> None:
    assert (
        rest_client.post(
            "/api/v1/projects", json={"project_id": "f12-cli", "domain_namespace": "ibor"}
        ).status_code
        == 200
    )
    out_zip = e2e_ws.workspace / "f12_cli.opendv.zip"
    res = cli_fast(["project", "export", "--project", "f12-cli", "--out", str(out_zip)])
    assert res.returncode == 0 and out_zip.is_file()
    with zipfile.ZipFile(out_zip, "r") as zf:
        assert json.loads(zf.read("manifest.json"))["bundle_version"] == "2.0"


def test_f12_t1_export_sealed_wave_preserves_frozen_consent_and_pins(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _run_certified_build(e2e_ws, rest_client, monkeypatch, "f12-seal")
    pdf = create_scanned_pdf(e2e_ws.workspace / "scan.pdf", num_pages=2)
    att = rest_client.post(
        "/api/v1/projects/f12-seal/sources",
        json={"kind": "pdf", "uri_or_filename": str(pdf)},
    )
    assert att.status_code == 200
    doc_id = att.json()["source_id"]
    assert (
        rest_client.post(
            f"/api/v1/projects/f12-seal/evidence/documents/{doc_id}/approve-scan",
            json={"page_numbers": [1], "rationale": "Approve page 1 scan for custody audit."},
        ).status_code
        == 200
    )
    r2 = rest_client.post("/api/v1/projects/f12-seal/runs", json={"policy": "balanced"})
    assert r2.status_code == 202
    assert _wait_run_done(rest_client, "f12-seal", r2.json()["run_id"])["status"] == "COMPLETED"
    assert rest_client.post("/api/v1/projects/f12-seal/waves/wave-1/seal").status_code == 200
    resp = rest_client.get("/api/v1/projects/f12-seal/bundle")
    assert resp.status_code == 200
    zpath = e2e_ws.workspace / "f12_seal.opendv.zip"
    zpath.write_bytes(resp.content)
    with zipfile.ZipFile(zpath, "r") as zf:
        waves = json.loads(zf.read("waves.json"))
        pins = json.loads(zf.read("wave_pinned_revisions.json"))
    assert waves[0]["status"] == "SEALED"
    assert waves[0]["frozen_source_consent"][doc_id] == [1]
    assert len(pins) >= 2

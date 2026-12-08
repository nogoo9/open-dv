"""Tier 2 opaque-box boundary/corner/error E2E tests for Features 12-13 (Export & Import)."""

from __future__ import annotations

import sqlite3
import time
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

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
    tamper_zip_bytes,
    write_fake_agy_bin,
)
from tests.e2e_project.conftest import GOLDEN_BUNDLE_V2, E2EProjectWorkspace

# ---- Feature 12 Tier 2: Export errors & mode boundaries ----


def test_f12_t2_export_missing_project_returns_404(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
    cli_fast: Callable[..., CliRunResult],
) -> None:
    r = rest_client.get("/api/v1/projects/does-not-exist/bundle")
    assert r.status_code == 404 and r.json()["error_code"] == ErrorCode.RESOURCE_NOT_FOUND
    c = cli_fast(
        ["project", "export", "--project", "does-not-exist", "--out", str(e2e_ws.workspace / "x.zip")]
    )
    assert c.returncode == CliExitCode.NOT_FOUND and c.error_code == ErrorCode.RESOURCE_NOT_FOUND


def test_f12_t2_export_invalid_mode_returns_400(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    assert (
        rest_client.post(
            "/api/v1/projects", json={"project_id": "f12-badmode", "domain_namespace": "ibor"}
        ).status_code
        == 200
    )
    r = rest_client.get("/api/v1/projects/f12-badmode/bundle?mode=invalid_mode")
    assert r.status_code == 400 and r.json()["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT


def test_f12_t2_export_core_state_excludes_source_binary_and_duckdb(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    init_r = rest_client.post(
        "/api/v1/projects", json={"project_id": "f12-excl", "domain_namespace": "ibor"}
    )
    base_rev = init_r.json()["active_ontology_rev_id"]
    csv_path = create_csv_fixture(e2e_ws.workspace / "f12_excl" / "accounts.csv")
    att = rest_client.post(
        "/api/v1/projects/f12-excl/sources",
        json={"kind": "csv", "uri_or_filename": str(csv_path)},
    ).json()
    tid = rest_client.get("/api/v1/projects/f12-excl/evidence/tables/index").json()[0]["table_id"]
    assert (
        rest_client.post(
            "/api/v1/projects/f12-excl/ontology/commit",
            json={
                "yaml_text": build_account_ontology_yaml(
                    source_id=att["source_id"], table_id=tid
                ),
                "base_revision_id": base_rev,
                "rationale": "Commit ontology for core_project_state exclusion test.",
                "waive_quarantine": True,
            },
        ).status_code
        == 200
    )
    agy = write_fake_agy_bin(
        e2e_ws.root / "agy_excl",
        draft_ir=build_account_draft_ir_dict("f12-excl", att["source_id"], tid),
    )
    monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(agy))
    r = rest_client.post("/api/v1/projects/f12-excl/runs", json={"policy": "balanced"})
    assert r.status_code == 202
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        if (
            rest_client.get(f"/api/v1/projects/f12-excl/runs/{r.json()['run_id']}").json()[
                "status"
            ]
            == "COMPLETED"
        ):
            break
        time.sleep(0.1)
    assert (
        rest_client.post(
            "/api/v1/projects/f12-excl/storage/migrate",
            json={"target_id": "duckdb_local", "wave_id": "wave-1"},
        ).status_code
        == 200
    )
    zbytes = rest_client.get("/api/v1/projects/f12-excl/bundle?mode=core_project_state").content
    zpath = e2e_ws.workspace / "f12_excl.opendv.zip"
    zpath.write_bytes(zbytes)
    with zipfile.ZipFile(zpath, "r") as zf:
        assert not any(n.startswith(("sources/", "targets/")) for n in zf.namelist())


def test_f12_t2_export_full_demo_blocked_by_active_duckdb_write_lease_409(
    e2e_ws: E2EProjectWorkspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sig = e2e_ws.root / "f12_sig.txt"
    barrier = e2e_ws.root / "f12_bar.flag"
    with loopback_server(e2e_ws) as srv, srv.client() as client:
        init_r = client.post(
            "/api/v1/projects", json={"project_id": "f12-aux", "domain_namespace": "ibor"}
        )
        base_rev = init_r.json()["active_ontology_rev_id"]
        csv_path = create_csv_fixture(e2e_ws.workspace / "f12_aux" / "accounts.csv")
        att = client.post(
            "/api/v1/projects/f12-aux/sources",
            json={"kind": "csv", "uri_or_filename": str(csv_path)},
        ).json()
        tid = client.get("/api/v1/projects/f12-aux/evidence/tables/index").json()[0]["table_id"]
        client.post(
            "/api/v1/projects/f12-aux/ontology/commit",
            json={
                "yaml_text": build_account_ontology_yaml(
                    source_id=att["source_id"], table_id=tid
                ),
                "base_revision_id": base_rev,
                "rationale": "Commit ontology for export lock test.",
                "waive_quarantine": True,
            },
        )
        agy = write_fake_agy_bin(
            e2e_ws.root / "agy_f12_aux",
            draft_ir=build_account_draft_ir_dict("f12-aux", att["source_id"], tid),
            signal_started_file=sig,
            barrier_file=barrier,
        )
        monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(agy))
        assert (
            client.post(
                "/api/v1/projects", json={"project_id": "f12-tgt", "domain_namespace": "ibor"}
            ).status_code
            == 200
        )
        r_aux = client.post("/api/v1/projects/f12-aux/runs", json={"policy": "balanced"})
        rid = r_aux.json()["run_id"]
        deadline = time.monotonic() + 15.0
        while not sig.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        try:
            conn = sqlite3.connect(e2e_ws.runtime_sqlite())
            try:
                row = conn.execute(
                    "SELECT holder_pid, process_start_ts, host_id FROM leases "
                    "WHERE lease_key = 'active_job_lease:f12-aux'"
                ).fetchone()
                assert row is not None
                now_iso = datetime.now(tz=UTC).isoformat()
                future = (datetime.now(tz=UTC) + timedelta(minutes=10)).isoformat()
                conn.execute(
                    "INSERT INTO leases (lease_key, project_id, lease_kind, target_id, "
                    "holder_run_id, holder_pid, process_start_ts, host_id, lease_epoch, "
                    "heartbeat_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        "duckdb_write:f12-tgt:duckdb_local",
                        "f12-tgt",
                        "duckdb_write",
                        "duckdb_local",
                        "mig-hold",
                        int(row[0]),
                        int(row[1]),
                        str(row[2]),
                        0,
                        now_iso,
                        future,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
            exp = client.get("/api/v1/projects/f12-tgt/bundle?mode=full_demo")
            assert exp.status_code == 409 and exp.json()["error_code"] == ErrorCode.PROJECT_JOB_ACTIVE
        finally:
            barrier.write_text("go", encoding="utf-8")
            while (
                client.get(f"/api/v1/projects/f12-aux/runs/{rid}").json()["status"]
                not in ("COMPLETED", "FAILED")
            ):
                time.sleep(0.1)


def test_f12_t2_export_cli_rejects_missing_project_exit_3(
    e2e_ws: E2EProjectWorkspace,
    cli_fast: Callable[..., CliRunResult],
) -> None:
    res = cli_fast(
        ["project", "export", "--project", "nope", "--out", str(e2e_ws.workspace / "nope.zip")]
    )
    assert res.returncode == CliExitCode.NOT_FOUND and res.error_code == ErrorCode.RESOURCE_NOT_FOUND


# ---- Feature 13 Tier 2: Import conflicts, containment, rollback, readiness ----


def test_f13_t2_import_conflict_fail_returns_409_project_id_conflict(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    assert (
        rest_client.post(
            "/api/v1/projects/import", json={"bundle_path": str(GOLDEN_BUNDLE_V2), "conflict": "fail"}
        ).status_code
        == 200
    )
    dup = rest_client.post(
        "/api/v1/projects/import", json={"bundle_path": str(GOLDEN_BUNDLE_V2), "conflict": "fail"}
    )
    assert dup.status_code == 409 and dup.json()["error_code"] == ErrorCode.PROJECT_ID_CONFLICT


def test_f13_t2_import_outside_workspace_path_rejected_and_untrusted_override_403(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outside_dir = e2e_ws.root / "outside_bundles"
    outside_dir.mkdir()
    outside_zip = build_minimal_bundle_v2(outside_dir / "ext.opendv.zip", project_id="f13-ext")
    monkeypatch.setenv("OPENDV_WORKSPACE_ROOTS", str(e2e_ws.workspace))
    r_out = rest_client.post(
        "/api/v1/projects/import", json={"bundle_path": str(outside_zip), "conflict": "fail"}
    )
    assert r_out.status_code == 400 and r_out.json()["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT

    # Untrusted workspace .opendv/agents override raises 403 UNTRUSTED_WORKSPACE_OVERRIDE
    agents_dir = e2e_ws.opendv_home / "agents" / "ship-vault"
    agents_dir.mkdir(parents=True, exist_ok=True)
    (agents_dir / "SKILL.md").write_text(
        "---\nagent_id: ship-vault\n---\n# Untrusted override\n", encoding="utf-8"
    )
    r_packs = rest_client.get("/api/v1/agents")
    assert r_packs.status_code == 403
    assert r_packs.json()["error_code"] == ErrorCode.UNTRUSTED_WORKSPACE_OVERRIDE


def test_f13_t2_import_replace_rollback_preserves_existing_project_on_bad_bundle(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    assert (
        rest_client.post(
            "/api/v1/projects", json={"project_id": "f13-keep", "domain_namespace": "ibor"}
        ).status_code
        == 200
    )
    assert (
        rest_client.patch(
            "/api/v1/projects/f13-keep/settings", json={"max_turns": 77}
        ).status_code
        == 200
    )
    valid_zip = build_minimal_bundle_v2(
        e2e_ws.workspace / "f13_ok.opendv.zip", project_id="f13-keep", domain_namespace="wealth"
    )
    bad_zip = tamper_zip_bytes(
        valid_zip,
        e2e_ws.workspace / "f13_bad.opendv.zip",
        replace_entries={"project.json": b'{"project_id": "f13-keep", "broken": true}\n'},
    )
    rep = rest_client.post(
        "/api/v1/projects/import", json={"bundle_path": str(bad_zip), "conflict": "replace"}
    )
    assert rep.status_code == 422
    kept = rest_client.get("/api/v1/projects/f13-keep").json()
    assert kept["domain_namespace"] == "ibor"
    assert kept["settings_snapshot"]["max_turns"] == 77
    assert list((e2e_ws.opendv_home / "projects").glob(".backup-replace-*")) == []


def test_f13_t2_import_missing_binary_marks_metadata_only_binary_absent(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    src_summary = {
        "source_id": "src-missing-csv",
        "kind": "csv",
        "uri_or_filename": "missing.csv",
        "status": "READY_OFFLINE",
        "table_count": 0,
        "page_count": 0,
        "approved_scan_pages": [],
        "attached_at": "2026-11-28T00:00:00Z",
    }
    bpath = build_minimal_bundle_v2(
        e2e_ws.workspace / "f13_nobin.opendv.zip",
        project_id="f13-nobin",
        extra_json_entries={
            "sources.json": [src_summary],
            "source_digests.json": {
                "src-missing-csv": {"binary_sha256": "c" * 64, "approved_scan_pages": []}
            },
            "project.json": {
                "project_id": "f13-nobin",
                "domain_namespace": "ibor",
                "active_ontology_rev_id": None,
                "open_wave_id": "wave-1",
                "latest_sealed_wave_id": None,
                "active_vault_ir_rev_id": None,
                "settings_snapshot": {},
                "sources": [src_summary],
                "revision_keys": [],
            },
        },
    )
    imp = rest_client.post(
        "/api/v1/projects/import", json={"bundle_path": str(bpath), "conflict": "fail"}
    )
    assert imp.status_code == 200
    body = imp.json()
    assert "METADATA_ONLY_BINARY_ABSENT" in body["readiness_flags"]
    assert body["missing_source_ids"] == ["src-missing-csv"]


def test_f13_t2_import_manifest_project_id_mismatch_fails_422_hash_mismatch(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    bpath = build_minimal_bundle_v2(
        e2e_ws.workspace / "f13_pidmm.opendv.zip",
        project_id="f13-a",
        manifest_overrides={"project_id": "f13-b"},
    )
    imp = rest_client.post(
        "/api/v1/projects/import", json={"bundle_path": str(bpath), "conflict": "fail"}
    )
    assert imp.status_code == 422 and imp.json()["error_code"] == ErrorCode.BUNDLE_HASH_MISMATCH

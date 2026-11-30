"""Opaque-box Tier 2 boundary/error tests for Feature 4 (Project Delete Safety, Locks & Tombstones)."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import closing
from typing import Any

import pytest

from opendv.models.errors import CliExitCode, ErrorCode
from tests.e2e_project._e2e_harness import (
    CliRunResult,
    build_account_draft_ir_dict,
    build_account_ontology_yaml,
    create_csv_fixture,
    open_rest_client,
    write_fake_agy_bin,
)
from tests.e2e_project.conftest import E2EProjectWorkspace


def _init_rest(client: Any, pid: str, *, baseline_yaml: str | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"project_id": pid, "domain_namespace": "ibor"}
    if baseline_yaml is not None:
        body["baseline_content"] = baseline_yaml
        body["baseline_format"] = "yaml"
    r = client.post("/api/v1/projects", json=body)
    assert r.status_code == 200, r.text
    return r.json()


# ---- F4 Tier 2: Delete Safety, SQLITE_BUSY, Lease Block, Tombstones ----


def test_f4_t2_01_delete_missing_project_404(
    e2e_ws: E2EProjectWorkspace, cli_fast: Callable[..., CliRunResult]
) -> None:
    """Deleting a nonexistent project fails 404 RESOURCE_NOT_FOUND (CLI exit 3)."""
    cli_res = cli_fast(["project", "delete", "--project", "nope"])
    assert cli_res.returncode == CliExitCode.NOT_FOUND
    assert cli_res.error_code == ErrorCode.RESOURCE_NOT_FOUND
    with open_rest_client(e2e_ws) as c:
        r = c.delete("/api/v1/projects/nope")
        assert r.status_code == 404
        assert r.json()["error_code"] == ErrorCode.RESOURCE_NOT_FOUND


def test_f4_t2_02_delete_corrupt_without_allow_corrupt_fails(
    e2e_ws: E2EProjectWorkspace, cli_fast: Callable[..., CliRunResult]
) -> None:
    """delete without --allow-corrupt refuses to delete corrupt project.sqlite and preserves dir."""
    assert (
        cli_fast(["project", "init", "--project", "cor-keep", "--namespace", "ibor"]).returncode
        == CliExitCode.OK
    )
    e2e_ws.project_sqlite("cor-keep").write_bytes(b"corrupted-bytes-keep")
    res = cli_fast(["project", "delete", "--project", "cor-keep"])
    assert res.returncode == CliExitCode.EXECUTION_ERROR
    assert res.error_code == ErrorCode.INTERNAL_SERVER_ERROR
    assert e2e_ws.project_dir("cor-keep").exists()


def test_f4_t2_03_sqlite_busy_not_treated_as_corrupt_on_allow_corrupt(
    e2e_ws: E2EProjectWorkspace,
) -> None:
    """delete --allow-corrupt never treats SQLITE_BUSY lock contention as corrupt."""
    with open_rest_client(e2e_ws) as c:
        _init_rest(c, "busy-p")
    db_path = e2e_ws.project_sqlite("busy-p")
    locked_sig = e2e_ws.root / "locked.sig"
    release_sig = e2e_ws.root / "release.sig"
    holder = e2e_ws.root / "lock_holder.py"
    holder.write_text(
        "import sqlite3, sys, time\n"
        "from pathlib import Path\n"
        "conn = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
        "conn.execute('BEGIN EXCLUSIVE')\n"
        "Path(sys.argv[2]).write_text('1', encoding='utf-8')\n"
        "dl = time.monotonic() + 20.0\n"
        "while not Path(sys.argv[3]).exists() and time.monotonic() < dl:\n"
        "    time.sleep(0.05)\n"
        "conn.execute('ROLLBACK')\n"
        "conn.close()\n",
        encoding="utf-8",
    )
    proc = subprocess.Popen(
        [sys.executable, str(holder), str(db_path), str(locked_sig), str(release_sig)]
    )
    try:
        dl = time.monotonic() + 10.0
        while not locked_sig.exists() and time.monotonic() < dl:
            time.sleep(0.05)
        assert locked_sig.exists()
        with open_rest_client(e2e_ws) as c:
            r = c.delete("/api/v1/projects/busy-p", params={"allow_corrupt": "true"})
            assert r.status_code == 409, (
                f"Expected 409 busy rejection, got {r.status_code}: {r.text}"
            )
            body = r.json()
            assert body["error_code"] == ErrorCode.PROJECT_JOB_ACTIVE
            assert (body.get("context") or {}).get("reason") == "sqlite_busy"
        assert db_path.exists(), "Live busy DB must NOT be destroyed by allow_corrupt"
        assert e2e_ws.project_dir("busy-p").exists()
        assert not list((e2e_ws.opendv_home / "projects").glob(".trash-*"))
    finally:
        release_sig.write_text("go", encoding="utf-8")
        proc.wait(timeout=10.0)


def test_f4_t2_04_delete_blocked_while_active_job_lease_held(
    e2e_ws: E2EProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """delete (even with allow_corrupt=true) fails 409 PROJECT_JOB_ACTIVE while lease is held."""
    csv_path = create_csv_fixture(e2e_ws.workspace / "del_lease.csv")
    sig, barrier = e2e_ws.root / "dl_sig.txt", e2e_ws.root / "dl_bar.txt"
    agy = write_fake_agy_bin(
        e2e_ws.root / "agy_dl",
        draft_ir=build_account_draft_ir_dict("del-lock", "s1", "t1"),
        signal_started_file=sig,
        barrier_file=barrier,
    )
    monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(agy))
    with open_rest_client(e2e_ws) as c:
        _init_rest(c, "del-lock", baseline_yaml=build_account_ontology_yaml(version="1.0.0"))
        c.post(
            "/api/v1/projects/del-lock/sources",
            json={"kind": "csv", "uri_or_filename": str(csv_path)},
        )
        run_id = c.post("/api/v1/projects/del-lock/runs", json={"policy": "fast"}).json()["run_id"]
        dl = time.monotonic() + 15.0
        while not sig.exists() and time.monotonic() < dl:
            time.sleep(0.05)
        assert sig.exists()
        r = c.delete("/api/v1/projects/del-lock", params={"allow_corrupt": "true"})
        assert r.status_code == 409 and r.json()["error_code"] == ErrorCode.PROJECT_JOB_ACTIVE
        assert "lease_key" in (r.json().get("context") or {})
        barrier.write_text("go", encoding="utf-8")
        end_dl = time.monotonic() + 20.0
        while time.monotonic() < end_dl:
            if (
                c.get(f"/api/v1/projects/del-lock/runs/{run_id}").json()["status"]
                in ("COMPLETED", "FAILED")
            ):
                break
            time.sleep(0.05)


def test_f4_t2_05_tombstoned_project_blocks_mutations_and_lease_claims(
    e2e_ws: E2EProjectWorkspace,
) -> None:
    """Tombstoned project (deleting_at IS NOT NULL) rejects settings, source attach, and runs with 404."""
    csv_path = create_csv_fixture(e2e_ws.workspace / "tomb.csv")
    with open_rest_client(e2e_ws) as c:
        _init_rest(c, "tomb-blk")
    with closing(sqlite3.connect(e2e_ws.project_sqlite("tomb-blk"))) as conn:
        conn.execute("UPDATE projects SET deleting_at = '2026-01-01T00:00:00Z'")
        conn.commit()
    with open_rest_client(e2e_ws) as c:
        r_set = c.patch("/api/v1/projects/tomb-blk/settings", json={"max_turns": 5})
        assert r_set.status_code == 404 and r_set.json()["error_code"] == ErrorCode.RESOURCE_NOT_FOUND
        r_src = c.post(
            "/api/v1/projects/tomb-blk/sources",
            json={"kind": "csv", "uri_or_filename": str(csv_path)},
        )
        assert r_src.status_code == 404 and r_src.json()["error_code"] == ErrorCode.RESOURCE_NOT_FOUND
        r_run = c.post("/api/v1/projects/tomb-blk/runs", json={"policy": "fast"})
        assert r_run.status_code == 404 and r_run.json()["error_code"] == ErrorCode.RESOURCE_NOT_FOUND

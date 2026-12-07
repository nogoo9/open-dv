"""CLI in-process & remote HTTP parity tests for Stage 1 jobs, catalog, and OCR settings."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from opendv.api.server import create_app
from opendv.cli._client import CliClient
from opendv.cli._output import CliGlobalOptions
from opendv.cli.main import build_cli_app
from opendv.models.wire_dtos_discovery import ProjectInitReq
from opendv.service.app_service import OpenDVService
from tests.helpers import InMemoryKeyringBackend


def _seed_stage1_workspace(tmp_path: Path) -> OpenDVService:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    svc = OpenDVService(
        workspace_root=ws,
        state_dir=tmp_path / "state",
        keyring_backend=InMemoryKeyringBackend(),
    )
    svc.init_project(ProjectInitReq(project_id="proj-cli", domain_namespace="finance"))
    svc.upload_source(
        "proj-cli", filename="trades.csv", content=b"trade_id,px\n1,100\n", kind="csv"
    )
    svc.upload_source(
        "proj-cli", filename="notes.md", content=b"# Notes\nCustody ledger.\n", kind="markdown"
    )
    return svc


def test_cli_stage1_in_process_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify settings, project settings, source catalog, and source jobs in-process CLI."""
    svc = _seed_stage1_workspace(tmp_path)
    svc.close()

    monkeypatch.setenv("OPENDV_HOME", str(tmp_path / "ws"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "state"))
    runner = CliRunner()
    app = build_cli_app()

    # settings set --stage1-max-concurrency
    r_ws = runner.invoke(app, ["--json", "settings", "set", "--stage1-max-concurrency", "4"])
    assert r_ws.exit_code == 0, r_ws.stdout + r_ws.stderr
    assert json.loads(r_ws.stdout)["data"]["stage1_max_concurrency"] == 4

    # project settings set --auto-approve-ocr / --no-auto-approve-ocr
    r_on = runner.invoke(
        app,
        ["--json", "project", "settings", "set", "--project", "proj-cli", "--auto-approve-ocr"],
    )
    assert r_on.exit_code == 0, r_on.stdout + r_on.stderr
    assert json.loads(r_on.stdout)["data"]["settings_snapshot"]["auto_approve_ocr"] is True

    r_off = runner.invoke(
        app,
        [
            "--json",
            "project",
            "settings",
            "set",
            "--project",
            "proj-cli",
            "--no-auto-approve-ocr",
        ],
    )
    assert r_off.exit_code == 0, r_off.stdout + r_off.stderr
    assert json.loads(r_off.stdout)["data"]["settings_snapshot"]["auto_approve_ocr"] is False

    # source catalog + filters
    r_cat = runner.invoke(
        app,
        [
            "--json",
            "source",
            "catalog",
            "--project",
            "proj-cli",
            "--kind",
            "table",
            "--q",
            "trades",
            "--limit",
            "10",
            "--offset",
            "0",
        ],
    )
    assert r_cat.exit_code == 0, r_cat.stdout + r_cat.stderr
    cat_data = json.loads(r_cat.stdout)["data"]
    assert cat_data["counts"]["total_tables"] == 1
    assert cat_data["counts"]["total_docs"] == 1
    assert len(cat_data["items"]) == 1

    # source jobs list
    r_jobs = runner.invoke(app, ["--json", "source", "jobs", "list", "--project", "proj-cli"])
    assert r_jobs.exit_code == 0, r_jobs.stdout + r_jobs.stderr
    assert json.loads(r_jobs.stdout)["data"]["project_id"] == "proj-cli"


def test_cli_stage1_remote_http_parity(tmp_path: Path) -> None:
    """Verify CliClient remote HTTP parity for catalog, jobs list/cancel/dismiss/retry."""
    svc = _seed_stage1_workspace(tmp_path)
    app = create_app(svc, static_dir=tmp_path / "empty_static")
    with TestClient(app, base_url="http://127.0.0.1:8420") as tc:
        cli = CliClient(CliGlobalOptions(api_url="http://127.0.0.1:8420", json_mode=True))
        cli._http = lambda method, path, **kw: tc.request(  # type: ignore[assignment,method-assign]
            method, path, json=kw.get("json_body"), params=kw.get("params")
        )

        # Catalog parity
        remote_cat = cli.list_evidence_catalog("proj-cli", kind="all", limit=25)
        local_cat = svc.list_evidence_catalog("proj-cli", kind="all", limit=25)
        assert remote_cat == local_cat

        # Enqueue a blocking job to test cancel, and a failed OCR job to test retry + dismiss
        gate = threading.Event()
        j_blk = svc.stage1_queue.enqueue(
            "proj-cli",
            "upload_ingest",
            "queued.csv",
            lambda _c, _p: gate.wait(timeout=5.0),
        )
        snap = cli.get_stage1_jobs("proj-cli")
        assert any(j.job_id == j_blk.job_id for j in snap.jobs)

        cancelled = cli.delete_stage1_job("proj-cli", j_blk.job_id)
        assert cancelled["deleted"] is True
        gate.set()
        time.sleep(0.05)

        attempts = {"n": 0}

        def _retry_work(_c: threading.Event, _p: object) -> None:
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise RuntimeError("fail first")

        j_fail = svc.stage1_queue.enqueue(
            "proj-cli",
            "ocr_local",
            "retry.pdf",
            _retry_work,
            retry_factory=lambda: _retry_work,
        )
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            cur = svc.stage1_queue.get_job("proj-cli", j_fail.job_id)
            if cur is not None and cur.status == "FAILED":
                break
            time.sleep(0.02)

        retried = cli.retry_stage1_job("proj-cli", j_fail.job_id)
        assert retried.attempt == 2

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            cur = svc.stage1_queue.get_job("proj-cli", j_fail.job_id)
            if cur is not None and cur.status == "COMPLETED":
                break
            time.sleep(0.02)

        dismissed = cli.delete_stage1_job("proj-cli", j_fail.job_id)
        assert dismissed["deleted"] is True

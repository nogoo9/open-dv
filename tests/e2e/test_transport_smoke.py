"""Layer-4 Real Transport Smoke Tests (strictly 3 subprocess / loopback socket tests)."""

from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from opendv.api.server import create_app
from opendv.models import CliExitCode, ProjectInitReq, SourceAttachReq
from opendv.service import OpenDVService
from tests.e2e._golden_fixtures import GoldenEnv, build_account_ontology_yaml, create_csv_fixture
from tests.helpers.mock_harness import DeterministicMockHarness, MockTurnScript


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.mark.hardening
def test_smoke_serve_loopback_health_and_remote_host_exit_40(golden_env: GoldenEnv) -> None:
    """Smoke 1: `opendv serve --host 0.0.0.0` fails closed (exit 40); loopback serves `/api/v1/health`."""
    proc_fail = subprocess.run(
        [sys.executable, "-m", "opendv.cli", "serve", "--host", "0.0.0.0", "--port", str(_free_port())],
        cwd=str(golden_env.ws),
        env=golden_env.env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
        check=False,
    )
    assert proc_fail.returncode == int(CliExitCode.REMOTE_BIND_UNAUTHENTICATED)

    port = _free_port()
    proc_ok = subprocess.Popen(
        [sys.executable, "-m", "opendv.cli", "serve", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(golden_env.ws),
        env=golden_env.env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    try:
        deadline = time.monotonic() + 15.0
        healthy = False
        while time.monotonic() < deadline:
            try:
                resp = httpx.get(f"http://127.0.0.1:{port}/api/v1/health", timeout=0.5)
                if resp.status_code == 200 and resp.json().get("status") == "ok":
                    healthy = True
                    break
            except httpx.HTTPError:
                time.sleep(0.1)
        assert healthy, "Timed out waiting for `opendv serve` loopback health check"
    finally:
        proc_ok.terminate()
        try:
            proc_ok.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc_ok.kill()
            proc_ok.wait(timeout=5)


def test_smoke_loopback_http_sse_last_event_id_replay(golden_env: GoldenEnv) -> None:
    """Smoke 2: Real loopback `uvicorn` HTTP + W3C SSE streaming and `Last-Event-ID` gapless replay."""
    harness = DeterministicMockHarness(
        scripts_by_agent={
            "ontology-first-mate": [
                MockTurnScript(
                    structured_output={
                        "proposed_ops": [],
                        "clarification_questions": [],
                        "staged_candidate_ids": [],
                        "summary": "Loopback SSE turn complete.",
                    }
                )
            ]
        }
    )
    svc = OpenDVService(golden_env.ws, state_dir=golden_env.state_root / "opendv", harness=harness)
    svc.init_project(
        ProjectInitReq(
            project_id="smoke-sse",
            domain_namespace="ibor",
            baseline_content=build_account_ontology_yaml(),
            baseline_format="yaml",
        )
    )
    csv_p = create_csv_fixture(golden_env.ws / "smoke.csv")
    svc.attach_source("smoke-sse", SourceAttachReq(kind="csv", uri_or_filename=str(csv_p)))

    port = _free_port()
    app = create_app(service=svc, workspace_root=golden_env.ws)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            try:
                if httpx.get(f"{base_url}/api/v1/health", timeout=0.5).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.05)

        start_r = httpx.post(f"{base_url}/api/v1/projects/smoke-sse/ontology/construct", json={}, timeout=10.0)
        assert start_r.status_code == 202, start_r.text
        run_id = start_r.json()["run_id"]

        seen_ids: list[int] = []
        with httpx.stream("GET", f"{base_url}/api/v1/projects/smoke-sse/ontology/runs/{run_id}/events", timeout=15.0) as stream:
            assert stream.status_code == 200
            for line in stream.iter_lines():
                if line.startswith("id:"):
                    seen_ids.append(int(line.split(":", 1)[1].strip()))
        assert seen_ids and seen_ids == sorted(seen_ids)

        replay_ids: list[int] = []
        with httpx.stream(
            "GET",
            f"{base_url}/api/v1/projects/smoke-sse/ontology/runs/{run_id}/events",
            headers={"Last-Event-ID": str(seen_ids[0])},
            timeout=10.0,
        ) as replay:
            assert replay.status_code == 200
            for line in replay.iter_lines():
                if line.startswith("id:"):
                    replay_ids.append(int(line.split(":", 1)[1].strip()))
        assert all(eid > seen_ids[0] for eid in replay_ids)
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)
        svc.close()


def test_smoke_mcp_stdio_and_cli_subprocess_envelope(golden_env: GoldenEnv) -> None:
    """Smoke 3: Subprocess `opendv --json doctor` envelope + `opendv mcp serve` stdio JSON-RPC pipe."""
    doc_proc = subprocess.run(
        [sys.executable, "-m", "opendv.cli", "--json", "doctor"],
        cwd=str(golden_env.ws),
        env=golden_env.env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert doc_proc.returncode == 0, doc_proc.stderr
    envelope = json.loads(doc_proc.stdout)
    assert envelope["ok"] is True and "project_store" in envelope["data"]

    svc = OpenDVService(golden_env.ws, state_dir=golden_env.state_root / "opendv")
    svc.init_project(ProjectInitReq(project_id="smoke-mcp", domain_namespace="ibor"))
    svc.close()

    async def _stdio_roundtrip() -> dict[str, Any]:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "opendv.cli", "mcp", "serve", "--profile", "project", "--capability", "read_only", "--project", "smoke-mcp"],
            env=golden_env.env,
            cwd=str(golden_env.ws),
        )
        async with stdio_client(params) as (read_s, write_s), ClientSession(read_s, write_s) as sess:
            await sess.initialize()
            res = await sess.call_tool("project_get", {})
            assert not res.is_error
            return dict(json.loads(res.content[0].text))

    payload = asyncio.run(_stdio_roundtrip())
    assert payload["project_id"] == "smoke-mcp"

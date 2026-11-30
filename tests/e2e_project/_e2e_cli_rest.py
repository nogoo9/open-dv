"""Opaque-box CLI subprocess/fast runners, FastAPI TestClient, and loopback uvicorn helpers."""

from __future__ import annotations

import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import uvicorn
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from opendv.api import create_app
from opendv.cli.main import build_cli_app
from opendv.models.errors import CliEnvelope, ProblemDetails

if TYPE_CHECKING:
    from tests.e2e_project.conftest import E2EProjectWorkspace


@dataclass(frozen=True, slots=True)
class CliRunResult:
    """Captured stdout, stderr, OS exit code, and optional `CliEnvelope`."""

    returncode: int
    stdout: str
    stderr: str
    envelope: CliEnvelope | None

    @property
    def data(self) -> Any:
        """Return `envelope.data` when an envelope was parsed."""
        return self.envelope.data if self.envelope is not None else None

    @property
    def error_code(self) -> str | None:
        """Return `envelope.error_code` string when present."""
        if self.envelope is None or self.envelope.error_code is None:
            return None
        return str(self.envelope.error_code)

    @property
    def problem(self) -> ProblemDetails | None:
        """Return `envelope.problem` when present."""
        return self.envelope.problem if self.envelope is not None else None


def _parse_envelope(raw_stdout: str, expect_json: bool) -> CliEnvelope | None:
    if not expect_json:
        return None
    stripped = raw_stdout.strip()
    if not stripped:
        return None
    idx = stripped.find("{")
    if idx == -1:
        return None
    return CliEnvelope.model_validate_json(stripped[idx:])


def run_cli_subproc(
    ws: E2EProjectWorkspace,
    args: Sequence[str],
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    env_extra: Mapping[str, str] | None = None,
    expect_json: bool = True,
    api_url: str | None = None,
    stdin_text: str | None = None,
    timeout: float = 90.0,
) -> CliRunResult:
    """Execute `[sys.executable, '-m', 'opendv.cli', *args]` in an isolated subprocess."""
    cmd_args = list(args)
    if api_url is not None and "--api-url" not in cmd_args:
        cmd_args = ["--api-url", api_url, *cmd_args]
    if expect_json and "--json" not in cmd_args:
        cmd_args = ["--json", *cmd_args]

    child_env = (
        dict(env)
        if env is not None
        else ws.subprocess_env(extra=env_extra, include_api_url=api_url is not None)
    )
    if env is not None and env_extra:
        child_env.update(env_extra)

    proc = subprocess.run(
        [sys.executable, "-m", "opendv.cli", *cmd_args],
        cwd=str(cwd or ws.workspace),
        env=child_env,
        input=stdin_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
        check=False,
    )
    return CliRunResult(
        returncode=proc.returncode,
        stdout=proc.stdout,
        stderr=proc.stderr,
        envelope=_parse_envelope(proc.stdout, expect_json),
    )


def run_cli_fast(
    ws: E2EProjectWorkspace,
    args: Sequence[str],
    *,
    env_extra: Mapping[str, str] | None = None,
    expect_json: bool = True,
    api_url: str | None = None,
    stdin_text: str | None = None,
) -> CliRunResult:
    """Execute `build_cli_app()` via Typer `CliRunner` with isolated environment."""
    cmd_args = list(args)
    if api_url is not None and "--api-url" not in cmd_args:
        cmd_args = ["--api-url", api_url, *cmd_args]
    if expect_json and "--json" not in cmd_args:
        cmd_args = ["--json", *cmd_args]

    child_env = ws.subprocess_env(extra=env_extra, include_api_url=api_url is not None)
    runner = CliRunner()
    res = runner.invoke(build_cli_app(), cmd_args, env=child_env, input=stdin_text)
    stderr_txt = ""
    with suppress(ValueError, AttributeError):
        stderr_txt = res.stderr
    return CliRunResult(
        returncode=res.exit_code,
        stdout=res.stdout,
        stderr=stderr_txt,
        envelope=_parse_envelope(res.stdout, expect_json),
    )


@contextmanager
def open_rest_client(
    ws: E2EProjectWorkspace,
    *,
    allow_remote_unauthenticated: bool | None = None,
    bound_host: str | None = None,
) -> Iterator[TestClient]:
    """Yield a FastAPI `TestClient` whose lifespan shutdown cleanly closes SQLite handles."""
    app = create_app(
        workspace_root=ws.workspace,
        allow_remote_unauthenticated=allow_remote_unauthenticated,
        bound_host=bound_host,
    )
    with TestClient(app) as client:
        yield client


@dataclass(frozen=True, slots=True)
class LoopbackServer:
    """Running threaded uvicorn loopback server descriptor."""

    url: str
    host: str
    port: int

    def client(self, *, timeout: float = 30.0) -> httpx.Client:
        """Create an `httpx.Client` bound to this loopback server."""
        return httpx.Client(base_url=self.url, timeout=timeout)


def _find_free_port(host: str = "127.0.0.1") -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


@contextmanager
def loopback_server(
    ws: E2EProjectWorkspace,
    *,
    host: str = "127.0.0.1",
    allow_remote_unauthenticated: bool = False,
) -> Iterator[LoopbackServer]:
    """Run `create_app()` on a threaded loopback `uvicorn` server and shut down cleanly."""
    port = _find_free_port(host)
    app = create_app(
        workspace_root=ws.workspace,
        allow_remote_unauthenticated=allow_remote_unauthenticated,
        bound_host=host,
    )
    config = uvicorn.Config(app, host=host, port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    url = f"http://{host}:{port}"
    deadline = time.monotonic() + 15.0
    try:
        while time.monotonic() < deadline:
            if not thread.is_alive():
                raise RuntimeError("Loopback uvicorn server exited prematurely")
            try:
                resp = httpx.get(f"{url}/api/v1/health", timeout=0.5)
                if resp.status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.05)
        else:
            raise TimeoutError(f"Loopback server at {url} did not become healthy within 15s")
        yield LoopbackServer(url=url, host=host, port=port)
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)

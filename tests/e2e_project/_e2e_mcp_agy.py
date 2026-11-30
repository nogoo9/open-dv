"""Opaque-box stdio MCP session/raw-RPC helpers and cross-platform fake `agy` stub."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from opendv.models.errors import ProblemDetails

if TYPE_CHECKING:
    from tests.e2e_project.conftest import E2EProjectWorkspace


def _build_mcp_args(
    *,
    profile: str | None = "project",
    capability: str | None = "read_only",
    project: str | None = None,
    allow_roots: Sequence[Path | str] | None = None,
    allow_unredacted: bool | None = None,
    max_inline_bytes: int | None = None,
    spill_dir: Path | str | None = None,
    extra_args: Sequence[str] | None = None,
) -> list[str]:
    args = ["-m", "opendv.cli", "mcp", "serve", "--transport", "stdio"]
    if profile is not None:
        args.extend(["--profile", profile])
    if capability is not None:
        args.extend(["--capability", capability])
    if project is not None:
        args.extend(["--project", project])
    if allow_roots is not None:
        for root in allow_roots:
            args.extend(["--allow-root", str(root)])
    if allow_unredacted is True:
        args.append("--allow-unredacted")
    elif allow_unredacted is False:
        args.append("--no-allow-unredacted")
    if max_inline_bytes is not None:
        args.extend(["--max-inline-bytes", str(max_inline_bytes)])
    if spill_dir is not None:
        args.extend(["--spill-dir", str(spill_dir)])
    if extra_args:
        args.extend(extra_args)
    return args


@asynccontextmanager
async def open_mcp(
    ws: E2EProjectWorkspace,
    *,
    profile: str | None = "project",
    capability: str | None = "read_only",
    project: str | None = None,
    allow_roots: Sequence[Path | str] | None = None,
    allow_unredacted: bool | None = None,
    max_inline_bytes: int | None = None,
    spill_dir: Path | str | None = None,
    extra_args: Sequence[str] | None = None,
    env_extra: Mapping[str, str] | None = None,
) -> AsyncIterator[tuple[ClientSession, dict[str, Any]]]:
    """Launch `opendv mcp serve` over stdio and yield `(ClientSession, tools_by_name)`."""
    args = _build_mcp_args(
        profile=profile,
        capability=capability,
        project=project,
        allow_roots=allow_roots,
        allow_unredacted=allow_unredacted,
        max_inline_bytes=max_inline_bytes,
        spill_dir=spill_dir,
        extra_args=extra_args,
    )
    params = StdioServerParameters(
        command=sys.executable,
        args=args,
        env=ws.subprocess_env(extra=env_extra),
        cwd=str(ws.workspace),
    )
    async with (
        stdio_client(params) as (read_stream, write_stream),
        ClientSession(read_stream, write_stream) as session,
    ):
        await session.initialize()
        listed = await session.list_tools()
        yield session, {tool.name: tool for tool in listed.tools}


async def call_mcp_json(
    session: ClientSession,
    name: str,
    arguments: Mapping[str, Any] | None = None,
) -> tuple[bool, Any, ProblemDetails | None]:
    """Invoke an MCP tool and decode either its JSON result or `ProblemDetails` error."""
    res = await session.call_tool(name, dict(arguments) if arguments is not None else {})
    is_error = bool(getattr(res, "is_error", False))
    text = str(res.content[0].text) if res.content and hasattr(res.content[0], "text") else ""
    if is_error:
        idx = text.find("{")
        if idx != -1:
            raw = text[idx:]
            return True, json.loads(raw), ProblemDetails.model_validate_json(raw)
        if res.structured_content is not None:
            return True, dict(res.structured_content), ProblemDetails.model_validate(
                res.structured_content
            )
        return True, {"raw_error": text}, None
    if res.structured_content is not None:
        return False, res.structured_content.get("result", res.structured_content), None
    return False, (json.loads(text) if text else None), None


async def read_mcp_resource_json(session: ClientSession, uri: str) -> Any:
    """Read an `opendv://` MCP resource and parse its JSON content."""
    res = await session.read_resource(uri)  # type: ignore[arg-type]
    item = res.contents[0]
    text = str(getattr(item, "text", ""))
    return json.loads(text) if text else None


class RawMcpProcess:
    """Raw stdin/stdout JSON-RPC stdio client for oversized/malformed frame testing."""

    def __init__(self, proc: subprocess.Popen[bytes]) -> None:
        self.proc = proc
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._reader = threading.Thread(target=self._pump_stdout, daemon=True)
        self._reader.start()

    def _pump_stdout(self) -> None:
        assert self.proc.stdout is not None
        try:
            for raw in self.proc.stdout:
                self._lines.put(raw.decode("utf-8", errors="replace"))
        finally:
            self._lines.put(None)

    def send_raw(self, raw_line: bytes) -> None:
        """Write raw bytes (appending newline if missing) and flush stdin."""
        assert self.proc.stdin is not None
        payload = raw_line if raw_line.endswith(b"\n") else raw_line + b"\n"
        self.proc.stdin.write(payload)
        self.proc.stdin.flush()

    def send_rpc(self, obj: Mapping[str, Any]) -> dict[str, Any]:
        """Send a JSON-RPC request object and return the parsed JSON response line."""
        self.send_raw(json.dumps(obj, separators=(",", ":")).encode("utf-8"))
        return json.loads(self.recv_line())

    def recv_line(self, timeout: float = 15.0) -> str:
        """Read one JSON-RPC stdout line within `timeout` seconds."""
        line = self._lines.get(timeout=timeout)
        if line is None:
            raise EOFError("MCP server closed stdout unexpectedly")
        return line

    def initialize(self) -> dict[str, Any]:
        """Perform standard MCP `initialize` + `notifications/initialized` handshake."""
        resp = self.send_rpc(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "e2e-raw", "version": "1.0"},
                },
            }
        )
        self.send_raw(
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode("utf-8")
        )
        return resp


@contextmanager
def raw_mcp_proc(
    ws: E2EProjectWorkspace,
    *,
    profile: str | None = "project",
    capability: str | None = "read_only",
    project: str | None = None,
    allow_roots: Sequence[Path | str] | None = None,
    extra_args: Sequence[str] | None = None,
    env_extra: Mapping[str, str] | None = None,
) -> Iterator[RawMcpProcess]:
    """Spawn `opendv mcp serve` with raw JSON-RPC pipes and terminate cleanly on exit."""
    args = _build_mcp_args(
        profile=profile,
        capability=capability,
        project=project,
        allow_roots=allow_roots,
        extra_args=extra_args,
    )
    proc = subprocess.Popen(
        [sys.executable, *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(ws.workspace),
        env=ws.subprocess_env(extra=env_extra),
    )
    wrapper = RawMcpProcess(proc)
    try:
        yield wrapper
    finally:
        if proc.stdin is not None:
            with suppress(OSError):
                proc.stdin.close()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5.0)


_FAKE_AGY_PY = '''import json, os, sys, time
from pathlib import Path

args = sys.argv[1:]
schema = {}
prompt = ""
for i, a in enumerate(args):
    if a == "--json-schema" and i + 1 < len(args):
        raw = args[i + 1]
        schema = json.loads(Path(raw).read_text(encoding="utf-8")) if os.path.isfile(raw) else json.loads(raw)
    elif a.startswith("--print="):
        prompt = a[len("--print="):]
if not prompt and not sys.stdin.isatty():
    prompt = sys.stdin.read()

base = Path(__file__).resolve().parent
spec = json.loads((base / "fake_agy_spec.json").read_text(encoding="utf-8"))
state_file = base / "fake_agy_state.json"
st = json.loads(state_file.read_text(encoding="utf-8"))

sig = spec.get("signal_started_file")
if sig:
    Path(sig).parent.mkdir(parents=True, exist_ok=True)
    Path(sig).write_text(str(os.getpid()), encoding="utf-8")

barrier = spec.get("barrier_file")
if barrier:
    deadline = time.monotonic() + float(spec.get("barrier_timeout", 30.0))
    while not Path(barrier).exists() and time.monotonic() < deadline:
        time.sleep(0.05)

sleep_s = float(spec.get("sleep_seconds", 0.0))
if sleep_s > 0:
    time.sleep(sleep_s)

if spec.get("mode") == "fail":
    print(json.dumps({"event": "error", "error": {"message": "Simulated agy failure"}}))
    sys.exit(int(spec.get("fail_exit_code", 1)))

title = schema.get("title", "")
active_wave = int(spec.get("active_wave", 1))

if "SemanticCriticVerdict" in title or '"title": "SemanticCriticVerdict"' in prompt:
    payload = {
        "score": int(spec.get("semantic_score", 95)),
        "findings": [],
        "accepted_waiver_ids": list(spec.get("accepted_waiver_ids") or []),
    }
elif "HorizonCriticVerdict" in title or '"title": "HorizonCriticVerdict"' in prompt:
    call_idx = st.get("horizon_calls", 0)
    st["horizon_calls"] = call_idx + 1
    state_file.write_text(json.dumps(st), encoding="utf-8")
    if spec.get("horizon_hold") and call_idx == 0:
        payload = {
            "score": 76,
            "classification": "HUMAN_REVIEW_REQUIRED",
            "absorbed_natively": [],
            "bucket_a_ops": [],
            "bucket_b_questions": [{
                "question_id": "hq_1",
                "brk_code": "BRK-02",
                "title": "Confirm canonical BK longevity",
                "prompt": "Confirm whether current BK suffices for future waves.",
                "options": [{
                    "option_id": "keep_bk",
                    "label": "Confirm BK",
                    "description": "Proceed with current locked BK.",
                    "implications": "Low risk.",
                    "operator_hint": None,
                }],
                "impact_summary": "Protects future evolution.",
            }],
            "bucket_c_watchlist": [],
        }
    else:
        payload = {
            "score": 94,
            "classification": "REASONABLY_STABLE",
            "absorbed_natively": [],
            "bucket_a_ops": [],
            "bucket_b_questions": [],
            "bucket_c_watchlist": [],
        }
elif "Step4CoordinatorOutput" in title or "Step4CoordinatorOutput" in prompt:
    call_idx = st.get("step4_calls", 0)
    st["step4_calls"] = call_idx + 1
    state_file.write_text(json.dumps(st), encoding="utf-8")
    if spec.get("step4_hold") and call_idx == 0:
        payload = {
            "proposed_ops": [],
            "clarification_questions": [{
                "question_id": "q_step4",
                "concept_name": "Account",
                "title": "Confirm Account BK",
                "prompt": "Confirm account_id as canonical key?",
                "sample_rows": ["ACC1"],
                "impact_if_locked": "Binds Account key.",
                "recommended_answer": "account_id",
            }],
            "staged_candidate_ids": [],
            "summary": "Awaiting steward clarification.",
        }
    else:
        payload = {
            "proposed_ops": list(spec.get("step4_ops") or []),
            "clarification_questions": [],
            "staged_candidate_ids": [],
            "summary": "Step 4 discovery complete.",
        }
else:
    call_idx = st.get("ship_calls", 0)
    st["ship_calls"] = call_idx + 1
    state_file.write_text(json.dumps(st), encoding="utf-8")
    if active_wave >= 2 and spec.get("w2_draft_ir") is not None:
        payload = spec["w2_draft_ir"]
    elif spec.get("step6_hold") and call_idx == 0 and spec.get("hold_draft_ir") is not None:
        payload = spec["hold_draft_ir"]
    else:
        payload = spec.get("draft_ir") or {}

print(json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": json.dumps(payload)}}))
'''


def write_fake_agy_bin(
    dir_path: Path,
    *,
    mode: str = "default",
    draft_ir: dict[str, Any] | None = None,
    hold_draft_ir: dict[str, Any] | None = None,
    w2_draft_ir: dict[str, Any] | None = None,
    step4_ops: list[dict[str, Any]] | None = None,
    step4_hold: bool = False,
    step6_hold: bool = False,
    horizon_hold: bool = False,
    semantic_score: int = 95,
    accepted_waiver_ids: list[str] | None = None,
    sleep_seconds: float = 0.0,
    signal_started_file: Path | None = None,
    barrier_file: Path | None = None,
    fail_exit_code: int = 1,
) -> Path:
    """Create a cross-platform `OPENDV_AGY_CLI_BIN` stub (`.cmd` on Windows, `.sh` on POSIX)."""
    dir_path.mkdir(parents=True, exist_ok=True)
    if mode == "hold":
        step4_hold = True
        step6_hold = True
    elif mode == "horizon_hold":
        horizon_hold = True

    spec = {
        "mode": mode,
        "active_wave": 1,
        "draft_ir": draft_ir,
        "hold_draft_ir": hold_draft_ir,
        "w2_draft_ir": w2_draft_ir,
        "step4_ops": step4_ops or [],
        "step4_hold": step4_hold,
        "step6_hold": step6_hold,
        "horizon_hold": horizon_hold,
        "semantic_score": semantic_score,
        "accepted_waiver_ids": accepted_waiver_ids or [],
        "sleep_seconds": sleep_seconds,
        "signal_started_file": str(signal_started_file) if signal_started_file else None,
        "barrier_file": str(barrier_file) if barrier_file else None,
        "fail_exit_code": fail_exit_code,
    }
    (dir_path / "fake_agy_spec.json").write_text(json.dumps(spec), encoding="utf-8")
    (dir_path / "fake_agy_state.json").write_text(
        json.dumps({"step4_calls": 0, "ship_calls": 0, "horizon_calls": 0}),
        encoding="utf-8",
    )
    py_script = dir_path / "fake_agy_impl.py"
    py_script.write_text(_FAKE_AGY_PY, encoding="utf-8")

    if os.name == "nt":
        wrapper = dir_path / "fake_agy.cmd"
        wrapper.write_text(
            f'@echo off\r\n"{sys.executable}" "{py_script}" %*\r\n', encoding="utf-8"
        )
        return wrapper
    wrapper = dir_path / "fake_agy.sh"
    wrapper.write_text(
        f'#!/usr/bin/env sh\n"{sys.executable}" "{py_script}" "$@"\n', encoding="utf-8"
    )
    wrapper.chmod(0o755)
    return wrapper


def update_fake_agy_wave(dir_path: Path, active_wave: int) -> None:
    """Update `active_wave` in an existing `fake_agy_spec.json`."""
    spec_path = dir_path / "fake_agy_spec.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    spec["active_wave"] = active_wave
    spec_path.write_text(json.dumps(spec), encoding="utf-8")

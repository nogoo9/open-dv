"""Isolated child env, Windows shim unwrap, temp cwd, token counting, and process-tree reaper."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import json
import os
import shutil
import signal
import subprocess
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING, Any

from opendv._tiktoken import count_cl100k_tokens
from opendv.agents._cli_env import (
    BASE_OS_ENV_ALLOWLIST,
    build_isolated_child_env,
    is_auth_error,
    is_claude_bedrock_env,
)
from opendv.agents._cli_ndjson import (
    extract_json_from_stdout,
    is_non_result_stream_event,
    parse_ndjson_step_events,
    parse_ndjson_stream_line,
    redact_telemetry_text,
    strip_markdown_json_fences,
    validate_cli_structured_output,
)
from opendv.models.errors import ErrorCode, OpenDVError

if TYPE_CHECKING:
    from opendv.agents.ports import AgentTurnRequest

SubprocessExecFn = Callable[..., Awaitable[asyncio.subprocess.Process]]

_MAX_CLI_FLAG_CHARS = 7500


def build_stateless_turn_prompt(
    request: AgentTurnRequest,
    *,
    include_system: bool = True,
    inline_schema_json: str | None = None,
) -> str:
    """Build stateless turn prompt including STATELESS HOLD RESUME CONTEXT when present."""
    parts: list[str] = []
    if include_system and request.system_instructions.strip():
        parts.append(request.system_instructions.strip())
    if request.checkpoint is not None:
        cp = request.checkpoint
        resume_blob = json.dumps(
            {
                "checkpoint_phase": cp.phase,
                "checkpoint_status": cp.status,
                "resume_payload": cp.resume_payload,
            },
            separators=(",", ":"),
        )
        parts.append(f"STATELESS HOLD RESUME CONTEXT:\n{resume_blob}")
    if inline_schema_json:
        parts.append(
            "Return ONLY valid compact minified JSON (single JSON object, no markdown fences, "
            "no commentary, no pretty-print indentation) conforming to schema:\n"
            f"{inline_schema_json}"
        )
    parts.append(request.prompt.strip())
    return "\n\n".join(p for p in parts if p)


def unwrap_windows_npm_shim(
    bin_path: str,
    *,
    os_name: str | None = None,
    is_file_fn: Callable[[str], bool] | None = None,
) -> str:
    """Bypass Windows npm .cmd/.bat shims to invoke native claude.exe directly."""
    effective_os = os.name if os_name is None else os_name
    check_file = os.path.isfile if is_file_fn is None else is_file_fn
    if effective_os == "nt" and bin_path.lower().endswith((".cmd", ".bat")):
        exe = os.path.join(
            os.path.dirname(bin_path),
            "node_modules",
            "@anthropic-ai",
            "claude-code",
            "bin",
            "claude.exe",
        )
        if check_file(exe):
            return exe
    return bin_path


class IsolatedTempCwd:
    """Context manager providing an isolated empty temporary working directory."""

    def __init__(self, *, prefix: str = "opendv_agent_cwd_") -> None:
        self._prefix = prefix
        self._temp_dir: tempfile.TemporaryDirectory[str] | None = None
        self.path: Path | None = None

    def __enter__(self) -> Path:
        self._temp_dir = tempfile.TemporaryDirectory(prefix=self._prefix)
        self.path = Path(self._temp_dir.name)
        return self.path

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._temp_dir is not None:
            with contextlib.suppress(OSError):
                self._temp_dir.cleanup()
        self._temp_dir = None
        self.path = None


def _configure_win32_kernel32() -> Any | None:
    if os.name != "nt":
        return None
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return None
    kernel32: Any = windll.kernel32
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel32.CreateJobObjectW.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.SetInformationJobObject.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_uint32,
    ]
    kernel32.SetInformationJobObject.restype = ctypes.c_int
    kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel32.AssignProcessToJobObject.restype = ctypes.c_int
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int
    return kernel32


def attach_windows_job_object(pid: int) -> int | None:
    """Create a KILL_ON_JOB_CLOSE Win32 Job Object and attach pid (best-effort)."""
    kernel32 = _configure_win32_kernel32()
    if kernel32 is None:
        return None
    raw_job = kernel32.CreateJobObjectW(None, None)
    job_handle = int(raw_job) if raw_job else 0
    if not job_handle:
        return None

    class _BasicLimitInfo(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", ctypes.c_uint32),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", ctypes.c_uint32),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", ctypes.c_uint32),
            ("SchedulingClass", ctypes.c_uint32),
        ]

    class _IoCounters(ctypes.Structure):
        _fields_ = [(f"c{i}", ctypes.c_uint64) for i in range(6)]

    class _ExtendedLimitInfo(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimitInfo),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    info = _ExtendedLimitInfo()
    info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    ok_info = kernel32.SetInformationJobObject(
        ctypes.c_void_p(job_handle),
        9,
        ctypes.byref(info),
        ctypes.sizeof(info),
    )
    raw_proc = kernel32.OpenProcess(0x001F0FFF, False, pid)
    proc_handle = int(raw_proc) if raw_proc else 0
    if ok_info and proc_handle:
        assigned = bool(
            kernel32.AssignProcessToJobObject(
                ctypes.c_void_p(job_handle),
                ctypes.c_void_p(proc_handle),
            )
        )
        kernel32.CloseHandle(ctypes.c_void_p(proc_handle))
        if assigned:
            return job_handle
    if proc_handle:
        kernel32.CloseHandle(ctypes.c_void_p(proc_handle))
    kernel32.CloseHandle(ctypes.c_void_p(job_handle))
    return None


def _close_windows_job_object(job_handle: int | None) -> None:
    if job_handle is None:
        return
    kernel32 = _configure_win32_kernel32()
    if kernel32 is not None:
        with contextlib.suppress(OSError, ValueError):
            kernel32.CloseHandle(ctypes.c_void_p(job_handle))


async def reap_process_tree(
    proc: asyncio.subprocess.Process,
    *,
    job_handle: int | None = None,
) -> None:
    """Terminate a subprocess and its entire child process tree cleanly."""
    try:
        if proc.returncode is None:
            if os.name == "nt":
                taskkill_bin = shutil.which("taskkill")
                if taskkill_bin and proc.pid:
                    with contextlib.suppress(OSError, subprocess.SubprocessError):
                        await asyncio.to_thread(
                            subprocess.run,
                            [taskkill_bin, "/T", "/F", "/PID", str(proc.pid)],
                            capture_output=True,
                            timeout=5,
                            check=False,
                        )
                with contextlib.suppress(ProcessLookupError, OSError):
                    proc.kill()
            else:
                killpg = getattr(os, "killpg", None)
                sigkill = getattr(signal, "SIGKILL", signal.SIGTERM)
                if callable(killpg) and proc.pid:
                    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                        killpg(proc.pid, sigkill)
                with contextlib.suppress(ProcessLookupError, OSError):
                    proc.kill()
            with contextlib.suppress(OSError, ProcessLookupError, TimeoutError):
                await asyncio.wait_for(proc.wait(), timeout=5.0)
    finally:
        if job_handle is not None:
            _close_windows_job_object(job_handle)
            job_handle = None


def _build_subprocess_spawn_kwargs(
    env: Mapping[str, str],
    cwd: Path,
    *,
    stdin: int,
    limit: int | None = None,
) -> dict[str, Any]:
    cwd.mkdir(parents=True, exist_ok=True)
    spawn_kwargs: dict[str, Any] = {
        "stdin": stdin,
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
        "env": dict(env),
        "cwd": str(cwd),
    }
    if limit is not None:
        spawn_kwargs["limit"] = limit
    if os.name == "nt":
        spawn_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
    else:
        spawn_kwargs["start_new_session"] = True
    return spawn_kwargs


async def run_cli_subprocess_capture(
    argv: Sequence[str],
    *,
    env: Mapping[str, str],
    cwd: Path,
    timeout_seconds: float,
    subprocess_exec_fn: SubprocessExecFn | None = None,
) -> tuple[int, str, str]:
    """Spawn CLI in an isolated cwd, capture stdout/stderr, and reap tree on exit/timeout."""
    exec_fn: SubprocessExecFn = (
        asyncio.create_subprocess_exec if subprocess_exec_fn is None else subprocess_exec_fn
    )
    spawn_kwargs = _build_subprocess_spawn_kwargs(
        env,
        cwd,
        stdin=asyncio.subprocess.DEVNULL,
    )
    proc: asyncio.subprocess.Process | None = None
    job_handle: int | None = None
    try:
        async with asyncio.timeout(timeout_seconds):
            proc = await exec_fn(*argv, **spawn_kwargs)
            job_handle = attach_windows_job_object(proc.pid) if proc.pid else None
            stdout_bytes, stderr_bytes = await proc.communicate()
    finally:
        if proc is not None:
            await reap_process_tree(proc, job_handle=job_handle)
    returncode = int(proc.returncode) if proc.returncode is not None else -1
    return (
        returncode,
        stdout_bytes.decode("utf-8", errors="replace"),
        stderr_bytes.decode("utf-8", errors="replace"),
    )


async def stream_cli_subprocess_lines(
    cmd: list[str],
    *,
    input_text: str,
    env: dict[str, str],
    cwd: Path,
    timeout_seconds: float,
    state_out: dict[str, Any],
    cli_label: str,
) -> AsyncIterator[str]:
    """Spawn CLI in an isolated cwd with OS process-tree containment and yield stdout lines."""
    spawn_kwargs = _build_subprocess_spawn_kwargs(
        env,
        cwd,
        stdin=asyncio.subprocess.PIPE,
        limit=16 * 1024 * 1024,
    )

    proc = await asyncio.create_subprocess_exec(*cmd, **spawn_kwargs)
    job_handle = attach_windows_job_object(proc.pid) if proc.pid else None
    stdout_lines: list[str] = []
    stderr_bytes = b""
    returncode = -1
    try:
        try:
            async with asyncio.timeout(timeout_seconds):
                if proc.stdin is not None:
                    stdin_ok = False
                    try:
                        if input_text:
                            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                                proc.stdin.write(input_text.encode("utf-8"))
                                await proc.stdin.drain()
                        stdin_ok = True
                    finally:
                        with contextlib.suppress(
                            BrokenPipeError, ConnectionResetError, asyncio.InvalidStateError
                        ):
                            proc.stdin.close()
                    if stdin_ok:
                        wait_closed = getattr(proc.stdin, "wait_closed", None)
                        if callable(wait_closed):
                            wait_task = asyncio.ensure_future(wait_closed())
                            wait_task.add_done_callback(
                                lambda t: None if t.cancelled() else t.exception()
                            )
                            with contextlib.suppress(
                                BrokenPipeError,
                                ConnectionResetError,
                                OSError,
                                asyncio.InvalidStateError,
                            ):
                                await asyncio.wait({wait_task}, timeout=0.05)
                assert proc.stdout is not None
                while True:
                    raw_bytes = await proc.stdout.readline()
                    if not raw_bytes:
                        break
                    decoded = raw_bytes.decode("utf-8", errors="replace")
                    stdout_lines.append(decoded)
                    yield decoded.rstrip("\r\n")
                stderr_bytes = await proc.stderr.read() if proc.stderr is not None else b""
                returncode = await proc.wait()
        except TimeoutError as exc:
            raise OpenDVError(
                f"{cli_label} timed out after {timeout_seconds}s.",
                error_code=ErrorCode.AGENT_EXECUTION_FAILED,
            ) from exc
    finally:
        await reap_process_tree(proc, job_handle=job_handle)

    state_out["returncode"] = returncode
    state_out["stdout"] = "".join(stdout_lines)
    state_out["stderr"] = stderr_bytes.decode("utf-8", errors="replace")


def extract_tool_use_input(response: Any) -> Any:
    """Extract tool_use input payload from Anthropic SDK message/dict response."""
    content = (
        response.get("content")
        if isinstance(response, dict)
        else getattr(response, "content", None)
    )
    if not isinstance(content, list):
        return None
    fallback: Any = None
    for blk in content:
        b_type = blk.get("type") if isinstance(blk, dict) else getattr(blk, "type", None)
        b_name = blk.get("name") if isinstance(blk, dict) else getattr(blk, "name", None)
        b_input = blk.get("input") if isinstance(blk, dict) else getattr(blk, "input", None)
        if b_input is None:
            continue
        if b_name == "emit_structured_output":
            return b_input
        if b_type == "tool_use" and fallback is None:
            fallback = b_input
    return fallback


__all__ = [
    "BASE_OS_ENV_ALLOWLIST",
    "_MAX_CLI_FLAG_CHARS",
    "IsolatedTempCwd",
    "SubprocessExecFn",
    "attach_windows_job_object",
    "build_isolated_child_env",
    "build_stateless_turn_prompt",
    "count_cl100k_tokens",
    "extract_json_from_stdout",
    "extract_tool_use_input",
    "is_auth_error",
    "is_claude_bedrock_env",
    "is_non_result_stream_event",
    "parse_ndjson_step_events",
    "parse_ndjson_stream_line",
    "reap_process_tree",
    "redact_telemetry_text",
    "run_cli_subprocess_capture",
    "stream_cli_subprocess_lines",
    "strip_markdown_json_fences",
    "unwrap_windows_npm_shim",
    "validate_cli_structured_output",
]

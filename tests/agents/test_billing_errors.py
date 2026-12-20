"""Regression tests for non-retryable billing errors, TEXT_DELTA buffering, probes, and auto critic."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from opendv.agents import (
    AgentTurnRequest,
    SdkHarnessRunner,
    SubprocessHarnessRunner,
    is_auth_error,
    probe_claude_cli,
)
from opendv.agents._cli_env import CLAUDE_CLI_BILLING_HINT, is_billing_error
from opendv.models import ModelingPreferences, WorkspaceSettings
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.project import ProjectSettingsSnapshot
from opendv.service.secrets import KeyringSecretStore
from opendv.service.workflows._harness_factory import (
    resolve_harness,
    resolve_secondary_critic_harness,
)
from tests.helpers import InMemoryRunEventSink
from tests.helpers.secret_backends import InMemoryKeyringBackend


class _StatusError(RuntimeError):
    def __init__(self, message: str, *, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


class _FakeProcess:
    def __init__(self, *, returncode: int = 1, stdout: bytes = b"", stderr: bytes = b"") -> None:
        self.returncode = returncode
        self._stdout = stdout
        self._stderr = stderr
        self.pid = 0

    async def communicate(self) -> tuple[bytes, bytes]:
        return self._stdout, self._stderr

    def kill(self) -> None:
        pass

    async def wait(self) -> int:
        return self.returncode


def test_is_billing_error_markers_status_group_and_auth_distinctness() -> None:
    """Billing classifier matches 5 markers, HTTP 402, and groups without overlapping auth."""
    for marker in (
        "Credit balance is too low",
        "Insufficient credits remaining",
        "insufficient_quota",
        "billing_hard_limit_reached",
        "Quota exceeded for tenant",
    ):
        assert is_billing_error(marker) is True
        assert is_auth_error(marker, provider="claude-cli") is False

    assert is_billing_error(_StatusError("Payment required", status_code=402)) is True
    assert is_billing_error(BaseExceptionGroup("bg", [_StatusError("pay", status_code=402)])) is True
    assert is_billing_error(_StatusError("Too many requests", status_code=429)) is False
    assert is_billing_error("invalid x-api-key") is False
    assert is_billing_error("HTTP 402 mention without status") is False


@pytest.mark.asyncio
async def test_subprocess_billing_no_retry_and_hint(tmp_path: Path) -> None:
    """CLI billing errors never retry even with resource_exhausted; claude-cli includes hint."""
    fake_bin = tmp_path / "claude"
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    calls = 0
    sleeps: list[float] = []

    async def _sleep(delay: float) -> None:
        sleeps.append(delay)

    async def _stream_billing(
        _cmd: list[str],
        *,
        state_out: dict[str, Any],
        **_kw: Any,
    ) -> AsyncIterator[str]:
        nonlocal calls
        calls += 1
        state_out["returncode"] = 1
        state_out["stderr"] = "RESOURCE_EXHAUSTED: quota exceeded for sk-ant-secret1234567890"
        if False:
            yield ""

    for provider in ("claude-cli", "agy"):
        calls = 0
        sleeps.clear()
        runner = SubprocessHarnessRunner(
            provider,
            binary_path=str(fake_bin),
            env={"PATH": str(tmp_path)},
            stream_fn=_stream_billing,
            max_rate_limit_retries=3,
            sleep_fn=_sleep,
        )
        req = AgentTurnRequest(
            run_id=f"r-bill-{provider}",
            agent_id="ship-vault",
            step="step6",
            prompt="hi",
        )
        orig_timeout = req.budget.timeout_seconds
        with pytest.raises(OpenDVError) as exc_info:
            await runner.run_turn(req)
        assert req.budget.timeout_seconds == orig_timeout
        assert calls == 1
        assert sleeps == []
        assert exc_info.value.error_code == ErrorCode.AGENT_EXECUTION_FAILED
        assert exc_info.value.context == {"reason": "billing_exhausted"}
        assert "sk-ant-secret" not in exc_info.value.detail
        if provider == "claude-cli":
            assert CLAUDE_CLI_BILLING_HINT in exc_info.value.detail
        else:
            assert CLAUDE_CLI_BILLING_HINT not in exc_info.value.detail


@pytest.mark.asyncio
async def test_subprocess_text_delta_buffer_blocks_split_billing_and_flushes_ok(
    tmp_path: Path,
) -> None:
    """Split billing tokens never leak as TEXT_DELTA; short and >160-char valid streams emit."""
    fake_bin = tmp_path / "claude"
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")

    async def _split_billing(
        _cmd: list[str],
        *,
        state_out: dict[str, Any],
        **_kw: Any,
    ) -> AsyncIterator[str]:
        lines = [
            json.dumps({"type": "text_delta", "delta": "Credit "}),
            json.dumps({"type": "text_delta", "delta": "balance "}),
            json.dumps({"type": "text_delta", "delta": "is too low"}),
            json.dumps({"type": "result", "is_error": True}),
        ]
        state_out["returncode"] = 0
        state_out["stdout"] = "\n".join(lines)
        for ln in lines:
            yield ln

    sink_err = InMemoryRunEventSink()
    runner_err = SubprocessHarnessRunner(
        "claude-cli",
        binary_path=str(fake_bin),
        env={"PATH": str(tmp_path)},
        stream_fn=_split_billing,
    )
    with pytest.raises(OpenDVError) as exc_info:
        await runner_err.run_turn(
            AgentTurnRequest(run_id="r-split-bill", agent_id="ship-vault", step="step6", prompt="hi"),
            event_sink=sink_err,
        )
    assert exc_info.value.context == {"reason": "billing_exhausted"}
    assert [e for e in sink_err.events if e.event_type == "TEXT_DELTA"] == []

    # Short valid response flushes after payload check
    async def _short_ok(
        _cmd: list[str],
        *,
        state_out: dict[str, Any],
        **_kw: Any,
    ) -> AsyncIterator[str]:
        lines = [
            json.dumps({"type": "text_delta", "delta": '{"ok": true}'}),
            json.dumps({"type": "result", "is_error": False, "result": '{"ok": true}'}),
        ]
        state_out["returncode"] = 0
        state_out["stdout"] = "\n".join(lines)
        for ln in lines:
            yield ln

    sink_short = InMemoryRunEventSink()
    runner_short = SubprocessHarnessRunner(
        "claude-cli",
        binary_path=str(fake_bin),
        env={"PATH": str(tmp_path)},
        stream_fn=_short_ok,
    )
    res_short = await runner_short.run_turn(
        AgentTurnRequest(run_id="r-short-ok", agent_id="ship-vault", step="step6", prompt="hi"),
        event_sink=sink_short,
    )
    assert res_short.text_output == '{"ok": true}'
    assert [e.payload["delta_text"] for e in sink_short.events if e.event_type == "TEXT_DELTA"] == [
        '{"ok": true}'
    ]

    # Long valid response (>160 chars) flushes before end-of-stream
    mid_stream_counts: list[int] = []
    sink_long = InMemoryRunEventSink()

    async def _long_ok(
        _cmd: list[str],
        *,
        state_out: dict[str, Any],
        **_kw: Any,
    ) -> AsyncIterator[str]:
        chunk = "a" * 170
        yield json.dumps({"type": "text_delta", "delta": chunk})
        mid_stream_counts.append(
            sum(1 for e in sink_long.events if e.event_type == "TEXT_DELTA")
        )
        res_line = json.dumps({"type": "result", "is_error": False, "result": chunk})
        state_out["returncode"] = 0
        state_out["stdout"] = res_line
        yield res_line

    runner_long = SubprocessHarnessRunner(
        "claude-cli",
        binary_path=str(fake_bin),
        env={"PATH": str(tmp_path)},
        stream_fn=_long_ok,
    )
    await runner_long.run_turn(
        AgentTurnRequest(run_id="r-long-ok", agent_id="ship-vault", step="step6", prompt="hi"),
        event_sink=sink_long,
    )
    assert mid_stream_counts == [1]


@pytest.mark.asyncio
async def test_subprocess_long_text_delta_not_misclassified_as_billing_error(
    tmp_path: Path,
) -> None:
    """Long assistant prose (>240 chars) mentioning 'quota exceeded' is ignored on fallback."""
    fake_bin = tmp_path / "claude"
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    prose = ("Analysis of system limits: " + "x" * 220) + " quota exceeded happened last week."
    assert len(prose) > 240

    async def _is_error_long_prose(
        _cmd: list[str],
        *,
        state_out: dict[str, Any],
        **_kw: Any,
    ) -> AsyncIterator[str]:
        lines = [
            json.dumps({"type": "text_delta", "delta": prose}),
            json.dumps({"type": "result", "is_error": True}),
        ]
        state_out["returncode"] = 0
        state_out["stdout"] = "\n".join(lines)
        for ln in lines:
            yield ln

    runner_err = SubprocessHarnessRunner(
        "claude-cli",
        binary_path=str(fake_bin),
        env={"PATH": str(tmp_path)},
        stream_fn=_is_error_long_prose,
    )
    with pytest.raises(OpenDVError) as exc_payload:
        await runner_err.run_turn(
            AgentTurnRequest(run_id="r-long-err", agent_id="ship-vault", step="step6", prompt="hi")
        )
    assert (exc_payload.value.context or {}).get("reason") != "billing_exhausted"
    assert "CLI returned error payload." in exc_payload.value.detail
    assert "quota exceeded" not in exc_payload.value.detail

    async def _rc_long_prose(
        _cmd: list[str],
        *,
        state_out: dict[str, Any],
        **_kw: Any,
    ) -> AsyncIterator[str]:
        lines = [json.dumps({"type": "text_delta", "delta": prose})]
        state_out["returncode"] = 1
        state_out["stderr"] = "process crashed"
        state_out["stdout"] = "\n".join(lines)
        for ln in lines:
            yield ln

    runner_rc = SubprocessHarnessRunner(
        "claude-cli",
        binary_path=str(fake_bin),
        env={"PATH": str(tmp_path)},
        stream_fn=_rc_long_prose,
    )
    with pytest.raises(OpenDVError) as exc_rc:
        await runner_rc.run_turn(
            AgentTurnRequest(run_id="r-long-rc", agent_id="ship-vault", step="step6", prompt="hi")
        )
    assert (exc_rc.value.context or {}).get("reason") != "billing_exhausted"
    assert "process crashed" in exc_rc.value.detail
    assert "quota exceeded" not in exc_rc.value.detail

    async def _rc_long_prose_no_stderr(
        _cmd: list[str],
        *,
        state_out: dict[str, Any],
        **_kw: Any,
    ) -> AsyncIterator[str]:
        lines = [json.dumps({"type": "text_delta", "delta": prose})]
        state_out["returncode"] = 1
        state_out["stderr"] = ""
        state_out["stdout"] = "\n".join(lines)
        for ln in lines:
            yield ln

    runner_no_err = SubprocessHarnessRunner(
        "claude-cli",
        binary_path=str(fake_bin),
        env={"PATH": str(tmp_path)},
        stream_fn=_rc_long_prose_no_stderr,
    )
    with pytest.raises(OpenDVError) as exc_no_err:
        await runner_no_err.run_turn(
            AgentTurnRequest(run_id="r-long-nostderr", agent_id="ship-vault", step="step6", prompt="hi")
        )
    assert (exc_no_err.value.context or {}).get("reason") != "billing_exhausted"
    assert "exit 1" in exc_no_err.value.detail
    assert "quota exceeded" not in exc_no_err.value.detail


@pytest.mark.asyncio
async def test_sdk_runner_and_mcp_loop_billing_errors_do_not_retry() -> None:
    """Both bare SDK turn and Step-4 MCP loop abort immediately on 429+quota or HTTP 402."""
    sleeps: list[float] = []
    attempts = 0

    async def _sleep(delay: float) -> None:
        sleeps.append(delay)

    class _QuotaMessages:
        async def create(self, **_kw: Any) -> Any:
            nonlocal attempts
            attempts += 1
            raise _StatusError("HTTP 429 insufficient_quota", status_code=429)

    sdk_runner = SdkHarnessRunner(
        "claude",
        api_key="sk-ant-test-key",
        module_loader=lambda _m: object(),
        client_factory=lambda _p, _m, _k: SimpleNamespace(messages=_QuotaMessages()),
        max_rate_limit_retries=3,
        sleep_fn=_sleep,
    )
    with pytest.raises(OpenDVError) as exc_sdk:
        await sdk_runner.run_turn(
            AgentTurnRequest(run_id="r-sdk-bill", agent_id="ship-vault", step="step6", prompt="hi")
        )
    assert attempts == 1
    assert sleeps == []
    assert exc_sdk.value.error_code == ErrorCode.AGENT_EXECUTION_FAILED
    assert exc_sdk.value.context == {"reason": "billing_exhausted"}

    # Step-4 MCP broker loop path with HTTP 402
    mcp_attempts = 0
    mcp_sleeps: list[float] = []

    async def _mcp_sleep(delay: float) -> None:
        mcp_sleeps.append(delay)

    class _PayMessages:
        async def create(self, **_kw: Any) -> Any:
            nonlocal mcp_attempts
            mcp_attempts += 1
            raise _StatusError("Payment required", status_code=402)

    class _FakeSession:
        async def list_tools(self) -> Any:
            return SimpleNamespace(tools=[])

    @asynccontextmanager
    async def _fake_mcp(_url: str, _tok: str, _timeout: float) -> AsyncIterator[_FakeSession]:
        yield _FakeSession()

    mcp_runner = SdkHarnessRunner(
        "claude",
        api_key="sk-ant-test-key",
        module_loader=lambda _m: object(),
        client_factory=lambda _p, _m, _k: SimpleNamespace(messages=_PayMessages()),
        mcp_session_factory=_fake_mcp,
        max_rate_limit_retries=3,
        sleep_fn=_mcp_sleep,
    )
    with pytest.raises(OpenDVError) as exc_mcp:
        await mcp_runner.run_turn(
            AgentTurnRequest(
                run_id="r-mcp-bill",
                agent_id="ontology-coord",
                step="step4",
                role_kind="coord",
                broker_url="http://127.0.0.1:8421/mcp",
                role_token="tok-123",
                prompt="discover",
            )
        )
    assert mcp_attempts == 1
    assert mcp_sleeps == []
    assert exc_mcp.value.error_code == ErrorCode.AGENT_EXECUTION_FAILED
    assert exc_mcp.value.context == {"reason": "billing_exhausted"}


@pytest.mark.asyncio
async def test_probe_claude_cli_classifies_billing_as_transient_error() -> None:
    """HTTP 402, billing body on 401, Bedrock, and CLI status return transient_error."""
    res_402 = await probe_claude_cli(
        binary_path="claude",
        api_key="sk-ant-1234567890abcdef",
        parent_env={},
        transport=httpx.MockTransport(lambda _r: httpx.Response(402, text="Payment required")),
    )
    assert res_402.kind == "transient_error"
    assert "Billing exhausted" in (res_402.error_summary or "")
    assert CLAUDE_CLI_BILLING_HINT in (res_402.error_summary or "")

    res_401_bill = await probe_claude_cli(
        binary_path="claude",
        api_key="sk-ant-1234567890abcdef",
        parent_env={},
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(401, text="Your credit balance is too low")
        ),
    )
    assert res_401_bill.kind == "transient_error"
    assert "Billing exhausted" in (res_401_bill.error_summary or "")

    async def _exec_bedrock_bill(*_a: Any, **_kw: Any) -> Any:
        return _FakeProcess(returncode=1, stderr=b"Throttling: quota exceeded")

    res_bedrock = await probe_claude_cli(
        binary_path="claude",
        api_key=None,
        parent_env={"CLAUDE_CODE_USE_BEDROCK": "1", "AWS_REGION": "us-east-1"},
        subprocess_exec_fn=_exec_bedrock_bill,
    )
    assert res_bedrock.kind == "transient_error"
    assert "Billing exhausted" in (res_bedrock.error_summary or "")

    async def _exec_cli_bill(*_a: Any, **_kw: Any) -> Any:
        return _FakeProcess(returncode=1, stderr=b"Credit balance is too low")

    res_cli = await probe_claude_cli(
        binary_path="claude",
        api_key=None,
        parent_env={},
        subprocess_exec_fn=_exec_cli_bill,
    )
    assert res_cli.kind == "transient_error"
    assert "Billing exhausted" in (res_cli.error_summary or "")
    assert CLAUDE_CLI_BILLING_HINT in (res_cli.error_summary or "")


def test_secondary_critic_auto_does_not_treat_keyring_key_as_explicit(tmp_path: Path) -> None:
    """Auto critic skips unverified keyring ANTHROPIC_API_KEY; env/bedrock/verified still pass."""
    fake_claude = tmp_path / "claude"
    fake_claude.write_text("#!/bin/sh\n", encoding="utf-8")
    which = lambda name: str(fake_claude) if name.startswith("claude") else None  # noqa: E731
    no_sdk = lambda _name: None  # noqa: E731

    settings = ProjectSettingsSnapshot(
        harness_provider="agy",
        modeling_preferences=ModelingPreferences(cross_provider_critics="auto"),
    )

    backend = InMemoryKeyringBackend()
    store_keyring = KeyringSecretStore(
        state_dir=tmp_path / "s_kr",
        keyring_backend=backend,
        environ={},
    )
    store_keyring.set_secret("ANTHROPIC_API_KEY", "sk-ant-depleted-keyring")
    assert (
        resolve_secondary_critic_harness(
            settings,
            store_keyring,
            which_fn=which,
            find_spec_fn=no_sdk,
        )
        is None
    )

    # Direct resolve_harness still honors the keyring ANTHROPIC_API_KEY explicitly.
    primary_runner = resolve_harness(
        WorkspaceSettings(harness_provider="claude-cli"),
        store_keyring,
        which_fn=which,
        find_spec_fn=no_sdk,
    )
    assert isinstance(primary_runner, SubprocessHarnessRunner)
    assert primary_runner._api_key == "sk-ant-depleted-keyring"

    # VERIFIED readiness status permits keyring-backed claude-cli in auto mode.
    fake_readiness = SimpleNamespace(
        get_provider_statuses=lambda: {"claude-cli": "VERIFIED"},
        which_fn=which,
        find_spec_fn=no_sdk,
        should_record_to_disk=lambda **_kw: False,
    )
    assert (
        resolve_secondary_critic_harness(
            settings,
            store_keyring,
            readiness_service=fake_readiness,  # type: ignore[arg-type]
            which_fn=which,
            find_spec_fn=no_sdk,
        )
        is not None
    )

    # Explicit OS env ANTHROPIC_API_KEY or Bedrock env permits auto mode without VERIFIED.
    store_env = KeyringSecretStore(
        state_dir=tmp_path / "s_env",
        keyring_backend=InMemoryKeyringBackend(),
        environ={"ANTHROPIC_API_KEY": "sk-ant-explicit-env"},
    )
    assert (
        resolve_secondary_critic_harness(
            settings,
            store_env,
            which_fn=which,
            find_spec_fn=no_sdk,
        )
        is not None
    )

    store_bedrock = KeyringSecretStore(
        state_dir=tmp_path / "s_br",
        keyring_backend=InMemoryKeyringBackend(),
        environ={"CLAUDE_CODE_USE_BEDROCK": "1", "AWS_REGION": "us-east-1"},
    )
    assert (
        resolve_secondary_critic_harness(
            settings,
            store_bedrock,
            which_fn=which,
            find_spec_fn=no_sdk,
        )
        is not None
    )

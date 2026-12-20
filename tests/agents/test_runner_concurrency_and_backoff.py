"""Behavioral tests for runner-level concurrency semaphores and HTTP 429 backoff."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from opendv.agents import AgentTurnRequest, SdkHarnessRunner, SubprocessHarnessRunner
from opendv.agents._runner_concurrency import LoopBoundSemaphore
from opendv.models.errors import ErrorCode, OpenDVError


class _RateLimitError(RuntimeError):
    def __init__(self, message: str, *, status_code: int = 429, retry_after: str | None = None):
        super().__init__(message)
        self.status_code = status_code

        class _Resp:
            def __init__(self, sc: int, ra: str | None) -> None:
                self.status_code = sc
                self.headers = {"retry-after": ra} if ra is not None else {}

        self.response = _Resp(status_code, retry_after)


def _req(run_id: str, idx: int) -> AgentTurnRequest:
    return AgentTurnRequest(
        run_id=f"{run_id}-{idx}",
        agent_id="ship-vault",
        step="step6",
        prompt="Emit JSON",
        model_tier="STANDARD_WORKER",
    )


def test_sdk_runner_bounds_concurrency_to_12_and_backs_off_on_429() -> None:
    """SdkHarnessRunner caps peak active turns at <= 12 and retries 429 with bounded backoff."""

    async def _run() -> None:
        state = {"active": 0, "peak": 0}

        class _Messages:
            async def create(self, **_kwargs: Any) -> dict[str, Any]:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
                try:
                    await asyncio.sleep(0.02)
                    return {"text": '{"ok": true}', "usage": {"input_tokens": 5, "output_tokens": 5}}
                finally:
                    state["active"] -= 1

        class _Client:
            messages = _Messages()

        runner = SdkHarnessRunner(
            "claude",
            api_key="sk-test-secret-value-12345",
            module_loader=lambda _m: object(),
            client_factory=lambda _p, _m, _k: _Client(),
            max_concurrency=50,
        )
        assert runner.max_concurrency == 12
        with pytest.raises(ValueError, match=">= 1"):
            SdkHarnessRunner("claude", api_key="k", max_concurrency=0)

        results = await asyncio.gather(*(runner.run_turn(_req("sdk", i)) for i in range(24)))
        assert len(results) == 24
        assert state["peak"] <= 12
        assert state["peak"] >= 2

        # Adaptive backoff on HTTP 429 (honors Retry-After, then succeeds).
        attempts = {"n": 0}
        sleeps: list[float] = []

        async def _fake_sleep(delay: float) -> None:
            sleeps.append(delay)

        class _RetryMessages:
            async def create(self, **_kwargs: Any) -> dict[str, Any]:
                attempts["n"] += 1
                if attempts["n"] <= 2:
                    raise _RateLimitError("HTTP 429 too many requests", retry_after="0.25")
                return {"text": '{"ok": true}', "usage": {"input_tokens": 3, "output_tokens": 3}}

        class _RetryClient:
            messages = _RetryMessages()

        retry_runner = SdkHarnessRunner(
            "claude",
            api_key="sk-test-secret-value-99999",
            module_loader=lambda _m: object(),
            client_factory=lambda _p, _m, _k: _RetryClient(),
            max_rate_limit_retries=3,
            backoff_base_seconds=0.1,
            backoff_max_seconds=1.0,
            sleep_fn=_fake_sleep,
        )
        res = await retry_runner.run_turn(_req("sdk-rl", 1))
        assert res.text_output == '{"ok": true}'
        assert attempts["n"] == 3
        assert sleeps == [0.25, 0.25]

        # Exhausted 429 retries fail closed with redacted message (no API key leak).
        class _Always429Messages:
            async def create(self, **_kwargs: Any) -> dict[str, Any]:
                raise _RateLimitError("HTTP 429 rate limit with sk-ant-api03-SECRETTOKENVALUE")

        class _Always429Client:
            messages = _Always429Messages()

        fail_sleeps: list[float] = []

        async def _rec_sleep(delay: float) -> None:
            fail_sleeps.append(delay)

        fail_runner = SdkHarnessRunner(
            "claude",
            api_key="sk-ant-api03-SECRETTOKENVALUE",
            module_loader=lambda _m: object(),
            client_factory=lambda _p, _m, _k: _Always429Client(),
            max_rate_limit_retries=2,
            backoff_base_seconds=0.1,
            backoff_max_seconds=1.0,
            sleep_fn=_rec_sleep,
        )
        with pytest.raises(OpenDVError) as exc_info:
            await fail_runner.run_turn(_req("sdk-rl-fail", 1))
        assert exc_info.value.error_code == ErrorCode.AGENT_EXECUTION_FAILED
        assert len(fail_sleeps) == 2
        assert "SECRETTOKENVALUE" not in exc_info.value.message

    asyncio.run(_run())


def test_subprocess_runner_bounds_concurrency_to_3_and_backs_off_on_429(tmp_path: Path) -> None:
    """SubprocessHarnessRunner caps peak active subprocesses at <= 3 and retries 429 errors."""

    async def _run() -> None:
        fake_bin = tmp_path / "agy"
        fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        state = {"active": 0, "peak": 0}

        async def _stream_fn(
            _cmd: list[str],
            *,
            state_out: dict[str, Any],
            **_kwargs: Any,
        ) -> AsyncIterator[str]:
            state["active"] += 1
            state["peak"] = max(state["peak"], state["active"])
            try:
                await asyncio.sleep(0.02)
                state_out["returncode"] = 0
                payload = json.dumps({"response": '{"ok": true}', "usage": {"input_tokens": 4, "output_tokens": 4}})
                state_out["stdout"] = payload
                yield payload
            finally:
                state["active"] -= 1

        runner = SubprocessHarnessRunner(
            "agy",
            binary_path=str(fake_bin),
            env={"PATH": str(tmp_path)},
            stream_fn=_stream_fn,
            max_concurrency=10,
        )
        assert runner.max_concurrency == 3
        with pytest.raises(ValueError, match=">= 1"):
            SubprocessHarnessRunner("agy", binary_path=str(fake_bin), max_concurrency=0)

        results = await asyncio.gather(*(runner.run_turn(_req("sub", i)) for i in range(9)))
        assert len(results) == 9
        assert state["peak"] <= 3
        assert state["peak"] >= 2

        # Retry on HTTP 429 stderr, then succeed.
        calls = {"n": 0}
        sleeps: list[float] = []

        async def _fake_sleep(delay: float) -> None:
            sleeps.append(delay)

        async def _retry_stream(
            _cmd: list[str],
            *,
            state_out: dict[str, Any],
            **_kwargs: Any,
        ) -> AsyncIterator[str]:
            calls["n"] += 1
            if calls["n"] <= 2:
                state_out["returncode"] = 1
                state_out["stderr"] = "HTTP 429 Too Many Requests - rate_limit_exceeded"
                return
            state_out["returncode"] = 0
            payload = json.dumps({"response": '{"ok": true}', "usage": {"input_tokens": 4, "output_tokens": 4}})
            state_out["stdout"] = payload
            yield payload

        retry_runner = SubprocessHarnessRunner(
            "agy",
            binary_path=str(fake_bin),
            env={"PATH": str(tmp_path)},
            stream_fn=_retry_stream,
            max_rate_limit_retries=3,
            backoff_base_seconds=0.1,
            backoff_max_seconds=2.0,
            sleep_fn=_fake_sleep,
        )
        res = await retry_runner.run_turn(_req("sub-rl", 1))
        assert res.text_output == '{"ok": true}'
        assert calls["n"] == 3
        assert len(sleeps) == 2
        assert all(0.0 < d <= 2.0 for d in sleeps)

    asyncio.run(_run())


def test_gemini_429_retry_and_step4_broker_mcp_no_tool_replay() -> None:
    """Gemini honors Retry-After on 429; Step-4 broker retries 429 without replaying tools."""

    async def _run() -> None:
        g_attempts = {"n": 0}
        g_sleeps: list[float] = []

        async def _g_sleep(delay: float) -> None:
            g_sleeps.append(delay)

        class _GenResp:
            def __init__(self, text: str) -> None:
                self.text = text
                self.usage_metadata = None
                self.candidates = []

        class _AioModels:
            async def generate_content(self, **_kwargs: Any) -> _GenResp:
                g_attempts["n"] += 1
                if g_attempts["n"] == 1:
                    raise _RateLimitError("RESOURCE_EXHAUSTED 429", retry_after="0.35")
                return _GenResp('{"ok": true}')

        class _Aio:
            models = _AioModels()

        class _GeminiClient:
            aio = _Aio()

        g_runner = SdkHarnessRunner(
            "gemini",
            api_key="gm-test-key",
            module_loader=lambda _m: object(),
            client_factory=lambda _p, _m, _k: _GeminiClient(),
            max_rate_limit_retries=2,
            backoff_base_seconds=0.1,
            backoff_max_seconds=2.0,
            sleep_fn=_g_sleep,
        )
        g_res = await g_runner.run_turn(_req("gm-rl", 1))
        assert g_res.text_output == '{"ok": true}'
        assert g_attempts["n"] == 2
        assert g_sleeps == [0.35]

        # Step-4 broker MCP: turn 1 calls search_concepts once; turn 2 hits 429 and retries
        # strictly inside _invoke_model_once without re-init or replaying search_concepts.
        mcp_stats = {"inits": 0, "tool_calls": 0}
        llm_turn = {"n": 0}
        mcp_sleeps: list[float] = []

        async def _mcp_sleep(delay: float) -> None:
            mcp_sleeps.append(delay)

        fake_tool = type(
            "_FakeTool",
            (),
            {
                "name": "search_concepts",
                "description": "Search concepts",
                "inputSchema": {"type": "object", "properties": {}},
            },
        )()

        class _FakeListRes:
            tools = [fake_tool]

        fake_call_res = type(
            "_FakeCallRes",
            (),
            {
                "isError": False,
                "content": [type("_C", (), {"text": '{"hits": []}'})()],
            },
        )()

        class _FakeSession:
            async def list_tools(self) -> _FakeListRes:
                return _FakeListRes()

            async def call_tool(self, _name: str, _args: dict[str, Any]) -> Any:
                mcp_stats["tool_calls"] += 1
                return fake_call_res

        @asynccontextmanager
        async def _fake_mcp(_url: str, _tok: str, _timeout: float) -> AsyncIterator[_FakeSession]:
            mcp_stats["inits"] += 1
            yield _FakeSession()

        class _BrokerMessages:
            async def create(self, **_kwargs: Any) -> dict[str, Any]:
                llm_turn["n"] += 1
                if llm_turn["n"] == 1:
                    return {
                        "content": [
                            {"type": "tool_use", "id": "t1", "name": "search_concepts", "input": {}}
                        ],
                        "usage": {"input_tokens": 5, "output_tokens": 5},
                    }
                if llm_turn["n"] == 2:
                    raise _RateLimitError("HTTP 429 rate_limit_exceeded", retry_after="0.2")
                return {
                    "content": [{"type": "text", "text": '{"done": true}'}],
                    "usage": {"input_tokens": 5, "output_tokens": 5},
                }

        class _BrokerClient:
            messages = _BrokerMessages()

        broker_runner = SdkHarnessRunner(
            "claude",
            api_key="sk-test-broker",
            module_loader=lambda _m: object(),
            client_factory=lambda _p, _m, _k: _BrokerClient(),
            mcp_session_factory=_fake_mcp,
            max_rate_limit_retries=2,
            backoff_base_seconds=0.1,
            backoff_max_seconds=2.0,
            sleep_fn=_mcp_sleep,
        )
        b_req = AgentTurnRequest(
            run_id="broker-429",
            agent_id="ontology-coord",
            step="step4",
            role_kind="coord",
            broker_url="http://127.0.0.1:8421/mcp",
            role_token="tok-123",
            allowed_tools=["search_concepts"],
            prompt="Discover concepts",
            model_tier="STANDARD_WORKER",
        )
        b_res = await broker_runner.run_turn(b_req)
        assert b_res.text_output == '{"done": true}'
        assert mcp_stats == {"inits": 1, "tool_calls": 1}
        assert llm_turn["n"] == 3
        assert mcp_sleeps == [0.2]

    asyncio.run(_run())


def test_claude_cli_is_error_backoff_and_loop_bound_semaphore(tmp_path: Path) -> None:
    """claude-cli retries is_error=True 429 payloads honoring Retry-After; sem works across loops."""
    fake_bin = tmp_path / "claude"
    fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    calls = {"n": 0}
    sleeps: list[float] = []

    async def _sleep(delay: float) -> None:
        sleeps.append(delay)

    async def _stream_fn(
        _cmd: list[str],
        *,
        state_out: dict[str, Any],
        **_kwargs: Any,
    ) -> AsyncIterator[str]:
        calls["n"] += 1
        state_out["returncode"] = 0
        if calls["n"] <= 2:
            payload = json.dumps(
                {
                    "type": "result",
                    "is_error": True,
                    "error": "rate_limit_exceeded - retry-after: 0.4",
                }
            )
        else:
            payload = json.dumps(
                {
                    "type": "result",
                    "is_error": False,
                    "result": '{"ok": true}',
                    "usage": {"input_tokens": 2, "output_tokens": 2},
                }
            )
        state_out["stdout"] = payload
        yield payload

    runner = SubprocessHarnessRunner(
        "claude-cli",
        binary_path=str(fake_bin),
        env={"PATH": str(tmp_path)},
        stream_fn=_stream_fn,
        max_rate_limit_retries=3,
        backoff_base_seconds=0.1,
        backoff_max_seconds=2.0,
        sleep_fn=_sleep,
    )

    async def _invoke_cli() -> str:
        return (await runner.run_turn(_req("cli-err", 1))).text_output

    assert asyncio.run(_invoke_cli()) == '{"ok": true}'
    assert calls["n"] == 3
    assert sleeps == [0.4, 0.4]

    sem = LoopBoundSemaphore(2)

    async def _use_sem() -> int:
        async with sem.acquire():
            return sem.limit

    assert asyncio.run(_use_sem()) == 2
    assert asyncio.run(_use_sem()) == 2

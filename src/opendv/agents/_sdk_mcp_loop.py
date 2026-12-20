"""Multi-turn MCP StreamableHTTP loop for Claude and Gemini SDK runners (Layer 3)."""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any, cast

import httpx

from opendv.agents._cli_env import is_billing_error
from opendv.agents._runner_concurrency import (
    RunnerConcurrencyControl,
    is_rate_limit_error,
)
from opendv.agents._sdk_helpers import (
    SdkProvider,
    build_sdk_turn_result,
    emit_sdk_event,
    extract_claude_blocks,
    extract_gemini_calls_and_text,
    extract_mcp_tool_text,
    extract_sdk_text_and_usage,
    filter_mcp_tools,
    normalize_schema_for_gemini,
)
from opendv.agents.cli_subprocess_base import (
    build_stateless_turn_prompt,
    is_auth_error,
    redact_telemetry_text,
    validate_cli_structured_output,
)
from opendv.agents.ports import (
    AgentTurnRequest,
    AgentTurnResult,
    RunEventSink,
)
from opendv.models.errors import ErrorCode, OpenDVError

McpSessionFactory = Callable[[str, str, float], AbstractAsyncContextManager[Any]]


@asynccontextmanager
async def open_streamable_http_session(
    broker_url: str,
    role_token: str,
    timeout_seconds: float,
) -> AsyncIterator[Any]:
    """Open an authenticated MCP ClientSession over StreamableHTTP."""
    from mcp.client.session import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async with (
        httpx.AsyncClient(
            headers={"Authorization": f"Bearer {role_token}"},
            follow_redirects=False,
            timeout=timeout_seconds,
        ) as hc,
        streamable_http_client(broker_url, http_client=cast(Any, hc)) as (
            read_stream,
            write_stream,
        ),
        ClientSession(read_stream, write_stream) as session,
    ):
        await session.initialize()
        yield session


async def _call_broker_tool(
    session: Any,
    tool_name: str,
    args: dict[str, Any],
    *,
    request: AgentTurnRequest,
    event_sink: RunEventSink | None,
    seq_ref: list[int],
    tool_events: list[dict[str, Any]],
) -> tuple[str, bool, Any]:
    emit_sdk_event(
        event_sink,
        seq_ref,
        request,
        "TOOL_CALL",
        {
            "tool_name": tool_name,
            "args_redacted": redact_telemetry_text(json.dumps(args, separators=(",", ":"))),
        },
    )
    raw_res = await session.call_tool(tool_name, args)
    text, is_err, parsed = extract_mcp_tool_text(raw_res)
    summary_text = redact_telemetry_text(text)[:500]
    emit_sdk_event(
        event_sink,
        seq_ref,
        request,
        "TOOL_RESULT",
        {"tool_name": tool_name, "ok": not is_err, "summary": summary_text},
    )
    tool_events.append(
        {"tool_name": tool_name, "ok": not is_err, "args": args, "summary": summary_text}
    )
    return text, is_err, parsed


def _check_hold_result(
    *,
    provider: SdkProvider,
    model_id: str,
    request: AgentTurnRequest,
    user_prompt: str,
    tool_name: str,
    is_err: bool,
    parsed: Any,
    args: Mapping[str, Any],
    turns_used: int,
    in_tot: int,
    out_tot: int,
    tot_tok: int,
    tool_events: list[dict[str, Any]],
) -> AgentTurnResult | None:
    if tool_name != "ask_domain_clarification" or is_err or not isinstance(parsed, Mapping):
        return None
    if "hold_id" not in parsed and parsed.get("status") != "HOLD_CHECKPOINTED":
        return None
    hold_id = str(parsed.get("hold_id") or "hold")
    hold_out = (
        request.output_schema.model_validate(
            {
                "clarification_questions": list(args.get("questions") or []),
                "summary": f"Hold checkpointed ({hold_id}).",
            }
        )
        if request.output_schema is not None
        else None
    )
    hold_txt = (
        hold_out.model_dump_json()
        if hold_out is not None
        else json.dumps(parsed)
    )
    return build_sdk_turn_result(
        provider=provider,
        model_id=model_id,
        request=request,
        user_prompt=user_prompt,
        text_output=hold_txt,
        structured_output=hold_out,
        turns_used=turns_used,
        in_tot=in_tot,
        out_tot=out_tot,
        tot_tok=tot_tok,
        tool_events=tool_events,
    )


async def _call_sdk_raw(provider: SdkProvider, client: Any, payload: dict[str, Any]) -> Any:
    if provider == "claude":
        res = client.messages.create(**payload)
        return await res if inspect.isawaitable(res) else res
    aio_models = getattr(getattr(client, "aio", None), "models", None)
    aio_gen = getattr(aio_models, "generate_content", None)
    if callable(aio_gen):
        res = aio_gen(**payload)
        return await res if inspect.isawaitable(res) else res
    gen_fn = client.models.generate_content
    if inspect.iscoroutinefunction(gen_fn):
        return await gen_fn(**payload)
    res = await asyncio.to_thread(gen_fn, **payload)
    return await res if inspect.isawaitable(res) else res


async def _invoke_model_once(
    provider: SdkProvider,
    client: Any,
    payload: dict[str, Any],
    sdk_errors: tuple[type[BaseException], ...],
    run_id: str,
    *,
    concurrency: RunnerConcurrencyControl | None = None,
    catch_types: tuple[type[BaseException], ...] = (),
) -> Any:
    eff_errors = tuple(dict.fromkeys([*sdk_errors, *catch_types]))
    max_retries = concurrency.max_rate_limit_retries if concurrency is not None else 0
    for rl_attempt in range(max_retries + 1):
        try:
            if concurrency is not None:
                async with concurrency.acquire():
                    return await _call_sdk_raw(provider, client, payload)
            return await _call_sdk_raw(provider, client, payload)
        except eff_errors as exc:
            billing_err = is_billing_error(exc)
            if (
                concurrency is not None
                and rl_attempt < max_retries
                and not billing_err
                and not is_auth_error(exc, provider=provider)
                and is_rate_limit_error(exc)
            ):
                await concurrency.sleep(concurrency.backoff_delay(rl_attempt, exc))
                continue
            msg = redact_telemetry_text(str(exc))[:300]
            err_code = (
                ErrorCode.AGENT_NOT_CONFIGURED
                if not billing_err and is_auth_error(exc, provider=provider)
                else ErrorCode.AGENT_EXECUTION_FAILED
            )
            raise OpenDVError(
                f"SDK invocation failed for provider '{provider}': {msg}",
                error_code=err_code,
                run_id=run_id,
                context={"reason": "billing_exhausted"} if billing_err else None,
            ) from exc


def _assert_budget_available(turns_used: int, tot_tok: int, request: AgentTurnRequest) -> None:
    if turns_used >= request.budget.max_turns or tot_tok > request.budget.max_tokens:
        raise OpenDVError(
            "Step 4 SDK budget exhausted before terminal output.",
            error_code=ErrorCode.UNCERTIFIED_DRAFT,
            run_id=request.run_id,
        )


def _assert_allowed_tools(names: Sequence[str], allowed: set[str], run_id: str) -> None:
    for name in names:
        if name not in allowed:
            raise OpenDVError(
                f"Disallowed tool '{name}' requested.",
                error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
                run_id=run_id,
            )


async def _run_claude_loop(
    client: Any,
    session: Any,
    *,
    model_id: str,
    request: AgentTurnRequest,
    allowed_tools: list[dict[str, Any]],
    effective_allowed: set[str],
    sdk_errors: tuple[type[BaseException], ...],
    event_sink: RunEventSink | None,
    seq_ref: list[int],
    concurrency: RunnerConcurrencyControl | None = None,
    catch_types: tuple[type[BaseException], ...] = (),
) -> AgentTurnResult:
    claude_tools = [
        {"name": t["name"], "description": t["description"], "input_schema": t["input_schema"]}
        for t in allowed_tools
    ]
    if request.output_schema is not None:
        claude_tools.append(
            {
                "name": "emit_structured_output",
                "description": "Emit final structured JSON output matching the schema.",
                "input_schema": request.output_schema.model_json_schema(),
            }
        )
    user_prompt = build_stateless_turn_prompt(request, include_system=False)
    messages: list[dict[str, Any]] = [{"role": "user", "content": user_prompt}]
    turns_used = in_tot = out_tot = tot_tok = 0
    tool_events: list[dict[str, Any]] = []

    while True:
        _assert_budget_available(turns_used, tot_tok, request)
        turns_used += 1
        kwargs: dict[str, Any] = {
            "model": model_id,
            "max_tokens": min(8192, request.budget.max_tokens),
            "messages": messages,
            "tools": claude_tools,
        }
        if claude_tools:
            kwargs["tool_choice"] = {"type": "auto"}
        if request.system_instructions.strip():
            kwargs["system"] = request.system_instructions.strip()

        resp = await _invoke_model_once(
            "claude",
            client,
            kwargs,
            sdk_errors,
            request.run_id,
            concurrency=concurrency,
            catch_types=catch_types,
        )
        t_text, tin, tout, ttot, _ = extract_sdk_text_and_usage(resp)
        in_tot, out_tot = in_tot + tin, out_tot + tout
        tot_tok += ttot if ttot > 0 else (tin + tout)

        blocks = extract_claude_blocks(resp)
        messages.append({"role": "assistant", "content": blocks})
        emit_blocks = [
            b
            for b in blocks
            if b.get("type") == "tool_use" and b.get("name") == "emit_structured_output"
        ]
        tool_blocks = [
            b
            for b in blocks
            if b.get("type") == "tool_use" and b.get("name") != "emit_structured_output"
        ]
        _assert_allowed_tools(
            [str(b["name"]) for b in tool_blocks], effective_allowed, request.run_id
        )

        if not tool_blocks:
            raw_struct = emit_blocks[-1].get("input") if emit_blocks else None
            validated = validate_cli_structured_output(
                request.output_schema,
                raw_structured=raw_struct,
                raw_response_text=t_text,
                cli_label="claude SDK",
            )
            dumped = (
                validated.model_dump_json()
                if validated is not None
                else ""
            )
            return build_sdk_turn_result(
                provider="claude",
                model_id=model_id,
                request=request,
                user_prompt=user_prompt,
                text_output=t_text or dumped,
                structured_output=validated,
                turns_used=turns_used,
                in_tot=in_tot,
                out_tot=out_tot,
                tot_tok=tot_tok,
                tool_events=tool_events,
            )

        ordered = [b for b in tool_blocks if b["name"] != "ask_domain_clarification"] + [
            b for b in tool_blocks if b["name"] == "ask_domain_clarification"
        ]
        result_blocks: list[dict[str, Any]] = []
        for b in ordered:
            args = dict(b.get("input") or {})
            res_text, is_err, parsed = await _call_broker_tool(
                session,
                b["name"],
                args,
                request=request,
                event_sink=event_sink,
                seq_ref=seq_ref,
                tool_events=tool_events,
            )
            hold_res = _check_hold_result(
                provider="claude",
                model_id=model_id,
                request=request,
                user_prompt=user_prompt,
                tool_name=b["name"],
                is_err=is_err,
                parsed=parsed,
                args=args,
                turns_used=turns_used,
                in_tot=in_tot,
                out_tot=out_tot,
                tot_tok=tot_tok,
                tool_events=tool_events,
            )
            if hold_res is not None:
                return hold_res
            blk_res: dict[str, Any] = {
                "type": "tool_result",
                "tool_use_id": b["id"],
                "content": res_text,
            }
            if is_err:
                blk_res["is_error"] = True
            result_blocks.append(blk_res)

        for eb in emit_blocks:
            result_blocks.append(
                {
                    "type": "tool_result",
                    "tool_use_id": eb["id"],
                    "content": "Deferred until broker tool calls finish.",
                }
            )
        messages.append({"role": "user", "content": result_blocks})


async def _run_gemini_loop(
    client: Any,
    session: Any,
    *,
    model_id: str,
    request: AgentTurnRequest,
    allowed_tools: list[dict[str, Any]],
    effective_allowed: set[str],
    sdk_errors: tuple[type[BaseException], ...],
    event_sink: RunEventSink | None,
    seq_ref: list[int],
    concurrency: RunnerConcurrencyControl | None = None,
    catch_types: tuple[type[BaseException], ...] = (),
) -> AgentTurnResult:
    decls = [
        {
            "name": t["name"],
            "description": t["description"],
            "parameters": normalize_schema_for_gemini(t["input_schema"]),
        }
        for t in allowed_tools
    ]
    schema_hint = ""
    if request.output_schema is not None:
        raw_s = json.dumps(request.output_schema.model_json_schema(), separators=(",", ":"))
        schema_hint = f"\n\nReturn ONLY JSON matching schema:\n{raw_s}"
    sys_inst = f"{request.system_instructions.strip()}{schema_hint}".strip()
    user_prompt = build_stateless_turn_prompt(request, include_system=False)
    contents: list[Any] = [user_prompt]
    turns_used = in_tot = out_tot = tot_tok = 0
    tool_events: list[dict[str, Any]] = []

    while True:
        _assert_budget_available(turns_used, tot_tok, request)
        turns_used += 1
        cfg: dict[str, Any] = {"tools": [{"function_declarations": decls}]} if decls else {}
        if sys_inst:
            cfg["system_instruction"] = sys_inst

        resp = await _invoke_model_once(
            "gemini",
            client,
            {"model": model_id, "contents": contents, "config": cfg},
            sdk_errors,
            request.run_id,
            concurrency=concurrency,
            catch_types=catch_types,
        )
        _, tin, tout, ttot, _ = extract_sdk_text_and_usage(resp)
        in_tot, out_tot = in_tot + tin, out_tot + tout
        tot_tok += ttot if ttot > 0 else (tin + tout)
        calls, t_text, model_content = extract_gemini_calls_and_text(resp)
        _assert_allowed_tools([name for name, _ in calls], effective_allowed, request.run_id)

        if not calls:
            validated: Any = None
            try:
                validated = validate_cli_structured_output(
                    request.output_schema,
                    raw_structured=None,
                    raw_response_text=t_text,
                    cli_label="gemini SDK",
                )
            except OpenDVError:
                over_budget = (
                    request.output_schema is None
                    or turns_used >= request.budget.max_turns
                    or tot_tok > request.budget.max_tokens
                )
                if over_budget:
                    raise
                assert request.output_schema is not None
                turns_used += 1
                ext_cfg: dict[str, Any] = {
                    "response_mime_type": "application/json",
                    "response_schema": normalize_schema_for_gemini(
                        request.output_schema.model_json_schema()
                    ),
                }
                if sys_inst:
                    ext_cfg["system_instruction"] = sys_inst
                ext_payload = {
                    "model": model_id,
                    "contents": [*contents, t_text, "Emit the final JSON object only."],
                    "config": ext_cfg,
                }
                ext_resp = await _invoke_model_once(
                    "gemini",
                    client,
                    ext_payload,
                    sdk_errors,
                    request.run_id,
                    concurrency=concurrency,
                    catch_types=catch_types,
                )
                t_text, tin2, tout2, ttot2, _ = extract_sdk_text_and_usage(ext_resp)
                in_tot, out_tot = in_tot + tin2, out_tot + tout2
                tot_tok += ttot2 if ttot2 > 0 else (tin2 + tout2)
                validated = validate_cli_structured_output(
                    request.output_schema,
                    raw_structured=None,
                    raw_response_text=t_text,
                    cli_label="gemini SDK",
                )
            return build_sdk_turn_result(
                provider="gemini",
                model_id=model_id,
                request=request,
                user_prompt=user_prompt,
                text_output=t_text,
                structured_output=validated,
                turns_used=turns_used,
                in_tot=in_tot,
                out_tot=out_tot,
                tot_tok=tot_tok,
                tool_events=tool_events,
            )

        ordered = [c for c in calls if c[0] != "ask_domain_clarification"] + [
            c for c in calls if c[0] == "ask_domain_clarification"
        ]
        contents.append(
            model_content
            if model_content is not None
            else {
                "role": "model",
                "parts": [{"function_call": {"name": n, "args": a}} for n, a in calls],
            }
        )
        fr_parts: list[dict[str, Any]] = []
        for name, args in ordered:
            res_text, is_err, parsed = await _call_broker_tool(
                session,
                name,
                args,
                request=request,
                event_sink=event_sink,
                seq_ref=seq_ref,
                tool_events=tool_events,
            )
            hold_res = _check_hold_result(
                provider="gemini",
                model_id=model_id,
                request=request,
                user_prompt=user_prompt,
                tool_name=name,
                is_err=is_err,
                parsed=parsed,
                args=args,
                turns_used=turns_used,
                in_tot=in_tot,
                out_tot=out_tot,
                tot_tok=tot_tok,
                tool_events=tool_events,
            )
            if hold_res is not None:
                return hold_res
            fr_parts.append(
                {
                    "function_response": {
                        "name": name,
                        "response": {"error": res_text} if is_err else {"output": res_text},
                    }
                }
            )
        contents.append({"role": "user", "parts": fr_parts})


async def run_sdk_mcp_loop(
    *,
    provider: SdkProvider,
    client: Any,
    model_id: str,
    request: AgentTurnRequest,
    effective_allowed: set[str],
    event_sink: RunEventSink | None,
    seq_ref: list[int],
    mcp_session_factory: McpSessionFactory | None,
    sdk_errors: tuple[type[BaseException], ...],
    concurrency: RunnerConcurrencyControl | None = None,
    catch_types: tuple[type[BaseException], ...] = (),
) -> AgentTurnResult:
    """Execute bounded multi-turn Step 4 SDK MCP loop over StreamableHTTP."""
    assert request.broker_url is not None and request.role_token is not None
    factory = mcp_session_factory or open_streamable_http_session
    timeout_s = float(request.budget.timeout_seconds)
    async with (
        asyncio.timeout(timeout_s),
        factory(request.broker_url, request.role_token, timeout_s) as session,
    ):
        listed = await session.list_tools()
        allowed_tools = filter_mcp_tools(listed, effective_allowed)
        runner_fn = _run_claude_loop if provider == "claude" else _run_gemini_loop
        return await runner_fn(
            client,
            session,
            model_id=model_id,
            request=request,
            allowed_tools=allowed_tools,
            effective_allowed=effective_allowed,
            sdk_errors=sdk_errors,
            event_sink=event_sink,
            seq_ref=seq_ref,
            concurrency=concurrency,
            catch_types=catch_types,
        )


__all__ = [
    "McpSessionFactory",
    "open_streamable_http_session",
    "run_sdk_mcp_loop",
]

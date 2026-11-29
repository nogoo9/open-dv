"""Shared SDK exception, event, usage, and Gemini schema normalization helpers (Layer 3)."""

from __future__ import annotations

import contextlib
import importlib
import inspect
import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Literal

import httpx

from opendv.agents.cli_subprocess_base import count_cl100k_tokens
from opendv.agents.cli_subprocess_base import extract_tool_use_input as _extract_tool_use_input
from opendv.agents.ports import (
    AgentTurnRequest,
    AgentTurnResult,
    RunEventSink,
)
from opendv.models.errors import OpenDVError
from opendv.models.events import RunStreamEvent

SdkProvider = Literal["claude", "gemini"]

OPTIONAL_HTTP_ERROR_SPECS: tuple[tuple[str, str], ...] = (
    ("aiohttp", "ClientError"),
    ("httpx2", "HTTPError"),
)
_OPTIONAL_CLOSE_ERROR_SPECS: tuple[tuple[str, str], ...] = (
    *OPTIONAL_HTTP_ERROR_SPECS,
    ("anyio", "ClosedResourceError"),
)
_GEMINI_STRIP_KEYS = frozenset(
    {"$schema", "$defs", "definitions", "additionalProperties", "title", "default", "const"}
)
_GEMINI_SCALARS = frozenset({"string", "integer", "number", "boolean"})
_MAX_GEMINI_REF_DEPTH = 4


def resolve_optional_exception_types(
    specs: Sequence[tuple[str, str]],
) -> tuple[type[BaseException], ...]:
    """Resolve optional exception classes from third-party modules when installed."""
    resolved: list[type[BaseException]] = []
    for mod_name, attr_name in specs:
        with contextlib.suppress(ImportError, AttributeError):
            mod = importlib.import_module(mod_name)
            cls_obj = getattr(mod, attr_name, None)
            if isinstance(cls_obj, type) and issubclass(cls_obj, BaseException):
                resolved.append(cls_obj)
    return tuple(dict.fromkeys(resolved))


def collect_sdk_error_types(sdk_mod: Any) -> tuple[type[BaseException], ...]:
    """Collect typed SDK error classes from an imported anthropic or google.genai module."""
    if sdk_mod is None:
        return ()
    found: list[type[BaseException]] = []
    for cls_name in ("APIError", "AuthenticationError", "RateLimitError", "GenAIError"):
        cls_obj = getattr(sdk_mod, cls_name, None)
        if isinstance(cls_obj, type) and issubclass(cls_obj, BaseException):
            found.append(cls_obj)
    errors_sub = getattr(sdk_mod, "errors", None)
    if errors_sub is not None:
        for cls_name in ("APIError", "ClientError", "ServerError"):
            cls_obj = getattr(errors_sub, cls_name, None)
            if isinstance(cls_obj, type) and issubclass(cls_obj, BaseException):
                found.append(cls_obj)
    return tuple(dict.fromkeys(found))


async def close_sdk_client(client: Any, *, used_aio: bool = False) -> None:
    """Best-effort close of sync/async SDK clients suppressing transport teardown errors."""
    suppress_types: tuple[type[BaseException], ...] = (
        OSError,
        RuntimeError,
        ValueError,
        TypeError,
        httpx.HTTPError,
        httpx.InvalidURL,
        *resolve_optional_exception_types(_OPTIONAL_CLOSE_ERROR_SPECS),
    )
    if used_aio:
        aio_obj = getattr(client, "aio", None)
        aclose_fn = getattr(aio_obj, "aclose", None)
        if callable(aclose_fn):
            with contextlib.suppress(*suppress_types):
                res = aclose_fn()
                if inspect.isawaitable(res):
                    await res
    close_fn = getattr(client, "close", None)
    if callable(close_fn):
        with contextlib.suppress(*suppress_types):
            res = close_fn()
            if inspect.isawaitable(res):
                await res


def extract_sdk_text_and_usage(response: Any) -> tuple[str, int, int, int, list[dict[str, Any]]]:
    """Extract text, token usage, and mock scout_calls from a Claude or Gemini response."""
    if isinstance(response, dict):
        text_val = str(response.get("text") or response.get("output_text") or "")
        if not text_val and isinstance(response.get("content"), list):
            text_val = "".join(
                str(b.get("text", ""))
                for b in response["content"]
                if isinstance(b, dict) and b.get("text")
            )
        if not text_val and (ti := _extract_tool_use_input(response)) is not None:
            text_val = ti if isinstance(ti, str) else json.dumps(ti, separators=(",", ":"))
        u = response["usage"] if isinstance(response.get("usage"), dict) else {}
        in_t = int(u.get("input_tokens") or u.get("prompt_token_count") or 0)
        out_t = int(u.get("output_tokens") or u.get("candidates_token_count") or 0)
        tot_t = int(u.get("total_tokens") or u.get("total_token_count") or (in_t + out_t))
        return text_val, in_t, out_t, tot_t, list(response.get("scout_calls") or [])

    raw_text = getattr(response, "text", None)
    if isinstance(raw_text, str):
        text_out = raw_text
    elif isinstance((content := getattr(response, "content", None)), list):
        text_out = "".join(str(getattr(b, "text", "")) for b in content if getattr(b, "text", None))
    else:
        text_out = ""
    if not text_out and (ti := _extract_tool_use_input(response)) is not None:
        text_out = ti if isinstance(ti, str) else json.dumps(ti, separators=(",", ":"))
    uobj = getattr(response, "usage", None) or getattr(response, "usage_metadata", None)
    in_t = int(getattr(uobj, "input_tokens", 0) or getattr(uobj, "prompt_token_count", 0) or 0)
    out_t = int(
        getattr(uobj, "output_tokens", 0) or getattr(uobj, "candidates_token_count", 0) or 0
    )
    tot_t = int(
        getattr(uobj, "total_tokens", 0) or getattr(uobj, "total_token_count", 0) or (in_t + out_t)
    )
    return text_out, in_t, out_t, tot_t, []


def unwrap_opendv_error(exc: BaseException) -> OpenDVError | None:
    """Recursively unwrap an OpenDVError out of a Python 3.11+ BaseExceptionGroup."""
    if isinstance(exc, OpenDVError):
        return exc
    if isinstance(exc, BaseExceptionGroup):
        for sub in exc.exceptions:
            found = unwrap_opendv_error(sub)
            if found is not None:
                return found
    return None


def emit_sdk_event(
    event_sink: RunEventSink | None,
    seq_ref: list[int],
    request: AgentTurnRequest,
    event_type: Literal["SESSION_START", "THOUGHT_DELTA", "TEXT_DELTA", "TOOL_CALL", "TOOL_RESULT"],
    payload: dict[str, Any],
) -> None:
    """Emit a monotonic RunStreamEvent when event_sink is attached."""
    if event_sink is None:
        return
    current_seq_fn = getattr(event_sink, "current_seq", None)
    if callable(current_seq_fn):
        seq_ref[0] = max(seq_ref[0], int(current_seq_fn(request.run_id)))
    seq_ref[0] += 1
    event_sink.emit(
        RunStreamEvent(
            seq=seq_ref[0],
            run_id=request.run_id,
            ts=datetime.now(tz=UTC).isoformat(),
            event_type=event_type,
            step=request.step,
            payload=payload,
        )
    )


def build_sdk_turn_result(
    *,
    provider: SdkProvider,
    model_id: str,
    request: AgentTurnRequest,
    user_prompt: str,
    text_output: str,
    structured_output: Any,
    turns_used: int,
    in_tot: int,
    out_tot: int,
    tot_tok: int,
    tool_events: list[dict[str, Any]],
) -> AgentTurnResult:
    """Construct normalized AgentTurnResult with token estimation fallback."""
    tok_src: Literal["reported", "estimated"] = "reported" if tot_tok > 0 else "estimated"
    eff_in = in_tot if tot_tok > 0 else count_cl100k_tokens(user_prompt)
    eff_out = out_tot if tot_tok > 0 else count_cl100k_tokens(text_output)
    eff_tot = tot_tok if tot_tok > 0 else (eff_in + eff_out)
    return AgentTurnResult(
        agent_id=request.agent_id,
        provider=provider,
        model_id=model_id,
        text_output=text_output,
        structured_output=structured_output,
        turns_used=turns_used,
        input_tokens=eff_in,
        output_tokens=eff_out,
        total_tokens=eff_tot,
        token_count_source=tok_src,
        text_deltas=[text_output] if text_output else [],
        tool_events=tool_events,
    )


def extract_mcp_tool_text(result: Any) -> tuple[str, bool, Any]:
    """Extract concatenated text, isError/is_error flag, and parsed JSON from an MCP result."""
    if isinstance(result, Mapping):
        is_err = bool(result.get("isError") or result.get("is_error", False))
        content = result.get("content") or []
        sc = result.get("structuredContent")
        if sc is None:
            sc = result.get("structured_content")
    else:
        is_err = bool(getattr(result, "isError", False) or getattr(result, "is_error", False))
        content = getattr(result, "content", None) or []
        sc = getattr(result, "structuredContent", None)
        if sc is None:
            sc = getattr(result, "structured_content", None)
    parts = [
        str(txt)
        for blk in content
        if (txt := blk.get("text") if isinstance(blk, Mapping) else getattr(blk, "text", None))
        is not None
    ]
    text = "\n".join(parts)
    parsed: Any = None
    if text.strip():
        with contextlib.suppress(json.JSONDecodeError, ValueError):
            parsed = json.loads(text)
    if parsed is None and sc is not None:
        parsed = sc
        if not text:
            text = json.dumps(sc, separators=(",", ":"))
    return text, is_err, parsed


def extract_claude_blocks(resp: Any) -> list[dict[str, Any]]:
    """Normalize Anthropic Message content blocks into plain JSON-serializable dicts."""
    raw_content = (
        resp.get("content") if isinstance(resp, Mapping) else getattr(resp, "content", None)
    )
    if not isinstance(raw_content, list):
        txt = (
            str(resp.get("text") or resp.get("output_text") or "")
            if isinstance(resp, Mapping)
            else str(getattr(resp, "text", "") or "")
        )
        return [{"type": "text", "text": txt}] if txt else []
    blocks: list[dict[str, Any]] = []
    for blk in raw_content:
        if isinstance(blk, Mapping):
            blocks.append(dict(blk))
        elif getattr(blk, "type", None) == "tool_use":
            blocks.append(
                {
                    "type": "tool_use",
                    "id": str(getattr(blk, "id", "")),
                    "name": str(getattr(blk, "name", "")),
                    "input": dict(getattr(blk, "input", None) or {}),
                }
            )
        elif getattr(blk, "type", None) == "text":
            blocks.append({"type": "text", "text": str(getattr(blk, "text", ""))})
    return blocks


def extract_gemini_calls_and_text(resp: Any) -> tuple[list[tuple[str, dict[str, Any]]], str, Any]:
    """Extract Gemini function calls, text, and raw model content from SDK or dict responses."""
    calls: list[tuple[str, dict[str, Any]]] = []
    text_parts: list[str] = []
    model_content: Any = None
    if isinstance(resp, Mapping):
        for fc in resp.get("function_calls") or ():
            if isinstance(fc, Mapping) and fc.get("name"):
                calls.append((str(fc["name"]), dict(fc.get("args") or {})))
        return calls, str(resp.get("text") or ""), resp.get("content")
    for fc in getattr(resp, "function_calls", None) or ():
        name = fc.get("name") if isinstance(fc, Mapping) else getattr(fc, "name", None)
        args = fc.get("args") if isinstance(fc, Mapping) else getattr(fc, "args", None)
        if name:
            calls.append((str(name), dict(args or {})))
    cands = getattr(resp, "candidates", None)
    if isinstance(cands, Sequence) and cands:
        model_content = getattr(cands[0], "content", None)
        for part in getattr(model_content, "parts", None) or ():
            fc = getattr(part, "function_call", None)
            if fc is not None and not calls and getattr(fc, "name", None):
                calls.append((str(fc.name), dict(getattr(fc, "args", None) or {})))
            ptxt = getattr(part, "text", None)
            if isinstance(ptxt, str):
                text_parts.append(ptxt)
    txt_attr = getattr(resp, "text", None)
    text = str(txt_attr) if isinstance(txt_attr, str) and txt_attr else "".join(text_parts)
    return calls, text, model_content


def filter_mcp_tools(tools_resp: Any, allowed: set[str]) -> list[dict[str, Any]]:
    """Filter MCP list_tools response strictly to effective_allowed names."""
    raw = (
        tools_resp.get("tools")
        if isinstance(tools_resp, Mapping)
        else getattr(tools_resp, "tools", ())
    )
    out: list[dict[str, Any]] = []
    for t in raw or ():
        name = str(t.get("name") if isinstance(t, Mapping) else getattr(t, "name", ""))
        if name not in allowed:
            continue
        desc = t.get("description") if isinstance(t, Mapping) else getattr(t, "description", "")
        schema = t.get("inputSchema") if isinstance(t, Mapping) else getattr(t, "inputSchema", {})
        out.append(
            {"name": name, "description": str(desc or ""), "input_schema": dict(schema or {})}
        )
    return out


def normalize_schema_for_gemini(
    schema: Mapping[str, Any],
    *,
    defs: Mapping[str, Any] | None = None,
    depth: int = 0,
) -> dict[str, Any]:
    """Inline $defs/$ref (<= depth 4), flatten anyOf/oneOf & const, strip unsupported keywords."""
    raw_defs = schema.get("$defs") or schema.get("definitions")
    root_defs: Mapping[str, Any] = (
        defs if defs is not None else (raw_defs if isinstance(raw_defs, Mapping) else {})
    )
    if isinstance((ref := schema.get("$ref")), str):
        if depth >= _MAX_GEMINI_REF_DEPTH:
            return {"type": "object"}
        target = root_defs.get(ref.rsplit("/", 1)[-1])
        if not isinstance(target, Mapping):
            return {"type": "object"}
        resolved = normalize_schema_for_gemini(target, defs=root_defs, depth=depth + 1)
        if isinstance(schema.get("description"), str) and "description" not in resolved:
            resolved["description"] = schema["description"]
        return resolved

    union_branches = schema.get("anyOf") or schema.get("oneOf")
    if isinstance(union_branches, Sequence):
        non_null = [
            b for b in union_branches if isinstance(b, Mapping) and b.get("type") != "null"
        ]
        if len(non_null) == 1:
            out = normalize_schema_for_gemini(non_null[0], defs=root_defs, depth=depth + 1)
            if isinstance(schema.get("description"), str) and "description" not in out:
                out["description"] = schema["description"]
            return out
        normed = [normalize_schema_for_gemini(b, defs=root_defs, depth=depth + 1) for b in non_null]
        types = {b.get("type") for b in normed if isinstance(b.get("type"), str)}
        scalar_ok = len(types) == 1 and next(iter(types)) in _GEMINI_SCALARS
        out = {"type": next(iter(types))} if scalar_ok else {"type": "object"}
        if isinstance(schema.get("description"), str):
            out["description"] = schema["description"]
        return out

    out = {}
    if "const" in schema:
        cval = schema["const"]
        ctype = (
            "integer"
            if isinstance(cval, int) and not isinstance(cval, bool)
            else (
                "boolean"
                if isinstance(cval, bool)
                else ("number" if isinstance(cval, float) else "string")
            )
        )
        out["type"] = ctype
        out["enum"] = [str(cval)] if ctype == "string" else [cval]

    for k, v in schema.items():
        if k in _GEMINI_STRIP_KEYS or k in ("$ref", "anyOf", "oneOf"):
            continue
        if k == "properties" and isinstance(v, Mapping):
            out["properties"] = {
                str(pk): normalize_schema_for_gemini(pv, defs=root_defs, depth=depth + 1)
                for pk, pv in v.items()
                if isinstance(pv, Mapping)
            }
        elif k == "items" and isinstance(v, Mapping):
            out["items"] = normalize_schema_for_gemini(v, defs=root_defs, depth=depth + 1)
        elif k == "enum" and isinstance(v, Sequence):
            out["enum"] = list(v)
        else:
            out[k] = v

    if "type" not in out:
        out["type"] = "object" if "properties" in out else "string"
    if "required" in out and isinstance(out.get("properties"), dict):
        props = out["properties"]
        out["required"] = [r for r in out["required"] if r in props]
    elif "required" in out and out.get("type") != "object":
        out.pop("required", None)
    return out

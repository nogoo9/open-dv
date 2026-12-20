"""MCP config preparation and transient error detection for CLI subprocess harnesses."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from opendv.agents._cli_env import CLAUDE_CLI_BILLING_HINT, is_billing_error
from opendv.agents._runner_concurrency import (
    compute_backoff_delay,
    extract_retry_after_seconds,
    is_rate_limit_error,
)
from opendv.agents.cli_subprocess_base import is_auth_error, redact_telemetry_text
from opendv.agents.ports import RoleKind
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import RunStep
from opendv.models.project import HarnessProvider


def build_empty_mcp_config_json() -> str:
    """Return canonical empty MCP config JSON for Step 6 zero-tool isolation."""
    return json.dumps({"mcpServers": {}}, separators=(",", ":"))


def build_broker_mcp_config_json(
    broker_url: str,
    *,
    role_kind: RoleKind,
    format_kind: Literal["claude_cli", "agy"] = "claude_cli",
) -> str:
    """Build Step 4 MCP broker JSON referencing the role-scoped bearer env var."""
    if role_kind == "none":
        return build_empty_mcp_config_json()
    token_env = "OPENDV_MCP_COORD_TOKEN" if role_kind == "coord" else "OPENDV_MCP_SCOUT_TOKEN"
    headers = {"Authorization": f"Bearer ${{{token_env}}}"}
    entry: dict[str, Any] = (
        {"serverUrl": broker_url, "headers": headers}
        if format_kind == "agy"
        else {"type": "http", "url": broker_url, "headers": headers}
    )
    return json.dumps({"mcpServers": {"opendv_broker": entry}}, separators=(",", ":"))


def _prepare_agy_workspace_mcp(
    temp_cwd: Path,
    *,
    broker_url: str | None,
    step: RunStep,
    role_kind: RoleKind,
) -> Path | None:
    if step != "step4" or role_kind == "none" or not broker_url:
        return None
    agents_dir = temp_cwd / ".agents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    (agents_dir / "mcp_config.json").write_text(
        build_broker_mcp_config_json(broker_url, role_kind=role_kind, format_kind="agy"),
        encoding="utf-8",
    )
    settings_path = temp_cwd / ".opendv_agy_settings.json"
    settings_path.write_text(
        json.dumps(
            {
                "permissions": {
                    "allow": ["mcp(opendv_broker/*)"],
                    "deny": [
                        "run_command",
                        "read_file",
                        "write_file",
                        "edit_file",
                        "list_dir",
                        "grep_search",
                        "find_by_name",
                    ],
                }
            },
            separators=(",", ":"),
        ),
        encoding="utf-8",
    )
    return settings_path


def _is_transient_agy_init_error(err_msg: str) -> bool:
    low = err_msg.lower()
    return "empty conversation id" in low or "failed to start conversation" in low


def _extract_cli_error_text(payload: Mapping[str, Any] | None) -> str:
    if not isinstance(payload, Mapping):
        return ""
    for key in ("error", "message", "result", "response"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, Mapping):
            nested = _extract_cli_error_text(val)
            if nested:
                return nested
    return ""


def should_hold_text_delta(pending: list[str]) -> bool:
    """Hold short initial assistant text until it cannot be a split billing error."""
    joined = "".join(pending)
    return is_billing_error(joined) or len(joined) <= 160


def handle_cli_retry_or_raise(
    err_msg: str,
    *,
    provider: HarnessProvider,
    prefix: str,
    run_id: str,
    rate_limit_attempt: int,
    max_rate_limit_retries: int,
    backoff_base_seconds: float,
    backoff_max_seconds: float,
    init_attempt: int,
    max_init_attempts: int,
    can_retry_init: bool,
) -> tuple[float | None, int, int]:
    """Return (sleep_seconds, next_rate_limit_attempt, next_init_attempt) or raise OpenDVError."""
    redacted = redact_telemetry_text(err_msg)[:300]
    # Check billing before rate-limit because _RATE_LIMIT_RE matches resource_exhausted.
    if is_billing_error(err_msg):
        hint = f" {CLAUDE_CLI_BILLING_HINT}" if provider == "claude-cli" else ""
        raise OpenDVError(
            f"{prefix}: {redacted}{hint}",
            error_code=ErrorCode.AGENT_EXECUTION_FAILED,
            run_id=run_id,
            context={"reason": "billing_exhausted"},
        )
    auth_err = is_auth_error(err_msg, provider=provider)
    if (
        rate_limit_attempt < max_rate_limit_retries
        and not auth_err
        and is_rate_limit_error(err_msg)
    ):
        delay = compute_backoff_delay(
            rate_limit_attempt,
            base_seconds=backoff_base_seconds,
            max_seconds=backoff_max_seconds,
            retry_after_seconds=extract_retry_after_seconds(err_msg),
        )
        return delay, rate_limit_attempt + 1, init_attempt
    if (
        init_attempt + 1 < max_init_attempts
        and can_retry_init
        and not auth_err
        and _is_transient_agy_init_error(err_msg)
    ):
        nxt = init_attempt + 1
        return 1.5 * nxt, rate_limit_attempt, nxt
    err_code = ErrorCode.AGENT_NOT_CONFIGURED if auth_err else ErrorCode.AGENT_EXECUTION_FAILED
    raise OpenDVError(
        f"{prefix}: {redacted}",
        error_code=err_code,
        run_id=run_id,
    )


__all__ = [
    "_extract_cli_error_text",
    "_is_transient_agy_init_error",
    "_prepare_agy_workspace_mcp",
    "build_broker_mcp_config_json",
    "build_empty_mcp_config_json",
    "handle_cli_retry_or_raise",
    "should_hold_text_delta",
]

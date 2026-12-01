"""MCP config preparation and transient error detection for CLI subprocess harnesses."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from opendv.agents.ports import RoleKind
from opendv.models.events import RunStep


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


__all__ = [
    "_extract_cli_error_text",
    "_is_transient_agy_init_error",
    "_prepare_agy_workspace_mcp",
    "build_broker_mcp_config_json",
    "build_empty_mcp_config_json",
]

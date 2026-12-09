"""Live-provider selector for Phase 7 live UAT (``OPENDV_LIVE_PROVIDER=agy|claude-cli``)."""

from __future__ import annotations

import os
from typing import Literal, cast

from opendv.agents import probe_agy, probe_claude_cli, resolve_cli_binary

LiveProvider = Literal["agy", "claude-cli"]

_PINNED_MODELS: dict[LiveProvider, dict[str, str]] = {
    "agy": {
        "STANDARD_WORKER": "gemini-3.8-flash-low",
        "FRONTIER_CRITIC": "gemini-3.8-flash-high",
        "ontology-first-mate": "gemini-3.8-flash-high",
        "ship-vault": "gemini-3.8-flash-high",
    },
    "claude-cli": {
        "STANDARD_WORKER": "claude-sonnet-4-6",
        "FRONTIER_CRITIC": "claude-sonnet-4-6",
        "ontology-first-mate": "claude-sonnet-4-6",
        "ship-vault": "claude-sonnet-4-6",
    },
}


def live_provider() -> LiveProvider:
    """Return the live provider selected by env (default ``agy``)."""
    raw = os.environ.get("OPENDV_LIVE_PROVIDER", "agy").strip() or "agy"
    if raw not in _PINNED_MODELS:
        raise ValueError(f"OPENDV_LIVE_PROVIDER must be 'agy' or 'claude-cli', got {raw!r}")
    return cast(LiveProvider, raw)


def pinned_models() -> dict[str, str]:
    """Model overrides for the selected live provider."""
    prov = live_provider()
    out = dict(_PINNED_MODELS[prov])
    if prov == "agy":
        if fast := os.environ.get("OPENDV_AGY_FAST_MODEL", "").strip():
            out["STANDARD_WORKER"] = fast
        if high := os.environ.get("OPENDV_AGY_HIGH_MODEL", "").strip():
            out["FRONTIER_CRITIC"] = high
            out["ontology-first-mate"] = high
            out["ship-vault"] = high
    return out


async def require_verified_provider() -> str:
    """Resolve the selected CLI binary and assert its Tier-2 auth probe is verified."""
    provider = live_provider()
    binary = resolve_cli_binary(provider)
    if provider == "agy":
        probe = await probe_agy(
            binary_path=binary,
            parent_env=dict(os.environ),
            model_overrides=pinned_models(),
        )
    else:
        probe = await probe_claude_cli(
            binary_path=binary, api_key=None, parent_env=dict(os.environ)
        )
    assert probe.kind == "verified", f"{provider} probe failed: {probe}"
    return binary


def external_mode1_argv(binary: str, workspace: str, prompt: str) -> list[str]:
    """argv for an autonomous external Mode-1 agent run (UAT-ARB-04)."""
    if live_provider() == "agy":
        return [
            binary,
            "--mode",
            "auto",
            "--dangerously-skip-permissions",
            "--add-dir",
            workspace,
            "--output-format",
            "json",
            "--model",
            os.environ.get("OPENDV_AGY_FAST_MODEL", "").strip() or "gemini-3.8-flash-medium",
            "--print-timeout",
            "900s",
            f"--print={prompt}",
        ]
    return [
        binary,
        "-p",
        "--dangerously-skip-permissions",
        "--add-dir",
        workspace,
        "--output-format",
        "json",
        "--model",
        _PINNED_MODELS["claude-cli"]["STANDARD_WORKER"],
        prompt,
    ]

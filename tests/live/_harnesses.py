"""Live harness selector, Tier-2 probe dispatch, and execution-time parity resolution."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from collections.abc import Mapping
from typing import Literal, cast

import pytest

from opendv.agents import (
    AgentHarnessPort,
    SdkHarnessRunner,
    SubprocessHarnessRunner,
    is_claude_bedrock_env,
    probe_agy,
    probe_claude_cli,
    probe_claude_sdk,
    probe_gemini_sdk,
    resolve_cli_binary,
)
from opendv.agents.ports import MODEL_TIER_DEFAULTS
from opendv.models.errors import OpenDVError

HarnessName = Literal["agy", "claude-cli", "claude", "gemini"]
ALL_HARNESSES: tuple[HarnessName, ...] = ("agy", "claude-cli", "claude", "gemini")

_PINNED_MODELS: dict[HarnessName, dict[str, str]] = {
    "agy": {
        "STANDARD_WORKER": "gemini-3.8-flash-low",
        "FRONTIER_CRITIC": "gemini-3.8-flash-high",
        "ontology-first-mate": "gemini-3.8-flash-high",
        "ship-vault": "gemini-3.8-flash-high",
    },
    "claude-cli": {
        "STANDARD_WORKER": MODEL_TIER_DEFAULTS["claude-cli"]["STANDARD_WORKER"],
        "FRONTIER_CRITIC": MODEL_TIER_DEFAULTS["claude-cli"]["STANDARD_WORKER"],
        "ontology-first-mate": MODEL_TIER_DEFAULTS["claude-cli"]["STANDARD_WORKER"],
        "ship-vault": MODEL_TIER_DEFAULTS["claude-cli"]["STANDARD_WORKER"],
    },
    "claude": {
        "STANDARD_WORKER": MODEL_TIER_DEFAULTS["claude"]["STANDARD_WORKER"],
        "FRONTIER_CRITIC": MODEL_TIER_DEFAULTS["claude"]["FRONTIER_CRITIC"],
        "ontology-first-mate": MODEL_TIER_DEFAULTS["claude"]["FRONTIER_CRITIC"],
        "ship-vault": MODEL_TIER_DEFAULTS["claude"]["FRONTIER_CRITIC"],
    },
    "gemini": {
        "STANDARD_WORKER": MODEL_TIER_DEFAULTS["gemini"]["STANDARD_WORKER"],
        "FRONTIER_CRITIC": MODEL_TIER_DEFAULTS["gemini"]["FRONTIER_CRITIC"],
        "ontology-first-mate": MODEL_TIER_DEFAULTS["gemini"]["FRONTIER_CRITIC"],
        "ship-vault": MODEL_TIER_DEFAULTS["gemini"]["FRONTIER_CRITIC"],
    },
}


def live_provider() -> HarnessName:
    """Return the live harness selected by ``OPENDV_LIVE_PROVIDER`` (default ``agy``)."""
    raw = os.environ.get("OPENDV_LIVE_PROVIDER", "agy").strip() or "agy"
    if raw not in ALL_HARNESSES:
        raise ValueError(
            f"OPENDV_LIVE_PROVIDER must be one of {ALL_HARNESSES}, got {raw!r}"
        )
    return cast(HarnessName, raw)


def pinned_models(harness: HarnessName | None = None) -> dict[str, str]:
    """Return pinned model overrides for ``harness`` with env-var overrides applied."""
    prov = harness or live_provider()
    out = dict(_PINNED_MODELS[prov])
    if prov == "agy":
        if fast := os.environ.get("OPENDV_AGY_FAST_MODEL", "").strip():
            out["STANDARD_WORKER"] = fast
        if high := os.environ.get("OPENDV_AGY_HIGH_MODEL", "").strip():
            out["FRONTIER_CRITIC"] = high
            out["ontology-first-mate"] = high
            out["ship-vault"] = high
    elif prov in ("claude", "claude-cli"):
        if model := os.environ.get("OPENDV_CLAUDE_MODEL", "").strip():
            for key in out:
                out[key] = model
    elif prov == "gemini":
        if model := os.environ.get("OPENDV_GEMINI_MODEL", "").strip():
            for key in out:
                out[key] = model
    return out


def _has_claude_cli_login(binary_path: str) -> bool:
    """Check ``claude auth status --json`` synchronously without leaking credentials."""
    try:
        proc = subprocess.run(
            [binary_path, "auth", "status", "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if proc.returncode != 0:
        return False
    try:
        parsed = json.loads(proc.stdout.strip() or "{}")
    except ValueError:
        return False
    return isinstance(parsed, dict) and parsed.get("loggedIn") is True


def check_harness_prerequisites(
    harness: HarnessName,
    *,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Return ``None`` when ``harness`` is configured, or actionable remediation without secrets."""
    active_env = os.environ if env is None else env
    if harness == "agy":
        try:
            resolve_cli_binary("agy", env=active_env)
        except OpenDVError:
            return "Install/authenticate 'agy' CLI on PATH (or set OPENDV_AGY_CLI_BIN)."
        return None

    if harness == "claude-cli":
        try:
            binary = resolve_cli_binary("claude-cli", env=active_env)
        except OpenDVError:
            return "Install 'claude' CLI on PATH (or set OPENDV_CLAUDE_CLI_BIN)."
        has_key = bool(active_env.get("ANTHROPIC_API_KEY", "").strip())
        if has_key or is_claude_bedrock_env(active_env) or _has_claude_cli_login(binary):
            return None
        return (
            "Authenticate 'claude-cli' via 'claude auth login', set ANTHROPIC_API_KEY, "
            "or configure AWS Bedrock env vars."
        )

    if harness == "claude":
        missing: list[str] = []
        if importlib.util.find_spec("anthropic") is None:
            missing.append("install SDK extra via 'uv sync --group dev --extra sdk'")
        if not active_env.get("ANTHROPIC_API_KEY", "").strip():
            missing.append("set ANTHROPIC_API_KEY in environment (host keyring is isolated)")
        if missing:
            return "claude SDK: " + "; ".join(missing) + "."
        return None

    if harness == "gemini":
        missing = []
        if (
            importlib.util.find_spec("google") is None
            or importlib.util.find_spec("google.genai") is None
        ):
            missing.append("install SDK extra via 'uv sync --group dev --extra sdk'")
        has_gem_key = bool(
            active_env.get("GEMINI_API_KEY", "").strip()
            or active_env.get("GOOGLE_API_KEY", "").strip()
        )
        if not has_gem_key:
            missing.append(
                "set GEMINI_API_KEY or GOOGLE_API_KEY in environment (host keyring is isolated)"
            )
        if missing:
            return "gemini SDK: " + "; ".join(missing) + "."
        return None

    return f"Unsupported harness {harness!r}; expected one of {ALL_HARNESSES}."


def resolve_parity_harnesses() -> list[HarnessName]:
    """Resolve configured parity harnesses at test-execution time (never at collection time)."""
    raw = os.environ.get("OPENDV_PARITY_HARNESSES", "").strip()
    if raw:
        requested: list[HarnessName] = []
        invalid: list[str] = []
        for token in raw.split(","):
            name = token.strip()
            if not name:
                continue
            if name not in ALL_HARNESSES:
                invalid.append(name)
            elif name not in requested:
                requested.append(cast(HarnessName, name))
        if invalid:
            pytest.fail(
                f"Invalid harness name(s) in OPENDV_PARITY_HARNESSES: {invalid}. "
                f"Valid harnesses: {', '.join(ALL_HARNESSES)}."
            )
        if not requested:
            pytest.fail(
                "OPENDV_PARITY_HARNESSES was set but contained no harness names. "
                f"Specify at least one of: {', '.join(ALL_HARNESSES)}."
            )
        failures = [
            f"  - {h}: {err}"
            for h in requested
            if (err := check_harness_prerequisites(h)) is not None
        ]
        if failures:
            pytest.fail(
                "Explicitly requested OPENDV_PARITY_HARNESSES failed prerequisite checks:\n"
                + "\n".join(failures)
            )
        return requested

    detected: list[HarnessName] = []
    missing_notes: list[str] = []
    for h in ALL_HARNESSES:
        err = check_harness_prerequisites(h)
        if err is None:
            detected.append(h)
        else:
            missing_notes.append(f"  - {h}: {err}")
    if len(detected) < 2:
        pytest.fail(
            f"live_parity requires >= 2 configured harnesses; detected={detected}.\n"
            "Configure additional harnesses (or set OPENDV_PARITY_HARNESSES explicitly):\n"
            + "\n".join(missing_notes)
        )
    return detected


async def verify_harness_probe(harness: HarnessName) -> str | None:
    """Run the Tier-2 readiness probe for ``harness`` and return CLI binary path if applicable."""
    err = check_harness_prerequisites(harness)
    if err is not None:
        pytest.fail(f"Harness '{harness}' prerequisite check failed: {err}")

    if harness == "agy":
        binary = resolve_cli_binary("agy")
        probe = await probe_agy(
            binary_path=binary,
            parent_env=dict(os.environ),
            model_overrides=pinned_models("agy"),
        )
        assert probe.kind == "verified", f"agy probe failed: {probe}"
        return binary

    if harness == "claude-cli":
        binary = resolve_cli_binary("claude-cli")
        api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip() or None
        probe = await probe_claude_cli(
            binary_path=binary,
            api_key=api_key,
            parent_env=dict(os.environ),
            model_overrides=pinned_models("claude-cli"),
        )
        assert probe.kind == "verified", f"claude-cli probe failed: {probe}"
        return binary

    if harness == "claude":
        api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
        probe = await probe_claude_sdk(api_key=api_key, parent_env=dict(os.environ))
        assert probe.kind == "verified", f"claude SDK probe failed: {probe}"
        return None

    if harness == "gemini":
        api_key = (
            os.environ.get("GEMINI_API_KEY", "").strip()
            or os.environ.get("GOOGLE_API_KEY", "").strip()
        )
        probe = await probe_gemini_sdk(api_key=api_key)
        assert probe.kind == "verified", f"gemini SDK probe failed: {probe}"
        return None

    raise ValueError(f"Unsupported harness {harness!r}")


async def require_verified_provider() -> str | None:
    """Verify the Tier-2 probe for the active ``OPENDV_LIVE_PROVIDER``."""
    return await verify_harness_probe(live_provider())


def build_live_harness_runner(
    harness: HarnessName,
    *,
    model_overrides: Mapping[str, str] | None = None,
) -> AgentHarnessPort:
    """Construct a live SubprocessHarnessRunner or SdkHarnessRunner for ``harness``."""
    merged = pinned_models(harness)
    if model_overrides:
        merged.update(model_overrides)
    if harness in ("agy", "claude-cli"):
        return SubprocessHarnessRunner(harness, model_overrides=merged)
    return SdkHarnessRunner(harness, model_overrides=merged)


def external_mode1_argv(
    binary: str,
    workspace: str,
    prompt: str,
    *,
    harness: HarnessName | None = None,
) -> list[str]:
    """Return CLI argv for an autonomous external Mode-1 agent run."""
    prov = harness or live_provider()
    if prov == "agy":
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
    if prov == "claude-cli":
        return [
            binary,
            "-p",
            "--dangerously-skip-permissions",
            "--add-dir",
            workspace,
            "--output-format",
            "json",
            "--model",
            pinned_models("claude-cli")["STANDARD_WORKER"],
            prompt,
        ]
    raise ValueError(f"External Mode-1 CLI execution requires 'agy' or 'claude-cli', got {prov!r}")


__all__ = [
    "ALL_HARNESSES",
    "HarnessName",
    "build_live_harness_runner",
    "check_harness_prerequisites",
    "external_mode1_argv",
    "live_provider",
    "pinned_models",
    "require_verified_provider",
    "resolve_parity_harnesses",
    "verify_harness_probe",
]

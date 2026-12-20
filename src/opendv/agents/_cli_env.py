"""Allowlisted subprocess environment builder and provider auth-error classifiers."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any, Literal

from opendv.models.events import RunStep
from opendv.models.project import HarnessProvider

BASE_OS_ENV_ALLOWLIST: tuple[str, ...] = (
    "PATH",
    "SYSTEMROOT",
    "COMSPEC",
    "WINDIR",
    "HOME",
    "TMPDIR",
    "TEMP",
    "TMP",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    "XDG_DATA_HOME",
)

_ALLOWLISTED_OS_ENV_KEYS: tuple[str, ...] = (
    *BASE_OS_ENV_ALLOWLIST,
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
)

_PROVIDER_KEY_ALLOWLIST: dict[str, tuple[str, ...]] = {
    "agy": (),
    "claude-cli": ("ANTHROPIC_API_KEY",),
}

_TRUTHY_ENV_VALUES: frozenset[str] = frozenset({"1", "true", "yes"})


def is_claude_bedrock_env(env: Mapping[str, str] | None) -> bool:
    """Return True when CLAUDE_CODE_USE_BEDROCK is enabled in env."""
    if not env:
        return False
    return (env.get("CLAUDE_CODE_USE_BEDROCK") or "").strip().lower() in _TRUTHY_ENV_VALUES


_PROVIDER_ENV_ALLOWLIST: dict[str, tuple[str, ...]] = {
    "agy": (
        "GOOGLE_APPLICATION_CREDENTIALS",
        "CLOUDSDK_CONFIG",
        "AGY_ACCOUNT",
        "DBUS_SESSION_BUS_ADDRESS",
        "XDG_RUNTIME_DIR",
    ),
    "claude-cli": (
        "ANTHROPIC_BASE_URL",
        "DBUS_SESSION_BUS_ADDRESS",
        "XDG_RUNTIME_DIR",
    ),
}

_CLAUDE_BEDROCK_ENV_ALLOWLIST: tuple[str, ...] = (
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_SKIP_BEDROCK_AUTH",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
    "ANTHROPIC_BEDROCK_BASE_URL",
    "ANTHROPIC_MODEL",
    "ANTHROPIC_SMALL_FAST_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    "AWS_REGION",
    "AWS_DEFAULT_REGION",
    "AWS_PROFILE",
    "AWS_DEFAULT_PROFILE",
    "AWS_CONFIG_FILE",
    "AWS_SHARED_CREDENTIALS_FILE",
    "AWS_SDK_LOAD_CONFIG",
    "AWS_ROLE_ARN",
    "AWS_WEB_IDENTITY_TOKEN_FILE",
    "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
    "AWS_CONTAINER_CREDENTIALS_FULL_URI",
    "AWS_CONTAINER_AUTHORIZATION_TOKEN",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "AWS_BEARER_TOKEN_BEDROCK",
    "AWS_CA_BUNDLE",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "NODE_EXTRA_CA_CERTS",
    "SSL_CERT_FILE",
)

_AUTH_ERROR_MARKERS: tuple[str, ...] = (
    "not logged in",
    "not authenticated",
    "unauthenticated",
    "please run /login",
    "invalid x-api-key",
    "invalid api key",
    "api_key_invalid",
    "api key not valid",
    "authentication_error",
    "authentication failed",
    "unauthorized",
    "login required",
    "credentials expired",
    "token expired",
    "invalid_grant",
    "session expired",
    "expiredtoken",
    "expiredtokenexception",
    "unrecognizedclientexception",
    "invalidclienttokenid",
    "unable to locate credentials",
    "sso session",
    "error loading sso token",
    "security token included in the request is expired",
    "accessdeniedexception",
)


_BILLING_ERROR_MARKERS: tuple[str, ...] = (
    "credit balance is too low",
    "insufficient credits",
    "insufficient_quota",
    "billing_hard_limit",
    "quota exceeded",
)
CLAUDE_CLI_BILLING_HINT = (
    "Check API credits or remove a depleted ANTHROPIC_API_KEY from the opendv keyring "
    "to use claude.ai login."
)


def is_billing_error(err: BaseException | str) -> bool:
    """Classify a message or exception as a non-retryable billing/quota failure."""
    if isinstance(err, BaseExceptionGroup):
        return any(is_billing_error(sub) for sub in err.exceptions)
    if not isinstance(err, str):
        resp = getattr(err, "response", None)
        for cand in (
            getattr(err, "status_code", None),
            getattr(resp, "status_code", None),
            getattr(err, "code", None),
        ):
            if isinstance(cand, int) and not isinstance(cand, bool) and cand == 402:
                return True
    low = (err if isinstance(err, str) else str(err)).lower()
    return any(marker in low for marker in _BILLING_ERROR_MARKERS)


def is_auth_error(
    err: BaseException | str,
    *,
    provider: HarnessProvider,
    status_code: int | None = None,
) -> bool:
    """Classify an exception or raw message as an authentication failure."""
    raw_text = err if isinstance(err, str) else str(err)
    raw_lower = raw_text.lower()
    if isinstance(err, str):
        candidates: tuple[Any, ...] = (status_code,)
    else:
        resp = getattr(err, "response", None)
        candidates = (
            status_code,
            getattr(err, "status_code", None),
            getattr(resp, "status_code", None),
            getattr(err, "code", None),
        )
    resolved_code: int | None = None
    for cand in candidates:
        if isinstance(cand, int) and not isinstance(cand, bool) and 100 <= cand <= 599:
            resolved_code = cand
            break
    if resolved_code is not None:
        if resolved_code == 401:
            return True
        if resolved_code == 403 and provider == "gemini":
            return True
        if resolved_code == 400 and provider == "gemini":
            return "API_KEY_INVALID" in raw_text or "api key not valid" in raw_lower
        return False
    if not isinstance(err, str) and type(err).__name__ == "AuthenticationError":
        return True
    return any(marker in raw_lower for marker in _AUTH_ERROR_MARKERS)


def build_isolated_child_env(
    *,
    provider: Literal["agy", "claude-cli"],
    step: RunStep,
    role_kind: Literal["coord", "scout", "none"] = "none",
    role_token: str | None = None,
    api_key: str | None = None,
    parent_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build a minimal allowlisted environment for isolated CLI child execution."""
    src_env = os.environ if parent_env is None else parent_env
    child_env: dict[str, str] = {}
    for key in _ALLOWLISTED_OS_ENV_KEYS:
        val = src_env.get(key)
        if val is not None and val != "":
            child_env[key] = val

    child_env["NO_COLOR"] = "1"
    child_env["NoDefaultCurrentDirectoryInExePath"] = "1"

    use_bedrock = provider == "claude-cli" and is_claude_bedrock_env(src_env)
    allowed_provider_keys = _PROVIDER_KEY_ALLOWLIST.get(provider, ())
    if not use_bedrock:
        if api_key and api_key.strip() and allowed_provider_keys:
            child_env[allowed_provider_keys[0]] = api_key.strip()
        else:
            for pkey in allowed_provider_keys:
                val = src_env.get(pkey)
                if val and val.strip():
                    child_env[pkey] = val.strip()

    for evar in _PROVIDER_ENV_ALLOWLIST.get(provider, ()):
        val = src_env.get(evar)
        if val and val.strip():
            child_env[evar] = val.strip()

    if use_bedrock:
        for evar in _CLAUDE_BEDROCK_ENV_ALLOWLIST:
            val = src_env.get(evar)
            if val and val.strip():
                child_env[evar] = val.strip()
        child_env.setdefault("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1")

    if step == "step4" and role_kind == "coord" and role_token and role_token.strip():
        child_env["OPENDV_MCP_COORD_TOKEN"] = role_token.strip()
    elif step == "step4" and role_kind == "scout" and role_token and role_token.strip():
        child_env["OPENDV_MCP_SCOUT_TOKEN"] = role_token.strip()

    return child_env

"""Shared option enums, flag aliases, and mutation helpers for settings CLI commands."""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum
from typing import Annotated, Any

import typer

from opendv.models import VALID_MODEL_OVERRIDE_TARGETS, ErrorCode, OpenDVError


class HarnessProviderOpt(StrEnum):
    """Supported agent harness provider identifiers."""

    AGY = "agy"
    CLAUDE_CLI = "claude-cli"
    CLAUDE = "claude"
    GEMINI = "gemini"


class CegarPolicyOpt(StrEnum):
    """Supported CEGAR verification policies."""

    SYMBOLIC_ONLY = "symbolic_only"
    FAST = "fast"
    BALANCED = "balanced"
    STRICT = "strict"


class ModelTierOpt(StrEnum):
    """Supported V7 semantic critic model tiers."""

    FRONTIER_CRITIC = "FRONTIER_CRITIC"
    STANDARD_WORKER = "STANDARD_WORKER"


class DbtSqlDialectOpt(StrEnum):
    """Supported dbt SQL dialects."""

    DUCKDB = "duckdb"
    DATABRICKS = "databricks"
    SNOWFLAKE = "snowflake"
    POSTGRES = "postgres"
    BIGQUERY = "bigquery"
    TSQL = "tsql"
    REDSHIFT = "redshift"
    CLICKHOUSE = "clickhouse"


class SecretBackendOpt(StrEnum):
    """Supported secret persistence backends."""

    KEYRING = "keyring"
    USER_STATE_FILE = "user_state_file"


class SecretPrecedenceOpt(StrEnum):
    """Supported secret resolution precedence modes."""

    STORE_FIRST = "store_first"
    ENV_FIRST = "env_first"


class DiscoveryModeOpt(StrEnum):
    """Supported Step 4 ontology discovery modes."""

    INCREMENTAL_NEW = "incremental_new"
    INCREMENTAL_REVERIFY = "incremental_reverify"
    FULL_REBUILD = "full_rebuild"


class DomainModeOpt(StrEnum):
    """Supported project domain grounding modes."""

    FIBO = "fibo"
    GLOSSARY = "glossary"
    ARBITRARY = "arbitrary"


class ClearFieldOpt(StrEnum):
    """Nullable setting fields clearable via `--clear`."""

    MAX_TURNS = "max-turns"
    MAX_TOKENS = "max-tokens"
    TIMEOUT_SECONDS = "timeout-seconds"
    MODEL_OVERRIDES = "model-overrides"
    ALL = "all"


class ProjectClearFieldOpt(StrEnum):
    """Nullable project setting fields clearable via `--clear`."""

    MAX_TURNS = "max-turns"
    MAX_TOKENS = "max-tokens"
    TIMEOUT_SECONDS = "timeout-seconds"
    MODEL_OVERRIDES = "model-overrides"
    GLOSSARY = "glossary"
    ALL = "all"


class StructuredAdapterOpt(StrEnum):
    """Supported structured connector adapter IDs for connection profiles."""

    SQLITE = "sqlite"
    DUCKDB = "duckdb"
    PARQUET = "parquet"
    CSV = "csv"
    XLSX = "xlsx"
    DATABRICKS_UC = "databricks_uc"


HarnessProviderFlag = Annotated[
    HarnessProviderOpt | None,
    typer.Option("--harness-provider", help="Default agent harness provider."),
]
CegarPolicyFlag = Annotated[
    CegarPolicyOpt | None,
    typer.Option("--cegar-policy", help="Default CEGAR verification policy."),
]
CriticTierFlag = Annotated[
    ModelTierOpt | None,
    typer.Option("--v7-critic-tier", help="Default V7 semantic critic tier."),
]
DbtDialectFlag = Annotated[
    DbtSqlDialectOpt | None,
    typer.Option("--dbt-sql-dialect", help="Default dbt SQL dialect."),
]
SecretBackendFlag = Annotated[
    SecretBackendOpt | None,
    typer.Option("--secret-backend", help="Secret backend (keyring or user_state_file)."),
]
SecretPrecedenceFlag = Annotated[
    SecretPrecedenceOpt | None,
    typer.Option("--secret-precedence", help="Secret resolution order."),
]
DiscoveryModeFlag = Annotated[
    DiscoveryModeOpt | None,
    typer.Option("--discovery-mode", help="Default Step 4 ontology discovery mode."),
]
DomainModeFlag = Annotated[
    DomainModeOpt | None,
    typer.Option("--domain-mode", help="Domain grounding mode: fibo, glossary, or arbitrary."),
]
MaxTurnsFlag = Annotated[
    int | None,
    typer.Option("--max-turns", help="Max agent turns per run (1..500)."),
]
MaxTokensFlag = Annotated[
    int | None,
    typer.Option("--max-tokens", help="Max token budget per run (>= 1)."),
]
TimeoutSecondsFlag = Annotated[
    int | None,
    typer.Option("--timeout-seconds", help="Per-turn timeout in seconds (1..7200)."),
]
Stage1MaxConcurrencyFlag = Annotated[
    int | None,
    typer.Option("--stage1-max-concurrency", help="Stage 1 upload/OCR worker concurrency (1..8)."),
]
ModelOverrideFlag = Annotated[
    list[str] | None,
    typer.Option("--model-override", help="Set TARGET=MODEL override (repeatable)."),
]
ClearModelOverrideFlag = Annotated[
    list[str] | None,
    typer.Option("--clear-model-override", help="Clear TARGET model override (repeatable)."),
]
ClearFieldFlag = Annotated[
    list[ClearFieldOpt] | None,
    typer.Option("--clear", help="Clear nullable fields (repeatable)."),
]
ProjectClearFieldFlag = Annotated[
    list[ProjectClearFieldOpt] | None,
    typer.Option("--clear", help="Clear nullable project fields (repeatable)."),
]

CLEAR_SCALAR_MAP: dict[str, str] = {
    "max-turns": "max_turns",
    "max-tokens": "max_tokens",
    "timeout-seconds": "timeout_seconds",
}


def parse_override_flags(
    model_override: list[str] | None,
    clear_model_override: list[str] | None,
) -> tuple[dict[str, str], list[str]]:
    """Validate and split `--model-override` and `--clear-model-override` CLI flags."""
    set_map: dict[str, str] = {}
    for raw in model_override or ():
        target, sep, model_id = raw.partition("=")
        if not sep:
            raise OpenDVError(
                f"Invalid --model-override '{raw}'; expected TARGET=MODEL.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        clean_target = target.strip()
        clean_model = model_id.strip()
        if clean_target not in VALID_MODEL_OVERRIDE_TARGETS:
            raise OpenDVError(
                f"Unknown model override target '{clean_target}'; "
                f"expected one of {sorted(VALID_MODEL_OVERRIDE_TARGETS)}.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        if not clean_model:
            raise OpenDVError(
                f"Model override for '{clean_target}' must not be empty.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        set_map[clean_target] = clean_model

    clear_targets: list[str] = []
    for raw_target in clear_model_override or ():
        clean_target = raw_target.strip()
        if clean_target not in VALID_MODEL_OVERRIDE_TARGETS:
            raise OpenDVError(
                f"Unknown model override target '{clean_target}'; "
                f"expected one of {sorted(VALID_MODEL_OVERRIDE_TARGETS)}.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        if clean_target in set_map:
            raise OpenDVError(
                f"Conflicting --model-override and --clear-model-override for '{clean_target}'.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        if clean_target not in clear_targets:
            clear_targets.append(clean_target)
    return set_map, clear_targets


def validate_clear_flags(
    clear: Sequence[ClearFieldOpt | ProjectClearFieldOpt] | None,
    *,
    max_turns: int | None,
    max_tokens: int | None,
    timeout_seconds: int | None,
    model_override: list[str] | None,
    clear_model_override: list[str] | None,
    include_glossary_in_all: bool = False,
) -> set[str]:
    """Expand `--clear` options and reject conflicting explicit setting flags."""
    raw_clears = {item.value for item in (clear or ())}
    all_fields = {"max-turns", "max-tokens", "timeout-seconds", "model-overrides"}
    if include_glossary_in_all:
        all_fields.add("glossary")
    expanded = all_fields if "all" in raw_clears else raw_clears
    scalar_vals: dict[str, int | None] = {
        "max-turns": max_turns,
        "max-tokens": max_tokens,
        "timeout-seconds": timeout_seconds,
    }
    for flag_key, val in scalar_vals.items():
        if flag_key in expanded and val is not None:
            raise OpenDVError(
                f"Cannot combine --{flag_key} with --clear {flag_key} or --clear all.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
    if "model-overrides" in expanded and (model_override or clear_model_override):
        raise OpenDVError(
            "Cannot combine --model-override/--clear-model-override with "
            "--clear model-overrides or --clear all.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    return expanded


def collect_updates(raw_fields: dict[str, Any]) -> dict[str, Any]:
    """Collect non-None CLI setting options, unwrapping `StrEnum` values."""
    out: dict[str, Any] = {}
    for key, val in raw_fields.items():
        if val is None:
            continue
        out[key] = val.value if isinstance(val, StrEnum) else val
    return out


def prepare_settings_mutation(
    raw_fields: dict[str, Any],
    *,
    max_turns: int | None,
    max_tokens: int | None,
    timeout_seconds: int | None,
    model_override: list[str] | None,
    clear_model_override: list[str] | None,
    clear: Sequence[ClearFieldOpt | ProjectClearFieldOpt] | None,
    include_glossary_in_all: bool = False,
    allow_empty_when_glossary: bool = False,
) -> tuple[dict[str, Any], dict[str, str], list[str], set[str]]:
    """Build validated update map, model overrides, and cleared field set."""
    updates = collect_updates(
        {
            **raw_fields,
            "max_turns": max_turns,
            "max_tokens": max_tokens,
            "timeout_seconds": timeout_seconds,
        }
    )
    set_map, clear_targets = parse_override_flags(model_override, clear_model_override)
    cleared = validate_clear_flags(
        clear,
        max_turns=max_turns,
        max_tokens=max_tokens,
        timeout_seconds=timeout_seconds,
        model_override=model_override,
        clear_model_override=clear_model_override,
        include_glossary_in_all=include_glossary_in_all,
    )
    if (
        not allow_empty_when_glossary
        and not updates
        and not set_map
        and not clear_targets
        and not cleared
    ):
        raise OpenDVError(
            "At least one setting flag must be provided.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    return updates, set_map, clear_targets, cleared


__all__ = [
    "CLEAR_SCALAR_MAP",
    "CegarPolicyFlag",
    "CegarPolicyOpt",
    "ClearFieldFlag",
    "ClearFieldOpt",
    "ClearModelOverrideFlag",
    "CriticTierFlag",
    "DbtDialectFlag",
    "DbtSqlDialectOpt",
    "DiscoveryModeFlag",
    "DiscoveryModeOpt",
    "DomainModeFlag",
    "DomainModeOpt",
    "HarnessProviderFlag",
    "HarnessProviderOpt",
    "MaxTokensFlag",
    "MaxTurnsFlag",
    "ModelOverrideFlag",
    "ModelTierOpt",
    "ProjectClearFieldFlag",
    "ProjectClearFieldOpt",
    "SecretBackendFlag",
    "SecretBackendOpt",
    "SecretPrecedenceFlag",
    "SecretPrecedenceOpt",
    "Stage1MaxConcurrencyFlag",
    "StructuredAdapterOpt",
    "TimeoutSecondsFlag",
    "collect_updates",
    "parse_override_flags",
    "prepare_settings_mutation",
    "validate_clear_flags",
]

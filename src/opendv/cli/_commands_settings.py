"""Workspace settings, connection profiles, and project settings CLI subcommands."""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import typer

from opendv.cli._client import CliClient
from opendv.cli._commands_profiles import StructuredAdapterOpt, profile_app
from opendv.cli.commands_core import ProjectOpt, run_cli_action
from opendv.cli.commands_model import apply_project_settings_cli, read_workspace_safe_text
from opendv.models import (
    VALID_MODEL_OVERRIDE_TARGETS,
    ErrorCode,
    OpenDVError,
    ProjectSettingsPatchReq,
    WorkspaceSettings,
)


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
ModelOverrideFlag = Annotated[
    list[str] | None,
    typer.Option("--model-override", help="Set TARGET=MODEL override (repeatable)."),
]
ClearModelOverrideFlag = Annotated[
    list[str] | None,
    typer.Option("--clear-model-override", help="Clear TARGET model override (repeatable)."),
]
ProjectClearFieldFlag = Annotated[
    list[ProjectClearFieldOpt] | None,
    typer.Option("--clear", help="Clear nullable project fields (repeatable)."),
]
ClearFieldFlag = Annotated[
    list[ClearFieldOpt] | None,
    typer.Option("--clear", help="Clear nullable fields (repeatable)."),
]

_CLEAR_SCALAR_MAP: dict[str, str] = {
    "max-turns": "max_turns",
    "max-tokens": "max_tokens",
    "timeout-seconds": "timeout_seconds",
}

settings_app = typer.Typer(
    name="settings",
    help="Inspect and update workspace settings.",
    no_args_is_help=True,
)
settings_app.add_typer(profile_app, name="profile")

project_settings_app = typer.Typer(
    name="settings",
    help="Inspect and update per-project execution settings.",
    no_args_is_help=True,
)


def _parse_override_flags(
    model_override: list[str] | None,
    clear_model_override: list[str] | None,
) -> tuple[dict[str, str], list[str]]:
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


def _validate_clear_flags(
    clear: Sequence[ClearFieldOpt | ProjectClearFieldOpt] | None,
    *,
    max_turns: int | None,
    max_tokens: int | None,
    timeout_seconds: int | None,
    model_override: list[str] | None,
    clear_model_override: list[str] | None,
    include_glossary_in_all: bool = False,
) -> set[str]:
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


def _collect_updates(raw_fields: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in raw_fields.items():
        if val is None:
            continue
        out[key] = val.value if isinstance(val, StrEnum) else val
    return out


def _prepare_settings_mutation(
    raw_fields: dict[str, Any],
    *,
    max_turns: int | None,
    max_tokens: int | None,
    timeout_seconds: int | None,
    model_override: list[str] | None,
    clear_model_override: list[str] | None,
    clear: Sequence[ClearFieldOpt | ProjectClearFieldOpt] | None,
    allow_empty: bool = False,
    include_glossary_in_all: bool = False,
) -> tuple[dict[str, Any], dict[str, str], list[str], set[str]]:
    updates = _collect_updates(
        {
            **raw_fields,
            "max_turns": max_turns,
            "max_tokens": max_tokens,
            "timeout_seconds": timeout_seconds,
        }
    )
    set_map, clear_targets = _parse_override_flags(model_override, clear_model_override)
    cleared = _validate_clear_flags(
        clear,
        max_turns=max_turns,
        max_tokens=max_tokens,
        timeout_seconds=timeout_seconds,
        model_override=model_override,
        clear_model_override=clear_model_override,
        include_glossary_in_all=include_glossary_in_all,
    )
    if not allow_empty and not updates and not set_map and not clear_targets and not cleared:
        raise OpenDVError(
            "At least one setting flag must be provided.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    return updates, set_map, clear_targets, cleared


@settings_app.command("show")
def settings_show(ctx: typer.Context) -> None:
    """Show persisted workspace settings."""
    run_cli_action(ctx, lambda c: c.get_settings())


@settings_app.command("set")
def settings_set(
    ctx: typer.Context,
    harness_provider: HarnessProviderFlag = None,
    cegar_policy: CegarPolicyFlag = None,
    v7_critic_tier: CriticTierFlag = None,
    dbt_sql_dialect: DbtDialectFlag = None,
    secret_backend: SecretBackendFlag = None,
    secret_precedence: SecretPrecedenceFlag = None,
    max_turns: MaxTurnsFlag = None,
    max_tokens: MaxTokensFlag = None,
    timeout_seconds: TimeoutSecondsFlag = None,
    model_override: ModelOverrideFlag = None,
    clear_model_override: ClearModelOverrideFlag = None,
    clear: ClearFieldFlag = None,
) -> None:
    """Update workspace-level defaults with strict schema validation."""

    def _run(client: CliClient) -> WorkspaceSettings:
        updates, set_map, clear_targets, cleared = _prepare_settings_mutation(
            {
                "harness_provider": harness_provider,
                "cegar_policy": cegar_policy,
                "v7_critic_tier": v7_critic_tier,
                "dbt_sql_dialect": dbt_sql_dialect,
                "secret_backend": secret_backend,
                "secret_precedence": secret_precedence,
            },
            max_turns=max_turns,
            max_tokens=max_tokens,
            timeout_seconds=timeout_seconds,
            model_override=model_override,
            clear_model_override=clear_model_override,
            clear=clear,
        )
        current = client.get_settings()
        merged = current.model_dump(mode="python")
        for flag_key, field_name in _CLEAR_SCALAR_MAP.items():
            if flag_key in cleared:
                merged[field_name] = None
        if "model-overrides" in cleared:
            merged["model_overrides"] = {}
        elif set_map or clear_targets:
            overrides = dict(merged.get("model_overrides") or {})
            for target in clear_targets:
                overrides.pop(target, None)
            overrides.update(set_map)
            merged["model_overrides"] = overrides
        merged.update(updates)
        if updates.get("cegar_policy") == "strict" and "v7_critic_tier" not in updates:
            merged["v7_critic_tier"] = "FRONTIER_CRITIC"
        updated = WorkspaceSettings.model_validate(merged)
        return client.update_settings(updated)

    run_cli_action(ctx, _run)


@settings_app.command("models")
def settings_models(
    ctx: typer.Context,
    provider: Annotated[
        HarnessProviderOpt | None,
        typer.Option("--provider", help="Provider id (defaults to active harness_provider)."),
    ] = None,
) -> None:
    """List offline default model suggestions for the active or specified provider."""

    def _run(client: CliClient) -> dict[str, Any]:
        target_provider = (
            provider.value if provider is not None else client.get_settings().harness_provider
        )
        readiness = client.get_agent_readiness()
        rec = next((p for p in readiness.providers if p.provider == target_provider), None)
        return {
            "provider": target_provider,
            "models": list(rec.available_models) if rec is not None else [],
        }

    run_cli_action(ctx, _run)


@settings_app.command("trust-workspace")
def settings_trust_workspace(
    ctx: typer.Context,
    path: Annotated[
        str, typer.Option("--path", help="Workspace directory path to trust or revoke.")
    ],
    revoke: Annotated[
        bool,
        typer.Option(
            "--revoke",
            help="Revoke workspace trust via POST /api/v1/settings/trusted-workspaces/revoke.",
        ),
    ] = False,
) -> None:
    """Approve or revoke SHA-256 hashes for `.opendv/agents/*/SKILL.md` overrides."""

    def _run(client: CliClient) -> WorkspaceSettings:
        if revoke:
            return client.revoke_trusted_workspace(path)
        return client.trust_workspace(path)

    run_cli_action(ctx, _run)


@project_settings_app.command("show")
def project_settings_show(ctx: typer.Context, project: ProjectOpt) -> None:
    """Show persisted execution settings snapshot for a project."""
    run_cli_action(ctx, lambda c: c.get_project(project).settings_snapshot)


@project_settings_app.command("set")
def project_settings_set(
    ctx: typer.Context,
    project: ProjectOpt,
    harness_provider: HarnessProviderFlag = None,
    cegar_policy: CegarPolicyFlag = None,
    v7_critic_tier: CriticTierFlag = None,
    dbt_sql_dialect: DbtDialectFlag = None,
    secret_precedence: SecretPrecedenceFlag = None,
    max_turns: MaxTurnsFlag = None,
    max_tokens: MaxTokensFlag = None,
    timeout_seconds: TimeoutSecondsFlag = None,
    discovery_mode: DiscoveryModeFlag = None,
    model_override: ModelOverrideFlag = None,
    clear_model_override: ClearModelOverrideFlag = None,
    glossary: Annotated[
        Path | None,
        typer.Option("--glossary", help="Path to YAML glossary file to persist on the project."),
    ] = None,
    glossary_label: Annotated[
        str | None,
        typer.Option("--glossary-label", help="Optional display label for --glossary."),
    ] = None,
    clear: ProjectClearFieldFlag = None,
    pref: Annotated[
        list[str] | None,
        typer.Option("--pref", help="Repeatable ModelingPreferences key=value update."),
    ] = None,
    hints_file: Annotated[
        Path | None,
        typer.Option("--hints-file", help="Path to business context hints file."),
    ] = None,
    hints_text: Annotated[
        str | None,
        typer.Option("--hints-text", help="Inline business context hints text."),
    ] = None,
    proving_sample_rows: Annotated[
        int | None,
        typer.Option("--proving-sample-rows", help="Proving sample row limit (1..5000)."),
    ] = None,
    real_row_proving: Annotated[
        bool | None,
        typer.Option(
            "--real-row-proving/--no-real-row-proving",
            help="Toggle Step 2/3 real-row proving capture.",
        ),
    ] = None,
) -> None:
    """Atomically patch per-project execution, modeling, hints, proving, or glossary settings."""

    def _run(client: CliClient) -> Any:
        if glossary_label is not None and glossary is None:
            raise OpenDVError(
                "--glossary-label requires --glossary.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        has_modeling = any(
            v is not None
            for v in (pref, hints_file, hints_text, proving_sample_rows, real_row_proving)
        )
        patch_dict, set_map, clear_targets, cleared = _prepare_settings_mutation(
            {
                "harness_provider": harness_provider,
                "cegar_policy": cegar_policy,
                "v7_critic_tier": v7_critic_tier,
                "dbt_sql_dialect": dbt_sql_dialect,
                "secret_precedence": secret_precedence,
                "discovery_mode": discovery_mode,
            },
            max_turns=max_turns,
            max_tokens=max_tokens,
            timeout_seconds=timeout_seconds,
            model_override=model_override,
            clear_model_override=clear_model_override,
            clear=clear,
            allow_empty=has_modeling or glossary is not None,
            include_glossary_in_all=True,
        )
        if "glossary" in cleared and (glossary is not None or glossary_label is not None):
            raise OpenDVError(
                "Cannot combine --glossary/--glossary-label with --clear glossary or --clear all.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        for flag_key, field_name in _CLEAR_SCALAR_MAP.items():
            if flag_key in cleared:
                patch_dict[field_name] = None
        if "model-overrides" in cleared:
            patch_dict["model_overrides"] = None
        elif set_map or clear_targets:
            ovr_patch: dict[str, str | None] = {target: None for target in clear_targets}
            ovr_patch.update(set_map)
            patch_dict["model_overrides"] = ovr_patch
        if "glossary" in cleared:
            patch_dict["glossary_yaml"] = None
        elif glossary is not None:
            ws_root = getattr(client, "workspace_root", None) or Path.cwd()
            _, glossary_yaml = read_workspace_safe_text(
                glossary,
                workspace_root=ws_root,
                label="--glossary",
                max_bytes=2_097_152,
            )
            patch_dict["glossary_yaml"] = glossary_yaml
            if glossary_label is not None:
                patch_dict["glossary_label"] = glossary_label
        if has_modeling:
            return apply_project_settings_cli(
                client,
                project,
                pref=pref,
                hints_file=hints_file,
                hints_text=hints_text,
                proving_sample_rows=proving_sample_rows,
                real_row_proving=real_row_proving,
                extra_updates=patch_dict or None,
            )
        patch = ProjectSettingsPatchReq.model_validate(patch_dict)
        return client.update_project_settings(project, patch)

    run_cli_action(ctx, _run)


__all__ = [
    "StructuredAdapterOpt",
    "profile_app",
    "project_settings_app",
    "settings_app",
]

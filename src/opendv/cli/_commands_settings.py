"""Workspace settings, connection profiles, and project settings CLI subcommands."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

import typer

from opendv.cli._client import CliClient
from opendv.cli._commands_profiles import StructuredAdapterOpt, profile_app
from opendv.cli._commands_settings_helpers import (
    CLEAR_SCALAR_MAP,
    CegarPolicyFlag,
    ClearFieldFlag,
    ClearModelOverrideFlag,
    CriticTierFlag,
    DbtDialectFlag,
    DiscoveryModeFlag,
    DomainModeFlag,
    HarnessProviderFlag,
    HarnessProviderOpt,
    MaxTokensFlag,
    MaxTurnsFlag,
    ModelOverrideFlag,
    ProjectClearFieldFlag,
    SecretBackendFlag,
    SecretPrecedenceFlag,
    Stage1MaxConcurrencyFlag,
    TimeoutSecondsFlag,
    prepare_settings_mutation,
)
from opendv.cli.commands_core import ProjectOpt, run_cli_action
from opendv.cli.commands_model import apply_project_settings_cli, read_workspace_safe_text
from opendv.models import (
    ErrorCode,
    OpenDVError,
    ProjectSettingsPatchReq,
    WorkspaceSettings,
)

_CLEAR_SCALAR_MAP = CLEAR_SCALAR_MAP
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
    stage1_max_concurrency: Stage1MaxConcurrencyFlag = None,
    model_override: ModelOverrideFlag = None,
    clear_model_override: ClearModelOverrideFlag = None,
    clear: ClearFieldFlag = None,
) -> None:
    """Update workspace-level defaults with strict schema validation."""

    def _run(client: CliClient) -> WorkspaceSettings:
        updates, set_map, clear_targets, cleared = prepare_settings_mutation(
            {
                "harness_provider": harness_provider,
                "cegar_policy": cegar_policy,
                "v7_critic_tier": v7_critic_tier,
                "dbt_sql_dialect": dbt_sql_dialect,
                "secret_backend": secret_backend,
                "secret_precedence": secret_precedence,
                "stage1_max_concurrency": stage1_max_concurrency,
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
        for flag_key, field_name in CLEAR_SCALAR_MAP.items():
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
    domain_mode: DomainModeFlag = None,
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
    auto_approve_ocr: Annotated[
        bool | None,
        typer.Option(
            "--auto-approve-ocr/--no-auto-approve-ocr",
            help="Auto-approve and run local Tesseract OCR for scanned pages.",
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
        patch_dict, set_map, clear_targets, cleared = prepare_settings_mutation(
            {
                "harness_provider": harness_provider,
                "cegar_policy": cegar_policy,
                "v7_critic_tier": v7_critic_tier,
                "dbt_sql_dialect": dbt_sql_dialect,
                "secret_precedence": secret_precedence,
                "discovery_mode": discovery_mode,
                "domain_mode": domain_mode,
                "auto_approve_ocr": auto_approve_ocr,
            },
            max_turns=max_turns,
            max_tokens=max_tokens,
            timeout_seconds=timeout_seconds,
            model_override=model_override,
            clear_model_override=clear_model_override,
            clear=clear,
            allow_empty_when_glossary=has_modeling or glossary is not None,
            include_glossary_in_all=True,
        )
        if "glossary" in cleared and (glossary is not None or glossary_label is not None):
            raise OpenDVError(
                "Cannot combine --glossary/--glossary-label with --clear glossary or --clear all.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        for flag_key, field_name in CLEAR_SCALAR_MAP.items():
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

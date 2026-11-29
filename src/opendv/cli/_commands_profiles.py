"""User-global saved connection profile CLI subcommands."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any

import typer

from opendv.cli._client import CliClient
from opendv.cli._output import coerce_option_dict, parse_json_arg
from opendv.cli.commands_core import SecretRefsOpt, run_cli_action
from opendv.models import (
    ConnectorConfigPayload,
    ErrorCode,
    OpenDVError,
    SourceInspectReq,
)


class StructuredAdapterOpt(StrEnum):
    """Supported structured connector adapter IDs for connection profiles."""

    SQLITE = "sqlite"
    DUCKDB = "duckdb"
    PARQUET = "parquet"
    CSV = "csv"
    XLSX = "xlsx"
    DATABRICKS_UC = "databricks_uc"


profile_app = typer.Typer(
    name="profile",
    help="Manage user-global saved connection profiles.",
    no_args_is_help=True,
)


@profile_app.command("list")
def settings_profile_list(ctx: typer.Context) -> None:
    """List user-global saved connection profiles."""
    run_cli_action(ctx, lambda c: c.get_settings().connection_profiles)


@profile_app.command("set")
def settings_profile_set(
    ctx: typer.Context,
    name: Annotated[str, typer.Option("--name", help="Unique connection profile name.")],
    adapter: Annotated[
        StructuredAdapterOpt,
        typer.Option("--adapter", help="Structured connector adapter identifier."),
    ],
    display_name: Annotated[
        str | None,
        typer.Option("--display-name", help="Human-readable label (defaults to --name)."),
    ] = None,
    uri: Annotated[
        str | None,
        typer.Option(
            "--uri",
            help="Source path or host URI (optional for databricks_uc when options.host is set).",
        ),
    ] = None,
    options_json: Annotated[
        str | None,
        typer.Option("--options-json", help="Connector options JSON object or file path."),
    ] = None,
    secret_ref: SecretRefsOpt = None,
    selected_tables: Annotated[
        list[str] | None,
        typer.Option("--selected-tables", help="Selected table filter (repeatable)."),
    ] = None,
    timeout_seconds: Annotated[
        int,
        typer.Option("--timeout-seconds", help="Profile inspection timeout in seconds."),
    ] = 30,
) -> None:
    """Create or replace a named user-global connection profile."""

    def _run(client: CliClient) -> dict[str, Any]:
        clean_name = name.strip()
        if not clean_name:
            raise OpenDVError(
                "Profile --name must not be blank.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        opts_raw = parse_json_arg(options_json, label="--options-json", expect_type=dict)
        opts = coerce_option_dict(opts_raw, label="--options-json")
        clean_uri = (uri or "").strip()
        adapter_id = adapter.value
        if adapter_id == "databricks_uc":
            host_val = opts.get("host")
            if not clean_uri and not (isinstance(host_val, str) and host_val.strip()):
                raise OpenDVError(
                    "databricks_uc profile requires --uri or a non-empty string options.host.",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                )
        elif not clean_uri:
            raise OpenDVError(
                f"Adapter '{adapter_id}' requires a non-empty --uri.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )

        clean_label = display_name.strip() if display_name and display_name.strip() else clean_name
        payload = ConnectorConfigPayload(
            adapter_id=adapter_id,
            display_name=clean_label,
            uri_or_path=clean_uri,
            options=opts,
            secret_refs=list(secret_ref or ()),
            selected_tables=list(selected_tables) if selected_tables is not None else None,
            profile_timeout_seconds=timeout_seconds,
        )
        settings = client.get_settings()
        profiles = dict(settings.connection_profiles)
        profiles[clean_name] = payload
        updated = settings.model_copy(update={"connection_profiles": profiles})
        saved = client.update_settings(updated)
        return {"name": clean_name, "profile": saved.connection_profiles[clean_name]}

    run_cli_action(ctx, _run)


@profile_app.command("delete")
def settings_profile_delete(
    ctx: typer.Context,
    name: Annotated[str, typer.Option("--name", help="Connection profile name to delete.")],
) -> None:
    """Delete a saved user-global connection profile."""

    def _run(client: CliClient) -> dict[str, Any]:
        clean_name = name.strip()
        settings = client.get_settings()
        if clean_name not in settings.connection_profiles:
            raise OpenDVError(
                f"Connection profile '{clean_name}' not found.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        profiles = dict(settings.connection_profiles)
        profiles.pop(clean_name)
        client.update_settings(settings.model_copy(update={"connection_profiles": profiles}))
        return {"deleted": True, "name": clean_name}

    run_cli_action(ctx, _run)


@profile_app.command("test")
def settings_profile_test(
    ctx: typer.Context,
    name: Annotated[str, typer.Option("--name", help="Connection profile name to test.")],
) -> None:
    """Inspect and validate a saved connection profile via `sources/inspect`."""

    def _run(client: CliClient) -> Any:
        clean_name = name.strip()
        settings = client.get_settings()
        profile = settings.connection_profiles.get(clean_name)
        if profile is None:
            raise OpenDVError(
                f"Connection profile '{clean_name}' not found.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        opts = dict(profile.options)
        uri_or_path = profile.uri_or_path.strip()
        if profile.adapter_id == "databricks_uc":
            raw_host = opts.get("host")
            host_str = raw_host.strip() if isinstance(raw_host, str) else ""
            target = uri_or_path or host_str
            if target and "://" not in target:
                target = f"https://{target}"
            if not host_str and target:
                opts["host"] = target
            uri_or_path = target
        req = SourceInspectReq(
            kind=profile.adapter_id,
            uri_or_path=uri_or_path,
            options=opts,
            secret_refs=list(profile.secret_refs),
        )
        return client.inspect_source(req)

    run_cli_action(ctx, _run)


__all__ = [
    "StructuredAdapterOpt",
    "profile_app",
    "settings_profile_delete",
    "settings_profile_list",
    "settings_profile_set",
    "settings_profile_test",
]

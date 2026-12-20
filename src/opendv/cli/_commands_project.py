"""Project lifecycle, verification, wave, and lease CLI subcommands."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from opendv.cli._client import CliClient
from opendv.cli._commands_registry import project_mount_app
from opendv.cli._commands_settings_helpers import DomainModeOpt
from opendv.cli._output import read_text_arg
from opendv.cli.commands_core import ProjectOpt, run_cli_action
from opendv.models import ErrorCode, OpenDVError, ProjectInitReq

project_app = typer.Typer(
    name="project",
    help="Create, inspect, verify, export, import, and manage Open-DV projects.",
    no_args_is_help=True,
)
project_wave_app = typer.Typer(
    name="wave",
    help="Inspect and seal modeling waves.",
    no_args_is_help=True,
)
project_lease_app = typer.Typer(
    name="lease",
    help="Inspect and release runtime leases.",
    no_args_is_help=True,
)
project_app.add_typer(project_wave_app, name="wave")
project_app.add_typer(project_lease_app, name="lease")
project_app.add_typer(project_mount_app, name="mount")


@project_app.command("init")
def project_init(
    ctx: typer.Context,
    project: ProjectOpt,
    namespace: Annotated[str, typer.Option("--namespace", help="Domain namespace URI/slug.")],
    starter_pack: Annotated[str | None, typer.Option("--starter-pack")] = None,
    workspace_seed: Annotated[str | None, typer.Option("--workspace-seed")] = None,
    baseline: Annotated[
        str | None, typer.Option("--baseline", help="Baseline ontology file.")
    ] = None,
    baseline_format: Annotated[str, typer.Option("--baseline-format")] = "yaml",
    domain_mode: Annotated[
        DomainModeOpt,
        typer.Option(
            "--domain-mode",
            help="Project domain grounding mode: fibo, glossary, or arbitrary.",
        ),
    ] = DomainModeOpt.FIBO,
) -> None:
    """Initialize a new Open-DV project."""

    def _run(client: CliClient) -> object:
        baseline_content = read_text_arg(baseline, label="--baseline") if baseline else None
        req = ProjectInitReq(
            project_id=project,
            domain_namespace=namespace,
            starter_pack_id=starter_pack,
            workspace_seed_id=workspace_seed,
            baseline_content=baseline_content,
            baseline_format=baseline_format,  # type: ignore[arg-type]
            domain_mode=domain_mode.value,
        )
        return client.init_project(req)

    run_cli_action(ctx, _run)


@project_app.command("list")
def project_list(ctx: typer.Context) -> None:
    """List all projects in the workspace."""
    run_cli_action(ctx, lambda c: c.list_projects())


@project_app.command("show")
def project_show(ctx: typer.Context, project: ProjectOpt) -> None:
    """Show full metadata for one project."""
    run_cli_action(ctx, lambda c: c.get_project(project))


@project_app.command("runs")
def project_runs(
    ctx: typer.Context,
    project: ProjectOpt,
    step: Annotated[
        str | None,
        typer.Option("--step", help="Optional workflow step filter: step4 or step6."),
    ] = None,
) -> None:
    """List Step 4 / Step 6 runs recorded for a project."""

    def _run(client: CliClient) -> object:
        if step is not None and step not in ("step4", "step6"):
            raise OpenDVError(
                f"Invalid --step '{step}'; expected step4 or step6.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        return client.list_runs(project, step=step)

    run_cli_action(ctx, _run)


@project_app.command("delete")
def project_delete(
    ctx: typer.Context,
    project: ProjectOpt,
    allow_corrupt: Annotated[
        bool,
        typer.Option(
            "--allow-corrupt",
            help="Quarantine project folder directly if project.sqlite is corrupt or missing.",
        ),
    ] = False,
) -> None:
    """Delete a project cleanly (or quarantine corrupt state with --allow-corrupt)."""
    run_cli_action(ctx, lambda c: c.delete_project(project, allow_corrupt=allow_corrupt))


@project_app.command("export")
def project_export(
    ctx: typer.Context,
    project: ProjectOpt,
    out: Annotated[Path, typer.Option("--out", help="Output `.opendv.zip` bundle path.")],
    full_demo: Annotated[
        bool, typer.Option("--full-demo", help="Include raw sources in export bundle.")
    ] = False,
) -> None:
    """Export a project bundle (`core_project_state` by default)."""
    run_cli_action(ctx, lambda c: c.export_project(project, out_path=out, full_demo=full_demo))


@project_app.command("import")
def project_import(
    ctx: typer.Context,
    bundle_zip: Annotated[Path, typer.Argument(help="Path to `.opendv.zip` archive.")],
    conflict: Annotated[str, typer.Option("--conflict", help="fail, rename, or replace.")] = "fail",
    trust_workspace: Annotated[
        bool, typer.Option("--trust-workspace", help="Opt-in to trust embedded workspace agents.")
    ] = False,
) -> None:
    """Import a signed `.opendv.zip` project bundle."""
    run_cli_action(
        ctx,
        lambda c: c.import_project(
            bundle_zip, conflict=conflict, trust_workspace=trust_workspace
        ),
    )


@project_app.command("verify")
def project_verify(ctx: typer.Context, project: ProjectOpt) -> None:
    """Verify project SQLite integrity, wave invariants, JCS digests, and attachments."""
    run_cli_action(ctx, lambda c: c.verify_project(project))


@project_wave_app.command("list")
def project_wave_list(ctx: typer.Context, project: ProjectOpt) -> None:
    """List waves for a project."""
    run_cli_action(ctx, lambda c: c.list_waves(project))


@project_wave_app.command("show")
def project_wave_show(
    ctx: typer.Context,
    project: ProjectOpt,
    wave: Annotated[str, typer.Option("--wave", help="Wave identifier.")],
) -> None:
    """Show wave details and pinned artifact revisions."""
    run_cli_action(ctx, lambda c: c.get_wave_detail(project, wave))


@project_wave_app.command("seal")
def project_wave_seal(
    ctx: typer.Context,
    project: ProjectOpt,
    wave: Annotated[
        str | None,
        typer.Option("--wave", help="Optional wave identifier (defaults to active OPEN wave)."),
    ] = None,
) -> None:
    """Seal an active CERTIFIED OPEN wave."""
    run_cli_action(ctx, lambda c: c.seal_wave(project, wave_id=wave))


@project_lease_app.command("list")
def project_lease_list(ctx: typer.Context, project: ProjectOpt) -> None:
    """List active runtime leases for a project."""
    run_cli_action(ctx, lambda c: c.list_leases(project))


@project_lease_app.command("release")
def project_lease_release(
    ctx: typer.Context,
    project: ProjectOpt,
    lease_key: Annotated[str, typer.Option("--lease-key", help="Lease key to force-release.")],
    reason: Annotated[str, typer.Option("--reason", help="Audit reason for force-release.")] = "",
) -> None:
    """Force-release a runtime lease and record an audit entry when healthy."""
    run_cli_action(
        ctx,
        lambda c: c.force_release_lease(project, lease_key=lease_key, reason=reason),
    )


__all__ = ["project_app", "project_lease_app", "project_wave_app"]

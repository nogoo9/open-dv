"""Stateless CLI subcommands for bundled public Agent Skills: `opendv skills {list, export}`."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

import typer
from pydantic import ValidationError

from opendv.cli._output import (
    CLICK_EXCEPTION_TYPES,
    CliGlobalOptions,
    CliHandledError,
    coerce_cli_error,
    render_error,
    render_success,
)
from opendv.models import ErrorCode, OpenDVError

_SKILLS_HANDLED_EXC_TYPES: tuple[type[BaseException], ...] = (
    CliHandledError,
    OpenDVError,
    ValidationError,
    ValueError,
    OSError,
    RuntimeError,
    TypeError,
    *CLICK_EXCEPTION_TYPES,
)

skills_app = typer.Typer(
    name="skills",
    help="List and export bundled Open-DV Agent Skills.",
    no_args_is_help=True,
)


def _run_skills_action(
    ctx: typer.Context,
    action: Callable[[], Any],
    *,
    plain_formatter: Callable[[Any], str],
) -> None:
    obj = ctx.obj
    opts = obj if isinstance(obj, CliGlobalOptions) else CliGlobalOptions()
    try:
        result = action()
    except _SKILLS_HANDLED_EXC_TYPES as exc:
        err, data, instance = coerce_cli_error(exc)
        exit_code = render_error(err, json_mode=opts.json_mode, instance=instance, data=data)
        raise typer.Exit(code=exit_code) from exc
    render_success(result, json_mode=opts.json_mode, plain_text=plain_formatter(result))


@skills_app.command("list")
def skills_list(ctx: typer.Context) -> None:
    """List bundled public Open-DV Agent Skills and their reference files."""
    from opendv.service.skills_svc import list_bundled_skills

    def _fmt(items: list[dict[str, Any]]) -> str:
        return "\n".join(
            f"{item['name']} (refs={len(item.get('references') or ())})" for item in items
        )

    _run_skills_action(ctx, list_bundled_skills, plain_formatter=_fmt)


@skills_app.command("export")
def skills_export(
    ctx: typer.Context,
    skill: Annotated[
        list[str] | None,
        typer.Option("--skill", help="Specific skill name(s) to export (repeatable)."),
    ] = None,
    target: Annotated[
        str,
        typer.Option(
            "--target",
            help="Destination layout: agents (.agents/skills), claude (.claude/skills), cursor.",
        ),
    ] = "agents",
    dest_dir: Annotated[
        Path | None,
        typer.Option("--dir", help="Explicit destination directory overriding --target."),
    ] = None,
    force: Annotated[
        bool,
        typer.Option("--force", help="Overwrite existing destination skill files."),
    ] = False,
) -> None:
    """Export bundled public Agent Skills into a workspace or agent directory."""
    from opendv.service.skills_svc import SkillExportTarget, export_bundled_skills

    if target not in ("agents", "claude", "cursor"):
        err = OpenDVError(
            f"Invalid --target '{target}'; expected agents, claude, or cursor.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
        obj = ctx.obj
        opts = obj if isinstance(obj, CliGlobalOptions) else CliGlobalOptions()
        exit_code = render_error(err, json_mode=opts.json_mode)
        raise typer.Exit(code=exit_code)

    typed_target: SkillExportTarget = target  # type: ignore[assignment]
    _run_skills_action(
        ctx,
        lambda: export_bundled_skills(
            dest_dir=dest_dir,
            target=typed_target,
            skills=skill,
            force=force,
        ),
        plain_formatter=lambda res: (
            f"Exported {len(res['exported_skills'])} skill(s) "
            f"({res['file_count']} files) to {res['destination']}"
        ),
    )


__all__ = ["skills_app"]

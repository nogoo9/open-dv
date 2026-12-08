"""Stage 3 live preview and modeling decision CLI subcommands (`vault preview`, ...)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, cast

import typer

from opendv.cli.commands_core import ProjectOpt, run_cli_action
from opendv.models import ErrorCode, OpenDVError, VaultZoneId
from opendv.models.wire_dtos_vault import VaultRunPreviewResp

if TYPE_CHECKING:
    from opendv.cli._client import CliClient

_VALID_ZONES: frozenset[str] = frozenset({"Z0", "Z1", "Z2", "Z3", "Z4"})


def _fmt_vault_preview(res: VaultRunPreviewResp) -> str:
    lines = [
        f"Live Draft Preview | run={res.run_id} | attempt={res.attempt}/{res.max_attempts} | "
        f"energy_e={res.energy_e} | v1_v6_fail={res.v1_v6_fail_count} | "
        f"v6b_fail={res.v6b_fail_count} | v7_score={res.v7_score}",
        f"Zones: {res.zone_counts} | Entities: {len(res.entities)}/{res.page.total} | "
        f"Lineage: {len(res.lineage.nodes)}/{res.lineage.total_nodes} nodes "
        f"(focus={res.lineage.focus_entity}, truncated={res.lineage.truncated})",
    ]
    for item in res.entities:
        lines.append(f"  [{item.zone}/{item.dv_role}] {item.entity_name} ({item.col_count} cols)")
    return "\n".join(lines)


def vault_preview(
    ctx: typer.Context,
    project: ProjectOpt,
    run: Annotated[str, typer.Option("--run", help="Step 6 run identifier.")],
    zone: Annotated[str | None, typer.Option("--zone", help="Zone Z0..Z4 filter.")] = None,
    q: Annotated[str | None, typer.Option("--q", help="Search query.")] = None,
    limit: Annotated[int, typer.Option("--limit", help="Page size (1..200).")] = 50,
    offset: Annotated[int, typer.Option("--offset", help="Pagination offset.")] = 0,
    focus_entity: Annotated[
        str | None, typer.Option("--focus-entity", help="Focus entity name for lineage slice.")
    ] = None,
) -> None:
    """Inspect read-only live draft preview for an active or paused Step 6 run."""

    def _run(client: CliClient) -> VaultRunPreviewResp:
        eff_zone: VaultZoneId | None = None
        if zone is not None:
            cleaned = zone.strip().upper()
            if cleaned not in _VALID_ZONES:
                raise OpenDVError(
                    f"Invalid --zone '{zone}'; expected one of Z0..Z4.",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                )
            eff_zone = cast(VaultZoneId, cleaned)
        return client.get_vault_run_preview(
            project,
            run,
            zone=eff_zone,
            q=q,
            limit=limit,
            offset=offset,
            focus_entity=focus_entity,
        )

    run_cli_action(ctx, _run, plain_formatter=_fmt_vault_preview)


__all__ = ["vault_preview"]

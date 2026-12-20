"""Stage 3 preview and modeling decision CLI subcommands (`vault preview`, `vault decisions`)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, cast

import typer

from opendv.cli.commands_core import ProjectOpt, run_cli_action
from opendv.models import ErrorCode, OpenDVError, VaultZoneId
from opendv.models.modeling_decisions import (
    ModelingDecisionCreateReq,
    ModelingDecisionPatchReq,
    ModelingDecisionsListResp,
    ModelingDecisionStatus,
    ProjectModelingDecision,
)
from opendv.models.wire_dtos_vault import VaultRunPreviewResp

if TYPE_CHECKING:
    from opendv.cli._client import CliClient

_VALID_ZONES: frozenset[str] = frozenset({"Z0", "Z1", "Z2", "Z3", "Z4"})
_VALID_DECISION_STATUSES: frozenset[str] = frozenset({"ACTIVE", "REVOKED", "SUPERSEDED"})

decisions_app = typer.Typer(
    name="decisions",
    help="List, create, revise, and revoke durable project modeling decisions.",
    no_args_is_help=True,
)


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


def _fmt_decision(dec: ProjectModelingDecision) -> str:
    direction = dec.custom_direction or dec.selected_option_label or dec.selected_option_id or ""
    lines = [
        f"[{dec.status}] {dec.decision_id} | {dec.title} "
        f"(origin={dec.origin}, risk={dec.risk_category or 'general'})",
    ]
    if direction:
        lines.append(f"  Direction: {direction}")
    if dec.rationale:
        lines.append(f"  Rationale: {dec.rationale}")
    scopes: list[str] = []
    if dec.scope_entities:
        scopes.append(f"entities={', '.join(dec.scope_entities)}")
    if dec.scope_tables:
        scopes.append(f"tables={', '.join(dec.scope_tables)}")
    if dec.scope_concepts:
        scopes.append(f"concepts={', '.join(dec.scope_concepts)}")
    lines.append(f"  Scope: {'; '.join(scopes) if scopes else 'global'}")
    if dec.linked_waiver_ids:
        lines.append(f"  Linked waivers: {', '.join(dec.linked_waiver_ids)}")
    if dec.superseded_by:
        lines.append(f"  Superseded by: {dec.superseded_by}")
    return "\n".join(lines)


def _fmt_decisions_list(res: ModelingDecisionsListResp) -> str:
    header = (
        f"Modeling Decisions ({len(res.items)} items, wave={res.open_wave_id}, "
        f"tokens={res.active_prompt_tokens}/{res.token_budget_cap}"
    )
    if res.overflow_dropped_count > 0:
        header += f", overflow_dropped={res.overflow_dropped_count}"
    header += "):"
    lines = [header]
    if not res.items:
        lines.append("  (no modeling decisions)")
        return "\n".join(lines)
    for item in res.items:
        lines.append(_fmt_decision(item))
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
    max_inline_bytes: Annotated[
        int, typer.Option("--max-inline-bytes", help="Max inline JSON payload bytes.")
    ] = 262_144,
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
            max_inline_bytes=max_inline_bytes,
        )

    run_cli_action(ctx, _run, plain_formatter=_fmt_vault_preview)


@decisions_app.command("list")
def vault_decisions_list(
    ctx: typer.Context,
    project: ProjectOpt,
    status: Annotated[
        str | None, typer.Option("--status", help="Filter by ACTIVE, REVOKED, or SUPERSEDED.")
    ] = None,
    wave: Annotated[
        str | None, typer.Option("--wave", help="Filter by wave identifier.")
    ] = None,
) -> None:
    """List durable modeling decisions and prompt token-budget usage."""

    def _run(client: CliClient) -> ModelingDecisionsListResp:
        eff_status: ModelingDecisionStatus | None = None
        if status is not None:
            cleaned = status.strip().upper()
            if cleaned not in _VALID_DECISION_STATUSES:
                raise OpenDVError(
                    f"Invalid --status '{status}'; expected ACTIVE, REVOKED, or SUPERSEDED.",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                )
            eff_status = cast(ModelingDecisionStatus, cleaned)
        return client.list_modeling_decisions(project, status=eff_status, wave_id=wave)

    run_cli_action(ctx, _run, plain_formatter=_fmt_decisions_list)


@decisions_app.command("create")
def vault_decisions_create(
    ctx: typer.Context,
    project: ProjectOpt,
    title: Annotated[str, typer.Option("--title", help="Concise modeling decision title.")],
    direction: Annotated[
        str, typer.Option("--direction", help="Binding modeling direction for synthesis.")
    ],
    rationale: Annotated[
        str | None, typer.Option("--rationale", help="Optional business rationale.")
    ] = None,
    risk_category: Annotated[
        str, typer.Option("--risk-category", help="Optional risk category tag.")
    ] = "general",
    scope_entity: Annotated[
        list[str] | None,
        typer.Option("--scope-entity", help="Target Vault entity name (repeatable)."),
    ] = None,
    scope_table: Annotated[
        list[str] | None,
        typer.Option("--scope-table", help="Target source table ID (repeatable)."),
    ] = None,
    scope_concept: Annotated[
        list[str] | None,
        typer.Option("--scope-concept", help="Target ontology concept name (repeatable)."),
    ] = None,
) -> None:
    """Create a durable manual Steward modeling decision."""

    def _run(client: CliClient) -> ProjectModelingDecision:
        req = ModelingDecisionCreateReq(
            title=title,
            custom_direction=direction,
            rationale=rationale,
            risk_category=risk_category,
            scope_entities=list(scope_entity or []),
            scope_tables=list(scope_table or []),
            scope_concepts=list(scope_concept or []),
        )
        return client.create_modeling_decision(project, req)

    run_cli_action(ctx, _run, plain_formatter=_fmt_decision)


@decisions_app.command("revise")
def vault_decisions_revise(
    ctx: typer.Context,
    decision_id: Annotated[str, typer.Argument(help="Decision identifier to revise.")],
    project: ProjectOpt,
    direction: Annotated[
        str, typer.Option("--direction", help="Updated binding modeling direction.")
    ],
    title: Annotated[
        str | None, typer.Option("--title", help="Optional updated short decision title.")
    ] = None,
    rationale: Annotated[
        str | None, typer.Option("--rationale", help="Updated business rationale.")
    ] = None,
    scope_entity: Annotated[
        list[str] | None,
        typer.Option("--scope-entity", help="Replacement Vault entity scope (repeatable)."),
    ] = None,
    scope_table: Annotated[
        list[str] | None,
        typer.Option("--scope-table", help="Replacement source table scope (repeatable)."),
    ] = None,
    scope_concept: Annotated[
        list[str] | None,
        typer.Option("--scope-concept", help="Replacement concept scope (repeatable)."),
    ] = None,
) -> None:
    """Revise an ACTIVE decision, superseding it with a new ACTIVE decision."""

    def _run(client: CliClient) -> ProjectModelingDecision:
        req = ModelingDecisionPatchReq(
            action="revise",
            title=title,
            custom_direction=direction,
            rationale=rationale,
            scope_entities=list(scope_entity) if scope_entity is not None else None,
            scope_tables=list(scope_table) if scope_table is not None else None,
            scope_concepts=list(scope_concept) if scope_concept is not None else None,
        )
        return client.patch_modeling_decision(project, decision_id, req)

    run_cli_action(ctx, _run, plain_formatter=_fmt_decision)


@decisions_app.command("revoke")
def vault_decisions_revoke(
    ctx: typer.Context,
    decision_id: Annotated[str, typer.Argument(help="Decision identifier to revoke.")],
    project: ProjectOpt,
) -> None:
    """Revoke an ACTIVE project modeling decision."""
    req = ModelingDecisionPatchReq(action="revoke")
    run_cli_action(
        ctx,
        lambda c: c.patch_modeling_decision(project, decision_id, req),
        plain_formatter=_fmt_decision,
    )


__all__ = [
    "decisions_app",
    "vault_decisions_create",
    "vault_decisions_list",
    "vault_decisions_revise",
    "vault_decisions_revoke",
    "vault_preview",
]

"""Dual-mode CLI subcommands for Vault Lock-In & Structural Constraints (`opendv constraints`)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, get_args

import typer

from opendv.cli._client_analysis import validate_dual_mode_analysis_args
from opendv.cli.commands_core import run_cli_action
from opendv.models.constraints import (
    ConstraintDomain,
    ConstraintKind,
    ConstraintsSpecResp,
    VaultConstraintsResp,
)
from opendv.models.diagnostics import ConstraintSeverity
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.service.vault_analysis_svc import VaultAnalysisService

if TYPE_CHECKING:
    from opendv.cli._client import CliClient

_VALID_KINDS: frozenset[str] = frozenset(get_args(ConstraintKind))
_VALID_DOMAINS: frozenset[str] = frozenset(get_args(ConstraintDomain))
_VALID_SEVERITIES: frozenset[str] = frozenset(get_args(ConstraintSeverity))

constraints_app = typer.Typer(
    name="constraints",
    help="Inspect Data Vault 2.0 lock-in constraints, blast radius tiers, and EVO-01..08 specs.",
    no_args_is_help=True,
)


def _normalize_choice(raw: str | None, valid: frozenset[str], flag: str) -> Any:
    if raw is None:
        return None
    cleaned = raw.strip().upper()
    if cleaned not in valid:
        raise OpenDVError(
            f"Invalid {flag} '{raw}'; expected one of {', '.join(sorted(valid))}.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    return cleaned


def _fmt_constraints_spec(res: ConstraintsSpecResp) -> str:
    lines = [
        f"Constraints Spec v{res.schema_version} | domains={len(res.domains)} | "
        f"rules={len(res.rules)} | evo={len(res.evo_catalog)}"
    ]
    for rule in res.rules:
        lines.append(
            f"  {rule['rule_id']} [{rule['severity']}/{rule['blast_radius']}] "
            f"{rule['domain']}: {rule['summary']}"
        )
    return "\n".join(lines)


def _fmt_constraints_resp(res: VaultConstraintsResp) -> str:
    r = res.report
    lines = [
        f"Constraints | wave={r.wave_number} | risks={r.risk_count} | "
        f"commitments={r.commitment_count} | coverage={r.input_coverage.ratio:.2f} | "
        f"v8={r.horizon_summary.status} | shown={len(res.items)}/{len(r.findings)}"
    ]
    for item in res.items:
        lines.append(
            f"  [{item.kind}:{item.severity}:{item.governance_status}] {item.rule_id} "
            f"{item.entity_name} ({item.blast_radius}) - {item.title}"
        )
    return "\n".join(lines)


@constraints_app.command("spec")
def constraints_spec(ctx: typer.Context) -> None:
    """Emit static CON-* constraint rule catalog, domains, and EVO-01..08 guarantees."""
    run_cli_action(
        ctx,
        lambda _c: VaultAnalysisService().get_constraints_spec(),
        plain_formatter=_fmt_constraints_spec,
    )


@constraints_app.command("analyze")
def constraints_analyze(
    ctx: typer.Context,
    ir: Annotated[
        Path | None,
        typer.Option("--ir", help="Path to standalone CertifiedVaultIR JSON (stateless mode)."),
    ] = None,
    project: Annotated[
        str | None,
        typer.Option("--project", help="Managed project identifier."),
    ] = None,
    profile: Annotated[
        Path | None,
        typer.Option("--profile", help="Optional SourceProfile JSON path (--ir mode)."),
    ] = None,
    ontology: Annotated[
        Path | None,
        typer.Option("--ontology", help="Optional GraphAOntology JSON path (--ir mode)."),
    ] = None,
    locks: Annotated[
        Path | None,
        typer.Option("--locks", help="Optional EvolutionLockSpec JSON path (--ir mode)."),
    ] = None,
    wave: Annotated[
        str | None,
        typer.Option("--wave", help="Target wave identifier (--project mode)."),
    ] = None,
    kind: Annotated[
        str | None,
        typer.Option("--kind", help="Filter by kind: RISK or COMMITMENT."),
    ] = None,
    domain: Annotated[
        str | None,
        typer.Option("--domain", help="Filter by constraint domain."),
    ] = None,
    severity: Annotated[
        str | None,
        typer.Option("--severity", help="Filter by severity: BLOCKER, HIGH, MEDIUM, LOW, INFO."),
    ] = None,
    entity: Annotated[
        str | None,
        typer.Option("--entity", help="Filter by target entity name."),
    ] = None,
    q: Annotated[
        str | None,
        typer.Option("--q", help="Search query over rule ID, entity, title, or summary."),
    ] = None,
    include_commitments: Annotated[
        bool,
        typer.Option(
            "--include-commitments/--no-commitments",
            help="Include neutral COMMITMENT inventory items.",
        ),
    ] = True,
    limit: Annotated[
        int,
        typer.Option("--limit", help="Page size (1..200)."),
    ] = 50,
    offset: Annotated[
        int,
        typer.Option("--offset", help="Pagination offset."),
    ] = 0,
) -> None:
    """Analyze pre-seal Vault lock-in constraints in stateless --ir or managed --project mode."""

    def _run(client: CliClient) -> VaultConstraintsResp:
        is_stateless = validate_dual_mode_analysis_args(
            ir=ir,
            project=project,
            profile=profile,
            ontology=ontology,
            locks=locks,
            wave=wave,
            is_remote=client.is_remote,
        )
        eff_kind = _normalize_choice(kind, _VALID_KINDS, "--kind")
        eff_domain = _normalize_choice(domain, _VALID_DOMAINS, "--domain")
        eff_severity = _normalize_choice(severity, _VALID_SEVERITIES, "--severity")
        if is_stateless:
            assert ir is not None
            return VaultAnalysisService().analyze_stateless(
                ir,
                profile_path=profile,
                ontology_path=ontology,
                locks_path=locks,
                kind=eff_kind,
                domain=eff_domain,
                severity=eff_severity,
                entity=entity,
                q=q,
                include_commitments=include_commitments,
                limit=limit,
                offset=offset,
            )
        assert project is not None
        return client.get_vault_constraints(
            project,
            wave_id=wave,
            kind=eff_kind,
            domain=eff_domain,
            severity=eff_severity,
            entity=entity,
            q=q,
            include_commitments=include_commitments,
            limit=limit,
            offset=offset,
        )

    run_cli_action(ctx, _run, plain_formatter=_fmt_constraints_resp)


__all__ = ["constraints_app"]

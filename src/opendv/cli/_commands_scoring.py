"""Dual-mode CLI subcommands for 6-pillar Vault Model Quality Scoring (`opendv score`)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, get_args

import typer

from opendv.cli._client_analysis import validate_dual_mode_analysis_args
from opendv.cli._output import CliHandledError
from opendv.cli.commands_core import run_cli_action
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.scoring import (
    PatchSimulationReport,
    PillarId,
    ScoreSpecResp,
    VaultScoreResp,
)
from opendv.service._vault_analysis_io import load_patch_candidates
from opendv.service.vault_analysis_svc import VaultAnalysisService

if TYPE_CHECKING:
    from opendv.cli._client import CliClient

_VALID_PILLARS: frozenset[str] = frozenset(get_args(PillarId))

score_app = typer.Typer(
    name="score",
    help="Inspect scoring specs, evaluate 6-pillar model quality, and simulate Bucket-A patches.",
    no_args_is_help=True,
)


def _normalize_pillar(raw: str | None) -> Any:
    if raw is None:
        return None
    cleaned = raw.strip().lower()
    if cleaned not in _VALID_PILLARS:
        raise OpenDVError(
            f"Invalid --pillar '{raw}'; expected one of {', '.join(sorted(_VALID_PILLARS))}.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    return cleaned


def _fmt_score_spec(res: ScoreSpecResp) -> str:
    lines = [
        f"Score Spec v{res.schema_version} | pillars={len(res.pillars)} | "
        f"blocker_cap={res.blocker_cap}"
    ]
    for p in res.pillars:
        lines.append(f"  {p['pillar']} (weight={p['weight']})")
    return "\n".join(lines)


def _fmt_score_resp(res: VaultScoreResp) -> str:
    r = res.report
    raw_txt = (
        f" | raw={r.raw_score_before_waivers:.2f}"
        if r.raw_score_before_waivers is not None
        else ""
    )
    lines = [
        f"Model Score: {r.overall_score:.2f} [{r.grade}]{raw_txt} | "
        f"coverage={r.input_coverage.ratio:.2f} | waived={r.waived_count} | "
        f"accepted={r.accepted_count}"
    ]
    for p in r.pillars:
        sc = f"{p.score:.2f}" if p.score is not None else p.status
        lines.append(f"  {p.pillar} (w={p.weight:.2f}): {sc} [{p.status}]")
    return "\n".join(lines)


def _fmt_simulate_resp(res: PatchSimulationReport) -> str:
    lines = [
        f"Patch Simulation [{res.status}] | baseline_score={res.baseline_score} | "
        f"results={len(res.results)}"
    ]
    if res.reason:
        lines.append(f"  Reason: {res.reason}")
    for item in res.results:
        lines.append(
            f"  {item.patch_id}: {item.status} | before={item.score_before} | "
            f"after={item.score_after} | delta={item.score_delta}"
        )
    return "\n".join(lines)


@score_app.command("spec")
def score_spec(ctx: typer.Context) -> None:
    """Emit static specification of 6 scoring pillars, severity weights, and grades."""
    run_cli_action(
        ctx,
        lambda _c: VaultAnalysisService().get_score_spec(),
        plain_formatter=_fmt_score_spec,
    )


@score_app.command("evaluate")
def score_evaluate(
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
    pillar: Annotated[
        str | None,
        typer.Option("--pillar", help="Filter entity_items by scoring pillar."),
    ] = None,
    entity: Annotated[
        str | None,
        typer.Option("--entity", help="Filter entity_items by entity name."),
    ] = None,
    min_score: Annotated[
        float | None,
        typer.Option("--min-score", help="Fail with exit 2 if evaluated score < min-score."),
    ] = None,
    ignore_waivers: Annotated[
        bool,
        typer.Option("--ignore-waivers", help="Evaluate raw score ignoring waivers/acceptances."),
    ] = False,
    limit: Annotated[
        int,
        typer.Option("--limit", help="Page size (1..200)."),
    ] = 50,
    offset: Annotated[
        int,
        typer.Option("--offset", help="Pagination offset."),
    ] = 0,
) -> None:
    """Evaluate 6-pillar Vault model quality score in stateless --ir or managed --project mode."""

    def _run(client: CliClient) -> VaultScoreResp:
        is_stateless = validate_dual_mode_analysis_args(
            ir=ir,
            project=project,
            profile=profile,
            ontology=ontology,
            locks=locks,
            wave=wave,
            is_remote=client.is_remote,
        )
        eff_pillar = _normalize_pillar(pillar)
        if is_stateless:
            assert ir is not None
            res = VaultAnalysisService().evaluate_stateless(
                ir,
                profile_path=profile,
                ontology_path=ontology,
                locks_path=locks,
                pillar=eff_pillar,
                entity=entity,
                ignore_waivers=ignore_waivers,
                limit=limit,
                offset=offset,
            )
        else:
            assert project is not None
            res = client.get_vault_score(
                project,
                wave_id=wave,
                pillar=eff_pillar,
                entity=entity,
                ignore_waivers=ignore_waivers,
                limit=limit,
                offset=offset,
            )

        if min_score is not None:
            score_checked = (
                res.report.raw_score_before_waivers
                if ignore_waivers and res.report.raw_score_before_waivers is not None
                else res.report.overall_score
            )
            if score_checked < min_score:
                raise CliHandledError(
                    OpenDVError(
                        f"Model quality score {score_checked:.2f} is below "
                        f"--min-score {min_score:.2f}.",
                        error_code=ErrorCode.VERIFICATION_GATE_FAILED,
                        context={
                            "overall_score": f"{score_checked:.2f}",
                            "min_score": f"{min_score:.2f}",
                        },
                    ),
                    data=res.report.model_dump(mode="json"),
                )
        return res

    run_cli_action(ctx, _run, plain_formatter=_fmt_score_resp)


@score_app.command("simulate")
def score_simulate(
    ctx: typer.Context,
    patches: Annotated[
        Path,
        typer.Option("--patches", help="Path to JSON array of PatchCandidateInput objects."),
    ],
    draft_ir: Annotated[
        Path | None,
        typer.Option("--draft-ir", help="Path to standalone DraftVaultIR JSON (stateless mode)."),
    ] = None,
    ir: Annotated[
        Path | None,
        typer.Option("--ir", help="Optional baseline CertifiedVaultIR JSON (stateless mode)."),
    ] = None,
    project: Annotated[
        str | None,
        typer.Option("--project", help="Managed project identifier."),
    ] = None,
    wave: Annotated[
        str | None,
        typer.Option("--wave", help="Target wave identifier (--project mode)."),
    ] = None,
    profile: Annotated[
        Path | None,
        typer.Option("--profile", help="Optional SourceProfile JSON path (stateless mode)."),
    ] = None,
    ontology: Annotated[
        Path | None,
        typer.Option("--ontology", help="Optional GraphAOntology JSON path (stateless mode)."),
    ] = None,
    locks: Annotated[
        Path | None,
        typer.Option("--locks", help="Optional EvolutionLockSpec JSON path (stateless mode)."),
    ] = None,
) -> None:
    """Simulate candidate Bucket-A patches on standalone DraftVaultIR or managed project draft."""

    def _run(client: CliClient) -> PatchSimulationReport:
        if client.is_remote:
            raise OpenDVError(
                "`opendv score simulate` is local-only and does not support "
                "--api-url / OPENDV_API_URL.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        if project is not None:
            if any(p is not None for p in (draft_ir, ir, profile, ontology, locks)):
                raise OpenDVError(
                    "Stateless file flags (--draft-ir, --ir, --profile, --ontology, --locks) "
                    "cannot be combined with --project.",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                )
            parsed_patches = load_patch_candidates(
                patches,
                workspace_root=None,
                allowed_roots=None,
                cumulative_bytes=[0],
            )
            return client.simulate_vault_patches(project, parsed_patches, wave_id=wave)

        if wave is not None:
            raise OpenDVError(
                "--wave is only supported with --project.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        return VaultAnalysisService().simulate_stateless(
            draft_ir,
            patches,
            ir_path=ir,
            profile_path=profile,
            ontology_path=ontology,
            locks_path=locks,
        )

    run_cli_action(ctx, _run, plain_formatter=_fmt_simulate_resp)


__all__ = ["score_app"]

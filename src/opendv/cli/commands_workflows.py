"""Workflow CLI subcommands: ontology (Step 4-5), vault (Step 6), and storage (Step 7)."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Annotated, Any, cast

import typer

from opendv.cli._client import CliClient
from opendv.cli._commands_decisions import decisions_app, vault_preview
from opendv.cli._commands_docs_cli import docs_app
from opendv.cli._commands_glossary_cli import (
    ontology_glossary,
    ontology_project,
    ontology_spec,
)
from opendv.cli._commands_grounding import ontology_fibo_sync, ontology_ground
from opendv.cli._commands_visibility import (
    ontology_accountability,
    ontology_concepts_app,
    resolve_commit_exclusions,
    vault_entities_app,
    vault_fragility,
    vault_lineage,
    vault_sample_proof,
    vault_scorecard,
)
from opendv.cli._output import (
    coerce_str_dict,
    format_run_summary,
    parse_csv_or_json_list,
    parse_json_arg,
    read_text_arg,
)
from opendv.cli.commands_core import ProjectOpt, run_cli_action
from opendv.models import (
    ErrorCode,
    FiboQueryReq,
    HoldAnswersReq,
    HorizonActionReq,
    OntologyCommitReq,
    OntologyConstructReq,
    OntologyValidateReq,
    OpenDVError,
    RunControlReq,
    SqlQueryReq,
    StorageCompileReq,
    StorageTargetReq,
    VaultBuildReq,
    WaiverSubmitReq,
)
from opendv.models.enrichment import StewardControlLevel

RunOpt = Annotated[str, typer.Option("--run", help="Run identifier.")]
WaitOpt = Annotated[bool, typer.Option("--wait", help="Poll until run finishes or pauses.")]
HintOpt = Annotated[str | None, typer.Option("--hint", help="Optional steering hint.")]
AnswersJsonOpt = Annotated[
    str, typer.Option("--answers-json", help="Clarification answers JSON string or file path.")
]
YamlOpt = Annotated[str, typer.Option("--yaml", help="Path to Graph A YAML file.")]
ActionOpt = Annotated[str, typer.Option("--action", help="Control action name.")]
ExtraTurnsOpt = Annotated[int | None, typer.Option("--extra-turns")]
ExtraTokensOpt = Annotated[int | None, typer.Option("--extra-tokens")]
ExtraTimeoutOpt = Annotated[int | None, typer.Option("--extra-timeout")]
WaveOpt = Annotated[str | None, typer.Option("--wave", help="Target wave identifier.")]
SealOpt = Annotated[bool, typer.Option("--seal", help="Atomically seal target wave if CERTIFIED.")]

# ---- ontology ----
ontology_app = typer.Typer(
    name="ontology",
    help=(
        "Ground, bootstrap glossaries, construct, ask FIBO, validate, commit, "
        "and export Graph A ontologies."
    ),
    no_args_is_help=True,
)
ontology_app.command("spec")(ontology_spec)
ontology_app.command("glossary")(ontology_glossary)
ontology_app.command("ground")(ontology_ground)
ontology_app.command("project")(ontology_project)
ontology_app.command("fibo-sync")(ontology_fibo_sync)
ontology_app.command("accountability")(ontology_accountability)
ontology_app.add_typer(ontology_concepts_app, name="concepts")
ontology_app.add_typer(docs_app, name="docs")


@ontology_app.command("construct")
def ontology_construct(
    ctx: typer.Context,
    project: ProjectOpt,
    discovery_mode: Annotated[
        str | None,
        typer.Option(
            "--discovery-mode",
            help="incremental_new, incremental_reverify, or full_rebuild.",
        ),
    ] = None,
    hint: HintOpt = None,
    wave: WaveOpt = None,
    steward_control: Annotated[
        str,
        typer.Option("--steward-control", help="Steward control level: structural, all, or off."),
    ] = "structural",
    wait: WaitOpt = False,
) -> None:
    """Start Step 4 ontology construction discovery run."""

    def _run(client: CliClient) -> Any:
        if steward_control not in ("structural", "all", "off"):
            raise OpenDVError(
                f"Invalid --steward-control '{steward_control}'; expected structural, all, or off.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        return client.start_ontology_construct(
            project,
            OntologyConstructReq(
                discovery_mode=discovery_mode,  # type: ignore[arg-type]
                hint=hint,
                wave_id=wave,
                steward_control=cast(StewardControlLevel, steward_control),
            ),
            wait=wait,
        )

    run_cli_action(ctx, _run, plain_formatter=format_run_summary)


@ontology_app.command("control")
def ontology_control(
    ctx: typer.Context,
    project: ProjectOpt,
    run: RunOpt,
    action: ActionOpt,
    hint: HintOpt = None,
    extra_turns: ExtraTurnsOpt = None,
    extra_tokens: ExtraTokensOpt = None,
    extra_timeout: ExtraTimeoutOpt = None,
) -> None:
    """Send live pause, hint, or raise-budget control signal to a Step 4 run."""
    run_cli_action(
        ctx,
        lambda c: c.control_ontology_run(
            project,
            run,
            RunControlReq(
                action=action,  # type: ignore[arg-type]
                hint=hint,
                extra_turns=extra_turns,
                extra_tokens=extra_tokens,
                extra_timeout_seconds=extra_timeout,
            ),
        ),
        plain_formatter=format_run_summary,
    )


@ontology_app.command("answer")
def ontology_answer(
    ctx: typer.Context,
    project: ProjectOpt,
    run: RunOpt,
    answers_json: AnswersJsonOpt,
    wait: WaitOpt = False,
) -> None:
    """Submit clarification answers for a Step 4 HOLD_CHECKPOINTED run."""

    def _run(client: CliClient) -> Any:
        raw = parse_json_arg(answers_json, label="--answers-json", expect_type=dict)
        answers = coerce_str_dict(raw, label="--answers-json")
        return client.answer_ontology_hold(
            project, run, HoldAnswersReq(answers=answers), wait=wait
        )

    run_cli_action(ctx, _run, plain_formatter=format_run_summary)


@ontology_app.command("fibo-qa")
def ontology_fibo_qa(
    ctx: typer.Context,
    query: Annotated[str, typer.Option("--query", help="Natural-language or concept query.")],
    project: Annotated[
        str | None, typer.Option("--project", help="Optional project context.")
    ] = None,
    namespace: Annotated[str | None, typer.Option("--namespace")] = None,
    top_k: Annotated[int, typer.Option("--top-k")] = 10,
) -> None:
    """Query bundled FIBO Pack v2 classes using deterministic LexicalIndex."""
    run_cli_action(
        ctx,
        lambda c: c.fibo_qa(
            FiboQueryReq(query=query, domain_namespace=namespace, top_k=top_k),
            project_id=project,
        ),
    )


@ontology_app.command("validate")
def ontology_validate(
    ctx: typer.Context,
    project: ProjectOpt,
    yaml: YamlOpt,
    base_revision: Annotated[str | None, typer.Option("--base-revision")] = None,
) -> None:
    """Dry-run ontology YAML validation against invariants and vault evolution locks."""
    run_cli_action(
        ctx,
        lambda c: c.validate_ontology(
            project,
            OntologyValidateReq(
                yaml_text=read_text_arg(yaml, label="--yaml"),
                base_revision_id=base_revision,
            ),
        ),
    )


@ontology_app.command("commit")
def ontology_commit(
    ctx: typer.Context,
    project: ProjectOpt,
    yaml: YamlOpt,
    base_revision: Annotated[str, typer.Option("--base-revision")],
    rationale: Annotated[str, typer.Option("--rationale")],
    waive_quarantine: Annotated[bool, typer.Option("--waive-quarantine")] = False,
    wave: WaveOpt = None,
    confirm_suggested_exclusions: Annotated[
        bool,
        typer.Option(
            "--confirm-suggested-exclusions",
            help="Confirm all suggested system column exclusions before committing.",
        ),
    ] = False,
    exclude_column: Annotated[
        list[str] | None,
        typer.Option(
            "--exclude-column",
            help="Exclude column: <table_id>.<col_name>=<rationale> (>=15 chars).",
        ),
    ] = None,
) -> None:
    """Commit validated Graph A YAML revision with optimistic concurrency guard."""

    def _run(client: CliClient) -> Any:
        confirmed_exclusions = resolve_commit_exclusions(
            client,
            project,
            wave_id=wave,
            confirm_suggested_exclusions=confirm_suggested_exclusions,
            exclude_columns=exclude_column,
        )
        return client.commit_ontology(
            project,
            OntologyCommitReq(
                yaml_text=read_text_arg(yaml, label="--yaml"),
                base_revision_id=base_revision,
                rationale=rationale,
                waive_quarantine=waive_quarantine,
                wave_id=wave,
                confirmed_exclusions=confirmed_exclusions,
            ),
        )

    run_cli_action(ctx, _run)


@ontology_app.command("export")
def ontology_export(
    ctx: typer.Context,
    project: ProjectOpt,
    fmt: Annotated[str, typer.Option("--format", help="yaml, json, or ttl.")] = "yaml",
    include_staged: Annotated[bool, typer.Option("--include-staged")] = False,
) -> None:
    """Export active Graph A ontology (optionally including staged candidates)."""
    run_cli_action(
        ctx,
        lambda c: c.export_ontology(project, fmt=fmt, include_staged=include_staged),
        plain_formatter=lambda res: str(res["content"]),
    )


# ---- vault ----
vault_app = typer.Typer(
    name="vault",
    help="Synthesize, verify, waive, steer, and inspect Step 6 Data Vault 2.0 runs.",
    no_args_is_help=True,
)
vault_app.add_typer(vault_entities_app, name="entities")
vault_app.add_typer(decisions_app, name="decisions")
vault_app.command("lineage")(vault_lineage)
vault_app.command("preview")(vault_preview)
vault_app.command("scorecard")(vault_scorecard)
vault_app.command("fragility")(vault_fragility)
vault_app.command("sample-proof")(vault_sample_proof)


@vault_app.command("build")
def vault_build(
    ctx: typer.Context,
    project: ProjectOpt,
    policy: Annotated[
        str | None, typer.Option("--policy", help="balanced, strict, fast, or symbolic_only.")
    ] = None,
    wave: WaveOpt = None,
    seal: SealOpt = False,
    wait: WaitOpt = False,
    no_interrupts: Annotated[
        bool,
        typer.Option(
            "--no-interrupts",
            help="Downgrade synthesis and V7 interrupt questions to non-blocking advisories.",
        ),
    ] = False,
) -> None:
    """Launch Step 6 Data Vault 2.0 synthesis (policy, wave, seal, no-interrupts)."""
    run_cli_action(
        ctx,
        lambda c: c.build_vault(
            project,
            VaultBuildReq(
                policy=policy,  # type: ignore[arg-type]
                wave_id=wave,
                seal=seal,
                interrupts_mode="advisory_only" if no_interrupts else "auto",
            ),
            wait=wait,
        ),
        plain_formatter=format_run_summary,
    )


@vault_app.command("verify")
def vault_verify(ctx: typer.Context, project: ProjectOpt, wave: WaveOpt = None) -> None:
    """Verify Draft/Certified Vault IR deterministically (exits 2 on gate failure)."""
    run_cli_action(ctx, lambda c: c.verify_vault(project, wave_id=wave))


@vault_app.command("waive")
def vault_waive(
    ctx: typer.Context,
    project: ProjectOpt,
    rule: Annotated[str, typer.Option("--rule", help="Anti-pattern rule identifier.")],
    entity: Annotated[str, typer.Option("--entity", help="Target DV2 entity name.")],
    rationale: Annotated[str, typer.Option("--rationale", help="Audit justification.")],
    waiver_id: Annotated[str | None, typer.Option("--waiver-id")] = None,
    wave: WaveOpt = None,
) -> None:
    """Record a typed anti-pattern waiver rationale."""
    resolved_id = waiver_id or f"waiver-{uuid.uuid4().hex[:8]}"
    run_cli_action(
        ctx,
        lambda c: c.submit_vault_waiver(
            project,
            WaiverSubmitReq(
                waiver_id=resolved_id,
                rule_id=rule,
                entity_name=entity,
                rationale=rationale,
                wave_id=wave,
            ),
        ),
    )


@vault_app.command("hold")
def vault_hold(
    ctx: typer.Context,
    project: ProjectOpt,
    run: RunOpt,
    answers_json: AnswersJsonOpt,
    wait: WaitOpt = False,
) -> None:
    """Submit decision answers on a Step 6 HOLD_CHECKPOINTED run."""

    def _run(client: CliClient) -> Any:
        raw = parse_json_arg(answers_json, label="--answers-json", expect_type=dict)
        answers = coerce_str_dict(raw, label="--answers-json")
        return client.submit_vault_decisions(
            project, run, HoldAnswersReq(answers=answers), wait=wait
        )

    run_cli_action(ctx, _run, plain_formatter=format_run_summary)


@vault_app.command("control")
def vault_control(
    ctx: typer.Context,
    project: ProjectOpt,
    run: RunOpt,
    action: ActionOpt,
    hint: HintOpt = None,
    extra_turns: ExtraTurnsOpt = None,
    extra_tokens: ExtraTokensOpt = None,
    extra_timeout: ExtraTimeoutOpt = None,
) -> None:
    """Send live pause, hint, accept-best, raise-budget, horizon-review, or revert control."""
    run_cli_action(
        ctx,
        lambda c: c.send_vault_control(
            project,
            run,
            RunControlReq(
                action=action,  # type: ignore[arg-type]
                hint=hint,
                extra_turns=extra_turns,
                extra_tokens=extra_tokens,
                extra_timeout_seconds=extra_timeout,
            ),
        ),
        plain_formatter=format_run_summary,
    )


@vault_app.command("horizon")
def vault_horizon(
    ctx: typer.Context,
    project: ProjectOpt,
    run: RunOpt,
    action: Annotated[str, typer.Option("--action", help="accept, steer, or revert.")],
    assumptions_json: Annotated[
        str | None,
        typer.Option(
            "--assumptions-json",
            help="JSON object (or file) with horizon assumption answers or steering payload.",
        ),
    ] = None,
    notes: Annotated[str, typer.Option("--notes")] = "",
    added_fields: Annotated[str | None, typer.Option("--added-fields")] = None,
    wave: WaveOpt = None,
    wait: WaitOpt = False,
) -> None:
    """Accept, steer, or revert provisional horizon assumptions for a Step 6 run."""

    def _run(client: CliClient) -> Any:
        payload_obj = parse_json_arg(assumptions_json, label="--assumptions-json", expect_type=dict)
        parsed_answers: dict[str, str] = {}
        parsed_notes = notes
        parsed_fields = parse_csv_or_json_list(added_fields, label="--added-fields")
        if payload_obj is not None:
            if any(k in payload_obj for k in ("answers", "notes", "added_fields")):
                raw_ans = payload_obj.get("answers")
                if raw_ans is not None:
                    if not isinstance(raw_ans, dict):
                        raise OpenDVError(
                            "'answers' inside --assumptions-json must be an object.",
                            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                        )
                    parsed_answers = coerce_str_dict(raw_ans, label="--assumptions-json.answers")
                if not parsed_notes and isinstance(payload_obj.get("notes"), str):
                    parsed_notes = payload_obj["notes"]
                if not parsed_fields and isinstance(payload_obj.get("added_fields"), list):
                    parsed_fields = [str(x) for x in payload_obj["added_fields"]]
            else:
                parsed_answers = coerce_str_dict(payload_obj, label="--assumptions-json")
        req = HorizonActionReq(
            action=action,  # type: ignore[arg-type]
            answers=parsed_answers,
            notes=parsed_notes,
            added_fields=parsed_fields,
            wave_id=wave,
        )
        return client.submit_horizon_steering(project, run, req, wait=wait)

    run_cli_action(ctx, _run, plain_formatter=format_run_summary)


@vault_app.command("status")
def vault_status(
    ctx: typer.Context,
    project: ProjectOpt,
    run: Annotated[
        str | None, typer.Option("--run", help="Optional Step 6 run identifier.")
    ] = None,
    holds_only: Annotated[
        bool, typer.Option("--holds-only", help="Show only open Hold questions.")
    ] = False,
) -> None:
    """Inspect Step 6 vault governance, active wave, open Holds, and waived rules."""
    run_cli_action(
        ctx,
        lambda c: c.get_vault_status(project, run_id=run, holds_only=holds_only),
    )


@vault_app.command("logs")
def vault_logs(
    ctx: typer.Context,
    project: ProjectOpt,
    run: Annotated[str | None, typer.Option("--run", help="Run id (defaults to latest).")] = None,
    since_seq: Annotated[int, typer.Option("--since-seq")] = 0,
    limit: Annotated[int | None, typer.Option("--limit")] = None,
) -> None:
    """Fetch persisted JSONL run observability events."""

    def _run(client: CliClient) -> Any:
        run_id = run
        if run_id is None:
            runs = client.list_runs(project)
            if not runs:
                raise OpenDVError(
                    f"No runs recorded for project '{project}'.",
                    error_code=ErrorCode.RESOURCE_NOT_FOUND,
                )
            run_id = runs[0].run_id
        return client.get_run_logs(project, run_id, since_seq=since_seq, limit=limit)

    run_cli_action(ctx, _run)


# ---- storage ----
storage_app = typer.Typer(
    name="storage",
    help="Compile targets, apply local DuckDB/Parquet migrations, regenerate, and query SQL.",
    no_args_is_help=True,
)


@storage_app.command("compile")
def storage_compile(
    ctx: typer.Context,
    project: ProjectOpt,
    target: Annotated[str, typer.Option("--target", help="Target id or 'all'.")],
    dbt_dialect: Annotated[str, typer.Option("--dbt-dialect")] = "duckdb",
    verify_runtime: Annotated[bool, typer.Option("--verify-runtime")] = False,
    wave: WaveOpt = None,
    out: Annotated[
        Path | None,
        typer.Option("--out", help="Optional output directory to copy compiled DDL artifacts."),
    ] = None,
) -> None:
    """Compile CertifiedVaultIR into target SQL/dbt/Databricks/Iceberg bundles."""

    def _run(client: CliClient) -> Any:
        compiled = client.compile_storage(
            project,
            StorageCompileReq(
                target_id=target,
                dbt_sql_dialect=dbt_dialect,  # type: ignore[arg-type]
                verify_runtime=verify_runtime,
                wave_id=wave,
            ),
        )
        if out is not None:
            targets = compiled if isinstance(compiled, list) else [compiled]
            for item in targets:
                dest = out / item.target_id if isinstance(compiled, list) else out
                client.export_storage_target(project, item.target_id, out_path=dest, as_zip=False)
        return compiled

    run_cli_action(ctx, _run)


@storage_app.command("export")
def storage_export(
    ctx: typer.Context,
    project: ProjectOpt,
    target: Annotated[str, typer.Option("--target", help="Target id to export.")],
    out: Annotated[Path, typer.Option("--out", help="Output directory or .zip file path.")],
    as_zip: Annotated[
        bool, typer.Option("--zip", help="Write a .zip archive instead of a directory.")
    ] = False,
) -> None:
    """Export compiled target DDL, SQL, dbt, or manifest artifacts."""
    run_cli_action(
        ctx,
        lambda c: c.export_storage_target(project, target, out_path=out, as_zip=as_zip),
    )


@storage_app.command("migrate")
def storage_migrate(
    ctx: typer.Context,
    project: ProjectOpt,
    target: Annotated[str, typer.Option("--target", help="duckdb_local or parquet.")],
    wave: WaveOpt = None,
    seal: SealOpt = False,
) -> None:
    """Apply certified storage schema DDL and bronze/DV2 load into local DuckDB or Parquet."""
    run_cli_action(
        ctx,
        lambda c: c.migrate_storage(
            project,
            StorageTargetReq(target_id=target, wave_id=wave, seal=seal),
        ),
    )


@storage_app.command("regenerate")
def storage_regenerate(
    ctx: typer.Context,
    project: ProjectOpt,
    target: Annotated[str, typer.Option("--target", help="Target id or 'all'.")],
    wave: WaveOpt = None,
) -> None:
    """Re-verify and regenerate local storage artifacts against CertifiedVaultIR."""
    run_cli_action(
        ctx,
        lambda c: c.regenerate_storage(
            project,
            StorageTargetReq(target_id=target, wave_id=wave),
        ),
    )


@storage_app.command("query")
def storage_query(
    ctx: typer.Context,
    project: ProjectOpt,
    sql: Annotated[str, typer.Option("--sql", help="Read-only SELECT/WITH SQL statement.")],
    limit: Annotated[int, typer.Option("--limit")] = 1000,
) -> None:
    """Execute a read-only SQL query against local DuckDB/Parquet views."""
    run_cli_action(ctx, lambda c: c.query_storage(project, SqlQueryReq(sql=sql, limit=limit)))

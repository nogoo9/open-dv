"""Step 7 Storage CLI (`opendv storage {compile,export,migrate,regenerate,estate-tests,query}`)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

import typer
from pydantic import ValidationError

from opendv.cli._client import CliClient
from opendv.cli._commands_registry import storage_estate_tests
from opendv.cli._output import parse_json_arg
from opendv.cli.commands_core import ProjectOpt, run_cli_action
from opendv.models import ErrorCode, OpenDVError, SqlQueryReq, StorageCompileReq, StorageTargetReq
from opendv.models.conformance import EnterpriseCrosswalkContractSpec

WaveOpt = Annotated[str | None, typer.Option("--wave", help="Target wave identifier.")]
SealOpt = Annotated[bool, typer.Option("--seal", help="Atomically seal target wave if CERTIFIED.")]
FullRebuildOpt = Annotated[
    bool, typer.Option("--full-rebuild", help="Disable incremental dirty-cone reuse.")
]
IncludeEstateOpt = Annotated[
    bool, typer.Option("--include-estate-tests", help="Emit read-only estate SQL/dbt pack.")
]
ExecuteEstateOpt = Annotated[
    bool,
    typer.Option(
        "--execute-estate-tests",
        help="Opt in to local read-only duckdb_local estate SQL execution.",
    ),
]
CoreSchemaOpt = Annotated[
    str | None, typer.Option("--core-schema-override", help="Override core Hub schema.")
]
HighWaterMarkOpt = Annotated[
    str, typer.Option("--high-water-mark", help="ISO-8601 UTC watermark filter.")
]
PrefixLenOpt = Annotated[
    int, typer.Option("--prefix-len", help="Hex prefix bucket length for estate checks (1..64).")
]
CrosswalkOpt = Annotated[
    list[str] | None,
    typer.Option(
        "--crosswalk",
        help="EnterpriseCrosswalkContractSpec JSON string or file path (repeatable).",
    ),
]


def _parse_crosswalks(items: list[str] | None) -> list[EnterpriseCrosswalkContractSpec]:
    out: list[EnterpriseCrosswalkContractSpec] = []
    for raw_arg in items or ():
        parsed = parse_json_arg(raw_arg, label="--crosswalk", expect_type=dict)
        try:
            out.append(EnterpriseCrosswalkContractSpec.model_validate(parsed))
        except ValidationError as exc:
            raise OpenDVError(
                f"Invalid EnterpriseCrosswalkContractSpec in --crosswalk: {exc}",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            ) from exc
    return out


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
    full_rebuild: FullRebuildOpt = False,
    include_estate_tests: IncludeEstateOpt = False,
    execute_estate_tests: ExecuteEstateOpt = False,
    core_schema_override: CoreSchemaOpt = None,
    high_water_mark: HighWaterMarkOpt = "1970-01-01T00:00:00Z",
    prefix_len: PrefixLenOpt = 8,
    crosswalk: CrosswalkOpt = None,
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
                full_rebuild=full_rebuild,
                include_estate_tests=include_estate_tests,
                execute_estate_tests=execute_estate_tests,
                crosswalk_contracts=_parse_crosswalks(crosswalk),
                core_schema_override=core_schema_override,
                high_water_mark=high_water_mark,
                prefix_len=prefix_len,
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
    full_rebuild: FullRebuildOpt = False,
    include_estate_tests: IncludeEstateOpt = False,
    execute_estate_tests: ExecuteEstateOpt = False,
    core_schema_override: CoreSchemaOpt = None,
    high_water_mark: HighWaterMarkOpt = "1970-01-01T00:00:00Z",
    prefix_len: PrefixLenOpt = 8,
    crosswalk: CrosswalkOpt = None,
) -> None:
    """Apply certified storage schema DDL and bronze/DV2 load into local DuckDB or Parquet."""
    run_cli_action(
        ctx,
        lambda c: c.migrate_storage(
            project,
            StorageTargetReq(
                target_id=target,
                wave_id=wave,
                seal=seal,
                full_rebuild=full_rebuild,
                include_estate_tests=include_estate_tests,
                execute_estate_tests=execute_estate_tests,
                crosswalk_contracts=_parse_crosswalks(crosswalk),
                core_schema_override=core_schema_override,
                high_water_mark=high_water_mark,
                prefix_len=prefix_len,
            ),
        ),
    )


@storage_app.command("regenerate")
def storage_regenerate(
    ctx: typer.Context,
    project: ProjectOpt,
    target: Annotated[str, typer.Option("--target", help="Target id or 'all'.")],
    wave: WaveOpt = None,
    full_rebuild: FullRebuildOpt = False,
    include_estate_tests: IncludeEstateOpt = False,
    execute_estate_tests: ExecuteEstateOpt = False,
    core_schema_override: CoreSchemaOpt = None,
    high_water_mark: HighWaterMarkOpt = "1970-01-01T00:00:00Z",
    prefix_len: PrefixLenOpt = 8,
    crosswalk: CrosswalkOpt = None,
) -> None:
    """Re-verify and regenerate local storage artifacts against CertifiedVaultIR."""
    run_cli_action(
        ctx,
        lambda c: c.regenerate_storage(
            project,
            StorageTargetReq(
                target_id=target,
                wave_id=wave,
                full_rebuild=full_rebuild,
                include_estate_tests=include_estate_tests,
                execute_estate_tests=execute_estate_tests,
                crosswalk_contracts=_parse_crosswalks(crosswalk),
                core_schema_override=core_schema_override,
                high_water_mark=high_water_mark,
                prefix_len=prefix_len,
            ),
        ),
    )


storage_app.command("estate-tests")(storage_estate_tests)


@storage_app.command("query")
def storage_query(
    ctx: typer.Context,
    project: ProjectOpt,
    sql: Annotated[str, typer.Option("--sql", help="Read-only SELECT/WITH SQL statement.")],
    limit: Annotated[int, typer.Option("--limit")] = 1000,
) -> None:
    """Execute a read-only SQL query against local DuckDB/Parquet views."""
    run_cli_action(ctx, lambda c: c.query_storage(project, SqlQueryReq(sql=sql, limit=limit)))


__all__ = ["storage_app"]

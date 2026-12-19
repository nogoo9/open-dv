"""Enterprise Conformance Registry, Project Mount, and Estate-Test CLI subcommands."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import typer
from pydantic import TypeAdapter, ValidationError

from opendv.cli._client import CliClient
from opendv.cli._output import parse_json_arg
from opendv.cli.commands_core import ProjectOpt, run_cli_action
from opendv.models import ErrorCode, OpenDVError
from opendv.models.wire_dtos_conformance import (
    ConformanceContractPayload,
    ConformanceDiffPayload,
    ConformanceDiffReq,
    ConformanceProposeReq,
    ConformanceSnapshotReq,
    EstateTestsReq,
    ProjectMountAddReq,
    ProjectMountUpgradeReq,
)

_CONTRACT_ADAPTER: TypeAdapter[ConformanceContractPayload] = TypeAdapter(
    ConformanceContractPayload
)
_DIFF_ADAPTER: TypeAdapter[ConformanceDiffPayload] = TypeAdapter(ConformanceDiffPayload)

RegistryPathOpt = Annotated[
    Path, typer.Option("--registry-path", help="Local Git conformance registry directory.")
]
OptionalRegistryPathOpt = Annotated[
    Path | None,
    typer.Option("--registry-path", help="Optional conformance registry directory."),
]
ContractFileOpt = Annotated[
    Path | None,
    typer.Option("--contract-file", help="Path to a PublishedDomainContract JSON file."),
]
FromBundleOpt = Annotated[
    Path | None,
    typer.Option("--from-bundle", help="Path to an exported .opendv.zip bundle."),
]
EntityOpt = Annotated[
    str | None, typer.Option("--entity", help="Optional mounted entity name filter.")
]
WaveOpt = Annotated[str | None, typer.Option("--wave", help="Target wave identifier.")]


class MountRoleOpt(StrEnum):
    """Mount emission authority role for `opendv project mount add`."""

    EXTERNAL_READ_ONLY = "EXTERNAL_READ_ONLY"
    HUB_FEEDER = "HUB_FEEDER"


registry_app = typer.Typer(
    name="registry",
    help="Initialize, inspect, verify, publish, propose, snapshot, and diff Git conformance packs.",
    no_args_is_help=True,
)
project_mount_app = typer.Typer(
    name="mount",
    help="Add, list, upgrade, and diff copy-on-pin upstream domain contract mounts.",
    no_args_is_help=True,
)


def _parse_contract_payload(raw_arg: str, *, label: str) -> ConformanceContractPayload:
    raw = parse_json_arg(raw_arg, label=label, expect_type=dict)
    try:
        return _CONTRACT_ADAPTER.validate_python(raw)
    except ValidationError as exc:
        raise OpenDVError(
            f"Invalid conformance contract in {label}: {exc}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        ) from exc


def _parse_diff_payload(raw_arg: str, *, label: str) -> ConformanceDiffPayload:
    raw = parse_json_arg(raw_arg, label=label, expect_type=dict)
    try:
        return _DIFF_ADAPTER.validate_python(raw)
    except ValidationError as exc:
        raise OpenDVError(
            f"Invalid conformance contract in {label}: {exc}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        ) from exc


@registry_app.command("init")
def registry_init(ctx: typer.Context, registry_path: RegistryPathOpt) -> None:
    """Initialize a conflict-free one-file-per-contract conformance registry directory."""
    run_cli_action(
        ctx, lambda c: c.init_conformance_registry(str(registry_path))
    )


@registry_app.command("status")
def registry_status(ctx: typer.Context, registry_path: RegistryPathOpt) -> None:
    """Show contract counts, Git HEAD SHA, and Merkle digest for a conformance registry."""
    run_cli_action(
        ctx, lambda c: c.get_conformance_registry_status(str(registry_path))
    )


@registry_app.command("verify")
def registry_verify(ctx: typer.Context, registry_path: RegistryPathOpt) -> None:
    """Verify conformance registry JCS files, Hub ownership, and DuckDB witness vectors."""
    run_cli_action(
        ctx, lambda c: c.verify_conformance_registry(str(registry_path))
    )


@registry_app.command("list")
def registry_list(ctx: typer.Context, registry_path: RegistryPathOpt) -> None:
    """List all Hub, crosswalk, and domain contracts in a conformance registry."""
    run_cli_action(
        ctx, lambda c: c.list_conformance_contracts(str(registry_path))
    )


@registry_app.command("publish")
def registry_publish(
    ctx: typer.Context,
    registry_path: RegistryPathOpt,
    contract_file: Annotated[
        str,
        typer.Option("--contract-file", help="Contract JSON string or file path."),
    ],
) -> None:
    """Validate and atomically publish one canonical JCS contract file into a registry."""

    def _run(client: CliClient) -> Any:
        contract = _parse_contract_payload(contract_file, label="--contract-file")
        return client.publish_conformance_contract(str(registry_path), contract)

    run_cli_action(ctx, _run)


@registry_app.command("propose")
def registry_propose(
    ctx: typer.Context,
    registry_path: RegistryPathOpt,
    project: ProjectOpt,
    hub: Annotated[
        str | None, typer.Option("--hub", help="Optional Enterprise Hub name filter.")
    ] = None,
    crosswalk: Annotated[
        str | None,
        typer.Option("--crosswalk", help="Optional SAME_AS crosswalk link name."),
    ] = None,
    target_schema_hint: Annotated[
        str,
        typer.Option("--target-schema-hint", help="Default core target schema hint."),
    ] = "vault_core",
) -> None:
    """Write local contract proposals from project IR without auto-pushing Git."""
    run_cli_action(
        ctx,
        lambda c: c.propose_conformance_from_project(
            ConformanceProposeReq(
                registry_path=str(registry_path),
                project_id=project,
                hub_name=hub,
                crosswalk_name=crosswalk,
                target_schema_hint=target_schema_hint,
            )
        ),
    )


@registry_app.command("snapshot")
def registry_snapshot(
    ctx: typer.Context,
    registry_path: RegistryPathOpt,
    project: ProjectOpt,
    wave: WaveOpt = None,
) -> None:
    """Pin a conformance registry snapshot into project.sqlite."""
    run_cli_action(
        ctx,
        lambda c: c.snapshot_conformance_registry(
            project,
            ConformanceSnapshotReq(registry_path=str(registry_path), wave_id=wave),
        ),
    )


@registry_app.command("diff")
def registry_diff(
    ctx: typer.Context,
    old_contract: Annotated[
        str,
        typer.Option("--old", help="Old contract JSON string or file path."),
    ],
    new_contract: Annotated[
        str,
        typer.Option("--new", help="New contract JSON string or file path."),
    ],
) -> None:
    """Diff two conformance contract versions for breaking vs additive changes."""

    def _run(client: CliClient) -> Any:
        old_c = _parse_diff_payload(old_contract, label="--old")
        new_c = _parse_diff_payload(new_contract, label="--new")
        return client.diff_conformance_contracts(
            ConformanceDiffReq(old_contract=old_c, new_contract=new_c)
        )

    run_cli_action(ctx, _run)


@project_mount_app.command("add")
def project_mount_add(
    ctx: typer.Context,
    project: ProjectOpt,
    role: Annotated[
        MountRoleOpt,
        typer.Option("--role", help="EXTERNAL_READ_ONLY or HUB_FEEDER."),
    ] = MountRoleOpt.EXTERNAL_READ_ONLY,
    contract_file: ContractFileOpt = None,
    from_bundle: FromBundleOpt = None,
    entity: EntityOpt = None,
    wave: WaveOpt = None,
) -> None:
    """Mount a PublishedDomainContract JSON or .opendv.zip into project.sqlite."""
    run_cli_action(
        ctx,
        lambda c: c.mount_conformance_contract(
            project,
            ProjectMountAddReq(
                role=role.value,
                contract_file=str(contract_file) if contract_file is not None else None,
                from_bundle=str(from_bundle) if from_bundle is not None else None,
                entity_name=entity,
                wave_id=wave,
            ),
        ),
    )


@project_mount_app.command("list")
def project_mount_list(
    ctx: typer.Context,
    project: ProjectOpt,
    wave: WaveOpt = None,
    registry_path: OptionalRegistryPathOpt = None,
) -> None:
    """List mounted upstream contracts enriched with UPSTREAM_WAVE_AVAILABLE advisories."""
    run_cli_action(
        ctx,
        lambda c: c.list_mounted_contracts(
            project,
            wave_id=wave,
            registry_path=str(registry_path) if registry_path is not None else None,
        ),
    )


@project_mount_app.command("upgrade")
def project_mount_upgrade(
    ctx: typer.Context,
    project: ProjectOpt,
    entity: EntityOpt = None,
    contract_file: ContractFileOpt = None,
    from_bundle: FromBundleOpt = None,
    registry_path: OptionalRegistryPathOpt = None,
    wave: WaveOpt = None,
) -> None:
    """Upgrade pinned mounted contracts while enforcing epoch monotonicity."""
    run_cli_action(
        ctx,
        lambda c: c.upgrade_mounted_contract(
            project,
            ProjectMountUpgradeReq(
                entity_name=entity,
                contract_file=str(contract_file) if contract_file is not None else None,
                from_bundle=str(from_bundle) if from_bundle is not None else None,
                registry_path=str(registry_path) if registry_path is not None else None,
                wave_id=wave,
            ),
        ),
    )


@project_mount_app.command("diff")
def project_mount_diff(
    ctx: typer.Context,
    project: ProjectOpt,
    entity: EntityOpt = None,
    contract_file: ContractFileOpt = None,
    from_bundle: FromBundleOpt = None,
    registry_path: OptionalRegistryPathOpt = None,
    wave: WaveOpt = None,
) -> None:
    """Diff mounted contracts against a contract file, bundle, registry, or snapshot."""
    run_cli_action(
        ctx,
        lambda c: c.diff_mounted_contracts(
            project,
            contract_file=str(contract_file) if contract_file is not None else None,
            from_bundle=str(from_bundle) if from_bundle is not None else None,
            registry_path=str(registry_path) if registry_path is not None else None,
            entity_name=entity,
            wave_id=wave,
        ),
    )


def storage_estate_tests(
    ctx: typer.Context,
    project: ProjectOpt,
    target: Annotated[str, typer.Option("--target", help="Target dialect id.")] = "duckdb_local",
    wave: WaveOpt = None,
    high_water_mark: Annotated[
        str, typer.Option("--high-water-mark", help="ISO-8601 watermark filter.")
    ] = "1970-01-01T00:00:00Z",
    prefix_len: Annotated[
        int, typer.Option("--prefix-len", help="Hex prefix bucket length.")
    ] = 8,
    core_schema_override: Annotated[
        str | None, typer.Option("--core-schema-override", help="Override core Hub schema.")
    ] = None,
    execute_estate_tests: Annotated[
        bool,
        typer.Option(
            "--execute-estate-tests",
            help="Opt in to local read-only duckdb_local estate SQL execution.",
        ),
    ] = False,
) -> None:
    """Emit (and optionally execute on duckdb_local) Step-7 estate verification SQL checks."""
    run_cli_action(
        ctx,
        lambda c: c.run_estate_tests(
            project,
            EstateTestsReq(
                target_id=target,
                wave_id=wave,
                high_water_mark=high_water_mark,
                prefix_len=prefix_len,
                core_schema_override=core_schema_override,
                execute_estate_tests=execute_estate_tests,
            ),
        ),
    )


__all__ = ["project_mount_app", "registry_app", "storage_estate_tests"]

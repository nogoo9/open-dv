"""Offloaded Step 7 single-target compilation and estate verification helpers (D16 split)."""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, TypedDict

from opendv.models.conformance import EnterpriseCrosswalkContractSpec, ProofScopeEnum
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import AuditLogRecord
from opendv.models.project import DbtSqlDialect, TargetManifest
from opendv.models.wire_dtos_vault import (
    ArtifactFileSpec,
    StorageCompileReq,
    StorageTargetReq,
    TargetBundleResp,
)
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service.os_platform import atomic_write_text
from opendv.service.workflows._run_adapters import validate_project_id_or_error
from opendv.service.workflows._storage_helpers import (
    StorageIrContext,
    deterministic_receipt_id,
    emit_and_validate_estate_tests,
    execute_estate_tests_local,
    persist_target_manifest_artifact,
    resolve_storage_ir_context,
    scan_target_artifacts,
    validate_target_id,
)
from opendv.service.workflows._vault_conformance import load_conformance_and_mounts
from opendv.storage import (
    SQL_TARGET_IDS,
    DbtEmitter,
    IcebergEmitter,
    ParquetEmitter,
    SqlGlotVaultCompiler,
    TargetEvalGate,
)
from opendv.storage.emitters._estate_verify_sql import estate_result_violations


class StorageRunKwargs(TypedDict, total=False):
    """Optional Step 7 federation, rebuild, and estate-test keyword arguments."""

    wave_id: str | None
    crosswalk_contracts: Sequence[EnterpriseCrosswalkContractSpec]
    core_schema_override: str | None
    include_estate_tests: bool
    execute_estate_tests: bool
    full_rebuild: bool
    high_water_mark: str | None
    prefix_len: int | None
    is_remote_request: bool


class EstateTestKwargs(TypedDict, total=False):
    """Optional Step 7 estate-test keyword arguments."""

    target_id: str
    wave_id: str | None
    high_water_mark: str
    prefix_len: int
    core_schema_override: str | None
    execute_estate_tests: bool
    is_remote_request: bool


_STORAGE_RUN_KEYS = frozenset(StorageRunKwargs.__annotations__)


def merge_storage_opts(
    req: StorageCompileReq | StorageTargetReq | None,
    kwargs: Mapping[str, Any],
) -> tuple[bool, dict[str, Any]]:
    """Validate and merge optional StorageRunKwargs over an optional request DTO."""
    if unknown := set(kwargs) - _STORAGE_RUN_KEYS:
        raise TypeError(f"Unexpected keyword argument(s): {', '.join(sorted(unknown))}")
    wave_id = kwargs.get("wave_id")
    schema_ovr = kwargs.get("core_schema_override")
    hwm = kwargs.get("high_water_mark")
    plen = kwargs.get("prefix_len")
    cw = kwargs.get("crosswalk_contracts") or ()
    return bool(kwargs.get("is_remote_request", False)), {
        "wave_id": (req.wave_id if req is not None else None) if wave_id is None else wave_id,
        "crosswalk_contracts": cw or (req.crosswalk_contracts if req is not None else ()),
        "core_schema_override": (
            (req.core_schema_override if req is not None else None)
            if schema_ovr is None
            else schema_ovr
        ),
        "include_estate_tests": bool(
            kwargs.get("include_estate_tests") or (req.include_estate_tests if req else False)
        ),
        "execute_estate_tests": bool(
            kwargs.get("execute_estate_tests") or (req.execute_estate_tests if req else False)
        ),
        "full_rebuild": bool(kwargs.get("full_rebuild") or (req.full_rebuild if req else False)),
        "high_water_mark": (
            (req.high_water_mark if req is not None else "1970-01-01T00:00:00Z")
            if hwm is None
            else hwm
        ),
        "prefix_len": (req.prefix_len if req is not None else 8) if plen is None else plen,
    }


def resolve_crosswalks_and_schema(
    project_service: ProjectService,
    ctx: StorageIrContext,
    target_id: str,
    configs: dict[str, dict[str, Any]],
    *,
    crosswalk_contracts: Sequence[EnterpriseCrosswalkContractSpec] = (),
    core_schema_override: str | None = None,
) -> tuple[tuple[EnterpriseCrosswalkContractSpec, ...], str | None]:
    """Resolve effective crosswalk contracts and per-target core_schema_override."""
    eff_cw: tuple[EnterpriseCrosswalkContractSpec, ...]
    if crosswalk_contracts:
        eff_cw = tuple(crosswalk_contracts)
    else:
        pack, _mounts, _ports = load_conformance_and_mounts(
            project_service, ctx.view.project_id, ctx.target_wave
        )
        eff_cw = tuple(pack.crosswalks) if pack is not None else ()
    raw_override = (
        core_schema_override
        if core_schema_override is not None
        else configs.get(target_id, {}).get("core_schema_override")
    )
    eff_override = (
        raw_override.strip() if isinstance(raw_override, str) and raw_override.strip() else None
    )
    return eff_cw, eff_override


def check_execute_estate_allowed(
    target_id: str,
    *,
    execute_estate_tests: bool,
    is_remote_request: bool,
) -> None:
    """Fail closed on remote or emit-only estate SQL execution requests."""
    if not execute_estate_tests:
        return
    if is_remote_request:
        raise OpenDVError(
            "Estate SQL execution is forbidden on remote requests.",
            error_code=ErrorCode.LOOPBACK_ORIGIN_FORBIDDEN,
            context={"target_id": target_id},
        )
    if target_id != "duckdb_local":
        # shortcut: execute_estate_tests runs locally on duckdb_local only; remote warehouse
        # pushdown adapters arrive in Item 41 / follow-up.
        msg = (
            "target_id='all' cannot be combined with execute_estate_tests=True; "
            "execute estate tests explicitly against 'duckdb_local'."
            if target_id == "all"
            else (
                f"Target '{target_id}' is emit-only; local estate test execution requires "
                "'duckdb_local'."
            )
        )
        raise OpenDVError(
            msg,
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            context={"target_id": target_id, "reason": "estate_execution_emit_only"},
        )


def _execute_checked_estate_pack(
    project_service: ProjectService,
    project_id: str,
    target_id: str,
    target_dir: Path,
    *,
    holds_duckdb_write: bool = False,
) -> list[dict[str, Any]]:
    clean_pid = validate_project_id_or_error(project_id)
    db_path = target_dir / f"{clean_pid}.duckdb"
    if not db_path.is_file():
        raise OpenDVError(
            f"Local DuckDB database not found for '{project_id}'. Run migrate before "
            "execute_estate_tests.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
            context={"target_id": target_id},
        )
    pack_path = target_dir / "verification" / "estate_verification_pack.sql"
    if not pack_path.is_file():
        raise OpenDVError(
            f"Estate verification SQL pack not found for '{target_id}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
            context={"target_id": target_id},
        )
    pack_sql = pack_path.read_text(encoding="utf-8")
    holder_id = f"est-{uuid.uuid4().hex[:10]}"
    lease_key: str | None = None
    if not holds_duckdb_write:
        lease = project_service.claim_job_lease(
            project_id,
            lease_kind="duckdb_export_read",
            target_id="duckdb_local",
            holder_run_id=holder_id,
            ttl_seconds=60,
            step="step7",
        )
        lease_key = lease.lease_key
    try:
        results = execute_estate_tests_local(
            db_path, pack_sql, execute_estate_tests=True, dialect=target_id
        )
    finally:
        if lease_key is not None:
            with contextlib.suppress(OpenDVError):
                project_service.release_job_lease(
                    project_id, lease_key=lease_key, holder_run_id=holder_id
                )
    violations = estate_result_violations(results)
    if violations:
        raise OpenDVError(
            f"Estate verification failed with {len(violations)} violation(s): "
            + "; ".join(violations[:3]),
            error_code=ErrorCode.VERIFICATION_GATE_FAILED,
            context={
                "reason": "estate_verification_failed",
                "target_id": target_id,
                "violation_count": len(violations),
            },
        )
    return results


def finalize_estate_pack_for_target(
    project_service: ProjectService,
    ctx: StorageIrContext,
    project_id: str,
    target_id: str,
    target_dir: Path,
    *,
    dbt_sql_dialect: DbtSqlDialect,
    include_estate_tests: bool,
    execute_estate_tests: bool,
    core_schema_override: str | None,
    high_water_mark: str,
    prefix_len: int,
    existing_sha: str | None,
    is_remote_request: bool,
    holds_duckdb_write: bool = False,
    pack_already_fresh: bool = False,
) -> tuple[str | None, ProofScopeEnum | None]:
    """Emit fresh estate pack, optionally execute on duckdb_local under lease, and check counts."""
    check_execute_estate_allowed(
        target_id,
        execute_estate_tests=execute_estate_tests,
        is_remote_request=is_remote_request,
    )
    eff_include = include_estate_tests or execute_estate_tests
    pack_path = target_dir / "verification" / "estate_verification_pack.sql"
    estate_sha = existing_sha
    if eff_include and (not pack_already_fresh or estate_sha is None or not pack_path.is_file()):
        estate_sha, _rels = emit_and_validate_estate_tests(
            ctx.ir,
            target_id,
            target_dir,
            dbt_sql_dialect=dbt_sql_dialect,
            locks=ctx.locks,
            high_water_mark=high_water_mark,
            prefix_len=prefix_len,
            core_schema_override=core_schema_override,
            include_estate_tests=True,
        )
    proof_scope: ProofScopeEnum | None = None
    if execute_estate_tests:
        _execute_checked_estate_pack(
            project_service,
            project_id,
            target_id,
            target_dir,
            holds_duckdb_write=holds_duckdb_write,
        )
        proof_scope = "ESTATE_WAREHOUSE_PUSHDOWN"
    return estate_sha, proof_scope


def compile_single_target_artifact(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    targets_root: Path,
    configs: dict[str, dict[str, Any]],
    project_id: str,
    req: StorageCompileReq,
    *,
    wave_id: str | None = None,
    ir_ctx: StorageIrContext | None = None,
    holder_run_id: str | None = None,
    expected_lease_epoch: int | None = None,
    crosswalk_contracts: Sequence[EnterpriseCrosswalkContractSpec] = (),
    core_schema_override: str | None = None,
    include_estate_tests: bool = False,
    execute_estate_tests: bool = False,
    full_rebuild: bool = False,
    high_water_mark: str | None = None,
    prefix_len: int | None = None,
    is_remote_request: bool = False,
) -> TargetBundleResp:
    """Compile DDL/DML or format bundle into runtime targets/ and persist TARGET_MANIFEST."""
    tid = validate_target_id(req.target_id)
    eff_include = bool(include_estate_tests or getattr(req, "include_estate_tests", False))
    eff_execute = bool(execute_estate_tests or getattr(req, "execute_estate_tests", False))
    eff_full = bool(full_rebuild or getattr(req, "full_rebuild", False))
    eff_cw_in = crosswalk_contracts or tuple(getattr(req, "crosswalk_contracts", ()))
    eff_schema_in = (
        core_schema_override
        if core_schema_override is not None
        else getattr(req, "core_schema_override", None)
    )
    eff_hwm = (
        high_water_mark
        if high_water_mark is not None
        else getattr(req, "high_water_mark", "1970-01-01T00:00:00Z")
    )
    eff_prefix = prefix_len if prefix_len is not None else getattr(req, "prefix_len", 8)
    check_execute_estate_allowed(
        tid, execute_estate_tests=eff_execute, is_remote_request=is_remote_request
    )
    eff_include = eff_include or eff_execute

    ctx = ir_ctx or resolve_storage_ir_context(
        project_service,
        runtime_store,
        project_id,
        wave_id=wave_id,
        require_explicit_or_open=False,
    )
    eff_cw, eff_schema = resolve_crosswalks_and_schema(
        project_service,
        ctx,
        tid,
        configs,
        crosswalk_contracts=eff_cw_in,
        core_schema_override=eff_schema_in,
    )
    ir = ctx.ir
    prior_ir = None if eff_full else ctx.prior_ir
    locks, cert_status = ctx.locks, ctx.cert_status
    target_dir = targets_root / tid
    target_dir.mkdir(parents=True, exist_ok=True)
    gate = TargetEvalGate()

    manifest: TargetManifest
    if tid in SQL_TARGET_IDS:
        bundle = SqlGlotVaultCompiler(tid).compile(
            ir,
            prior_ir=prior_ir,
            locks=locks,
            output_dir=target_dir,
            certification_status=cert_status,
            crosswalk_contracts=eff_cw,
            core_schema_override=eff_schema,
            include_estate_tests=eff_include,
            high_water_mark=eff_hwm,
            prefix_len=eff_prefix,
        )
        gate.verify_sql_ast(
            tid,
            bundle.full_sql,
            ir=ir,
            locks=locks,
            physical_aliases=bundle.physical_aliases,
        )
        if tid == "duckdb_local" and req.verify_runtime:
            stubs_sql = bundle.files.get("00_mounted_stubs_local_only.sql", "")
            ddl_with_stubs = f"{stubs_sql}\n{bundle.ddl_sql}" if stubs_sql else bundle.ddl_sql
            gate.verify_duckdb_runtime(
                ir,
                ddl_with_stubs,
                bundle.dml_sql,
                physical_aliases=bundle.physical_aliases,
                include_estate_tests=eff_include,
                core_schema_override=eff_schema,
            )
        manifest = bundle.manifest or TargetManifest(
            target_id=tid,
            last_compiled_wave=ir.wave_number,
            verification_tier=bundle.dialect_profile.verification_tier,
            certification_status=cert_status,
            physical_aliases=bundle.physical_aliases,
        )
    elif tid == "iceberg":
        ice = IcebergEmitter().emit(ir, prior_ir=prior_ir, locks=locks, output_dir=target_dir)
        gate.verify_format_bundle("iceberg", target_dir, ir)
        manifest = ice.manifest
    elif tid == "parquet":
        pq_bundle = ParquetEmitter().emit(ir, target_dir, locks=locks)
        gate.verify_format_bundle("parquet", target_dir, ir)
        manifest = pq_bundle.manifest
    else:
        dbt_bundle = DbtEmitter().emit(
            ir,
            dbt_sql_dialect=req.dbt_sql_dialect,
            locks=locks,
            output_dir=target_dir,
            crosswalk_contracts=eff_cw,
            core_schema_override=eff_schema,
            include_estate_tests=eff_include,
            high_water_mark=eff_hwm,
            prefix_len=eff_prefix,
        )
        gate.verify_format_bundle("dbt", target_dir, ir, dbt_sql_dialect=req.dbt_sql_dialect)
        manifest = dbt_bundle.manifest

    estate_sha, proof_scope = finalize_estate_pack_for_target(
        project_service,
        ctx,
        project_id,
        tid,
        target_dir,
        dbt_sql_dialect=req.dbt_sql_dialect,
        include_estate_tests=eff_include,
        execute_estate_tests=eff_execute,
        core_schema_override=eff_schema,
        high_water_mark=eff_hwm,
        prefix_len=eff_prefix,
        existing_sha=manifest.estate_sql_pack_sha256,
        is_remote_request=is_remote_request,
        holds_duckdb_write=False,
        pack_already_fresh=(tid in SQL_TARGET_IDS or tid == "dbt"),
    )
    pre_artifacts: list[ArtifactFileSpec] = scan_target_artifacts(tid, target_dir)
    receipt_id = deterministic_receipt_id(project_id, ir.wave_number, tid, pre_artifacts)
    receipts = list(manifest.eval_receipts)
    if receipt_id not in receipts:
        receipts.append(receipt_id)
    updates: dict[str, Any] = {
        "eval_receipts": receipts,
        "certification_status": cert_status,
        "generated_files": [a.relpath for a in pre_artifacts],
        "estate_sql_pack_sha256": estate_sha,
    }
    if proof_scope is not None:
        updates["proof_scope"] = proof_scope
    final_manifest = manifest.model_copy(update=updates)
    atomic_write_text(
        target_dir / "target_manifest.json",
        final_manifest.model_dump_json(indent=2),
    )
    artifacts = scan_target_artifacts(tid, target_dir)
    persist_target_manifest_artifact(
        project_service,
        project_id,
        target_id=tid,
        wave_id=ctx.eff_wave_id,
        manifest=final_manifest,
        audit_record=AuditLogRecord(
            event_type="EVAL_RECEIPT",
            actor="system",
            step="step7",
            summary=f"Compiled target '{tid}' wave {ir.wave_number} ({receipt_id}).",
            details={
                "target_id": tid,
                "wave_number": ir.wave_number,
                "receipt_id": receipt_id,
                "artifact_count": len(artifacts),
                "estate_sql_pack_sha256": estate_sha,
            },
        ),
        holder_run_id=holder_run_id,
        expected_lease_epoch=expected_lease_epoch,
    )
    return TargetBundleResp(target_id=tid, manifest=final_manifest, artifacts=artifacts)


def run_estate_tests_for_target(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    targets_root: Path,
    configs: dict[str, dict[str, Any]],
    project_id: str,
    *,
    target_id: str = "duckdb_local",
    wave_id: str | None = None,
    high_water_mark: str = "1970-01-01T00:00:00Z",
    prefix_len: int = 8,
    core_schema_override: str | None = None,
    execute_estate_tests: bool = False,
    is_remote_request: bool = False,
) -> dict[str, Any]:
    """Emit (and optionally execute locally) the read-only estate SQL pack for target_id."""
    tid = validate_target_id(target_id)
    check_execute_estate_allowed(
        tid, execute_estate_tests=execute_estate_tests, is_remote_request=is_remote_request
    )
    ctx = resolve_storage_ir_context(
        project_service,
        runtime_store,
        project_id,
        wave_id=wave_id,
        require_explicit_or_open=False,
    )
    _cw, eff_schema = resolve_crosswalks_and_schema(
        project_service,
        ctx,
        tid,
        configs,
        core_schema_override=core_schema_override,
    )
    target_dir = targets_root / tid
    target_dir.mkdir(parents=True, exist_ok=True)
    estate_sha, relpaths = emit_and_validate_estate_tests(
        ctx.ir,
        tid,
        target_dir,
        dbt_sql_dialect=ctx.view.settings_snapshot.dbt_sql_dialect,
        locks=ctx.locks,
        high_water_mark=high_water_mark,
        prefix_len=prefix_len,
        core_schema_override=eff_schema,
        include_estate_tests=True,
    )
    results: list[dict[str, Any]] = []
    if execute_estate_tests:
        results = _execute_checked_estate_pack(
            project_service,
            project_id,
            tid,
            target_dir,
            holds_duckdb_write=False,
        )
    return {
        "target_id": tid,
        "estate_sql_pack_sha256": estate_sha,
        "files": relpaths,
        "executed": execute_estate_tests,
        "proof_scope": "ESTATE_WAREHOUSE_PUSHDOWN" if execute_estate_tests else "FULL_LOCAL",
        "results": results,
    }


__all__ = [
    "EstateTestKwargs",
    "StorageRunKwargs",
    "check_execute_estate_allowed",
    "compile_single_target_artifact",
    "finalize_estate_pack_for_target",
    "merge_storage_opts",
    "resolve_crosswalks_and_schema",
    "run_estate_tests_for_target",
]

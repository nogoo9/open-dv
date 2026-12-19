"""Offloaded Step 7 materialization/regeneration orchestrator split from storage_svc (D16)."""

from __future__ import annotations

import contextlib
import shutil
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from opendv.models.conformance import EnterpriseCrosswalkContractSpec
from opendv.models.errors import OpenDVError
from opendv.models.events import AuditLogRecord
from opendv.models.project import TargetManifest
from opendv.models.wire_dtos_vault import MigrationApplyResp, StorageCompileReq
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service.workflows._storage_compile import (
    check_execute_estate_allowed,
    compile_single_target_artifact,
    finalize_estate_pack_for_target,
    resolve_crosswalks_and_schema,
)
from opendv.service.workflows._storage_helpers import (
    persist_target_manifest_artifact,
    preflight_storage_seal,
    resolve_storage_ir_context,
    stage_structured_source_attachments,
    validate_target_id,
)
from opendv.storage import materialize_duckdb_local, materialize_parquet_local


def apply_target_materialization(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    workspace_root: Path,
    targets_root: Path,
    configs: dict[str, dict[str, Any]],
    project_id: str,
    target_id: str,
    *,
    wave_id: str | None,
    regenerate: bool,
    seal: bool,
    crosswalk_contracts: Sequence[EnterpriseCrosswalkContractSpec] = (),
    core_schema_override: str | None = None,
    include_estate_tests: bool = False,
    execute_estate_tests: bool = False,
    full_rebuild: bool = False,
    high_water_mark: str = "1970-01-01T00:00:00Z",
    prefix_len: int = 8,
    is_remote_request: bool = False,
) -> MigrationApplyResp:
    """Materialize or regenerate target_id with optional estate verification and wave sealing."""
    tid = validate_target_id(target_id)
    check_execute_estate_allowed(
        tid,
        execute_estate_tests=execute_estate_tests,
        is_remote_request=is_remote_request,
    )
    eff_regen = regenerate or full_rebuild
    ctx = resolve_storage_ir_context(
        project_service,
        runtime_store,
        project_id,
        wave_id=wave_id,
        require_explicit_or_open=not eff_regen,
        seal=seal,
    )
    if seal:
        preflight_storage_seal(project_service, ctx)

    target_dir = targets_root / tid
    holder_id = f"{'reg' if eff_regen else 'mig'}-{uuid.uuid4().hex[:10]}"
    job_lease_key: str | None = None
    duck_lease_key: str | None = None
    fence_epoch: int | None = None

    try:
        if seal:
            job_lease = project_service.claim_job_lease(
                project_id,
                lease_kind="active_job_lease",
                target_id=None,
                holder_run_id=holder_id,
                ttl_seconds=300,
                step="step7",
            )
            job_lease_key = job_lease.lease_key
            fence_epoch = job_lease.lease_epoch

        if tid == "duckdb_local":
            duck_lease = project_service.claim_job_lease(
                project_id,
                lease_kind="duckdb_write",
                target_id=tid,
                holder_run_id=holder_id,
                ttl_seconds=300,
                step="step7",
            )
            duck_lease_key = duck_lease.lease_key
            if fence_epoch is None:
                fence_epoch = duck_lease.lease_epoch

        if eff_regen and target_dir.exists() and tid not in ("duckdb_local", "parquet"):
            shutil.rmtree(target_dir)

        resp: MigrationApplyResp
        if tid in ("duckdb_local", "parquet"):
            cw, eff_schema = resolve_crosswalks_and_schema(
                project_service,
                ctx,
                tid,
                configs,
                crosswalk_contracts=crosswalk_contracts,
                core_schema_override=core_schema_override,
            )
            with contextlib.ExitStack() as stack:
                attachments, meta_only = stage_structured_source_attachments(
                    project_service,
                    runtime_store,
                    workspace_root,
                    project_id,
                    ctx.view,
                    wave_id=ctx.eff_wave_id,
                    exit_stack=stack,
                )
                if tid == "duckdb_local":
                    resp = materialize_duckdb_local(
                        ctx.ir,
                        target_dir,
                        attachments,
                        prior_ir=None if full_rebuild else ctx.prior_ir,
                        locks=ctx.locks,
                        metadata_only=meta_only,
                        regenerate=eff_regen,
                        crosswalk_contracts=cw,
                        core_schema_override=eff_schema,
                    )
                else:
                    resp = materialize_parquet_local(
                        ctx.ir,
                        target_dir,
                        attachments,
                        locks=ctx.locks,
                        metadata_only=meta_only,
                        regenerate=eff_regen,
                    )
            manifest = TargetManifest.model_validate_json(
                (target_dir / "target_manifest.json").read_text(encoding="utf-8")
            )
            if include_estate_tests or execute_estate_tests:
                estate_sha, proof_scope = finalize_estate_pack_for_target(
                    project_service,
                    ctx,
                    project_id,
                    tid,
                    target_dir,
                    dbt_sql_dialect=ctx.view.settings_snapshot.dbt_sql_dialect,
                    include_estate_tests=include_estate_tests,
                    execute_estate_tests=execute_estate_tests,
                    core_schema_override=eff_schema,
                    high_water_mark=high_water_mark,
                    prefix_len=prefix_len,
                    existing_sha=manifest.estate_sql_pack_sha256,
                    is_remote_request=is_remote_request,
                    holds_duckdb_write=(duck_lease_key is not None),
                )
                updates: dict[str, Any] = {"estate_sql_pack_sha256": estate_sha}
                if proof_scope is not None:
                    updates["proof_scope"] = proof_scope
                manifest = manifest.model_copy(update=updates)
                (target_dir / "target_manifest.json").write_text(
                    manifest.model_dump_json(indent=2), encoding="utf-8"
                )
            persist_target_manifest_artifact(
                project_service,
                project_id,
                target_id=tid,
                wave_id=ctx.eff_wave_id,
                manifest=manifest,
                audit_record=AuditLogRecord(
                    event_type="MIGRATION_REGENERATED" if eff_regen else "MIGRATION_APPLIED",
                    actor="system",
                    step="step7",
                    summary=(
                        f"{'Regenerated' if eff_regen else 'Migrated'} target '{tid}' "
                        f"wave {resp.wave_number} (rows_loaded={resp.rows_loaded})."
                    ),
                    details={
                        "target_id": tid,
                        "wave_number": resp.wave_number,
                        "rows_loaded": resp.rows_loaded,
                        "verified": resp.verified,
                    },
                ),
                holder_run_id=holder_id if seal else None,
                expected_lease_epoch=fence_epoch,
            )
        else:
            compiled = compile_single_target_artifact(
                project_service,
                runtime_store,
                targets_root,
                configs,
                project_id,
                StorageCompileReq(
                    target_id=tid,
                    dbt_sql_dialect=ctx.view.settings_snapshot.dbt_sql_dialect,
                ),
                wave_id=ctx.eff_wave_id,
                ir_ctx=ctx,
                holder_run_id=holder_id if seal else None,
                expected_lease_epoch=fence_epoch,
                crosswalk_contracts=crosswalk_contracts,
                core_schema_override=core_schema_override,
                include_estate_tests=include_estate_tests,
                execute_estate_tests=execute_estate_tests,
                full_rebuild=full_rebuild,
                high_water_mark=high_water_mark,
                prefix_len=prefix_len,
                is_remote_request=is_remote_request,
            )
            resp = MigrationApplyResp(
                target_id=compiled.target_id,
                wave_number=ctx.ir.wave_number,
                rows_loaded=0,
                verified=True,
            )

        if seal:
            with project_service.project_lock(project_id):
                if duck_lease_key is not None:
                    project_service.release_job_lease(
                        project_id, lease_key=duck_lease_key, holder_run_id=holder_id
                    )
                    duck_lease_key = None
                project_service.seal_wave(
                    project_id,
                    wave_id=ctx.eff_wave_id,
                    actor="human",
                    release_lease_key=job_lease_key,
                    holder_run_id=holder_id,
                )
                job_lease_key = None
        return resp
    finally:
        if duck_lease_key is not None:
            with contextlib.suppress(OpenDVError):
                project_service.release_job_lease(
                    project_id, lease_key=duck_lease_key, holder_run_id=holder_id
                )
        if job_lease_key is not None:
            with contextlib.suppress(OpenDVError):
                project_service.release_job_lease(
                    project_id, lease_key=job_lease_key, holder_run_id=holder_id
                )


__all__ = ["apply_target_materialization"]

"""Step 7 multi-target SQL/format compilation, materialization, regenerate, and query."""

from __future__ import annotations

import contextlib
import json
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import AuditLogRecord
from opendv.models.json_hasher import sha256_jcs
from opendv.models.project import DbtSqlDialect, RevisionMetadata, TargetManifest
from opendv.models.project_spi import ArtifactKind, ArtifactWriteOp, ProjectChangeSet
from opendv.models.wire_dtos_vault import (
    ArtifactFileSpec,
    MigrationApplyResp,
    SqlQueryReq,
    SqlQueryResult,
    StorageCompileReq,
    StorageTargetReq,
    TargetBundleResp,
)
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._mcp_ports import list_all_project_artifacts
from opendv.service.os_platform import atomic_write_text
from opendv.service.workflows._run_adapters import validate_project_id_or_error
from opendv.service.workflows._storage_export import (
    copy_compiled_target_to_dir,
    export_compiled_target_zip,
    list_compiled_target_files,
    read_compiled_target_file,
)
from opendv.service.workflows._storage_helpers import (
    StorageIrContext,
    deterministic_receipt_id,
    persist_target_manifest_artifact,
    preflight_storage_seal,
    resolve_storage_ir_context,
    scan_target_artifacts,
    stage_structured_source_attachments,
    validate_target_id,
)
from opendv.storage import (
    ALL_TARGET_IDS,
    SQL_TARGET_IDS,
    DbtEmitter,
    IcebergEmitter,
    ParquetEmitter,
    SqlGlotVaultCompiler,
    TargetEvalGate,
    execute_readonly_query,
    get_dialect_profile,
    materialize_duckdb_local,
    materialize_parquet_local,
)

_FORBIDDEN_CONFIG_KEY_RE = re.compile(r"(?:token|secret|password|api[_-]?key)", re.IGNORECASE)


class StorageService:
    """Step 7 compilation, migration, regeneration, evaluation receipts, and read-only SQL."""

    def __init__(
        self,
        *,
        project_service: ProjectService,
        runtime_store: RuntimeCoordinationStore,
        workspace_root: Path | str,
    ) -> None:
        self._project = project_service
        self._runtime = runtime_store
        self._workspace_root = Path(workspace_root)

    def _targets_root(self, project_id: str) -> Path:
        return self._runtime.runtime_project_dir(project_id) / "targets"

    def _load_configs(self, project_id: str) -> dict[str, dict[str, Any]]:
        arts = list_all_project_artifacts(
            self._project,
            project_id,
            kind=ArtifactKind.TARGET_CONFIG,
            is_active_only=True,
            include_payload=True,
        )
        return {art.key: dict(art.payload) for art in arts if isinstance(art.payload, dict)}

    def _latest_manifests_by_target(self, project_id: str) -> dict[str, TargetManifest]:
        arts = list_all_project_artifacts(
            self._project,
            project_id,
            kind=ArtifactKind.TARGET_MANIFEST,
            include_payload=True,
        )
        by_tid: dict[str, TargetManifest] = {}
        for art in arts:
            if art.payload is None:
                continue
            tm = TargetManifest.model_validate(art.payload)
            by_tid[tm.target_id] = tm
        return by_tid

    def list_targets(self, project_id: str) -> list[dict[str, Any]]:
        """List status and manifest summaries across all 11 supported targets."""
        self._project.get_project_view(project_id)
        configs = self._load_configs(project_id)
        by_tid = self._latest_manifests_by_target(project_id)
        targets_root = self._targets_root(project_id)
        summaries: list[dict[str, Any]] = []
        for tid in ALL_TARGET_IDS:
            profile = get_dialect_profile(tid)
            manifest_path = targets_root / tid / "target_manifest.json"
            manifest_obj: dict[str, Any] | None = None
            if manifest_path.is_file():
                manifest_obj = json.loads(manifest_path.read_text(encoding="utf-8"))
            elif tid in by_tid:
                manifest_obj = by_tid[tid].model_dump(mode="json")
            summaries.append(
                {
                    "target_id": tid,
                    "sqlglot_dialect": profile.sqlglot_dialect,
                    "verification_tier": profile.verification_tier,
                    "config": configs.get(tid, {}),
                    "compiled": manifest_obj is not None,
                    "manifest": manifest_obj,
                }
            )
        return summaries

    def list_target_manifests(self, project_id: str) -> list[TargetManifest]:
        """List validated TargetManifest records from ArtifactKind.TARGET_MANIFEST."""
        self._project.get_project_view(project_id)
        by_tid = self._latest_manifests_by_target(project_id)
        return [by_tid[tid] for tid in ALL_TARGET_IDS if tid in by_tid]

    def upsert_target_config(
        self,
        project_id: str,
        target_id: str,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        """Persist non-secret target configuration onto ArtifactKind.TARGET_CONFIG."""
        tid = validate_target_id(target_id)
        for key in config:
            if _FORBIDDEN_CONFIG_KEY_RE.search(key):
                raise OpenDVError(
                    f"Plaintext secret key '{key}' is forbidden in target config; use secret_refs.",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                )
        payload = dict(config)
        with self._project.project_lock(project_id):
            view = self._project.get_project_view(project_id)
            prior_rev_id: str | None = None
            try:
                prior = self._project.get_artifact(
                    project_id,
                    kind=ArtifactKind.TARGET_CONFIG,
                    key=tid,
                    include_payload=False,
                )
                prior_rev_id = prior.revision_id
            except OpenDVError as exc:
                if exc.error_code != ErrorCode.RESOURCE_NOT_FOUND:
                    raise
            op = ArtifactWriteOp(
                revision_id=f"tcfg-{tid}-{uuid.uuid4().hex[:8]}",
                kind=ArtifactKind.TARGET_CONFIG,
                key=tid,
                wave_id=None,
                parent_rev_id=prior_rev_id,
                content_sha256=sha256_jcs(payload),
                payload=payload,
                metadata=RevisionMetadata(actor="human", reason=f"Updated config for '{tid}'"),
                deactivate_prior_active=True,
            )
            self._project.commit_changeset(
                ProjectChangeSet(
                    project_id=project_id,
                    required_lease_epoch=view.lease_fence_epoch,
                    artifact_writes=[op],
                    expected_revisions={f"{ArtifactKind.TARGET_CONFIG}:{tid}": prior_rev_id},
                ),
                audit_records=[
                    AuditLogRecord(
                        event_type="TARGET_CONFIG_UPDATED",
                        actor="human",
                        step="step7",
                        summary=f"Updated config for target '{tid}'.",
                        details={"target_id": tid},
                    )
                ],
            )
        return payload

    def list_receipts(self, project_id: str) -> list[dict[str, Any]]:
        """List recorded Step 7 evaluation and migration audit receipts for project_id."""
        self._project.get_project_view(project_id)
        arts = list_all_project_artifacts(
            self._project,
            project_id,
            kind=ArtifactKind.AUDIT_LOG,
            include_payload=True,
        )
        receipts: list[dict[str, Any]] = []
        for art in arts:
            if isinstance(art.payload, dict) and str(art.payload.get("step") or "") == "step7":
                receipts.append(dict(art.payload))
        return receipts

    def compile_target(
        self,
        project_id: str,
        req: StorageCompileReq,
        *,
        wave_id: str | None = None,
    ) -> TargetBundleResp | list[TargetBundleResp]:
        """Compile DDL/DML or format bundle for target_id (falling back to latest sealed IR)."""
        req_wave_id = wave_id if wave_id is not None else getattr(req, "wave_id", None)
        if req.target_id == "all":
            return self.compile_all_targets(
                project_id,
                dbt_sql_dialect=req.dbt_sql_dialect,
                verify_runtime=req.verify_runtime,
                wave_id=req_wave_id,
            )
        return self._compile_single_target(project_id, req, wave_id=req_wave_id)

    def compile_all_targets(
        self,
        project_id: str,
        *,
        dbt_sql_dialect: DbtSqlDialect = "duckdb",
        verify_runtime: bool = False,
        wave_id: str | None = None,
    ) -> list[TargetBundleResp]:
        """Compile and gate all 11 supported targets deterministically."""
        self._project.get_project_view(project_id)
        return [
            self._compile_single_target(
                project_id,
                StorageCompileReq(
                    target_id=tid,
                    dbt_sql_dialect=dbt_sql_dialect,
                    verify_runtime=verify_runtime,
                ),
                wave_id=wave_id,
            )
            for tid in ALL_TARGET_IDS
        ]

    def _compile_single_target(
        self,
        project_id: str,
        req: StorageCompileReq,
        *,
        wave_id: str | None = None,
        ir_ctx: StorageIrContext | None = None,
        holder_run_id: str | None = None,
        expected_lease_epoch: int | None = None,
    ) -> TargetBundleResp:
        """Compile DDL/DML or format bundle into runtime targets/ and persist TARGET_MANIFEST."""
        tid = validate_target_id(req.target_id)
        ctx = ir_ctx or resolve_storage_ir_context(
            self._project,
            self._runtime,
            project_id,
            wave_id=wave_id,
            require_explicit_or_open=False,
        )
        ir, prior_ir, locks, cert_status = ctx.ir, ctx.prior_ir, ctx.locks, ctx.cert_status
        target_dir = self._targets_root(project_id) / tid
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
            )
            gate.verify_sql_ast(
                tid,
                bundle.full_sql,
                ir=ir,
                locks=locks,
                physical_aliases=bundle.physical_aliases,
            )
            if tid == "duckdb_local" and req.verify_runtime:
                gate.verify_duckdb_runtime(
                    ir,
                    bundle.ddl_sql,
                    bundle.dml_sql,
                    physical_aliases=bundle.physical_aliases,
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
            dbt_dialect: DbtSqlDialect = req.dbt_sql_dialect
            dbt_bundle = DbtEmitter().emit(
                ir,
                dbt_sql_dialect=dbt_dialect,
                locks=locks,
                output_dir=target_dir,
            )
            gate.verify_format_bundle("dbt", target_dir, ir, dbt_sql_dialect=dbt_dialect)
            manifest = dbt_bundle.manifest

        pre_artifacts = scan_target_artifacts(tid, target_dir)
        receipt_id = deterministic_receipt_id(project_id, ir.wave_number, tid, pre_artifacts)
        receipts = list(manifest.eval_receipts)
        if receipt_id not in receipts:
            receipts.append(receipt_id)
        final_manifest = manifest.model_copy(
            update={
                "eval_receipts": receipts,
                "certification_status": cert_status,
                "generated_files": [a.relpath for a in pre_artifacts],
            }
        )
        atomic_write_text(
            target_dir / "target_manifest.json",
            final_manifest.model_dump_json(indent=2),
        )
        artifacts = scan_target_artifacts(tid, target_dir)
        persist_target_manifest_artifact(
            self._project,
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
                },
            ),
            holder_run_id=holder_run_id,
            expected_lease_epoch=expected_lease_epoch,
        )
        return TargetBundleResp(target_id=tid, manifest=final_manifest, artifacts=artifacts)

    def _apply_materialization(
        self,
        project_id: str,
        target_id: str,
        *,
        wave_id: str | None,
        regenerate: bool,
        seal: bool,
    ) -> MigrationApplyResp:
        tid = validate_target_id(target_id)
        ctx = resolve_storage_ir_context(
            self._project,
            self._runtime,
            project_id,
            wave_id=wave_id,
            require_explicit_or_open=not regenerate,
            seal=seal,
        )
        if seal:
            preflight_storage_seal(self._project, ctx)

        target_dir = self._targets_root(project_id) / tid
        holder_id = f"{'reg' if regenerate else 'mig'}-{uuid.uuid4().hex[:10]}"
        job_lease_key: str | None = None
        duck_lease_key: str | None = None
        fence_epoch: int | None = None

        try:
            if seal:
                job_lease = self._project.claim_job_lease(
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
                duck_lease = self._project.claim_job_lease(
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

            if regenerate and target_dir.exists() and tid not in ("duckdb_local", "parquet"):
                shutil.rmtree(target_dir)

            resp: MigrationApplyResp
            if tid in ("duckdb_local", "parquet"):
                with contextlib.ExitStack() as stack:
                    attachments, meta_only = stage_structured_source_attachments(
                        self._project,
                        self._runtime,
                        self._workspace_root,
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
                            prior_ir=ctx.prior_ir,
                            locks=ctx.locks,
                            metadata_only=meta_only,
                            regenerate=regenerate,
                        )
                    else:
                        resp = materialize_parquet_local(
                            ctx.ir,
                            target_dir,
                            attachments,
                            locks=ctx.locks,
                            metadata_only=meta_only,
                            regenerate=regenerate,
                        )
                manifest = TargetManifest.model_validate_json(
                    (target_dir / "target_manifest.json").read_text(encoding="utf-8")
                )
                persist_target_manifest_artifact(
                    self._project,
                    project_id,
                    target_id=tid,
                    wave_id=ctx.eff_wave_id,
                    manifest=manifest,
                    audit_record=AuditLogRecord(
                        event_type="MIGRATION_REGENERATED" if regenerate else "MIGRATION_APPLIED",
                        actor="system",
                        step="step7",
                        summary=(
                            f"{'Regenerated' if regenerate else 'Migrated'} target '{tid}' "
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
                compiled = self._compile_single_target(
                    project_id,
                    StorageCompileReq(
                        target_id=tid,
                        dbt_sql_dialect=ctx.view.settings_snapshot.dbt_sql_dialect,
                    ),
                    wave_id=ctx.eff_wave_id,
                    ir_ctx=ctx,
                    holder_run_id=holder_id if seal else None,
                    expected_lease_epoch=fence_epoch,
                )
                resp = MigrationApplyResp(
                    target_id=compiled.target_id,
                    wave_number=ctx.ir.wave_number,
                    rows_loaded=0,
                    verified=True,
                )

            if seal:
                with self._project.project_lock(project_id):
                    if duck_lease_key is not None:
                        self._project.release_job_lease(
                            project_id, lease_key=duck_lease_key, holder_run_id=holder_id
                        )
                        duck_lease_key = None
                    self._project.seal_wave(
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
                    self._project.release_job_lease(
                        project_id, lease_key=duck_lease_key, holder_run_id=holder_id
                    )
            if job_lease_key is not None:
                with contextlib.suppress(OpenDVError):
                    self._project.release_job_lease(
                        project_id, lease_key=job_lease_key, holder_run_id=holder_id
                    )

    def migrate_target(
        self,
        project_id: str,
        req: StorageTargetReq,
        *,
        wave_id: str | None = None,
        seal: bool = False,
    ) -> MigrationApplyResp:
        """Materialize target_id (requires wave_id or open_wave_id; optionally seals atomically)."""
        req_wave_id = wave_id if wave_id is not None else getattr(req, "wave_id", None)
        req_seal = bool(seal or getattr(req, "seal", False))
        return self._apply_materialization(
            project_id,
            req.target_id,
            wave_id=req_wave_id,
            regenerate=False,
            seal=req_seal,
        )

    def regenerate_target(
        self,
        project_id: str,
        req: StorageTargetReq,
        *,
        wave_id: str | None = None,
    ) -> MigrationApplyResp:
        """Cleanly wipe target_dir and deterministically regenerate all artifacts from Wave IR."""
        req_wave_id = wave_id if wave_id is not None else getattr(req, "wave_id", None)
        return self._apply_materialization(
            project_id,
            req.target_id,
            wave_id=req_wave_id,
            regenerate=True,
            seal=False,
        )

    def query_target(
        self,
        project_id: str,
        req: SqlQueryReq,
    ) -> SqlQueryResult:
        """Execute a sandboxed read-only SQL query under a duckdb_export_read lease."""
        self._project.get_project_view(project_id)
        holder_id = f"qry-{uuid.uuid4().hex[:10]}"
        lease = self._project.claim_job_lease(
            project_id,
            lease_kind="duckdb_export_read",
            target_id="duckdb_local",
            holder_run_id=holder_id,
            ttl_seconds=60,
            step="step7",
        )
        try:
            clean_pid = validate_project_id_or_error(project_id)
            duckdb_dir = self._targets_root(clean_pid) / "duckdb_local"
            db_path = duckdb_dir / f"{clean_pid}.duckdb"
            if not db_path.is_file():
                raise OpenDVError(
                    f"Local DuckDB database not found for '{project_id}'. Run migrate first.",
                    error_code=ErrorCode.RESOURCE_NOT_FOUND,
                )
            return execute_readonly_query(db_path, req.sql, limit=req.limit)
        finally:
            with contextlib.suppress(OpenDVError):
                self._project.release_job_lease(
                    project_id, lease_key=lease.lease_key, holder_run_id=holder_id
                )

    def list_target_files(self, project_id: str, target_id: str) -> list[ArtifactFileSpec]:
        """List compiled non-database files for a storage target."""
        self._project.get_project_view(project_id)
        return list_compiled_target_files(self._targets_root(project_id), target_id)

    def read_target_file(self, project_id: str, target_id: str, relpath: str) -> tuple[bytes, str]:
        """Read one compiled target artifact after strict containment checks."""
        self._project.get_project_view(project_id)
        return read_compiled_target_file(self._targets_root(project_id), target_id, relpath)

    def export_target_bundle(
        self, project_id: str, target_id: str, output_path: Path | None = None
    ) -> Path:
        """Package compiled target artifacts into a ZIP archive."""
        clean_pid = validate_project_id_or_error(project_id)
        clean_tid = validate_target_id(target_id)
        self._project.get_project_view(clean_pid)
        tmp_name = f"{clean_pid}-{clean_tid}-{uuid.uuid4().hex[:8]}.zip"
        dest = output_path or (self._project.opendv_home / "tmp" / tmp_name)
        return export_compiled_target_zip(self._targets_root(clean_pid), clean_tid, dest)

    def copy_target_artifacts(
        self, project_id: str, target_id: str, output_dir: Path
    ) -> list[ArtifactFileSpec]:
        """Copy compiled target artifacts into output_dir."""
        self._project.get_project_view(project_id)
        return copy_compiled_target_to_dir(self._targets_root(project_id), target_id, output_dir)

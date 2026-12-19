"""Step 7 multi-target SQL/format compilation, materialization, regenerate, and query."""

from __future__ import annotations

import contextlib
import json
import re
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Unpack

from opendv.models.conformance import EnterpriseCrosswalkContractSpec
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
from opendv.service.workflows._run_adapters import validate_project_id_or_error
from opendv.service.workflows._storage_compile import (
    EstateTestKwargs,
    StorageRunKwargs,
    check_execute_estate_allowed,
    compile_single_target_artifact,
    merge_storage_opts,
    run_estate_tests_for_target,
)
from opendv.service.workflows._storage_export import (
    copy_compiled_target_to_dir,
    export_compiled_target_zip,
    list_compiled_target_files,
    read_compiled_target_file,
)
from opendv.service.workflows._storage_helpers import StorageIrContext, validate_target_id
from opendv.service.workflows._storage_materialize import apply_target_materialization
from opendv.storage import ALL_TARGET_IDS, execute_readonly_query, get_dialect_profile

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
        **kwargs: Unpack[StorageRunKwargs],
    ) -> TargetBundleResp | list[TargetBundleResp]:
        """Compile DDL/DML or format bundle for target_id (falling back to latest sealed IR)."""
        is_remote, opts = merge_storage_opts(req, kwargs)
        if req.target_id == "all":
            check_execute_estate_allowed(
                "all",
                execute_estate_tests=opts["execute_estate_tests"],
                is_remote_request=is_remote,
            )
            return self.compile_all_targets(
                project_id,
                dbt_sql_dialect=req.dbt_sql_dialect,
                verify_runtime=req.verify_runtime,
                is_remote_request=is_remote,
                **opts,
            )
        return self._compile_single_target(
            project_id, req, is_remote_request=is_remote, **opts
        )

    def compile_all_targets(
        self,
        project_id: str,
        *,
        dbt_sql_dialect: DbtSqlDialect = "duckdb",
        verify_runtime: bool = False,
        **kwargs: Unpack[StorageRunKwargs],
    ) -> list[TargetBundleResp]:
        """Compile and gate all 11 supported targets deterministically."""
        is_remote, opts = merge_storage_opts(None, kwargs)
        check_execute_estate_allowed(
            "all",
            execute_estate_tests=opts["execute_estate_tests"],
            is_remote_request=is_remote,
        )
        self._project.get_project_view(project_id)
        return [
            self._compile_single_target(
                project_id,
                StorageCompileReq(
                    target_id=tid,
                    dbt_sql_dialect=dbt_sql_dialect,
                    verify_runtime=verify_runtime,
                ),
                is_remote_request=is_remote,
                **opts,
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
        crosswalk_contracts: Sequence[EnterpriseCrosswalkContractSpec] = (),
        core_schema_override: str | None = None,
        include_estate_tests: bool = False,
        execute_estate_tests: bool = False,
        full_rebuild: bool = False,
        high_water_mark: str = "1970-01-01T00:00:00Z",
        prefix_len: int = 8,
        is_remote_request: bool = False,
    ) -> TargetBundleResp:
        return compile_single_target_artifact(
            self._project,
            self._runtime,
            self._targets_root(project_id),
            self._load_configs(project_id),
            project_id,
            req,
            wave_id=wave_id,
            ir_ctx=ir_ctx,
            holder_run_id=holder_run_id,
            expected_lease_epoch=expected_lease_epoch,
            crosswalk_contracts=crosswalk_contracts,
            core_schema_override=core_schema_override,
            include_estate_tests=include_estate_tests,
            execute_estate_tests=execute_estate_tests,
            full_rebuild=full_rebuild,
            high_water_mark=high_water_mark,
            prefix_len=prefix_len,
            is_remote_request=is_remote_request,
        )

    def run_estate_tests(
        self,
        project_id: str,
        **kwargs: Unpack[EstateTestKwargs],
    ) -> dict[str, Any]:
        """Emit (and optionally execute on duckdb_local) estate verification SQL checks."""
        return run_estate_tests_for_target(
            self._project,
            self._runtime,
            self._targets_root(project_id),
            self._load_configs(project_id),
            project_id,
            **kwargs,
        )

    def _apply_materialization(
        self,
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
        return apply_target_materialization(
            self._project,
            self._runtime,
            self._workspace_root,
            self._targets_root(project_id),
            self._load_configs(project_id),
            project_id,
            target_id,
            wave_id=wave_id,
            regenerate=regenerate,
            seal=seal,
            crosswalk_contracts=crosswalk_contracts,
            core_schema_override=core_schema_override,
            include_estate_tests=include_estate_tests,
            execute_estate_tests=execute_estate_tests,
            full_rebuild=full_rebuild,
            high_water_mark=high_water_mark,
            prefix_len=prefix_len,
            is_remote_request=is_remote_request,
        )

    def migrate_target(
        self,
        project_id: str,
        req: StorageTargetReq,
        *,
        seal: bool = False,
        **kwargs: Unpack[StorageRunKwargs],
    ) -> MigrationApplyResp:
        """Materialize target_id (requires wave_id or open_wave_id; optionally seals atomically)."""
        is_remote, opts = merge_storage_opts(req, kwargs)
        return self._apply_materialization(
            project_id,
            req.target_id,
            regenerate=False,
            seal=bool(seal or req.seal),
            is_remote_request=is_remote,
            **opts,
        )

    def regenerate_target(
        self,
        project_id: str,
        req: StorageTargetReq,
        **kwargs: Unpack[StorageRunKwargs],
    ) -> MigrationApplyResp:
        """Cleanly wipe target_dir and deterministically regenerate all artifacts from Wave IR."""
        is_remote, opts = merge_storage_opts(req, kwargs)
        return self._apply_materialization(
            project_id,
            req.target_id,
            regenerate=True,
            seal=False,
            is_remote_request=is_remote,
            **opts,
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

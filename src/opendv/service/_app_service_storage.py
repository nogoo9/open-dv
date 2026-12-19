"""Step 7 Storage Compile, Migrate, Regenerate, Receipts & Query Mixin for OpenDVService."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Unpack

from opendv.models.events import ExternalMcpReceipt
from opendv.models.project import DbtSqlDialect, TargetManifest
from opendv.models.wire_dtos_vault import (
    ArtifactFileSpec,
    MigrationApplyResp,
    SqlQueryReq,
    SqlQueryResult,
    StorageCompileReq,
    StorageTargetReq,
    TargetBundleResp,
)
from opendv.service.workflows._run_adapters import list_external_mcp_receipts
from opendv.service.workflows._storage_compile import EstateTestKwargs, StorageRunKwargs

if TYPE_CHECKING:
    from opendv.project import ProjectService
    from opendv.service.workflows.storage_svc import StorageService


class _AppServiceStorageMixin:
    """Step 7 storage compilation, target materialization, and artifact passthroughs."""

    storage: StorageService
    project_service: ProjectService

    def list_targets(self, project_id: str) -> list[dict[str, Any]]:
        return self.storage.list_targets(project_id)

    def list_target_manifests(self, project_id: str) -> list[TargetManifest]:
        return self.storage.list_target_manifests(project_id)

    def upsert_target_config(
        self, project_id: str, target_id: str, config: dict[str, Any]
    ) -> dict[str, Any]:
        return self.storage.upsert_target_config(project_id, target_id, config)

    def list_storage_receipts(self, project_id: str) -> list[dict[str, Any]]:
        return self.storage.list_receipts(project_id)

    def list_external_mcp_receipts(self, project_id: str) -> list[ExternalMcpReceipt]:
        return list_external_mcp_receipts(self.project_service, project_id)

    def compile_target(
        self,
        project_id: str,
        req: StorageCompileReq,
        **kwargs: Unpack[StorageRunKwargs],
    ) -> TargetBundleResp | list[TargetBundleResp]:
        return self.storage.compile_target(project_id, req, **kwargs)

    def compile_all_targets(
        self,
        project_id: str,
        *,
        dbt_sql_dialect: DbtSqlDialect = "duckdb",
        verify_runtime: bool = False,
        **kwargs: Unpack[StorageRunKwargs],
    ) -> list[TargetBundleResp]:
        return self.storage.compile_all_targets(
            project_id,
            dbt_sql_dialect=dbt_sql_dialect,
            verify_runtime=verify_runtime,
            **kwargs,
        )

    def migrate_target(
        self,
        project_id: str,
        req: StorageTargetReq,
        *,
        seal: bool = False,
        **kwargs: Unpack[StorageRunKwargs],
    ) -> MigrationApplyResp:
        return self.storage.migrate_target(project_id, req, seal=seal, **kwargs)

    def regenerate_target(
        self,
        project_id: str,
        req: StorageTargetReq,
        **kwargs: Unpack[StorageRunKwargs],
    ) -> MigrationApplyResp:
        return self.storage.regenerate_target(project_id, req, **kwargs)

    def run_estate_tests(
        self,
        project_id: str,
        **kwargs: Unpack[EstateTestKwargs],
    ) -> dict[str, Any]:
        return self.storage.run_estate_tests(project_id, **kwargs)

    def query_target(self, project_id: str, req: SqlQueryReq) -> SqlQueryResult:
        return self.storage.query_target(project_id, req)

    def list_target_files(self, project_id: str, target_id: str) -> list[ArtifactFileSpec]:
        return self.storage.list_target_files(project_id, target_id)

    def read_target_file(self, project_id: str, target_id: str, relpath: str) -> tuple[bytes, str]:
        return self.storage.read_target_file(project_id, target_id, relpath)

    def export_target_bundle(
        self, project_id: str, target_id: str, output_path: Path | None = None
    ) -> Path:
        return self.storage.export_target_bundle(project_id, target_id, output_path)

    def copy_target_artifacts(
        self, project_id: str, target_id: str, output_dir: Path
    ) -> list[ArtifactFileSpec]:
        return self.storage.copy_target_artifacts(project_id, target_id, output_dir)

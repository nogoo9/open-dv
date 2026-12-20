"""Conformance registry, mount, explain-scope, and estate-tests CLI client mixin."""

from __future__ import annotations

from opendv.cli._client_workflows import CliWorkflowMixin, proj_route
from opendv.models.conformance import MountedEntityContractSpec
from opendv.models.wire_dtos_conformance import (
    ConformanceContractPayload,
    ConformanceDiffReq,
    ConformanceDiffResp,
    ConformanceProposeReq,
    ConformanceProposeResp,
    ConformancePublishReq,
    ConformancePublishResp,
    ConformanceRegistryInitResp,
    ConformanceRegistryListResp,
    ConformanceRegistryPathReq,
    ConformanceRegistryStatusResp,
    ConformanceRegistryVerifyResp,
    ConformanceSnapshotReq,
    ConformanceSnapshotResp,
    EstateTestsReq,
    EstateTestsResp,
    ExplainScopeReq,
    MountedContractSummaryResp,
    ProjectMountAddReq,
    ProjectMountUpgradeReq,
)
from opendv.models.wire_dtos_vault import ExplainScopeResp, MountedEpochDiff


class CliConformanceMixin(CliWorkflowMixin):
    """Conformance registry, mount, explain-scope, and estate-tests client methods."""

    def init_conformance_registry(self, registry_path: str) -> ConformanceRegistryInitResp:
        """Initialize a one-file-per-contract conformance registry directory."""
        req = ConformanceRegistryPathReq(registry_path=registry_path)
        return self._call(
            lambda s: ConformanceRegistryInitResp.model_validate(
                s.init_conformance_registry(req.registry_path)
            ),
            ConformanceRegistryInitResp,
            "POST",
            "/api/v1/conformance/registry/init",
            json_body=req.model_dump(mode="json"),
        )

    def get_conformance_registry_status(
        self, registry_path: str
    ) -> ConformanceRegistryStatusResp:
        """Return compact counts, Git HEAD SHA, and Merkle digest for registry_path."""
        return self._call(
            lambda s: ConformanceRegistryStatusResp.model_validate(
                s.get_conformance_registry_status(registry_path)
            ),
            ConformanceRegistryStatusResp,
            "GET",
            "/api/v1/conformance/registry/status",
            params={"registry_path": registry_path},
        )

    def verify_conformance_registry(
        self, registry_path: str
    ) -> ConformanceRegistryVerifyResp:
        """Verify JCS schemas, ownership uniqueness, and witness vectors."""
        req = ConformanceRegistryPathReq(registry_path=registry_path)
        return self._call(
            lambda s: ConformanceRegistryVerifyResp.model_validate(
                s.verify_conformance_registry(req.registry_path)
            ),
            ConformanceRegistryVerifyResp,
            "POST",
            "/api/v1/conformance/registry/verify",
            json_body=req.model_dump(mode="json"),
        )

    def list_conformance_contracts(self, registry_path: str) -> ConformanceRegistryListResp:
        """List all Hub, crosswalk, and domain contracts in registry_path."""
        return self._call(
            lambda s: ConformanceRegistryListResp.model_validate(
                s.list_conformance_contracts(registry_path)
            ),
            ConformanceRegistryListResp,
            "GET",
            "/api/v1/conformance/registry/list",
            params={"registry_path": registry_path},
        )

    def publish_conformance_contract(
        self, registry_path: str, contract: ConformanceContractPayload
    ) -> ConformancePublishResp:
        """Publish one canonical JCS contract file into registry_path."""
        req = ConformancePublishReq(registry_path=registry_path, contract=contract)
        return self._call(
            lambda s: ConformancePublishResp.model_validate(
                s.publish_conformance_contract(req.registry_path, req.contract)
            ),
            ConformancePublishResp,
            "POST",
            "/api/v1/conformance/registry/publish",
            json_body=req.model_dump(mode="json"),
        )

    def propose_conformance_from_project(
        self, req: ConformanceProposeReq
    ) -> ConformanceProposeResp:
        """Write local contract proposals from project_id without auto-pushing Git."""
        return self._call(
            lambda s: ConformanceProposeResp.model_validate(
                s.propose_conformance_from_project(
                    req.registry_path,
                    req.project_id,
                    hub_name=req.hub_name,
                    crosswalk_name=req.crosswalk_name,
                    target_schema_hint=req.target_schema_hint,
                )
            ),
            ConformanceProposeResp,
            "POST",
            "/api/v1/conformance/registry/propose",
            json_body=req.model_dump(mode="json"),
        )

    def snapshot_conformance_registry(
        self, project_id: str, req: ConformanceSnapshotReq
    ) -> ConformanceSnapshotResp:
        """Pin registry_path into project.sqlite as ArtifactKind.CONFORMANCE_SNAPSHOT."""
        return self._call(
            lambda s: ConformanceSnapshotResp.model_validate(
                s.snapshot_conformance_registry(
                    project_id, req.registry_path, wave_id=req.wave_id
                )
            ),
            ConformanceSnapshotResp,
            "POST",
            proj_route(project_id, "/conformance/snapshot"),
            json_body=req.model_dump(mode="json"),
        )

    def diff_conformance_contracts(self, req: ConformanceDiffReq) -> ConformanceDiffResp:
        """Compute compatibility diff between two conformance contracts."""
        return self._call(
            lambda s: ConformanceDiffResp.model_validate(
                s.diff_conformance_contracts(req.old_contract, req.new_contract)
            ),
            ConformanceDiffResp,
            "POST",
            "/api/v1/conformance/registry/diff",
            json_body=req.model_dump(mode="json"),
        )

    def mount_conformance_contract(
        self, project_id: str, req: ProjectMountAddReq
    ) -> list[MountedEntityContractSpec]:
        """Copy-on-pin a PublishedDomainContract JSON or .opendv.zip into project.sqlite."""
        return self._call_list(
            lambda s: s.mount_conformance_contract(
                project_id,
                role=req.role,
                contract_file=req.contract_file,
                from_bundle=req.from_bundle,
                entity_name=req.entity_name,
                wave_id=req.wave_id,
            ),
            MountedEntityContractSpec,
            "POST",
            proj_route(project_id, "/mounts/add"),
            json_body=req.model_dump(mode="json"),
        )

    def list_mounted_contracts(
        self,
        project_id: str,
        *,
        wave_id: str | None = None,
        registry_path: str | None = None,
    ) -> list[MountedContractSummaryResp]:
        """List mounted contracts enriched with UPSTREAM_WAVE_AVAILABLE advisories."""
        params: dict[str, str] = {}
        if wave_id is not None:
            params["wave_id"] = wave_id
        if registry_path is not None:
            params["registry_path"] = registry_path
        return self._call_list(
            lambda s: [
                MountedContractSummaryResp.model_validate(r)
                for r in s.list_mounted_contracts(
                    project_id, wave_id=wave_id, registry_path=registry_path
                )
            ],
            MountedContractSummaryResp,
            "GET",
            proj_route(project_id, "/mounts"),
            params=params or None,
        )

    def upgrade_mounted_contract(
        self, project_id: str, req: ProjectMountUpgradeReq
    ) -> list[MountedEntityContractSpec]:
        """Upgrade pinned mounted contracts while enforcing epoch monotonicity."""
        return self._call_list(
            lambda s: s.upgrade_mounted_contract(
                project_id,
                entity_name=req.entity_name,
                contract_file=req.contract_file,
                from_bundle=req.from_bundle,
                registry_path=req.registry_path,
                wave_id=req.wave_id,
            ),
            MountedEntityContractSpec,
            "POST",
            proj_route(project_id, "/mounts/upgrade"),
            json_body=req.model_dump(mode="json"),
        )

    def diff_mounted_contracts(
        self,
        project_id: str,
        *,
        contract_file: str | None = None,
        from_bundle: str | None = None,
        registry_path: str | None = None,
        entity_name: str | None = None,
        wave_id: str | None = None,
    ) -> list[MountedEpochDiff]:
        """Diff mounted contracts against a contract file, bundle, registry, or snapshot."""
        params: dict[str, str] = {}
        for k, v in (
            ("contract_file", contract_file),
            ("from_bundle", from_bundle),
            ("registry_path", registry_path),
            ("entity_name", entity_name),
            ("wave_id", wave_id),
        ):
            if v is not None:
                params[k] = v
        return self._call_list(
            lambda s: [
                MountedEpochDiff.model_validate(r)
                for r in s.diff_mounted_contracts(
                    project_id,
                    contract_file=contract_file,
                    from_bundle=from_bundle,
                    registry_path=registry_path,
                    entity_name=entity_name,
                    wave_id=wave_id,
                )
            ],
            MountedEpochDiff,
            "GET",
            proj_route(project_id, "/mounts/diff"),
            params=params or None,
        )

    def explain_run_scope(self, project_id: str, req: ExplainScopeReq) -> ExplainScopeResp:
        """Compute dry-run dirty/clean scope, Z3 invalidations, and budget estimate."""
        return self._call(
            lambda s: s.explain_run_scope(
                project_id,
                wave_id=req.wave_id,
                full_rebuild=req.full_rebuild,
                registry_path=req.registry_path,
            ),
            ExplainScopeResp,
            "POST",
            proj_route(project_id, "/vault/explain-scope"),
            json_body=req.model_dump(mode="json"),
        )

    def run_estate_tests(self, project_id: str, req: EstateTestsReq) -> EstateTestsResp:
        """Emit (and optionally execute locally) Step-7 estate verification SQL checks."""
        return self._call(
            lambda s: EstateTestsResp.model_validate(
                s.run_estate_tests(
                    project_id,
                    target_id=req.target_id,
                    wave_id=req.wave_id,
                    high_water_mark=req.high_water_mark,
                    prefix_len=req.prefix_len,
                    core_schema_override=req.core_schema_override,
                    execute_estate_tests=req.execute_estate_tests,
                )
            ),
            EstateTestsResp,
            "POST",
            proj_route(project_id, "/storage/estate-tests"),
            json_body=req.model_dump(mode="json"),
        )


__all__ = ["CliConformanceMixin"]

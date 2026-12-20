"""Enterprise Conformance Registry and explain-scope mixin for OpenDVService."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from opendv.models.conformance import PublishedDomainContract
from opendv.models.wire_dtos_vault import ExplainScopeResp
from opendv.service.workflows._conformance_registry_svc import ConformanceContract
from opendv.service.workflows._conformance_registry_svc import (
    diff_conformance_contracts as _diff_conformance_contracts,
)
from opendv.service.workflows._conformance_registry_svc import (
    get_conformance_registry_status as _get_status,
)
from opendv.service.workflows._conformance_registry_svc import (
    init_conformance_registry as _init_registry,
)
from opendv.service.workflows._conformance_registry_svc import (
    list_conformance_contracts as _list_contracts,
)
from opendv.service.workflows._conformance_registry_svc import (
    propose_conformance_from_project as _propose_from_project,
)
from opendv.service.workflows._conformance_registry_svc import (
    publish_conformance_contract as _publish_contract,
)
from opendv.service.workflows._conformance_registry_svc import (
    snapshot_conformance_registry as _snapshot_registry,
)
from opendv.service.workflows._conformance_registry_svc import (
    verify_conformance_registry as _verify_registry,
)

if TYPE_CHECKING:
    from opendv.project import ProjectService
    from opendv.service.workflows.vault_svc import VaultService


class _AppServiceConformanceMixin:
    """Thin delegating mixin exposing Git conformance registry and explain-scope operations."""

    workspace_root: Path
    project_service: ProjectService
    vault: VaultService

    def init_conformance_registry(
        self,
        registry_path: Path | str,
        *,
        is_remote_request: bool = False,
    ) -> dict[str, Any]:
        """Initialize a one-file-per-contract conformance registry directory."""
        return _init_registry(
            registry_path,
            workspace_root=self.workspace_root,
            is_remote_request=is_remote_request,
        )

    def get_conformance_registry_status(
        self,
        registry_path: Path | str,
        *,
        is_remote_request: bool = False,
    ) -> dict[str, Any]:
        """Return compact counts, Git HEAD SHA, and Merkle digest for registry_path."""
        return _get_status(
            registry_path,
            workspace_root=self.workspace_root,
            is_remote_request=is_remote_request,
        )

    def verify_conformance_registry(
        self,
        registry_path: Path | str,
        *,
        is_remote_request: bool = False,
    ) -> dict[str, Any]:
        """Verify JCS contract schemas, ownership uniqueness, and witness vectors."""
        return _verify_registry(
            registry_path,
            workspace_root=self.workspace_root,
            is_remote_request=is_remote_request,
        )

    def list_conformance_contracts(
        self,
        registry_path: Path | str,
        *,
        is_remote_request: bool = False,
    ) -> dict[str, Any]:
        """List all Hub, crosswalk, and domain contracts from registry_path."""
        return _list_contracts(
            registry_path,
            workspace_root=self.workspace_root,
            is_remote_request=is_remote_request,
        )

    def publish_conformance_contract(
        self,
        registry_path: Path | str,
        contract: ConformanceContract,
        *,
        is_remote_request: bool = False,
    ) -> dict[str, Any]:
        """Validate and atomically publish one canonical JCS contract file."""
        return _publish_contract(
            registry_path,
            contract,
            workspace_root=self.workspace_root,
            is_remote_request=is_remote_request,
        )

    def propose_conformance_from_project(
        self,
        registry_path: Path | str,
        project_id: str,
        *,
        hub_name: str | None = None,
        crosswalk_name: str | None = None,
        target_schema_hint: str = "vault_core",
        is_remote_request: bool = False,
    ) -> dict[str, Any]:
        """Write local contract proposal files from project_id without auto-pushing Git."""
        return _propose_from_project(
            self.project_service,
            registry_path,
            project_id,
            hub_name=hub_name,
            crosswalk_name=crosswalk_name,
            target_schema_hint=target_schema_hint,
            workspace_root=self.workspace_root,
            is_remote_request=is_remote_request,
        )

    def snapshot_conformance_registry(
        self,
        project_id: str,
        registry_path: Path | str,
        *,
        wave_id: str | None = None,
        is_remote_request: bool = False,
    ) -> dict[str, Any]:
        """Pin registry_path into project.sqlite as ArtifactKind.CONFORMANCE_SNAPSHOT."""
        return _snapshot_registry(
            self.project_service,
            project_id,
            registry_path,
            wave_id=wave_id,
            workspace_root=self.workspace_root,
            is_remote_request=is_remote_request,
        )

    def diff_conformance_contracts(
        self,
        old_contract: ConformanceContract | PublishedDomainContract,
        new_contract: ConformanceContract | PublishedDomainContract,
    ) -> dict[str, Any]:
        """Compute deterministic breaking/non-breaking diff between two contracts."""
        return _diff_conformance_contracts(old_contract, new_contract)

    def explain_run_scope(
        self,
        project_id: str,
        *,
        wave_id: str | None = None,
        full_rebuild: bool = False,
        registry_path: Path | str | None = None,
        is_remote_request: bool = False,
    ) -> ExplainScopeResp:
        """Compute dry-run dirty/clean scope, Z3 invalidations, and budget estimate."""
        return self.vault.explain_run_scope(
            project_id,
            wave_id=wave_id,
            full_rebuild=full_rebuild,
            registry_path=registry_path,
            is_remote_request=is_remote_request,
        )


__all__ = ["_AppServiceConformanceMixin"]

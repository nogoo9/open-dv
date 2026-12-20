"""Layer-1 Pydantic v2 wire DTOs for Enterprise Conformance Registry, Mounts & Estate Tests."""

from __future__ import annotations

from typing import Any

from pydantic import Field

from opendv.models.conformance import (
    DomainOwnershipContractSpec,
    EnterpriseCrosswalkContractSpec,
    EnterpriseHubContractSpec,
    LogicalPortContractSpec,
    MountEmissionMode,
    ProofScopeEnum,
    PublishedDomainContract,
)
from opendv.models.diagnostics import StrictModel

ConformanceContractPayload = (
    EnterpriseHubContractSpec
    | EnterpriseCrosswalkContractSpec
    | DomainOwnershipContractSpec
)
ConformanceDiffPayload = (
    EnterpriseHubContractSpec
    | EnterpriseCrosswalkContractSpec
    | DomainOwnershipContractSpec
    | PublishedDomainContract
)


class ConformanceRegistryPathReq(StrictModel):
    """Request payload referencing a local Git conformance registry directory."""

    registry_path: str = Field(min_length=1)


class ConformanceRegistryInitResp(StrictModel):
    """Response payload for conformance registry directory initialization."""

    registry_path: str
    directories: list[str] = Field(default_factory=list)
    git_commit_sha: str | None = None
    registry_sha256: str
    initialized: bool = True


class ConformanceRegistryStatusResp(StrictModel):
    """Compact summary counts, Git commit SHA, and Merkle digest for a registry."""

    registry_path: str
    git_commit_sha: str | None = None
    registry_sha256: str
    hub_count: int = Field(ge=0)
    crosswalk_count: int = Field(ge=0)
    domain_count: int = Field(ge=0)
    hub_names: list[str] = Field(default_factory=list)
    crosswalk_names: list[str] = Field(default_factory=list)
    domain_ids: list[str] = Field(default_factory=list)
    file_digests: dict[str, str] = Field(default_factory=dict)


class ConformanceRegistryVerifyResp(StrictModel):
    """Verification receipt for conformance registry schemas, ownership, and witnesses."""

    valid: bool
    registry_path: str
    git_commit_sha: str | None = None
    registry_sha256: str
    file_count: int = Field(ge=0)
    witness_checks_passed: int = Field(ge=0)
    errors: list[str] = Field(default_factory=list)


class ConformanceRegistryListResp(StrictModel):
    """Full list of contracts and file digests in a conformance registry."""

    registry_path: str
    git_commit_sha: str | None = None
    registry_sha256: str
    hubs: list[EnterpriseHubContractSpec] = Field(default_factory=list)
    crosswalks: list[EnterpriseCrosswalkContractSpec] = Field(default_factory=list)
    domains: list[DomainOwnershipContractSpec] = Field(default_factory=list)
    file_digests: dict[str, str] = Field(default_factory=dict)


class ConformancePublishReq(StrictModel):
    """Request payload publishing one canonical JCS contract into a registry."""

    registry_path: str = Field(min_length=1)
    contract: ConformanceContractPayload


class ConformancePublishResp(StrictModel):
    """Publication receipt for one canonical conformance contract file."""

    contract_type: str
    name: str
    relpath: str
    contract_epoch: int = Field(ge=0)
    contract_sha256: str
    registry_sha256: str
    git_commit_sha: str | None = None


class ConformanceProposeReq(StrictModel):
    """Request payload writing local contract proposals from a project's IR."""

    registry_path: str = Field(min_length=1)
    project_id: str = Field(min_length=1)
    hub_name: str | None = None
    crosswalk_name: str | None = None
    target_schema_hint: str = "vault_core"


class ConformanceProposeResp(StrictModel):
    """Receipt listing contract files written by a local registry proposal."""

    project_id: str
    proposals: list[ConformancePublishResp] = Field(default_factory=list)


class ConformanceSnapshotReq(StrictModel):
    """Request payload pinning a conformance registry snapshot onto a project wave."""

    registry_path: str = Field(min_length=1)
    wave_id: str | None = None


class ConformanceSnapshotResp(StrictModel):
    """Pinned ArtifactKind.CONFORMANCE_SNAPSHOT revision receipt."""

    revision_id: str
    registry_sha256: str
    git_commit_sha: str | None = None


class ConformanceDiffReq(StrictModel):
    """Request payload diffing two conformance contracts."""

    old_contract: ConformanceDiffPayload
    new_contract: ConformanceDiffPayload


class ConformanceDiffResp(StrictModel):
    """Deterministic compatibility diff between two conformance contract versions."""

    old_epoch: int = Field(ge=0)
    new_epoch: int = Field(ge=0)
    epoch_delta: int
    status_change: str | None = None
    is_breaking: bool
    breaking_reasons: list[str] = Field(default_factory=list)
    added_ports: list[str] = Field(default_factory=list)
    removed_ports: list[str] = Field(default_factory=list)
    changed_ports: list[str] = Field(default_factory=list)


class ProjectMountAddReq(StrictModel):
    """Request payload mounting a PublishedDomainContract JSON or .opendv.zip into a project."""

    role: MountEmissionMode = "EXTERNAL_READ_ONLY"
    contract_file: str | None = None
    from_bundle: str | None = None
    entity_name: str | None = None
    wave_id: str | None = None


class ProjectMountUpgradeReq(StrictModel):
    """Request payload upgrading pinned mounted contracts inside a project."""

    entity_name: str | None = None
    contract_file: str | None = None
    from_bundle: str | None = None
    registry_path: str | None = None
    wave_id: str | None = None


class MountedContractSummaryResp(StrictModel):
    """Mounted upstream entity contract enriched with UPSTREAM_WAVE_AVAILABLE advisories."""

    upstream_project_id: str
    upstream_wave_number: int = Field(ge=1)
    entity_name: str
    mount_role: MountEmissionMode
    contract_epoch: int = Field(ge=0)
    contract_sha256: str
    hub_contract: EnterpriseHubContractSpec | None = None
    logical_ports: list[LogicalPortContractSpec] = Field(default_factory=list)
    advisories: list[str] = Field(default_factory=list)
    available_epoch: int | None = Field(default=None, ge=0)
    is_breaking_upgrade: bool = False


class ExplainScopeReq(StrictModel):
    """Dry-run impact scope request for POST /projects/{project_id}/vault/explain-scope."""

    wave_id: str | None = None
    full_rebuild: bool = False
    registry_path: str | None = None


class EstateTestsReq(StrictModel):
    """Request payload for Step-7 estate verification SQL emission and optional local execution."""

    target_id: str = "duckdb_local"
    wave_id: str | None = None
    high_water_mark: str = "1970-01-01T00:00:00Z"
    prefix_len: int = Field(default=8, ge=1, le=64)
    core_schema_override: str | None = None
    execute_estate_tests: bool = False


class EstateTestsResp(StrictModel):
    """Receipt returned by POST /projects/{project_id}/storage/estate-tests."""

    target_id: str
    estate_sql_pack_sha256: str
    files: list[str] = Field(default_factory=list)
    executed: bool = False
    proof_scope: ProofScopeEnum
    results: list[dict[str, Any]] = Field(default_factory=list)


__all__ = [
    "ConformanceContractPayload",
    "ConformanceDiffPayload",
    "ConformanceDiffReq",
    "ConformanceDiffResp",
    "ConformanceProposeReq",
    "ConformanceProposeResp",
    "ConformancePublishReq",
    "ConformancePublishResp",
    "ConformanceRegistryInitResp",
    "ConformanceRegistryListResp",
    "ConformanceRegistryPathReq",
    "ConformanceRegistryStatusResp",
    "ConformanceRegistryVerifyResp",
    "ConformanceSnapshotReq",
    "ConformanceSnapshotResp",
    "EstateTestsReq",
    "EstateTestsResp",
    "ExplainScopeReq",
    "MountedContractSummaryResp",
    "ProjectMountAddReq",
    "ProjectMountUpgradeReq",
]

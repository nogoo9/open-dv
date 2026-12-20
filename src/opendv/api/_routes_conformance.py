"""Conformance Registry & Project Mount API routes (Layer 5, D18 loopback guarded)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Request

from opendv.models.conformance import MountedEntityContractSpec
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.wire_dtos_conformance import (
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
    MountedContractSummaryResp,
    ProjectMountAddReq,
    ProjectMountUpgradeReq,
)
from opendv.models.wire_dtos_vault import MountedEpochDiff

from ._route_helpers import get_service
from ._security import is_remote_request

router = APIRouter()


def _require_loopback(request: Request, label: str) -> bool:
    """Fail closed with LOOPBACK_ORIGIN_FORBIDDEN when remote callers access local paths."""
    remote = is_remote_request(request)
    if remote:
        raise OpenDVError(
            f"Local filesystem {label} access is forbidden on remote requests.",
            error_code=ErrorCode.LOOPBACK_ORIGIN_FORBIDDEN,
            context={"field": label},
        )
    return remote


@router.post("/conformance/registry/init", response_model=ConformanceRegistryInitResp)
def init_conformance_registry(
    request: Request, body: ConformanceRegistryPathReq
) -> ConformanceRegistryInitResp:
    remote = _require_loopback(request, "registry_path")
    res = get_service(request).init_conformance_registry(
        body.registry_path, is_remote_request=remote
    )
    return ConformanceRegistryInitResp.model_validate(res)


@router.get("/conformance/registry/status", response_model=ConformanceRegistryStatusResp)
def get_conformance_registry_status(
    request: Request,
    registry_path: Annotated[str, Query(min_length=1)],
) -> ConformanceRegistryStatusResp:
    remote = _require_loopback(request, "registry_path")
    res = get_service(request).get_conformance_registry_status(
        registry_path, is_remote_request=remote
    )
    return ConformanceRegistryStatusResp.model_validate(res)


@router.post("/conformance/registry/verify", response_model=ConformanceRegistryVerifyResp)
def verify_conformance_registry(
    request: Request, body: ConformanceRegistryPathReq
) -> ConformanceRegistryVerifyResp:
    remote = _require_loopback(request, "registry_path")
    res = get_service(request).verify_conformance_registry(
        body.registry_path, is_remote_request=remote
    )
    return ConformanceRegistryVerifyResp.model_validate(res)


@router.get("/conformance/registry/list", response_model=ConformanceRegistryListResp)
def list_conformance_contracts(
    request: Request,
    registry_path: Annotated[str, Query(min_length=1)],
) -> ConformanceRegistryListResp:
    remote = _require_loopback(request, "registry_path")
    res = get_service(request).list_conformance_contracts(
        registry_path, is_remote_request=remote
    )
    return ConformanceRegistryListResp.model_validate(res)


@router.post("/conformance/registry/publish", response_model=ConformancePublishResp)
def publish_conformance_contract(
    request: Request, body: ConformancePublishReq
) -> ConformancePublishResp:
    remote = _require_loopback(request, "registry_path")
    res = get_service(request).publish_conformance_contract(
        body.registry_path, body.contract, is_remote_request=remote
    )
    return ConformancePublishResp.model_validate(res)


@router.post("/conformance/registry/propose", response_model=ConformanceProposeResp)
def propose_conformance_from_project(
    request: Request, body: ConformanceProposeReq
) -> ConformanceProposeResp:
    remote = _require_loopback(request, "registry_path")
    res = get_service(request).propose_conformance_from_project(
        body.registry_path,
        body.project_id,
        hub_name=body.hub_name,
        crosswalk_name=body.crosswalk_name,
        target_schema_hint=body.target_schema_hint,
        is_remote_request=remote,
    )
    return ConformanceProposeResp.model_validate(res)


@router.post("/conformance/registry/diff", response_model=ConformanceDiffResp)
def diff_conformance_contracts(
    request: Request, body: ConformanceDiffReq
) -> ConformanceDiffResp:
    res = get_service(request).diff_conformance_contracts(
        body.old_contract, body.new_contract
    )
    return ConformanceDiffResp.model_validate(res)


@router.post(
    "/projects/{project_id}/conformance/snapshot",
    response_model=ConformanceSnapshotResp,
)
def snapshot_conformance_registry(
    request: Request, project_id: str, body: ConformanceSnapshotReq
) -> ConformanceSnapshotResp:
    remote = _require_loopback(request, "registry_path")
    res = get_service(request).snapshot_conformance_registry(
        project_id,
        body.registry_path,
        wave_id=body.wave_id,
        is_remote_request=remote,
    )
    return ConformanceSnapshotResp.model_validate(res)


@router.post(
    "/projects/{project_id}/mounts/add",
    response_model=list[MountedEntityContractSpec],
)
def add_project_mount(
    request: Request, project_id: str, body: ProjectMountAddReq
) -> list[MountedEntityContractSpec]:
    remote = _require_loopback(request, "contract_source")
    return get_service(request).mount_conformance_contract(
        project_id,
        role=body.role,
        contract_file=body.contract_file,
        from_bundle=body.from_bundle,
        entity_name=body.entity_name,
        wave_id=body.wave_id,
        is_remote_request=remote,
    )


@router.post(
    "/projects/{project_id}/conformance/mounts",
    response_model=list[MountedEntityContractSpec],
    include_in_schema=False,
)
def add_project_mount_alias(
    request: Request, project_id: str, body: ProjectMountAddReq
) -> list[MountedEntityContractSpec]:
    return add_project_mount(request, project_id, body)


@router.get(
    "/projects/{project_id}/mounts",
    response_model=list[MountedContractSummaryResp],
)
def list_project_mounts(
    request: Request,
    project_id: str,
    wave_id: str | None = Query(default=None),
    registry_path: str | None = Query(default=None),
) -> list[MountedContractSummaryResp]:
    remote = is_remote_request(request)
    if registry_path is not None:
        _require_loopback(request, "registry_path")
    rows = get_service(request).list_mounted_contracts(
        project_id,
        wave_id=wave_id,
        registry_path=registry_path,
        is_remote_request=remote,
    )
    return [MountedContractSummaryResp.model_validate(r) for r in rows]


@router.get(
    "/projects/{project_id}/conformance/mounts",
    response_model=list[MountedContractSummaryResp],
    include_in_schema=False,
)
def list_project_mounts_alias(
    request: Request,
    project_id: str,
    wave_id: str | None = Query(default=None),
    registry_path: str | None = Query(default=None),
) -> list[MountedContractSummaryResp]:
    return list_project_mounts(
        request, project_id, wave_id=wave_id, registry_path=registry_path
    )


@router.post(
    "/projects/{project_id}/mounts/upgrade",
    response_model=list[MountedEntityContractSpec],
)
def upgrade_project_mount(
    request: Request, project_id: str, body: ProjectMountUpgradeReq
) -> list[MountedEntityContractSpec]:
    remote = is_remote_request(request)
    for field in ("contract_file", "from_bundle", "registry_path"):
        if getattr(body, field) is not None:
            _require_loopback(request, field)
    return get_service(request).upgrade_mounted_contract(
        project_id,
        entity_name=body.entity_name,
        contract_file=body.contract_file,
        from_bundle=body.from_bundle,
        registry_path=body.registry_path,
        wave_id=body.wave_id,
        is_remote_request=remote,
    )


@router.post(
    "/projects/{project_id}/conformance/mounts/upgrade",
    response_model=list[MountedEntityContractSpec],
    include_in_schema=False,
)
def upgrade_project_mount_alias(
    request: Request, project_id: str, body: ProjectMountUpgradeReq
) -> list[MountedEntityContractSpec]:
    return upgrade_project_mount(request, project_id, body)


@router.get(
    "/projects/{project_id}/mounts/diff",
    response_model=list[MountedEpochDiff],
)
def diff_project_mounts(
    request: Request,
    project_id: str,
    contract_file: str | None = Query(default=None),
    from_bundle: str | None = Query(default=None),
    registry_path: str | None = Query(default=None),
    entity_name: str | None = Query(default=None),
    wave_id: str | None = Query(default=None),
) -> list[MountedEpochDiff]:
    remote = is_remote_request(request)
    for label, val in (
        ("contract_file", contract_file),
        ("from_bundle", from_bundle),
        ("registry_path", registry_path),
    ):
        if val is not None:
            _require_loopback(request, label)
    rows = get_service(request).diff_mounted_contracts(
        project_id,
        contract_file=contract_file,
        from_bundle=from_bundle,
        registry_path=registry_path,
        entity_name=entity_name,
        wave_id=wave_id,
        is_remote_request=remote,
    )
    return [MountedEpochDiff.model_validate(r) for r in rows]


@router.get(
    "/projects/{project_id}/conformance/mounts/diff",
    response_model=list[MountedEpochDiff],
    include_in_schema=False,
)
def diff_project_mounts_alias(
    request: Request,
    project_id: str,
    contract_file: str | None = Query(default=None),
    from_bundle: str | None = Query(default=None),
    registry_path: str | None = Query(default=None),
    entity_name: str | None = Query(default=None),
    wave_id: str | None = Query(default=None),
) -> list[MountedEpochDiff]:
    return diff_project_mounts(
        request,
        project_id,
        contract_file=contract_file,
        from_bundle=from_bundle,
        registry_path=registry_path,
        entity_name=entity_name,
        wave_id=wave_id,
    )


__all__ = ["router"]

"""Groups 5-6 API routes: Step 6 Runs/CEGAR/Waivers/Guided UX & Step 7 Storage/Query."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from typing import Annotated

from fastapi import APIRouter, Body, Header, Query, Request
from fastapi.responses import Response, StreamingResponse

from opendv.models._security_guards import (
    ARCHIVE_STREAM_CHUNK_BYTES,
    build_stop_roots,
    safe_open_no_follow,
    validate_containment,
)
from opendv.models.diagnostics import AntiPatternJustification
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import ExternalMcpReceipt, RunEventLogPage, RunStep
from opendv.models.modeling_decisions import (
    ModelingDecisionCreateReq,
    ModelingDecisionPatchReq,
    ModelingDecisionsListResp,
    ModelingDecisionStatus,
    ProjectModelingDecision,
)
from opendv.models.project import TargetManifest
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.wire_dtos_conformance import (
    EstateTestsReq,
    EstateTestsResp,
    ExplainScopeReq,
)
from opendv.models.wire_dtos_discovery import HoldAnswersReq, RunControlReq, RunStateResp
from opendv.models.wire_dtos_vault import (
    ArtifactFileSpec,
    AttemptSnapshotSpec,
    ExplainScopeResp,
    GuidedRunView,
    HorizonActionReq,
    MigrationApplyResp,
    SqlQueryReq,
    SqlQueryResult,
    StorageCompileReq,
    StorageTargetReq,
    TargetBundleResp,
    VaultBuildReq,
    VaultRunPreviewResp,
    VaultStatusResp,
    VaultVerifyResp,
    WaiverSubmitReq,
)
from opendv.models.wire_dtos_visibility import VaultZoneId

from ._route_helpers import get_service, get_task_manager
from ._security import is_remote_request
from .sse import SseStreamAdapter

router = APIRouter()
_SSE = SseStreamAdapter()


@router.get("/projects/{project_id}/runs", response_model=list[RunStateResp])
def list_runs(
    request: Request,
    project_id: str,
    step: Annotated[RunStep | None, Query()] = None,
) -> list[RunStateResp]:
    return get_service(request).list_runs(project_id, step=step)


@router.post("/projects/{project_id}/runs", status_code=202, response_model=RunStateResp)
async def build_vault(
    request: Request, project_id: str, body: VaultBuildReq
) -> RunStateResp:
    if body.explain_scope:
        raise OpenDVError(
            "Use POST /api/v1/projects/{project_id}/vault/explain-scope "
            "for dry-run scope explanations.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    svc = get_service(request)
    effective_policy = body.policy or svc.get_project(project_id).settings_snapshot.cegar_policy
    if body.seal and effective_policy in ("fast", "symbolic_only"):
        raise OpenDVError(
            f"Cannot seal wave with policy '{effective_policy}'; "
            "requires 'balanced' or 'strict'.",
            error_code=ErrorCode.VERIFICATION_GATE_FAILED,
            context={"policy": effective_policy, "reason": "seal_requires_certified_policy"},
        )
    task_mgr = get_task_manager(request)
    run_id = f"run6-{uuid.uuid4().hex[:10]}"
    return await task_mgr.launch_run(
        svc,
        project_id,
        run_id,
        lambda rid: svc.build_vault(
            project_id, body, run_id=rid, wave_id=body.wave_id, seal=body.seal
        ),
        step="step6",
        policy=effective_policy,
    )


@router.get("/projects/{project_id}/runs/{rid}", response_model=RunStateResp)
def get_run(request: Request, project_id: str, rid: str) -> RunStateResp:
    return get_service(request).get_run(project_id, rid)


@router.get("/projects/{project_id}/runs/{rid}/logs", response_model=RunEventLogPage)
def get_run_logs(
    request: Request,
    project_id: str,
    rid: str,
    since_seq: int = Query(default=0, ge=0),
    limit: int | None = Query(default=None, ge=1),
) -> RunEventLogPage:
    svc = get_service(request)
    svc.get_run(project_id, rid)
    return svc.get_run_logs(project_id, rid, since_seq=since_seq, limit=limit)


@router.get(
    "/projects/{project_id}/runs/{rid}/attempts",
    response_model=list[AttemptSnapshotSpec],
)
def list_vault_attempts(
    request: Request, project_id: str, rid: str
) -> list[AttemptSnapshotSpec]:
    return get_service(request).list_vault_attempts(project_id, rid)


@router.get(
    "/projects/{project_id}/runs/{rid}/events",
    responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}},
)
async def stream_run_events(
    request: Request,
    project_id: str,
    rid: str,
    since_seq: int = Query(default=0, ge=0),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
) -> StreamingResponse:
    return await _SSE.stream_response(
        request,
        get_service(request),
        get_task_manager(request),
        project_id,
        rid,
        last_event_id=last_event_id,
        since_seq=since_seq,
        expected_step="step6",
    )


@router.post("/projects/{project_id}/runs/{rid}/controls", response_model=RunStateResp)
async def control_vault_run(
    request: Request, project_id: str, rid: str, body: RunControlReq
) -> RunStateResp:
    return await get_service(request).send_vault_control(project_id, rid, body)


@router.post(
    "/projects/{project_id}/runs/{rid}/decisions",
    status_code=202,
    response_model=RunStateResp,
)
async def submit_vault_decisions(
    request: Request, project_id: str, rid: str, body: HoldAnswersReq
) -> RunStateResp:
    svc = get_service(request)
    prior_state = svc.get_vault_run(project_id, rid)
    if prior_state.status not in ("HOLD_CHECKPOINTED", "UNCERTIFIED_DRAFT"):
        raise OpenDVError(
            f"Run '{rid}' cannot accept Hold decisions in status '{prior_state.status}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            run_id=rid,
        )
    task_mgr = get_task_manager(request)
    return await task_mgr.launch_run(
        svc,
        project_id,
        rid,
        lambda r: svc.submit_vault_decisions(project_id, r, body),
        step="step6",
        policy=prior_state.policy,
        allow_sync_failure_cleanup=False,
    )


@router.post(
    "/projects/{project_id}/runs/{rid}/horizon",
    status_code=202,
    response_model=RunStateResp,
)
async def submit_horizon_steering(
    request: Request, project_id: str, rid: str, body: HorizonActionReq
) -> RunStateResp:
    svc = get_service(request)
    prior_state = svc.get_vault_run(project_id, rid)
    if prior_state.status not in ("HOLD_CHECKPOINTED", "UNCERTIFIED_DRAFT", "COMPLETED"):
        raise OpenDVError(
            f"Run '{rid}' cannot accept Hold decisions in status '{prior_state.status}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            run_id=rid,
        )
    task_mgr = get_task_manager(request)
    return await task_mgr.launch_run(
        svc,
        project_id,
        rid,
        lambda r: svc.submit_horizon_steering(project_id, r, body, wave_id=body.wave_id),
        step="step6",
        policy=prior_state.policy,
        allow_sync_failure_cleanup=False,
    )


@router.post(
    "/projects/{project_id}/vault/waivers",
    response_model=AntiPatternJustification,
)
def submit_vault_waiver(
    request: Request, project_id: str, body: WaiverSubmitReq
) -> AntiPatternJustification:
    return get_service(request).submit_vault_waiver(project_id, body, wave_id=body.wave_id)


@router.get("/projects/{project_id}/runs/{rid}/guided-view", response_model=GuidedRunView)
def get_guided_view(request: Request, project_id: str, rid: str) -> GuidedRunView:
    return get_service(request).get_guided_view(project_id, run_id=rid)


@router.get("/projects/{project_id}/runs/{rid}/preview", response_model=VaultRunPreviewResp)
def get_vault_run_preview(
    request: Request,
    project_id: str,
    rid: str,
    zone: Annotated[VaultZoneId | None, Query()] = None,
    q: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    focus_entity: Annotated[str | None, Query()] = None,
    max_inline_bytes: Annotated[int, Query(ge=1024, le=16_777_204)] = 262_144,
) -> VaultRunPreviewResp:
    return get_service(request).get_vault_run_preview(
        project_id,
        rid,
        zone=zone,
        q=q,
        limit=limit,
        offset=offset,
        focus_entity=focus_entity,
        max_inline_bytes=max_inline_bytes,
    )


@router.get("/projects/{project_id}/vault/ir", response_model=CertifiedVaultIR)
def get_vault_ir(
    request: Request,
    project_id: str,
    wave_id: str | None = Query(default=None),
    max_inline_bytes: Annotated[int, Query(ge=1024, le=16_777_204)] = 262_144,
) -> CertifiedVaultIR:
    return get_service(request).get_vault_ir(
        project_id, wave_id=wave_id, max_inline_bytes=max_inline_bytes
    )


@router.get("/projects/{project_id}/vault/status", response_model=VaultStatusResp)
def get_vault_status(
    request: Request,
    project_id: str,
    run_id: str | None = Query(default=None),
    holds_only: bool = Query(default=False),
) -> VaultStatusResp:
    return get_service(request).get_vault_status(
        project_id, run_id=run_id, holds_only=holds_only
    )


@router.post("/projects/{project_id}/vault/explain-scope", response_model=ExplainScopeResp)
def explain_vault_scope(
    request: Request,
    project_id: str,
    body: Annotated[ExplainScopeReq | None, Body()] = None,
) -> ExplainScopeResp:
    eff = body or ExplainScopeReq()
    remote = is_remote_request(request)
    if eff.registry_path is not None and remote:
        raise OpenDVError(
            "Local filesystem registry_path access is forbidden on remote requests.",
            error_code=ErrorCode.LOOPBACK_ORIGIN_FORBIDDEN,
            context={"field": "registry_path"},
        )
    return get_service(request).explain_run_scope(
        project_id,
        wave_id=eff.wave_id,
        full_rebuild=eff.full_rebuild,
        registry_path=eff.registry_path,
        is_remote_request=remote,
    )


@router.post(
    "/projects/{project_id}/runs/explain-scope",
    response_model=ExplainScopeResp,
    include_in_schema=False,
)
def explain_runs_scope_alias(
    request: Request,
    project_id: str,
    body: Annotated[ExplainScopeReq | None, Body()] = None,
) -> ExplainScopeResp:
    return explain_vault_scope(request, project_id, body)


@router.post("/projects/{project_id}/vault/verify", response_model=VaultVerifyResp)
def verify_vault(
    request: Request,
    project_id: str,
    wave_id: str | None = Query(default=None),
) -> VaultVerifyResp:
    return get_service(request).verify_vault(project_id, wave_id=wave_id)


@router.get("/projects/{project_id}/decisions", response_model=ModelingDecisionsListResp)
def list_modeling_decisions(
    request: Request,
    project_id: str,
    status: Annotated[ModelingDecisionStatus | None, Query()] = None,
    wave_id: Annotated[str | None, Query()] = None,
) -> ModelingDecisionsListResp:
    return get_service(request).list_modeling_decisions(
        project_id, status=status, wave_id=wave_id
    )


@router.post(
    "/projects/{project_id}/decisions",
    status_code=201,
    response_model=ProjectModelingDecision,
)
def create_modeling_decision(
    request: Request,
    project_id: str,
    body: ModelingDecisionCreateReq,
) -> ProjectModelingDecision:
    return get_service(request).create_modeling_decision(project_id, body)


@router.patch(
    "/projects/{project_id}/decisions/{decision_id}",
    response_model=ProjectModelingDecision,
)
def patch_modeling_decision(
    request: Request,
    project_id: str,
    decision_id: str,
    body: ModelingDecisionPatchReq,
) -> ProjectModelingDecision:
    return get_service(request).patch_modeling_decision(project_id, decision_id, body)


@router.get(
    "/projects/{project_id}/storage/targets",
    response_model=list[TargetManifest],
)
def list_target_manifests(request: Request, project_id: str) -> list[TargetManifest]:
    return get_service(request).list_target_manifests(project_id)


@router.get(
    "/projects/{project_id}/receipts",
    response_model=list[ExternalMcpReceipt],
)
def list_external_mcp_receipts(
    request: Request, project_id: str
) -> list[ExternalMcpReceipt]:
    return get_service(request).list_external_mcp_receipts(project_id)


@router.post(
    "/projects/{project_id}/storage/compile",
    response_model=TargetBundleResp | list[TargetBundleResp],
)
def compile_target(
    request: Request, project_id: str, body: StorageCompileReq
) -> TargetBundleResp | list[TargetBundleResp]:
    return get_service(request).compile_target(
        project_id,
        body,
        wave_id=body.wave_id,
        is_remote_request=is_remote_request(request),
    )


@router.post("/projects/{project_id}/storage/migrate", response_model=MigrationApplyResp)
def migrate_target(
    request: Request, project_id: str, body: StorageTargetReq
) -> MigrationApplyResp:
    return get_service(request).migrate_target(
        project_id,
        body,
        wave_id=body.wave_id,
        seal=body.seal,
        is_remote_request=is_remote_request(request),
    )


@router.post(
    "/projects/{project_id}/storage/regenerate",
    response_model=MigrationApplyResp,
)
def regenerate_target(
    request: Request, project_id: str, body: StorageTargetReq
) -> MigrationApplyResp:
    return get_service(request).regenerate_target(
        project_id,
        body,
        wave_id=body.wave_id,
        is_remote_request=is_remote_request(request),
    )


@router.post("/projects/{project_id}/storage/estate-tests", response_model=EstateTestsResp)
def run_storage_estate_tests(
    request: Request, project_id: str, body: EstateTestsReq
) -> EstateTestsResp:
    remote = is_remote_request(request)
    if body.execute_estate_tests and remote:
        raise OpenDVError(
            "Estate SQL execution is forbidden on remote requests.",
            error_code=ErrorCode.LOOPBACK_ORIGIN_FORBIDDEN,
            context={"target_id": body.target_id},
        )
    res = get_service(request).run_estate_tests(
        project_id,
        target_id=body.target_id,
        wave_id=body.wave_id,
        high_water_mark=body.high_water_mark,
        prefix_len=body.prefix_len,
        core_schema_override=body.core_schema_override,
        execute_estate_tests=body.execute_estate_tests,
        is_remote_request=remote,
    )
    return EstateTestsResp.model_validate(res)


@router.post("/projects/{project_id}/storage/query", response_model=SqlQueryResult)
def query_target(
    request: Request, project_id: str, body: SqlQueryReq
) -> SqlQueryResult:
    return get_service(request).query_target(project_id, body)


@router.get(
    "/projects/{project_id}/storage/targets/{target_id}/files",
    response_model=list[ArtifactFileSpec],
)
def list_target_files(
    request: Request, project_id: str, target_id: str
) -> list[ArtifactFileSpec]:
    return get_service(request).list_target_files(project_id, target_id)


@router.get("/projects/{project_id}/storage/targets/{target_id}/file")
def read_target_file(
    request: Request,
    project_id: str,
    target_id: str,
    path: Annotated[str, Query(min_length=1)],
) -> Response:
    raw, media_type = get_service(request).read_target_file(project_id, target_id, path)
    return Response(content=raw, media_type=media_type)


@router.get(
    "/projects/{project_id}/storage/targets/{target_id}/bundle",
    responses={
        200: {
            "content": {
                "application/zip": {"schema": {"type": "string", "format": "binary"}}
            }
        }
    },
)
def download_target_bundle(
    request: Request, project_id: str, target_id: str
) -> StreamingResponse:
    svc = get_service(request)
    zip_path = svc.export_target_bundle(project_id, target_id)
    validate_containment(svc.project_service.opendv_home, zip_path)
    stops = build_stop_roots([svc.project_service.opendv_home])
    fd = safe_open_no_follow(zip_path, os.O_RDONLY, stop_roots=stops)
    try:
        file_size = os.fstat(fd).st_size
        fh = os.fdopen(fd, "rb")
    except Exception:
        os.close(fd)
        raise

    def _stream() -> Iterator[bytes]:
        try:
            while chunk := fh.read(ARCHIVE_STREAM_CHUNK_BYTES):
                yield chunk
        finally:
            fh.close()
            zip_path.unlink(missing_ok=True)

    return StreamingResponse(
        _stream(),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{zip_path.name}"',
            "Content-Length": str(file_size),
        },
    )


__all__ = ["router"]

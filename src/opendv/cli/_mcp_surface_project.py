"""Layer-5 unified stdio MCP state-management tool surface (17 tools)."""

from __future__ import annotations

import asyncio
import json
import os
import zipfile
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel

from opendv.cli._mcp_resources import (
    MCP_MAX_RESPONSE_BYTES,
    SECRET_KEY_RE,
    McpCapability,
    bound_json_payload,
    build_truncated_descriptor,
    json_byte_len,
    mask_artifact_envelope,
    parse_artifact_kind,
    resolve_scoped_project_id,
)
from opendv.cli._mcp_surface_lifecycle import register_shared_read_tools
from opendv.models import ProjectInitReq, ProjectSettingsPatchReq
from opendv.models._security_guards import (
    MAX_ARCHIVE_ENTRIES,
    build_stop_roots,
    safe_open_no_follow,
    stream_zip_member_bounded,
    validate_zip_member_info,
)
from opendv.models.diagnostics import AntiPatternJustification
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import (
    AuditLogRecord,
    ExternalMcpReceipt,
    GroundingReceipt,
    OcrPageReceipt,
)
from opendv.models.grounding_ext import (
    CatalogDescriptionBundle,
    GlossaryDraftBundle,
    GlossaryPatchProposal,
    PinnedGlossaryRevision,
)
from opendv.models.ontology import GraphAOntology
from opendv.models.project import (
    ConceptMemorySpec,
    EvolutionLockSpec,
    HorizonAssumptionSpec,
    ImportReadinessReport,
    OntologyProposalSpec,
    OntologyWaiverSpec,
    ProjectState,
    ProjectSummary,
    StagedCandidateSpec,
    TargetManifest,
)
from opendv.models.project_spi import (
    ARTIFACT_KIND_POLICIES,
    ArtifactEnvelope,
    ArtifactKind,
    ArtifactPage,
    LeaseRecord,
    LeaseReleaseResp,
    ProjectVerifyReport,
    WaveDetailResp,
    WaveRecord,
    WaveSealResp,
)
from opendv.models.sources import DocumentMap, SourceProfile
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.service import OpenDVService
from opendv.service._mcp_parse_tools import run_mcp_sync
from opendv.service.bundles import ConflictPolicy
from opendv.service.os_platform import validate_workspace_containment

_ARTIFACT_PAYLOAD_MODELS: dict[ArtifactKind, type[BaseModel]] = {
    ArtifactKind.ONTOLOGY: GraphAOntology,
    ArtifactKind.VAULT_IR: CertifiedVaultIR,
    ArtifactKind.EVOLUTION_LOCK: EvolutionLockSpec,
    ArtifactKind.HORIZON_ASSUMPTION: HorizonAssumptionSpec,
    ArtifactKind.CONCEPT_MEMORY: ConceptMemorySpec,
    ArtifactKind.STAGED_CANDIDATE: StagedCandidateSpec,
    ArtifactKind.ONTOLOGY_PROPOSAL: OntologyProposalSpec,
    ArtifactKind.VAULT_WAIVER: AntiPatternJustification,
    ArtifactKind.ONTOLOGY_WAIVER: OntologyWaiverSpec,
    ArtifactKind.SOURCE_PROFILE: SourceProfile,
    ArtifactKind.DOCUMENT_MAP: DocumentMap,
    ArtifactKind.TARGET_MANIFEST: TargetManifest,
    ArtifactKind.AUDIT_LOG: AuditLogRecord,
    ArtifactKind.GROUNDING_RECEIPT: GroundingReceipt,
    ArtifactKind.OCR_RECEIPT: OcrPageReceipt,
    ArtifactKind.MCP_RECEIPT: ExternalMcpReceipt,
    ArtifactKind.PROJECT_GLOSSARY: PinnedGlossaryRevision,
    ArtifactKind.CATALOG_DESCRIPTIONS: CatalogDescriptionBundle,
    ArtifactKind.GLOSSARY_DRAFT: GlossaryDraftBundle,
    ArtifactKind.GLOSSARY_PATCH: GlossaryPatchProposal,
}


def _check_no_secret_keys(obj: Any) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if SECRET_KEY_RE.search(str(k)):
                raise OpenDVError(
                    f"Plaintext secret key '{k}' is forbidden in target config; use secret_refs.",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                )
            _check_no_secret_keys(v)
    elif isinstance(obj, list):
        for item in obj:
            _check_no_secret_keys(item)


def validate_artifact_payload(kind: ArtifactKind, payload: dict[str, Any]) -> dict[str, Any]:
    """Validate raw artifact_put payload against Layer-1 StrictModel contracts."""
    if not isinstance(payload, dict):
        raise OpenDVError(
            "artifact_put payload must be a JSON object.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if ARTIFACT_KIND_POLICIES[kind].is_binary:
        raise OpenDVError(
            f"Binary artifact kind '{kind}' cannot be written via artifact_put.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            context={"artifact_kind": str(kind)},
        )
    if kind == ArtifactKind.TARGET_CONFIG:
        _check_no_secret_keys(payload)
        return dict(payload)
    model_cls = _ARTIFACT_PAYLOAD_MODELS[kind]
    return model_cls.model_validate(payload).model_dump(mode="json")

STATE_MCP_TOOL_NAMES: tuple[str, ...] = (
    "project_list",
    "project_get",
    "source_list",
    "evidence_tables_index",
    "wave_list",
    "wave_show",
    "wave_seal",
    "lease_list",
    "lease_release",
    "project_verify",
    "project_init",
    "project_delete",
    "project_import",
    "settings_patch",
    "artifact_list",
    "artifact_get",
    "artifact_put",
)

STATE_READ_ONLY_TOOLS: frozenset[str] = frozenset(
    {
        "project_list",
        "project_get",
        "source_list",
        "evidence_tables_index",
        "wave_list",
        "wave_show",
        "lease_list",
        "project_verify",
        "artifact_list",
        "artifact_get",
    }
)
STATE_AGENT_STAGE_TOOLS: frozenset[str] = STATE_READ_ONLY_TOOLS
STATE_STEWARD_TOOLS: frozenset[str] = frozenset(STATE_MCP_TOOL_NAMES)


def _inspect_pinned_bundle_project_id(
    svc: OpenDVService, bundle_path: str, pinned_project_id: str
) -> None:
    """Safely read manifest.json project_id and deny cross-project imports when pinned."""

    def _sec(msg: str) -> OpenDVError:
        return OpenDVError(msg, error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION)

    roots: list[Path] = [svc.workspace_root, svc.opendv_home]
    resolved = validate_workspace_containment(
        svc.resolve_bundle_path(bundle_path), allowed_roots=roots
    )
    try:
        fd = safe_open_no_follow(resolved, os.O_RDONLY, stop_roots=build_stop_roots(roots))
    except FileNotFoundError as exc:
        raise OpenDVError(
            f"Bundle not found: {resolved}", error_code=ErrorCode.RESOURCE_NOT_FOUND
        ) from exc
    except OSError as exc:
        raise _sec(f"Cannot open bundle '{resolved.name}': {exc}") from exc

    buf = bytearray()
    try:
        stream = os.fdopen(fd, "rb")
    except Exception:
        os.close(fd)
        raise
    try:
        with stream, zipfile.ZipFile(stream, "r") as zf:
            infos = zf.infolist()
            if len(infos) > MAX_ARCHIVE_ENTRIES:
                raise _sec("Archive entry limit exceeded.")
            seen: set[str] = set()
            m_info = next(
                (
                    i
                    for i in infos
                    if validate_zip_member_info(i, seen_normalized=seen)[0].as_posix()
                    == "manifest.json"
                ),
                None,
            )
            if m_info is None:
                raise _sec("Archive missing manifest.json.")
            stream_zip_member_bounded(
                zf,
                m_info,
                rel_posix="manifest.json",
                zip_disk_size=os.fstat(stream.fileno()).st_size,
                max_total_bytes=4 * 1024 * 1024,
                on_chunk=buf.extend,
            )
    except (zipfile.BadZipFile, OSError) as exc:
        raise _sec(f"Invalid .opendv.zip: {exc}") from exc

    try:
        obj = json.loads(bytes(buf).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _sec(f"Invalid manifest.json: {exc}") from exc
    bundle_pid = obj.get("project_id") if isinstance(obj, dict) else None
    if not isinstance(bundle_pid, str) or not bundle_pid:
        raise _sec("Invalid manifest.json project_id.")
    if bundle_pid != pinned_project_id:
        raise OpenDVError(
            f"Tool 'project_import' is pinned to '{pinned_project_id}', not '{bundle_pid}'.",
            error_code=ErrorCode.CAPABILITY_DENIED,
            context={
                "pinned_project_id": pinned_project_id,
                "project_id": bundle_pid,
                "tool": "project_import",
            },
        )


def allowed_state_tools(capability: McpCapability, *, pinned_project: bool) -> set[str]:
    """Return allowed state tool names for capability and project pinning."""
    base = set(STATE_STEWARD_TOOLS if capability == "steward_full" else STATE_READ_ONLY_TOOLS)
    if pinned_project:
        base.discard("project_list")
    return base


def register_state_mcp_tools(
    mcp: MCPServer,
    *,
    svc: OpenDVService,
    capability: McpCapability,
    pinned_project_id: str | None,
    include_shared: bool = True,
) -> None:
    """Register capability-filtered state-management MCP tools onto `mcp`."""
    allowed = allowed_state_tools(capability, pinned_project=pinned_project_id is not None)

    def _pid(req_pid: str | None, tool: str) -> str:
        return resolve_scoped_project_id(req_pid, pinned_project_id, tool_name=tool)

    if include_shared:
        register_shared_read_tools(mcp, svc=svc, pinned_project_id=pinned_project_id)

    if "project_list" in allowed:

        @mcp.tool(
            name="project_list",
            description="List non-tombstoned projects in the Open-DV workspace.",
        )
        async def project_list() -> list[ProjectSummary] | dict[str, Any]:
            def _call() -> list[ProjectSummary] | dict[str, Any]:
                items = svc.list_projects()
                return bound_json_payload(  # type: ignore[no-any-return]
                    items,
                    summary=f"Workspace project list ({len(items)} projects) exceeds 64 KB.",
                    hint="Read opendv://projects/{project_id} for individual projects.",
                )

            return await asyncio.to_thread(run_mcp_sync, "project_list", _call)

    if "wave_list" in allowed:

        @mcp.tool(name="wave_list", description="List modeling waves for a project.")
        async def wave_list(project_id: str | None = None) -> list[WaveRecord] | dict[str, Any]:
            def _call() -> list[WaveRecord] | dict[str, Any]:
                pid = _pid(project_id, "wave_list")
                waves = svc.list_waves(pid)
                return bound_json_payload(  # type: ignore[no-any-return]
                    waves,
                    summary=f"Wave list for '{pid}' ({len(waves)} waves) exceeds 64 KB.",
                    hint="Inspect a wave with wave_show(wave_id=...).",
                )

            return await asyncio.to_thread(run_mcp_sync, "wave_list", _call)

    if "wave_show" in allowed:

        @mcp.tool(name="wave_show", description="Show wave metadata and pinned revisions.")
        async def wave_show(
            wave_id: str, project_id: str | None = None
        ) -> WaveDetailResp | dict[str, Any]:
            def _call() -> WaveDetailResp | dict[str, Any]:
                pid = _pid(project_id, "wave_show")
                detail = svc.get_wave_detail(pid, wave_id)
                return bound_json_payload(  # type: ignore[no-any-return]
                    detail,
                    summary=f"Wave '{wave_id}' detail for '{pid}' exceeds 64 KB.",
                    hint="Use artifact_list(wave_id=...) for paginated pin artifacts.",
                )

            return await asyncio.to_thread(run_mcp_sync, "wave_show", _call)

    if "lease_list" in allowed:

        @mcp.tool(name="lease_list", description="List active runtime leases for a project.")
        async def lease_list(project_id: str | None = None) -> list[LeaseRecord] | dict[str, Any]:
            def _call() -> list[LeaseRecord] | dict[str, Any]:
                pid = _pid(project_id, "lease_list")
                leases = svc.list_leases(pid)
                return bound_json_payload(  # type: ignore[no-any-return]
                    leases,
                    summary=f"Lease list for '{pid}' ({len(leases)} leases) exceeds 64 KB.",
                    hint="Inspect specific leases via runtime diagnostics.",
                )

            return await asyncio.to_thread(run_mcp_sync, "lease_list", _call)

    if "project_verify" in allowed:

        @mcp.tool(
            name="project_verify",
            description="Verify SQLite integrity, JCS digests, attachments, and wave pins.",
        )
        async def project_verify(
            project_id: str | None = None,
        ) -> ProjectVerifyReport | dict[str, Any]:
            def _call() -> ProjectVerifyReport | dict[str, Any]:
                pid = _pid(project_id, "project_verify")
                report = svc.verify_project(pid)
                return bound_json_payload(  # type: ignore[no-any-return]
                    report,
                    summary=(
                        f"Verification report for '{pid}' "
                        f"(ok={report.ok}, {len(report.errors)} errors) exceeds 64 KB."
                    ),
                    hint="Inspect full verification details via `opendv project verify` CLI.",
                )

            return await asyncio.to_thread(run_mcp_sync, "project_verify", _call)

    if "artifact_list" in allowed:

        @mcp.tool(
            name="artifact_list",
            description="List cursor-paginated artifact metadata envelopes (<= 64 KB).",
        )
        async def artifact_list(
            project_id: str | None = None,
            kind: str | None = None,
            wave_id: str | None = None,
            is_active_only: bool = False,
            cursor: str | None = None,
            limit: int = 50,
        ) -> ArtifactPage | dict[str, Any]:
            def _call() -> ArtifactPage | dict[str, Any]:
                pid = _pid(project_id, "artifact_list")
                if limit < 1 or limit > 200:
                    raise OpenDVError(
                        f"limit must be between 1 and 200, got {limit}.",
                        error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                    )
                parsed_kind = parse_artifact_kind(kind) if kind is not None else None
                cur_limit = limit
                while True:
                    page = svc.list_artifacts(
                        pid,
                        kind=parsed_kind,
                        wave_id=wave_id,
                        is_active_only=is_active_only,
                        cursor=cursor,
                        limit=cur_limit,
                        include_payload=False,
                    )
                    if json_byte_len(page) <= MCP_MAX_RESPONSE_BYTES:
                        return page
                    if cur_limit <= 1:
                        return build_truncated_descriptor(
                            page,
                            summary=f"ArtifactPage item exceeds 64 KB ({len(page.items)} rows).",
                            hint="Filter by kind/wave_id or inspect individual revision_id.",
                        )
                    cur_limit = max(1, cur_limit // 2)

            return await asyncio.to_thread(run_mcp_sync, "artifact_list", _call)

    if "artifact_get" in allowed:

        @mcp.tool(
            name="artifact_get",
            description="Fetch a masked ArtifactEnvelope by revision_id or active (kind, key).",
        )
        async def artifact_get(
            project_id: str | None = None,
            revision_id: str | None = None,
            kind: str | None = None,
            key: str | None = None,
        ) -> ArtifactEnvelope | dict[str, Any]:
            def _call() -> ArtifactEnvelope | dict[str, Any]:
                pid = _pid(project_id, "artifact_get")
                parsed_kind = parse_artifact_kind(kind) if kind is not None else None
                env = svc.get_artifact(pid, revision_id=revision_id, kind=parsed_kind, key=key)
                masked = mask_artifact_envelope(svc, pid, env)
                return bound_json_payload(  # type: ignore[no-any-return]
                    masked,
                    summary=f"Artifact {masked.kind} ({masked.revision_id}) exceeds 64 KB.",
                    hint="Use artifact_list metadata or targeted workflow queries.",
                )

            return await asyncio.to_thread(run_mcp_sync, "artifact_get", _call)

    if "wave_seal" in allowed:

        @mcp.tool(
            name="wave_seal",
            description="Verify CERTIFIED status & InputProvenance and seal an OPEN wave.",
        )
        async def wave_seal(
            project_id: str | None = None, wave_id: str | None = None
        ) -> WaveSealResp:
            def _call() -> WaveSealResp:
                pid = _pid(project_id, "wave_seal")
                return svc.seal_wave(pid, wave_id=wave_id, actor="human")

            return await asyncio.to_thread(run_mcp_sync, "wave_seal", _call)

    if "lease_release" in allowed:

        @mcp.tool(
            name="lease_release",
            description="Force-release an active runtime lease and record an audit log entry.",
        )
        async def lease_release(
            lease_key: str,
            project_id: str | None = None,
            reason: str = "",
        ) -> LeaseReleaseResp:
            def _call() -> LeaseReleaseResp:
                pid = _pid(project_id, "lease_release")
                return svc.force_release_lease(
                    pid, lease_key=lease_key, reason=reason, actor="human"
                )

            return await asyncio.to_thread(run_mcp_sync, "lease_release", _call)

    if "project_init" in allowed:

        @mcp.tool(
            name="project_init",
            description="Initialize a new Open-DV project with optional settings patch.",
        )
        async def project_init(
            project_id: str,
            namespace: str,
            settings: dict[str, Any] | None = None,
        ) -> ProjectState:
            def _call() -> ProjectState:
                pid = _pid(project_id, "project_init")
                patch = (
                    ProjectSettingsPatchReq.model_validate(settings)
                    if settings is not None
                    else None
                )
                return svc.init_project(
                    ProjectInitReq(project_id=pid, domain_namespace=namespace),
                    settings_patch=patch,
                )

            return await asyncio.to_thread(run_mcp_sync, "project_init", _call)

    if "project_delete" in allowed:

        @mcp.tool(
            name="project_delete",
            description="Delete a project under lock (with optional allow_corrupt quarantine).",
        )
        async def project_delete(
            project_id: str | None = None, allow_corrupt: bool = False
        ) -> dict[str, Any]:
            def _call() -> dict[str, Any]:
                pid = _pid(project_id, "project_delete")
                svc.delete_project(pid, allow_corrupt=allow_corrupt)
                return {"project_id": pid, "deleted": True, "allow_corrupt": allow_corrupt}

            return await asyncio.to_thread(run_mcp_sync, "project_delete", _call)

    if "project_import" in allowed:

        @mcp.tool(
            name="project_import",
            description="Verify and import a portable .opendv.zip v2 bundle.",
        )
        async def project_import(
            bundle_path: str,
            conflict: ConflictPolicy = "fail",
            trust_workspace: bool = False,
        ) -> ImportReadinessReport:
            def _call() -> ImportReadinessReport:
                if pinned_project_id is not None:
                    if conflict == "rename":
                        raise OpenDVError(
                            f"Tool 'project_import' with conflict='rename' is denied when pinned "
                            f"to project '{pinned_project_id}'.",
                            error_code=ErrorCode.CAPABILITY_DENIED,
                            context={
                                "pinned_project_id": pinned_project_id,
                                "conflict": conflict,
                                "tool": "project_import",
                            },
                        )
                    _inspect_pinned_bundle_project_id(svc, bundle_path, pinned_project_id)
                return svc.import_bundle(
                    bundle_path, conflict=conflict, trust_workspace=trust_workspace
                )

            return await asyncio.to_thread(run_mcp_sync, "project_import", _call)

    if "settings_patch" in allowed:

        @mcp.tool(
            name="settings_patch",
            description="Patch per-project governance, harness, and modeling settings.",
        )
        async def settings_patch(
            patch: dict[str, Any], project_id: str | None = None
        ) -> ProjectState:
            def _call() -> ProjectState:
                pid = _pid(project_id, "settings_patch")
                req = ProjectSettingsPatchReq.model_validate(patch)
                return svc.update_project_settings(pid, req)

            return await asyncio.to_thread(run_mcp_sync, "settings_patch", _call)

    if "artifact_put" in allowed:

        @mcp.tool(
            name="artifact_put",
            description="Commit a validated JSON artifact revision (steward_full only).",
        )
        async def artifact_put(
            kind: str,
            key: str,
            payload: dict[str, Any],
            project_id: str | None = None,
            wave_id: str | None = None,
            reason: str = "",
        ) -> ArtifactEnvelope | dict[str, Any]:
            def _call() -> ArtifactEnvelope | dict[str, Any]:
                pid = _pid(project_id, "artifact_put")
                parsed_kind = parse_artifact_kind(kind)
                validated = validate_artifact_payload(parsed_kind, payload)
                env = svc.put_artifact(
                    pid,
                    kind=parsed_kind,
                    key=key,
                    payload=validated,
                    wave_id=wave_id,
                    actor="human",
                    reason=reason,
                )
                masked = mask_artifact_envelope(svc, pid, env)
                return bound_json_payload(  # type: ignore[no-any-return]
                    masked,
                    summary=f"Committed artifact {masked.kind} ({masked.revision_id}) > 64 KB.",
                    hint="Inspect via artifact_list or targeted queries.",
                )

            return await asyncio.to_thread(run_mcp_sync, "artifact_put", _call)


__all__ = [
    "STATE_AGENT_STAGE_TOOLS",
    "STATE_MCP_TOOL_NAMES",
    "STATE_READ_ONLY_TOOLS",
    "STATE_STEWARD_TOOLS",
    "allowed_state_tools",
    "register_state_mcp_tools",
]

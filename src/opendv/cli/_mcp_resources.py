"""Shared Layer-5 MCP bounds, PII/OCR consent masking, and opendv:// resource helpers."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ResourceError
from mcp.types import Resource as MCPResource
from pydantic import BaseModel, ValidationError

from opendv.cli._mcp_masking import mask_artifact_envelope
from opendv.cli._mcp_redaction import (
    SECRET_KEY_RE,
    redact_connector_config,
    redact_source_summary,
)
from opendv.cli._mcp_redaction import _redact_dict_secrets as _redact_dict_secrets
from opendv.cli._mcp_redaction import _redact_uri_userinfo as _redact_uri_userinfo
from opendv.cli._mcp_skill_resources import (
    build_skill_concrete_resources,
    register_skill_mcp_resources,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.project_spi import (
    ARTIFACT_KIND_POLICIES,
    ArtifactEnvelope,
    ArtifactKind,
)
from opendv.service import OpenDVService
from opendv.service._mcp_parse_tools import raise_mcp_tool_error

MCP_MAX_RESPONSE_BYTES = 65_536
MCP_MAX_INPUT_BYTES = 2_097_152
MCP_MAX_CONCRETE_RESOURCES = 25

McpProfile = Literal["project", "state", "parsing", "analysis", "all"]
McpCapability = Literal["read_only", "agent_stage", "steward_full"]


def resolve_scoped_project_id(
    requested_project_id: str | None,
    pinned_project_id: str | None,
    *,
    tool_name: str,
) -> str:
    """Resolve effective project_id and reject cross-project access when pinned."""
    if pinned_project_id is not None:
        if requested_project_id is not None and requested_project_id != pinned_project_id:
            raise OpenDVError(
                f"Tool '{tool_name}' is pinned to project '{pinned_project_id}', "
                f"not '{requested_project_id}'.",
                error_code=ErrorCode.CAPABILITY_DENIED,
                context={
                    "pinned_project_id": pinned_project_id,
                    "project_id": requested_project_id,
                    "tool": tool_name,
                },
            )
        return pinned_project_id
    if requested_project_id is None or not requested_project_id.strip():
        raise OpenDVError(
            f"Tool '{tool_name}' requires a non-blank 'project_id'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    return requested_project_id


def parse_artifact_kind(raw_kind: str) -> ArtifactKind:
    """Parse canonical ArtifactKind or raise SYNTAX_INVALID_ARGUMENT with context."""
    try:
        return ArtifactKind(str(raw_kind))
    except ValueError as exc:
        raise OpenDVError(
            f"Unknown artifact kind '{raw_kind}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            context={"artifact_kind": str(raw_kind)},
        ) from exc


def serialize_json_native(value: Any) -> Any:
    """Convert Pydantic models and nested containers into JSON-serializable native values."""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, list | tuple):
        return [serialize_json_native(item) for item in value]
    if isinstance(value, dict):
        return {str(k): serialize_json_native(v) for k, v in value.items()}
    return value


def json_byte_len(value: Any) -> int:
    """Return UTF-8 byte length matching MCP wire JSON serialization."""
    native = serialize_json_native(value)
    return len(json.dumps(native, indent=2, ensure_ascii=False).encode("utf-8"))


def build_truncated_descriptor(value: Any, *, summary: str, hint: str) -> dict[str, Any]:
    """Build a bounded metadata descriptor for payloads exceeding 64 KB."""
    native = serialize_json_native(value)
    compact = json.dumps(native, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return {
        "truncated": True,
        "total_bytes": len(compact),
        "sha256": hashlib.sha256(compact).hexdigest(),
        "summary": summary[:400],
        "hint": hint[:400],
    }


def bound_json_payload(
    value: Any,
    *,
    summary: str,
    hint: str,
    max_bytes: int = MCP_MAX_RESPONSE_BYTES,
) -> Any:
    """Return value if <= max_bytes serialized JSON, else a bounded truncated descriptor."""
    if json_byte_len(value) <= max_bytes:
        return value
    return build_truncated_descriptor(value, summary=summary, hint=hint)


def build_concrete_resources(
    svc: OpenDVService,
    *,
    pinned_project_id: str | None,
) -> list[MCPResource]:
    """Build <= 25 concrete opendv:// Resource entries (scoped first, else updated_at DESC)."""
    def _res(uri: str, name: str, desc: str) -> MCPResource:
        return MCPResource(uri=uri, name=name, description=desc, mime_type="application/json")

    entries: list[MCPResource] = []
    if pinned_project_id is not None:
        pid = svc.get_project(pinned_project_id).project_id
        for suffix, name, desc in (
            ("", f"project:{pid}", f"ProjectState for {pid}"),
            ("/waves", f"waves:{pid}", f"Wave records for {pid}"),
            ("/sources", f"sources:{pid}", f"Attached sources for {pid}"),
        ):
            entries.append(_res(f"opendv://projects/{pid}{suffix}", name, desc))
        for wave in sorted(svc.list_waves(pid), key=lambda w: w.wave_number, reverse=True):
            if len(entries) >= MCP_MAX_CONCRETE_RESOURCES:
                break
            entries.append(
                _res(
                    f"opendv://projects/{pid}/waves/{wave.wave_id}",
                    f"wave:{pid}:{wave.wave_id}",
                    f"Wave {wave.wave_id} ({wave.status})",
                )
            )
        return entries[:MCP_MAX_CONCRETE_RESOURCES] + build_skill_concrete_resources(
            max(0, MCP_MAX_CONCRETE_RESOURCES - len(entries))
        )

    for proj in sorted(svc.list_projects(), key=lambda p: p.updated_at, reverse=True)[
        :MCP_MAX_CONCRETE_RESOURCES
    ]:
        entries.append(
            _res(
                f"opendv://projects/{proj.project_id}",
                f"project:{proj.project_id}",
                f"Project '{proj.project_id}' ({proj.domain_namespace})",
            )
        )
    if len(entries) < MCP_MAX_CONCRETE_RESOURCES:
        entries.extend(build_skill_concrete_resources(MCP_MAX_CONCRETE_RESOURCES - len(entries)))
    return entries[:MCP_MAX_CONCRETE_RESOURCES]


def _resource_json(value: Any, *, summary: str, hint: str) -> str:
    bounded = bound_json_payload(value, summary=summary, hint=hint)
    return json.dumps(serialize_json_native(bounded), indent=2, ensure_ascii=False)


def _run_resource_sync(uri: str, fn: Callable[[], str]) -> str:
    try:
        return fn()
    except (OpenDVError, ValidationError, ValueError, OSError, RuntimeError) as exc:
        err_str = (
            exc.to_problem_details(instance=uri).model_dump_json()
            if isinstance(exc, OpenDVError)
            else str(raise_mcp_tool_error("resources/read", exc))
        )
        raise ResourceError(err_str) from exc


def _resolve_artifact_for_resource(
    svc: OpenDVService, project_id: str, kind: ArtifactKind, key: str
) -> ArtifactEnvelope:
    policy = ARTIFACT_KIND_POLICIES[kind]
    if policy.mutability != "append_only":
        try:
            return svc.get_artifact(project_id, kind=kind, key=key)
        except OpenDVError as exc:
            if exc.error_code != ErrorCode.RESOURCE_NOT_FOUND:
                raise
            env = svc.get_artifact(project_id, revision_id=key)
            if env.kind != kind:
                raise OpenDVError(
                    f"Artifact '{key}' of kind '{kind}' not found in project '{project_id}'.",
                    error_code=ErrorCode.RESOURCE_NOT_FOUND,
                ) from exc
            return env

    try:
        env = svc.get_artifact(project_id, revision_id=key)
    except OpenDVError as exc:
        if exc.error_code != ErrorCode.RESOURCE_NOT_FOUND:
            raise
    else:
        if env.kind == kind:
            return env
    cursor: str | None = None
    latest_match: ArtifactEnvelope | None = None
    while True:
        page = svc.list_artifacts(project_id, kind=kind, cursor=cursor, limit=200)
        for item in page.items:
            if item.key == key:
                latest_match = item
        if page.next_cursor is None:
            break
        cursor = page.next_cursor
    if latest_match is None:
        raise OpenDVError(
            f"Artifact {kind}:{key} not found in project '{project_id}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    return svc.get_artifact(project_id, revision_id=latest_match.revision_id)


def register_opendv_resources(
    mcp: MCPServer,
    *,
    svc: OpenDVService,
    pinned_project_id: str | None,
) -> None:
    """Register project + bundled skill opendv:// resource templates (distinct from list)."""
    register_skill_mcp_resources(mcp, max_bytes=MCP_MAX_RESPONSE_BYTES)

    async def _read_scoped(uri: str, project_id: str, fn: Callable[[str], str]) -> str:
        def _call() -> str:
            pid = resolve_scoped_project_id(
                project_id, pinned_project_id, tool_name="resources/read"
            )
            return fn(pid)

        return await asyncio.to_thread(_run_resource_sync, uri, _call)

    @mcp.resource(
        "opendv://projects/{project_id}",
        name="project_state_template",
        description="Read ProjectState JSON for a project.",
        mime_type="application/json",
    )
    async def read_project(project_id: str) -> str:
        return await _read_scoped(
            f"opendv://projects/{project_id}",
            project_id,
            lambda pid: _resource_json(
                svc.get_project(pid),
                summary=f"ProjectState for '{pid}' exceeds 64 KB.",
                hint="Inspect waves or sources individually.",
            ),
        )

    @mcp.resource(
        "opendv://projects/{project_id}/waves",
        name="project_waves_template",
        description="Read WaveRecord list JSON for a project.",
        mime_type="application/json",
    )
    async def read_waves(project_id: str) -> str:
        return await _read_scoped(
            f"opendv://projects/{project_id}/waves",
            project_id,
            lambda pid: _resource_json(
                svc.list_waves(pid),
                summary=f"Wave list for '{pid}' exceeds 64 KB.",
                hint="Read opendv://projects/{project_id}/waves/{wave_id}.",
            ),
        )

    @mcp.resource(
        "opendv://projects/{project_id}/waves/{wave_id}",
        name="project_wave_detail_template",
        description="Read WaveDetailResp JSON for a wave.",
        mime_type="application/json",
    )
    async def read_wave_detail(project_id: str, wave_id: str) -> str:
        return await _read_scoped(
            f"opendv://projects/{project_id}/waves/{wave_id}",
            project_id,
            lambda pid: _resource_json(
                svc.get_wave_detail(pid, wave_id),
                summary=f"Wave '{wave_id}' detail for '{pid}' exceeds 64 KB.",
                hint="Use artifact_list(wave_id=...) with pagination.",
            ),
        )

    @mcp.resource(
        "opendv://projects/{project_id}/artifacts/{kind}/{key}",
        name="project_artifact_template",
        description="Read masked ArtifactEnvelope JSON by kind and key/revision_id.",
        mime_type="application/json",
    )
    async def read_artifact(project_id: str, kind: str, key: str) -> str:
        def _build(pid: str) -> str:
            parsed_kind = parse_artifact_kind(kind)
            masked = mask_artifact_envelope(
                svc, pid, _resolve_artifact_for_resource(svc, pid, parsed_kind, key)
            )
            return _resource_json(
                masked,
                summary=f"Artifact {parsed_kind} ({masked.revision_id}) exceeds 64 KB.",
                hint="Use artifact_list metadata or targeted workflow queries.",
            )

        return await _read_scoped(
            f"opendv://projects/{project_id}/artifacts/{kind}/{key}", project_id, _build
        )

    @mcp.resource(
        "opendv://projects/{project_id}/sources",
        name="project_sources_template",
        description="Read attached SourceSummary list JSON (secrets redacted).",
        mime_type="application/json",
    )
    async def read_sources(project_id: str) -> str:
        return await _read_scoped(
            f"opendv://projects/{project_id}/sources",
            project_id,
            lambda pid: _resource_json(
                [redact_source_summary(src) for src in svc.list_sources(pid)],
                summary=f"Source list for '{pid}' exceeds 64 KB.",
                hint="Use evidence_tables_index with source_id filter.",
            ),
        )


__all__ = [
    "MCP_MAX_CONCRETE_RESOURCES",
    "MCP_MAX_INPUT_BYTES",
    "MCP_MAX_RESPONSE_BYTES",
    "SECRET_KEY_RE",
    "McpCapability",
    "McpProfile",
    "bound_json_payload",
    "build_concrete_resources",
    "build_truncated_descriptor",
    "json_byte_len",
    "mask_artifact_envelope",
    "parse_artifact_kind",
    "redact_connector_config",
    "redact_source_summary",
    "register_opendv_resources",
    "resolve_scoped_project_id",
    "serialize_json_native",
]

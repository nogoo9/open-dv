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

from opendv.cli._mcp_redaction import (
    _MCP_SQL_KEYS as _MCP_SQL_KEYS,
)
from opendv.cli._mcp_redaction import (
    SECRET_KEY_RE as SECRET_KEY_RE,
)
from opendv.cli._mcp_redaction import (
    _redact_dict_secrets as _redact_dict_secrets,
)
from opendv.cli._mcp_redaction import (
    _redact_uri_userinfo as _redact_uri_userinfo,
)
from opendv.cli._mcp_redaction import (
    redact_connector_config as redact_connector_config,
)
from opendv.cli._mcp_redaction import (
    redact_source_summary as redact_source_summary,
)
from opendv.cli._mcp_skill_resources import (
    build_skill_concrete_resources,
    register_skill_mcp_resources,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import OcrPageReceipt
from opendv.models.pii_tokenizer import (
    detect_pii_in_column_name,
    mask_cell_value,
    mask_pii_text,
    redact_pii_value_frequencies,
)
from opendv.models.project_spi import (
    ARTIFACT_KIND_POLICIES,
    ArtifactEnvelope,
    ArtifactKind,
)
from opendv.models.sources import (
    DocumentMap,
    SourceProfile,
)
from opendv.service import OpenDVService
from opendv.service._mcp_parse_tools import raise_mcp_tool_error
from opendv.service._mcp_scout_tools import _mask_table_profile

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


def _approved_pages_for_doc(
    svc: OpenDVService,
    project_id: str,
    doc_id: str,
    env: ArtifactEnvelope,
    *,
    document_map_rev_id: str | None = None,
) -> set[int]:
    def _from_map(consent: dict[str, list[int]] | None) -> set[int]:
        mapping = consent or {}
        if env.key in mapping:
            return set(mapping[env.key])
        if doc_id in mapping:
            return set(mapping[doc_id])
        return set()

    def _from_sources() -> set[int]:
        sources = svc.list_sources(project_id)
        src = next((s for s in sources if s.source_id == env.key), None)
        if src is None:
            src = next((s for s in sources if s.source_id == doc_id), None)
        return set(src.approved_scan_pages) if src is not None else set()

    waves = svc.list_waves(project_id)
    if env.wave_id is not None:
        wave = next((w for w in waves if w.wave_id == env.wave_id), None)
        if wave is None:
            return set()
        if wave.status == "SEALED":
            return _from_map(wave.frozen_source_consent)
        return _from_sources()

    if document_map_rev_id is not None:
        try:
            dm_env = svc.get_artifact(project_id, revision_id=document_map_rev_id)
        except OpenDVError as exc:
            if exc.error_code != ErrorCode.RESOURCE_NOT_FOUND:
                raise
        else:
            if dm_env.wave_id is not None:
                dm_wave = next((w for w in waves if w.wave_id == dm_env.wave_id), None)
                if dm_wave is None:
                    return set()
                if dm_wave.status == "SEALED":
                    return _from_map(dm_wave.frozen_source_consent)
                return _from_sources()

    sealed_waves = [w for w in waves if w.status == "SEALED"]
    for sw in sealed_waves:
        pins = svc.get_wave_detail(project_id, sw.wave_id).pinned_revisions
        if any(p.revision_id == env.revision_id for p in pins):
            return _from_map(sw.frozen_source_consent)

    if any(w.status == "OPEN" for w in waves):
        return _from_sources()
    if sealed_waves:
        latest_sealed = max(sealed_waves, key=lambda w: w.wave_number)
        return _from_map(latest_sealed.frozen_source_consent)
    return set()


def _mask_source_profile_payload(payload: dict[str, Any]) -> dict[str, Any]:
    prof = SourceProfile.model_validate(payload)
    masked_tables = []
    for tbl in prof.tables:
        base_tbl = _mask_table_profile(tbl)
        masked_cols = []
        for orig, masked_col in zip(tbl.columns, base_tbl.columns, strict=True):
            pii_sup = orig.shape_stats is not None and orig.shape_stats.pii_suppressed
            name_tags = detect_pii_in_column_name(orig.col_name)
            is_pii = bool(orig.pii_tags) or pii_sup or bool(name_tags)
            eff_tags = list(orig.pii_tags) or name_tags or (["pii_suppressed"] if pii_sup else [])
            masked_cols.append(
                masked_col.model_copy(
                    update={
                        "sample_values": [
                            mask_cell_value(v, col_name=orig.col_name, column_pii_tags=eff_tags)
                            for v in masked_col.sample_values[:5]
                        ],
                        "top_value_frequencies": redact_pii_value_frequencies(
                            orig.top_value_frequencies, is_pii_col=is_pii, col_name=orig.col_name
                        ),
                        "shape_stats": None,
                    }
                )
            )
        masked_tables.append(base_tbl.model_copy(update={"columns": masked_cols}))
    return prof.model_copy(update={"tables": masked_tables}).model_dump(mode="json")


def _mask_document_map_payload(
    svc: OpenDVService, project_id: str, env: ArtifactEnvelope, payload: dict[str, Any]
) -> dict[str, Any]:
    dm = DocumentMap.model_validate(payload)
    approved = _approved_pages_for_doc(svc, project_id, dm.doc_id, env)
    masked_pages = [
        page.model_copy(update={"heading_preview": "", "table_headers": []})
        if page.is_scanned_or_low_density and page.page_number not in approved
        else page.model_copy(
            update={
                "heading_preview": mask_pii_text(page.heading_preview),
                "table_headers": [mask_pii_text(h) for h in page.table_headers],
            }
        )
        for page in dm.pages
    ]
    return dm.model_copy(
        update={"approved_scan_pages": sorted(approved), "pages": masked_pages}
    ).model_dump(mode="json")


def _mask_ocr_receipt_payload(
    svc: OpenDVService, project_id: str, env: ArtifactEnvelope, payload: dict[str, Any]
) -> dict[str, Any]:
    rec = OcrPageReceipt.model_validate(payload)
    approved = _approved_pages_for_doc(
        svc, project_id, rec.doc_id, env, document_map_rev_id=rec.document_map_rev_id
    )
    if rec.page_number not in approved:
        raise OpenDVError(
            f"OCR receipt '{rec.receipt_id}' for scanned page {rec.page_number} of "
            f"'{rec.doc_id}' requires explicit scan approval.",
            error_code=ErrorCode.UNREDACTED_SCAN_BLOCKED,
            context={"doc_id": rec.doc_id, "page_number": rec.page_number},
        )
    return rec.model_copy(
        update={"ocr_text_masked": mask_pii_text(rec.ocr_text_masked)}
    ).model_dump(mode="json")


def mask_artifact_envelope(
    svc: OpenDVService, project_id: str, env: ArtifactEnvelope
) -> ArtifactEnvelope:
    """Apply Layer-5 PII, secret, and scan-consent masking to an ArtifactEnvelope."""
    if env.payload is None:
        return env
    if env.kind in (ArtifactKind.SOURCE_ATTACHMENT, ArtifactKind.TARGET_CONFIG):
        return env.model_copy(update={"payload": None})
    if env.kind == ArtifactKind.SOURCE_PROFILE:
        masked: dict[str, Any] = _mask_source_profile_payload(env.payload)
    elif env.kind == ArtifactKind.DOCUMENT_MAP:
        masked = _mask_document_map_payload(svc, project_id, env, env.payload)
    elif env.kind == ArtifactKind.OCR_RECEIPT:
        masked = _mask_ocr_receipt_payload(svc, project_id, env, env.payload)
    elif env.kind == ArtifactKind.MCP_RECEIPT:
        masked = _redact_dict_secrets(env.payload, strip_keys=_MCP_SQL_KEYS)
        if isinstance(masked.get("masked_excerpt"), str):
            masked["masked_excerpt"] = mask_pii_text(masked["masked_excerpt"])
    else:
        return env
    return env.model_copy(update={"payload": masked})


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

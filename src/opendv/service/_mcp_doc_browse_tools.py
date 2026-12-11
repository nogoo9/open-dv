"""Coordinator MCP `browse_documents` tool backed by Layer-2a PII-safe browsing."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Final, Literal

from opendv.agents._pii_redact import redact_telemetry_text
from opendv.grounding.unstructured import (
    DocumentBlockIndex,
    list_index_sections,
    read_index_section,
    search_index_blocks,
)
from opendv.models.enrichment import DocumentBrowseResp
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.service._mcp_tool_helpers import resolve_doc_records_and_inputs
from opendv.service.workflows._doc_enrichment import get_or_build_doc_block_index

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer

    from opendv.service._mcp_tools import BrokerToolContext

_MAX_BROWSE_CALLS_PER_RUN: Final[int] = 4
_MAX_BROWSE_PAYLOAD_BYTES: Final[int] = 65_536


def _ensure_index(ctx: BrokerToolContext) -> DocumentBlockIndex:
    if isinstance(ctx.doc_block_index, DocumentBlockIndex):
        return ctx.doc_block_index
    _, _, _, enr_inputs = resolve_doc_records_and_inputs(ctx)
    idx = get_or_build_doc_block_index(enr_inputs, cache=ctx._doc_block_index_cache)
    ctx.doc_block_index = idx
    return idx


def _trim_resp_to_bytes(resp: DocumentBrowseResp, *, max_bytes: int) -> dict[str, Any]:
    dumped = resp.model_dump(mode="json")
    while (
        len(json.dumps(dumped, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
        > max_bytes
    ):
        if dumped.get("hits"):
            dumped["hits"].pop()
            dumped["truncated"] = True
            continue
        if dumped.get("sections"):
            dumped["sections"].pop()
            dumped["truncated"] = True
            continue
        break
    return dumped


def coord_browse_documents(
    ctx: BrokerToolContext,
    *,
    action: Literal["sections", "search", "read"],
    doc_ids: list[str] | None = None,
    query: str | None = None,
    section_key: str | None = None,
    limit: int = 8,
    cursor: str | None = None,
) -> dict[str, Any]:
    """Bounded PII-safe Step-4 coordinator document browser (<= 4 calls/run, <= 64 KiB)."""
    redacted_args = redact_telemetry_text(
        f"action={action},doc_ids={doc_ids},query={query!r},section={section_key},limit={limit},cursor={cursor}"
    )
    ctx.coord().emit("TOOL_CALL", {"tool_name": "browse_documents", "args_redacted": redacted_args})

    if ctx.doc_browse_calls_used >= _MAX_BROWSE_CALLS_PER_RUN:
        idx = ctx.doc_block_index if isinstance(ctx.doc_block_index, DocumentBlockIndex) else None
        cap_resp = DocumentBrowseResp(
            action=action,
            doc_ids=list(doc_ids or ()),
            readiness_status=idx.readiness_status if idx is not None else "EMPTY_TEXT",
            unapproved_scan_pages=list(idx.unapproved_scan_pages) if idx is not None else [],
            cap_reached=True,
            diagnostics=[
                "browse_documents 4-call per-run cap reached; rely on pooled "
                "ground_documents packets or @page-range-scout."
            ],
        ).model_dump(mode="json")
        ctx.coord().emit(
            "TOOL_RESULT",
            {
                "tool_name": "browse_documents",
                "ok": True,
                "cap_reached": True,
                "summary": "cap_reached=True",
            },
        )
        return cap_resp

    ctx.budget_tracker.check_and_consume(
        {
            "action": action,
            "doc_ids": doc_ids,
            "query": query,
            "section_key": section_key,
            "limit": limit,
            "cursor": cursor,
        },
        tool_name="browse_documents",
    )
    ctx.doc_browse_calls_used += 1
    doc_idx = _ensure_index(ctx)

    if action == "sections":
        resp = list_index_sections(doc_idx, doc_ids=doc_ids, limit=limit, cursor=cursor)
    elif action == "search":
        if not (query and query.strip()):
            raise OpenDVError(
                "browse_documents(action='search') requires a non-empty query.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                run_id=ctx.run_id,
            )
        resp = search_index_blocks(doc_idx, query, doc_ids=doc_ids, limit=limit, cursor=cursor)
    elif action == "read":
        if not (section_key and section_key.strip()):
            raise OpenDVError(
                "browse_documents(action='read') requires a non-empty section_key.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                run_id=ctx.run_id,
            )
        resp = read_index_section(doc_idx, section_key, limit=limit, cursor=cursor)
    else:
        raise OpenDVError(
            f"Unsupported browse_documents action '{action}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            run_id=ctx.run_id,
        )

    cap_bytes = min(_MAX_BROWSE_PAYLOAD_BYTES, ctx.budget_tracker.budget.max_tool_payload_bytes)
    payload = _trim_resp_to_bytes(resp, max_bytes=cap_bytes)
    ctx.budget_tracker.check_payload_size(payload, label="browse_documents result")
    ctx.coord().emit(
        "TOOL_RESULT",
        {
            "tool_name": "browse_documents",
            "ok": True,
            "cap_reached": False,
            "summary": redact_telemetry_text(
                f"action={action},hits={len(payload.get('hits', []))},"
                f"sections={len(payload.get('sections', []))},"
                f"calls_used={ctx.doc_browse_calls_used}"
            ),
        },
    )
    return payload


def register_coord_doc_browse_tool(srv: MCPServer, ctx: BrokerToolContext) -> None:
    """Register `browse_documents` on coord MCPServer outside mcp_broker for D16."""

    @srv.tool()
    def browse_documents(
        action: Literal["sections", "search", "read"],
        doc_ids: list[str] | None = None,
        query: str | None = None,
        section_key: str | None = None,
        limit: int = 8,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """Browse PII-scrubbed document sections, search blocks, or read bounded sections."""
        return coord_browse_documents(
            ctx,
            action=action,
            doc_ids=doc_ids,
            query=query,
            section_key=section_key,
            limit=limit,
            cursor=cursor,
        )


__all__ = ["coord_browse_documents", "register_coord_doc_browse_tool"]

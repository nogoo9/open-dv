"""Step 4 Scout (5 read-only evidence tools) implementations for JobMcpBroker."""

from __future__ import annotations

import base64
import hashlib
import uuid
from typing import TYPE_CHECKING, Any

from opendv.models.document_ir import ParseOptions, SourceBlob, normalize_page_text
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import OcrPageReceipt
from opendv.models.grounding_packets import ClusterContextShardResp
from opendv.models.json_hasher import sha256_jcs
from opendv.models.project import RevisionMetadata
from opendv.models.project_spi import ArtifactKind, ArtifactWriteOp, ProjectView
from opendv.models.sources import (
    DocumentMap,
    PageTextView,
    SourceSummary,
    TableProfile,
)
from opendv.models.wire_dtos_discovery import ExternalMcpToolResult, ImageOcrResult
from opendv.parsing.redaction import mask_page_text_with_aba_tokens
from opendv.service._ext_mcp_guards import run_ocr_on_pdf_bytes
from opendv.service._mcp_grounding_helpers import (
    build_clean_cluster_descriptions,
    load_project_grounding_inputs,
    resolve_active_glossary_labels,
)
from opendv.service._mcp_ports import (
    commit_project_artifacts,
    load_hydrated_document_map,
    load_source_profiles_for_wave,
    resolve_doc_source_path_or_bytes,
)
from opendv.service._mcp_receipt_helpers import _json_bytes
from opendv.service.parsing_svc import ParsingService
from opendv.service.workflows._discovery_wave_ops import load_matched_ocr_receipts
from opendv.service.workflows._ocr_hydration import select_latest_ocr_receipts
from opendv.sources.pii import mask_cell_value

if TYPE_CHECKING:
    from pathlib import Path

    from opendv.service._mcp_tools import BrokerToolContext

_MAX_SCOUT_CLUSTER_BYTES = 65536


def _mask_table_profile(tp: TableProfile, *, max_samples: int = 5) -> TableProfile:
    masked_cols = []
    for col in tp.columns:
        samples = [
            mask_cell_value(v, col_name=col.col_name, column_pii_tags=col.pii_tags)
            for v in col.sample_values[:max_samples]
        ]
        masked_cols.append(col.model_copy(update={"sample_values": samples, "shape_stats": None}))
    return tp.model_copy(update={"columns": masked_cols})


def _cascade_cluster_resp(resp: ClusterContextShardResp, limit: int) -> ClusterContextShardResp:
    if _json_bytes(resp.model_dump(mode="json")) <= limit:
        return resp
    if resp.sidecar_summary is not None:
        resp = resp.model_copy(
            update={
                "sidecar_summary": resp.sidecar_summary.model_copy(
                    update={
                        "unmatched_sidecar_entries": [],
                        "ambiguous_table_matches": [],
                        "parse_warnings": [],
                    }
                )
            }
        )
        if _json_bytes(resp.model_dump(mode="json")) <= limit:
            return resp
    if resp.descriptions_by_table:
        clipped = {
            tid: {
                k: (v[:157] + "..." if len(v) > 160 else v)
                for k, v in cols.items()
            }
            for tid, cols in resp.descriptions_by_table.items()
        }
        resp = resp.model_copy(update={"descriptions_by_table": clipped})
        if _json_bytes(resp.model_dump(mode="json")) <= limit:
            return resp
    if len(resp.containment_overlaps) > 20:
        top_ov = sorted(
            resp.containment_overlaps,
            key=lambda ov: (-ov.overlap_ratio, ov.left_table_id, ov.right_table_id),
        )[:20]
        resp = resp.model_copy(update={"containment_overlaps": top_ov})
        if _json_bytes(resp.model_dump(mode="json")) <= limit:
            return resp
    for cap in (2, 0):
        trimmed = [
            tbl.model_copy(
                update={
                    "columns": [
                        c.model_copy(update={"sample_values": list(c.sample_values[:cap])})
                        for c in tbl.columns
                    ]
                }
            )
            for tbl in resp.tables
        ]
        resp = resp.model_copy(update={"tables": trimmed})
        if _json_bytes(resp.model_dump(mode="json")) <= limit:
            return resp
    return resp


def scout_inspect_table_cluster(
    ctx: BrokerToolContext, cluster_id: str
) -> ClusterContextShardResp:
    """Return bounded ClusterContextShardResp (tables, DF descriptions, sidecars, containment)."""
    ctx.budget_tracker.check_and_consume(
        {"cluster_id": cluster_id}, tool_name="inspect_table_cluster"
    )
    (
        _view,
        source_profiles,
        table_profiles,
        _fp_map,
        _id_map,
        catalog_metadata,
        overlaps,
        diagnostics,
        cluster_shards,
    ) = load_project_grounding_inputs(
        ctx.project_service,
        ctx.project_id,
        runtime_store=ctx.runtime_store,
        secret_store=getattr(ctx, "secret_store", None),
        wave_id=ctx.wave_id,
    )

    wanted_tids: set[str] = set()
    for cid, tids in cluster_shards:
        if cid == cluster_id:
            wanted_tids.update(tids)

    masked_tables = [
        _mask_table_profile(tbl) for tbl in table_profiles if tbl.table_id in wanted_tids
    ]
    active_labels = resolve_active_glossary_labels(
        ctx.project_service, ctx.project_id, fallback_source=ctx.fibo_source
    )
    descriptions_by_table, sidecar_summary = build_clean_cluster_descriptions(
        source_profiles, catalog_metadata, wanted_tids, active_labels
    )
    cluster_overlaps = [
        ov
        for ov in overlaps
        if ov.confidence_tier != "LOW_SUPPRESSED"
        and (ov.left_table_id in wanted_tids or ov.right_table_id in wanted_tids)
    ]
    resp = ClusterContextShardResp(
        cluster_id=cluster_id,
        tables=masked_tables,
        descriptions_by_table=descriptions_by_table,
        sidecar_summary=sidecar_summary,
        containment_overlaps=cluster_overlaps,
        suppression_counts=dict(diagnostics.suppression_counts_by_reason),
    )
    limit = min(_MAX_SCOUT_CLUSTER_BYTES, ctx.budget_tracker.budget.max_tool_payload_bytes)
    resp = _cascade_cluster_resp(resp, limit)
    ctx.budget_tracker.check_payload_size(
        resp.model_dump(mode="json"), label="inspect_table_cluster result"
    )
    return resp


def scout_inspect_table_profile(ctx: BrokerToolContext, table_id: str) -> TableProfile:
    """Return a single masked TableProfile (<= 5 sample values/column)."""
    ctx.budget_tracker.check_and_consume({"table_id": table_id}, tool_name="inspect_table_profile")
    _, profiles = load_source_profiles_for_wave(
        ctx.project_service, ctx.project_id, wave_id=ctx.wave_id
    )
    for prof in profiles:
        for tbl in prof.tables:
            if tbl.table_id == table_id:
                masked = _mask_table_profile(tbl)
                ctx.budget_tracker.check_payload_size(
                    masked.model_dump(mode="json"), label="inspect_table_profile result"
                )
                return masked
    raise OpenDVError(
        f"Table '{table_id}' not found in project '{ctx.project_id}'.",
        error_code=ErrorCode.RESOURCE_NOT_FOUND,
    )


def _load_doc_by_canonical_doc_id(
    ctx: BrokerToolContext, doc_id: str, original: OpenDVError
) -> tuple[ProjectView, SourceSummary, DocumentMap, str]:
    """Resolve a DocumentMap by canonical doc_id when it is not itself a source_id."""
    view = ctx.project_service.get_project_view(ctx.project_id)
    for cand in view.sources:
        try:
            hit = load_hydrated_document_map(
                ctx.project_service, ctx.project_id, cand.source_id, wave_id=ctx.wave_id
            )
        except OpenDVError as exc:
            if exc.error_code in (ErrorCode.RESOURCE_NOT_FOUND, ErrorCode.SOURCE_BINARY_ABSENT):
                continue
            raise
        if hit[2].doc_id == doc_id:
            return hit
    raise original


def _load_doc_record_and_path(
    ctx: BrokerToolContext, doc_id: str
) -> tuple[ProjectView, DocumentMap, Path | None, bytes | None, str]:
    try:
        view, src, dm, dm_rev_id = load_hydrated_document_map(
            ctx.project_service, ctx.project_id, doc_id, wave_id=ctx.wave_id
        )
    except OpenDVError as exc:
        if exc.error_code != ErrorCode.RESOURCE_NOT_FOUND:
            raise
        view, src, dm, dm_rev_id = _load_doc_by_canonical_doc_id(ctx, doc_id, exc)
    src_path, raw_bytes = resolve_doc_source_path_or_bytes(
        ctx.project_service,
        ctx.project_id,
        src,
        source_path_resolver=ctx.source_path_resolver,
        wave_id=ctx.wave_id,
    )
    return view, dm, src_path, raw_bytes, dm_rev_id


def scout_read_document_pages(
    ctx: BrokerToolContext, doc_id: str, page_start: int, page_end: int
) -> list[PageTextView]:
    """Return masked PageTextView objects for doc_id[page_start..page_end]."""
    ctx.budget_tracker.check_and_consume(
        {"doc_id": doc_id, "page_start": page_start, "page_end": page_end},
        tool_name="read_document_pages",
    )
    if page_start < 1 or page_end < page_start:
        raise OpenDVError(
            f"Invalid page range [{page_start}, {page_end}].",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    _view, dm, src_path, raw_bytes, dm_rev_id = _load_doc_record_and_path(ctx, doc_id)
    approved = set(dm.approved_scan_pages)
    end = min(page_end, dm.page_count)
    target_nums = [p.page_number for p in dm.pages if page_start <= p.page_number <= end]

    matched_rcpts = select_latest_ocr_receipts(
        load_matched_ocr_receipts(
            ctx.project_service,
            ctx.project_id,
            source_id=doc_id,
            dmap=dm,
            dmap_rev_id=dm_rev_id,
            wave_id=ctx.wave_id,
        )
    )

    page_map = ctx.parsed_pages.setdefault(doc_id, {})
    masked_store = getattr(ctx, "masked_doc_pages", None)
    masked_map = masked_store.setdefault(doc_id, {}) if isinstance(masked_store, dict) else {}
    missing = [n for n in target_nums if n not in page_map]
    is_pdf = dm.format == "pdf"
    has_source = (src_path is not None and src_path.is_file()) or raw_bytes is not None
    if missing:

        def _fill_page_maps(ir: Any, psvc: ParsingService) -> None:
            for pg in ir.pages:
                page_map[pg.page_number] = (
                    "" if (pg.needs_ocr and pg.page_number not in approved) else pg.canonical_text
                )
            proj = psvc.export_ir(
                ir,
                target="document_map",
                sink_class="MODEL_EGRESS",
                redaction="on",
                doc_id=dm.doc_id,
                filename=dm.filename,
                approved_scan_pages=sorted(approved),
            )
            assert isinstance(proj, dict)
            for v in proj["page_text_views"]:
                masked_map[v.page_number] = (
                    "" if (v.is_scanned and not v.scan_approved) else v.masked_text
                )

        cached_ir = ctx.parsed_irs.get(doc_id) or ctx.parsed_irs.get(dm.doc_id)
        if cached_ir is not None:
            cached_psvc = ctx.parsing_service or ParsingService(
                allowed_roots=[src_path.parent] if src_path is not None else None
            )
            _fill_page_maps(cached_ir, cached_psvc)
        else:
            if not has_source:
                raise OpenDVError(
                    f"Source file for '{doc_id}' is missing on disk.",
                    error_code=ErrorCode.SOURCE_BINARY_ABSENT,
                )
            blob_ctx = (
                SourceBlob.from_path(src_path)
                if src_path is not None
                else SourceBlob.from_bytes(raw_bytes or b"", filename_hint=dm.filename)
            )
            with blob_ctx as blob:
                psvc = ctx.parsing_service or ParsingService(allowed_roots=[blob.path.parent])
                parse_opts = ParseOptions(pages=missing) if is_pdf else None
                ir = psvc.parse_document(
                    blob,
                    options=parse_opts,
                    sink_class="LOCAL_HUMAN_IO",
                    redaction="off",
                )
                _fill_page_maps(ir, psvc)
        if dm.doc_id != doc_id:
            ctx.parsed_pages.setdefault(dm.doc_id, {}).update(page_map)
            if isinstance(masked_store, dict):
                masked_store.setdefault(dm.doc_id, {}).update(masked_map)

    missing_masked = [n for n in target_nums if n not in masked_map]
    if missing_masked:
        if has_source:
            blob_ctx = (
                SourceBlob.from_path(src_path)
                if src_path is not None
                else SourceBlob.from_bytes(raw_bytes or b"", filename_hint=dm.filename)
            )
            with blob_ctx as blob:
                psvc = ctx.parsing_service or ParsingService(allowed_roots=[blob.path.parent])
                parse_opts = ParseOptions(pages=missing_masked) if is_pdf else None
                ir_red = psvc.parse_document(
                    blob,
                    options=parse_opts,
                    sink_class="MODEL_EGRESS",
                    redaction="on",
                )
                for pg in ir_red.pages:
                    masked_map[pg.page_number] = (
                        ""
                        if (pg.needs_ocr and pg.page_number not in approved)
                        else pg.canonical_text
                    )
        else:
            for n in missing_masked:
                masked_map[n] = mask_page_text_with_aba_tokens(page_map.get(n, ""))
        if dm.doc_id != doc_id and isinstance(masked_store, dict):
            masked_store.setdefault(dm.doc_id, {}).update(masked_map)

    views = [
        PageTextView(
            doc_id=dm.doc_id,
            page_number=p.page_number,
            masked_text=(
                ""
                if (p.is_scanned_or_low_density and p.page_number not in approved)
                else (
                    matched_rcpts[p.page_number].ocr_text_masked
                    if (
                        p.page_number in matched_rcpts
                        and p.page_number in approved
                        and not masked_map.get(p.page_number, "").strip()
                    )
                    else masked_map.get(p.page_number, "")
                )
            ),
            is_scanned=p.is_scanned_or_low_density,
            scan_approved=p.page_number in approved,
        )
        for p in dm.pages
        if page_start <= p.page_number <= end
    ]
    ctx.budget_tracker.check_payload_size(
        [v.model_dump(mode="json") for v in views], label="read_document_pages result"
    )
    return views


def scout_view_page_image(
    ctx: BrokerToolContext, doc_id: str, page_number: int
) -> ImageOcrResult:
    """Gate scanned page approval + OCR boxes, redact PNG, and persist OcrPageReceipt."""
    ctx.budget_tracker.check_and_consume(
        {"doc_id": doc_id, "page_number": page_number}, tool_name="view_page_image"
    )
    view, dm, src_path, raw_bytes, dm_rev_id = _load_doc_record_and_path(ctx, doc_id)
    page_spec = next((p for p in dm.pages if p.page_number == page_number), None)
    if page_spec is None:
        raise OpenDVError(
            f"Page {page_number} not found in '{doc_id}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    if not page_spec.is_scanned_or_low_density:
        raise OpenDVError(
            f"Page {page_number} of '{doc_id}' is text-dense; use read_document_pages.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    approved = set(dm.approved_scan_pages)
    if page_number not in approved:
        raise OpenDVError(
            f"Scanned page {page_number} of '{doc_id}' is not in approved_scan_pages.",
            error_code=ErrorCode.UNREDACTED_SCAN_BLOCKED,
        )
    if (src_path is None or not src_path.is_file()) and raw_bytes is None:
        raise OpenDVError(
            f"Source binary absent for '{doc_id}'.",
            error_code=ErrorCode.SOURCE_BINARY_ABSENT,
        )

    pdf_bytes = raw_bytes if raw_bytes is not None else (src_path.read_bytes() if src_path else b"")
    binary_sha256 = hashlib.sha256(pdf_bytes).hexdigest()
    matched_rcpts = select_latest_ocr_receipts(
        load_matched_ocr_receipts(
            ctx.project_service,
            ctx.project_id,
            source_id=doc_id,
            dmap=dm,
            dmap_rev_id=dm_rev_id,
            expected_binary_sha256=binary_sha256,
            wave_id=ctx.wave_id,
        )
    )
    existing_rcpt = matched_rcpts.get(page_number)
    if existing_rcpt is not None and existing_rcpt.ocr_box_count >= 1:
        cached_res = ImageOcrResult(
            redacted_png_b64="",
            ocr_text=existing_rcpt.ocr_text_masked,
            ocr_box_count=existing_rcpt.ocr_box_count,
            receipt_id=existing_rcpt.receipt_id,
            redaction_applied=True,
        )
        ctx.budget_tracker.check_payload_size(
            cached_res.model_dump(mode="json"), label="view_page_image result"
        )
        return cached_res

    boxes, raw_ocr_text, png_bytes = run_ocr_on_pdf_bytes(
        pdf_bytes, page_number, ocr_provider=ctx.ocr_provider
    )
    if len(boxes) < 1:
        raise OpenDVError(
            f"Scanned page {page_number} of '{doc_id}' has ocr_box_count=0; blocked.",
            error_code=ErrorCode.UNREDACTED_SCAN_BLOCKED,
        )

    masked_ocr = mask_page_text_with_aba_tokens(normalize_page_text(raw_ocr_text))
    content_sha = hashlib.sha256(normalize_page_text(masked_ocr).encode("utf-8")).hexdigest()
    receipt_id = f"ocrr-{uuid.uuid4().hex[:12]}"
    receipt = OcrPageReceipt(
        receipt_id=receipt_id,
        doc_id=doc_id,
        page_number=page_number,
        ocr_text_masked=masked_ocr,
        content_sha256=content_sha,
        ocr_box_count=len(boxes),
        source_binary_sha256=hashlib.sha256(pdf_bytes).hexdigest(),
        document_map_rev_id=dm_rev_id,
    )
    receipt_payload = receipt.model_dump(mode="json")
    commit_project_artifacts(
        ctx.project_service,
        ctx.project_id,
        run_id=ctx.run_id,
        expected_lease_epoch=ctx.expected_lease_epoch,
        writes=[
            ArtifactWriteOp(
                revision_id=receipt_id,
                kind=ArtifactKind.OCR_RECEIPT,
                key=doc_id,
                wave_id=ctx.wave_id or view.open_wave_id,
                run_id=ctx.run_id,
                content_sha256=sha256_jcs(receipt_payload),
                payload=receipt_payload,
                metadata=RevisionMetadata(actor="system", reason="view_page_image"),
                deactivate_prior_active=False,
            )
        ],
    )
    res = ImageOcrResult(
        redacted_png_b64=base64.b64encode(png_bytes).decode("ascii"),
        ocr_text=masked_ocr,
        ocr_box_count=len(boxes),
        receipt_id=receipt_id,
        redaction_applied=True,
    )
    ctx.budget_tracker.check_payload_size(
        res.model_dump(mode="json"), label="view_page_image result"
    )
    return res


async def scout_call_external_mcp(
    ctx: BrokerToolContext,
    server_id: str,
    tool_name: str,
    arguments: dict[str, Any],
) -> ExternalMcpToolResult:
    """Delegate scout external MCP invocation through ExternalMcpGatewayPort."""
    ctx.budget_tracker.check_and_consume(
        {"server_id": server_id, "tool_name": tool_name, "arguments": arguments},
        tool_name="call_external_mcp",
    )
    if ctx.external_gateway is None:
        raise OpenDVError(
            "ExternalMcpGateway is not configured on JobMcpBroker.",
            error_code=ErrorCode.EXTERNAL_MCP_GATEWAY_ERROR,
            run_id=ctx.run_id,
        )
    res = await ctx.external_gateway.invoke_tool(
        project_id=ctx.project_id,
        run_id=ctx.run_id,
        server_id=server_id,
        tool_name=tool_name,
        arguments=arguments,
        is_scout_call=True,
        stage="step4_discovery",
    )
    ctx.budget_tracker.check_payload_size(
        res.model_dump(mode="json"), label="call_external_mcp result"
    )
    return res


__all__ = [
    "_mask_table_profile",
    "scout_call_external_mcp",
    "scout_inspect_table_cluster",
    "scout_inspect_table_profile",
    "scout_read_document_pages",
    "scout_view_page_image",
]

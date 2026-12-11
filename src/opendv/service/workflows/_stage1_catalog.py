"""Layer-4 server-paginated harmonized Stage 1 catalog combining tables and documents."""

from __future__ import annotations

from pathlib import Path

from opendv.models.document_ir import DOC_SOURCE_KINDS
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.project_spi import ArtifactKind
from opendv.models.wire_dtos_ingestion import CatalogCounts, CatalogEntry, CatalogPageResp
from opendv.project.core.service import ProjectService
from opendv.service._mcp_ports import list_all_project_artifacts
from opendv.service.workflows._discovery_wave_ops import (
    active_evolution_locks_for_project,
    expected_attachment_sha256,
    load_doc_map_for_source,
    load_matched_ocr_receipts,
    resolve_wave_record,
)
from opendv.service.workflows._ocr_hydration import (
    compute_document_ocr_summary,
    select_latest_ocr_receipts,
)
from opendv.service.workflows._stage1_queue import Stage1JobManager
from opendv.service.workflows._visibility_freshness import build_page_meta, validate_page_bounds

__all__ = ["list_evidence_catalog"]


def _table_badge_and_lock(
    tbl: dict[str, object],
    locked_cols: dict[str, set[str]],
    locked_wave: dict[str, int],
) -> tuple[str, str | None]:
    tid = str(tbl.get("table_id") or "")
    raw_cols = tbl.get("columns")
    cols = [c for c in raw_cols if isinstance(c, dict)] if isinstance(raw_cols, list) else []
    col_names = {str(c.get("col_name") or "") for c in cols}
    if tid in locked_cols:
        badge = "UNCHANGED" if col_names == locked_cols[tid] else "UPDATED"
    else:
        badge = "NEW"
    tw = locked_wave.get(tid)
    return badge, (f"v{tw}" if tw is not None else None)


def list_evidence_catalog(
    project_service: ProjectService,
    workspace_root: Path,
    project_id: str,
    *,
    stage1_queue: Stage1JobManager | None = None,
    kind: str = "all",
    needs_ocr: bool | None = None,
    source_id: str | None = None,
    q: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> CatalogPageResp:
    """Return server-paginated harmonized table and document rows with OCR status and counts."""
    _ = workspace_root
    if kind not in ("all", "table", "document"):
        raise OpenDVError(
            f"Invalid catalog kind filter '{kind}'; expected all, table, or document.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    eff_limit, eff_offset = validate_page_bounds(limit, offset)

    view = project_service.get_project_view(project_id)
    src_by_id = {s.source_id: s for s in view.sources}
    locks = active_evolution_locks_for_project(project_service, project_id)
    locked_cols: dict[str, set[str]] = {}
    locked_wave: dict[str, int] = {}
    for lk in locks:
        for tid, cols in lk.locked_source_columns.items():
            locked_cols.setdefault(tid, set()).update(cols)
            if lk.wave_number > locked_wave.get(tid, 0):
                locked_wave[tid] = lk.wave_number

    sealed_wave = (
        resolve_wave_record(view, view.latest_sealed_wave_id)
        if view.latest_sealed_wave_id
        else None
    )
    pinned_doc_sources: set[str] = set()
    if sealed_wave is not None:
        pins = project_service.list_wave_pins(project_id, sealed_wave.wave_id)
        for p in pins:
            if p.source_id is not None and p.role == "document_map":
                pinned_doc_sources.add(p.source_id)

    entries: list[CatalogEntry] = []
    prof_envs = list_all_project_artifacts(
        project_service,
        project_id,
        kind=ArtifactKind.SOURCE_PROFILE,
        is_active_only=True,
        include_payload=True,
    )
    for env in prof_envs:
        payload = env.payload if isinstance(env.payload, dict) else None
        if payload is None:
            continue
        sid = str(payload.get("source_id") or env.key)
        src = src_by_id.get(sid)
        if src is None or src.kind in DOC_SOURCE_KINDS:
            continue
        src_name = Path(src.uri_or_filename).name or src.uri_or_filename or sid
        for tbl in payload.get("tables") or ():
            if not isinstance(tbl, dict):
                continue
            tid = str(tbl.get("table_id") or "")
            tname = str(tbl.get("table_name") or tid)
            cid = str(tbl.get("cluster_id") or "cluster-0")
            raw_cols = tbl.get("columns")
            col_dicts: list[dict[str, object]] = (
                [c for c in raw_cols if isinstance(c, dict)]
                if isinstance(raw_cols, list)
                else []
            )
            pii_cnt = sum(1 for c in col_dicts if c.get("pii_tags"))
            badge, locked_ver = _table_badge_and_lock(tbl, locked_cols, locked_wave)
            entries.append(
                CatalogEntry(
                    entry_id=tid,
                    entry_kind="table",
                    source_id=sid,
                    source_name=src_name,
                    source_kind=str(src.kind),
                    title=tname,
                    locked_in_wave=locked_ver,
                    cluster_id=cid,
                    col_count=len(col_dicts),
                    pii_col_count=pii_cnt,
                    badge=badge,
                )
            )

    total_tables = sum(1 for e in entries if e.entry_kind == "table")
    total_docs = 0
    needs_ocr_docs = 0

    for src in view.sources:
        if src.kind not in DOC_SOURCE_KINDS:
            continue
        try:
            dmap, dmap_rev_id = load_doc_map_for_source(project_service, view, src)
        except OpenDVError as exc:
            if exc.error_code != ErrorCode.RESOURCE_NOT_FOUND:
                raise
            continue
        total_docs += 1
        src_name = dmap.filename or Path(src.uri_or_filename).name or src.source_id
        att_sha = expected_attachment_sha256(project_service, view, src.source_id)
        matched = load_matched_ocr_receipts(
            project_service,
            project_id,
            source_id=src.source_id,
            dmap=dmap,
            dmap_rev_id=dmap_rev_id,
            expected_binary_sha256=att_sha,
        )
        latest_rcpts = select_latest_ocr_receipts(matched)
        active_job = None
        terminal_job = None
        if stage1_queue is not None:
            active_job, terminal_job = stage1_queue.get_source_ocr_job_state(
                project_id, src.source_id, att_sha
            )
        (
            scanned_cnt,
            approved_cnt,
            ocr_completed,
            needing_ocr,
            ocr_status,
        ) = compute_document_ocr_summary(
            dmap,
            source_status=src.status,
            receipts_by_page=latest_rcpts,
            active_job=active_job,
            latest_terminal_job=terminal_job,
        )
        if needing_ocr > 0:
            needs_ocr_docs += 1
        locked_doc = (
            f"v{sealed_wave.wave_number}"
            if sealed_wave is not None and src.source_id in pinned_doc_sources
            else None
        )
        entries.append(
            CatalogEntry(
                entry_id=src.source_id,
                entry_kind="document",
                source_id=src.source_id,
                source_name=src_name,
                source_kind=str(src.kind),
                title=dmap.filename or src_name,
                locked_in_wave=locked_doc,
                page_count=dmap.page_count,
                scanned_page_count=scanned_cnt,
                approved_page_count=approved_cnt,
                ocr_completed_pages=ocr_completed,
                pages_needing_ocr=needing_ocr,
                ocr_status=ocr_status,
                active_job_id=active_job.job_id if active_job is not None else None,
            )
        )

    counts = CatalogCounts(
        total_tables=total_tables,
        total_docs=total_docs,
        needs_ocr_docs=needs_ocr_docs,
    )

    q_clean = q.strip().lower() if q else ""
    filtered: list[CatalogEntry] = []
    entry_kind_facets: dict[str, int] = {}
    ocr_status_facets: dict[str, int] = {}
    for entry in entries:
        if kind != "all" and entry.entry_kind != kind:
            continue
        if source_id and entry.source_id != source_id:
            continue
        if needs_ocr is True:
            if entry.entry_kind != "document" or (entry.pages_needing_ocr or 0) < 1:
                continue
        elif (
            needs_ocr is False
            and entry.entry_kind == "document"
            and (entry.pages_needing_ocr or 0) > 0
        ):
            continue
        if (
            q_clean
            and q_clean not in entry.title.lower()
            and q_clean not in entry.source_name.lower()
            and q_clean not in (entry.cluster_id or "").lower()
        ):
            continue
        filtered.append(entry)
        entry_kind_facets[entry.entry_kind] = entry_kind_facets.get(entry.entry_kind, 0) + 1
        if entry.ocr_status is not None:
            ocr_status_facets[entry.ocr_status] = ocr_status_facets.get(entry.ocr_status, 0) + 1

    filtered.sort(
        key=lambda e: (
            e.source_name.lower(),
            0 if e.entry_kind == "table" else 1,
            e.title.lower(),
            e.entry_id,
        )
    )
    page_meta, sliced = build_page_meta(
        filtered,
        limit=eff_limit,
        offset=eff_offset,
        facets={"entry_kind": entry_kind_facets, "ocr_status": ocr_status_facets},
    )
    return CatalogPageResp(items=sliced, counts=counts, page=page_meta)

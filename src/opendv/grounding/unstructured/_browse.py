"""Layer-2a PII-safe document section listing, search, and bounded reading."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Literal

from opendv.grounding.unstructured._anchors import _extract_subtokens
from opendv.grounding.unstructured._pii_egress import (
    has_pii_or_leak,
    sanitize_block_for_egress,
    sanitize_heading_path,
)
from opendv.grounding.unstructured._retriever import DocumentBlockIndex, _IndexedBlock
from opendv.models.enrichment import (
    DocumentBrowseHit,
    DocumentBrowseResp,
    DocumentBrowseSection,
    EnrichmentRetrievalMetrics,
)
from opendv.models.errors import ErrorCode, OpenDVError

BlockScorerFn = Callable[[DocumentBlockIndex, str, int], Mapping[str, float]]


def _parse_cursor(cursor: str | None) -> int:
    if cursor is None or cursor == "":
        return 0
    if not cursor.isdigit():
        raise OpenDVError(
            f"Invalid cursor '{cursor}': expected a non-negative integer string.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    return int(cursor)


def _doc_filter_records(
    index: DocumentBlockIndex,
    doc_ids: Sequence[str] | None,
) -> tuple[list[_IndexedBlock], list[str]]:
    if not doc_ids:
        all_ids = sorted({rec.doc_id for rec in index._records})
        return list(index._records), all_ids
    wanted = set(doc_ids)
    filtered = [rec for rec in index._records if rec.doc_id in wanted]
    return filtered, [did for did in doc_ids if did in wanted]


def _browse_metrics(
    index: DocumentBlockIndex,
    *,
    returned: int,
    dropped_pii: int = 0,
    shrunk_pii: int = 0,
    ctrl_scrubbed: int = 0,
) -> EnrichmentRetrievalMetrics:
    return EnrichmentRetrievalMetrics(
        docs_indexed=index.docs_indexed,
        blocks_scanned=index.blocks_scanned,
        blocks_returned=returned,
        blocks_dropped_pii=dropped_pii,
        pages_skipped_unapproved_scan=index.pages_skipped_unapproved_scan,
        blocks_stripped_boilerplate=index.blocks_stripped_boilerplate,
        windows_synthesized=index.windows_synthesized,
        abbreviations_mined_count=index.abbreviations_mined_count,
        ocr_pages_hydrated=index.ocr_pages_hydrated,
        ocr_pages_approved_missing_receipt=index.ocr_pages_approved_missing_receipt,
        blocks_shrunk_pii=shrunk_pii,
        control_chars_scrubbed=ctrl_scrubbed,
    )


def _materialize_hits(
    index: DocumentBlockIndex,
    scored_recs: Sequence[tuple[_IndexedBlock, float]],
    *,
    offset: int,
    limit: int,
    max_chars_per_block: int = 1_200,
) -> tuple[list[DocumentBrowseHit], bool, str | None, int, int, int]:
    hits: list[DocumentBrowseHit] = []
    dropped_pii = 0
    shrunk_pii = 0
    ctrl_scrubbed = 0
    clean_entries: list[tuple[_IndexedBlock, float]] = []

    for rec, score in scored_recs:
        out = sanitize_block_for_egress(
            rec.block,
            rec.norm_page,
            rec.page_number,
            rec.heading_path,
            (),
            cache_key=rec.entry_id,
            pii_cache=index._pii_cache,
            max_chars_per_block=max_chars_per_block,
        )
        ctrl_scrubbed += out.control_chars_scrubbed
        if not out.accepted:
            dropped_pii += 1
            continue
        if out.shrunk_pii:
            shrunk_pii += 1
        clean_entries.append((rec, score))
        if len(hits) < limit and len(clean_entries) > offset:
            hits.append(
                DocumentBrowseHit(
                    doc_id=rec.doc_id,
                    filename=rec.filename,
                    section_key=rec.section_key,
                    block_id=rec.block.block_id,
                    block_kind=rec.block.kind,
                    heading_path=list(out.heading_path),
                    page_number=rec.page_number,
                    text_sanitized=out.text_sanitized,
                    score=round(max(0.0, score), 6),
                    raw_char_start=out.raw_char_start,
                    raw_char_end=out.raw_char_end,
                    page_content_sha256=rec.page_content_sha256,
                    span_modified_by_pii_shrink=out.span_modified_by_pii_shrink,
                )
            )
    truncated = len(clean_entries) > offset + limit
    next_cursor = str(offset + limit) if truncated else None
    return hits, truncated, next_cursor, dropped_pii, shrunk_pii, ctrl_scrubbed


def list_index_sections(
    index: DocumentBlockIndex,
    *,
    doc_ids: Sequence[str] | None = None,
    limit: int = 25,
    cursor: str | None = None,
) -> DocumentBrowseResp:
    """List paginated PII-safe outline sections and topical windows."""
    if limit < 1:
        raise OpenDVError(
            "limit must be >= 1.", error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT
        )
    offset = _parse_cursor(cursor)
    recs, resolved_ids = _doc_filter_records(index, doc_ids)

    grouped: dict[tuple[str, str], list[_IndexedBlock]] = {}
    for rec in recs:
        grouped.setdefault((rec.doc_id, rec.section_key), []).append(rec)

    sections: list[DocumentBrowseSection] = []
    ctrl_scrubbed = 0
    for (doc_id, sec_key), grp in grouped.items():
        first = grp[0]
        clean_hp = list(sanitize_heading_path(first.heading_path))
        title = clean_hp[-1] if clean_hp else f"Window p{first.page_number}"
        total_chars = 0
        for rec in grp:
            out = sanitize_block_for_egress(
                rec.block,
                rec.norm_page,
                rec.page_number,
                rec.heading_path,
                (),
                cache_key=rec.entry_id,
                pii_cache=index._pii_cache,
            )
            ctrl_scrubbed += out.control_chars_scrubbed
            if out.accepted:
                total_chars += len(out.text_sanitized)
        sections.append(
            DocumentBrowseSection(
                doc_id=doc_id,
                filename=first.filename,
                section_key=sec_key,
                title=title,
                heading_path=clean_hp,
                page_start=min(r.page_number for r in grp),
                page_end=max(r.page_number for r in grp),
                block_count=len(grp),
                char_count=total_chars,
                windowed=":win_" in sec_key,
            )
        )

    page = sections[offset : offset + limit]
    truncated = len(sections) > offset + limit
    next_cursor = str(offset + limit) if truncated else None
    return DocumentBrowseResp(
        action="sections",
        doc_ids=resolved_ids,
        readiness_status=index.readiness_status,
        unapproved_scan_pages=list(index.unapproved_scan_pages),
        sections=page,
        truncated=truncated,
        next_cursor=next_cursor,
        metrics=_browse_metrics(index, returned=len(page), ctrl_scrubbed=ctrl_scrubbed),
    )


def _default_block_scorer(index: DocumentBlockIndex, query: str, top_k: int) -> dict[str, float]:
    scores: dict[str, float] = {}
    if not query.strip() or index.blocks_scanned == 0:
        return scores
    eff_k = min(256, max(top_k, 16))
    for hit, raw_bm25, _ in index._lexical.match_detailed(query, top_k=eff_k):
        scores[hit.entry_id] = float(hit.raw_score) + min(1.2, float(raw_bm25) * 0.04)
    q_low = query.lower().strip()
    q_subs = [t for t in _extract_subtokens(query) if len(t) >= 2]
    cand_ids: set[str] = set(scores)
    for tok in q_subs:
        cand_ids.update(index._post_ident_raw.get(tok, ()))
        cand_ids.update(index._post_ident_sub.get(tok, ()))
    for eid in cand_ids:
        rec = index._record_by_entry_id.get(eid)
        if rec is None:
            continue
        bonus = 0.0
        if len(q_low) >= 3 and q_low in rec.lower_text:
            bonus += 1.0
        for tok in q_subs:
            if tok in rec.ident_raw_set or tok in rec.ident_subtokens:
                bonus += 0.5
        if bonus > 0.0:
            scores[eid] = scores.get(eid, 0.0) + bonus
    return scores


def search_index_blocks(
    index: DocumentBlockIndex,
    query: str,
    *,
    doc_ids: Sequence[str] | None = None,
    limit: int = 8,
    cursor: str | None = None,
    scorer: BlockScorerFn | None = None,
    max_chars_per_block: int = 1_200,
) -> DocumentBrowseResp:
    """Search indexed document blocks by plain-English query with PII-safe egress."""
    if limit < 1:
        raise OpenDVError("limit must be >= 1.", error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT)
    if has_pii_or_leak(query):
        raise OpenDVError(
            "Search query must not contain PII or redaction placeholders.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    offset = _parse_cursor(cursor)
    recs, resolved_ids = _doc_filter_records(index, doc_ids)
    allowed = {r.entry_id: r for r in recs}

    score_fn = scorer or _default_block_scorer
    raw_scores = score_fn(index, query, min(256, max(limit * 4, 64)))
    ranked = sorted(
        (
            (allowed[eid], float(sc))
            for eid, sc in raw_scores.items()
            if eid in allowed and sc > 0.0
        ),
        key=lambda row: (-row[1], row[0].doc_id, row[0].page_number, row[0].order_idx),
    )
    hits, truncated, next_cursor, dropped, shrunk, ctrl = _materialize_hits(
        index, ranked, offset=offset, limit=limit, max_chars_per_block=max_chars_per_block
    )
    return DocumentBrowseResp(
        action="search",
        doc_ids=resolved_ids,
        readiness_status=index.readiness_status,
        unapproved_scan_pages=list(index.unapproved_scan_pages),
        hits=hits,
        truncated=truncated,
        next_cursor=next_cursor,
        metrics=_browse_metrics(
            index,
            returned=len(hits),
            dropped_pii=dropped,
            shrunk_pii=shrunk,
            ctrl_scrubbed=ctrl,
        ),
    )


def read_index_section(
    index: DocumentBlockIndex,
    section_key: str,
    *,
    doc_ids: Sequence[str] | None = None,
    limit: int = 16,
    cursor: str | None = None,
    max_chars_per_block: int = 1_200,
) -> DocumentBrowseResp:
    """Read bounded PII-scrubbed blocks belonging to one section_key."""
    if limit < 1:
        raise OpenDVError("limit must be >= 1.", error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT)
    if not section_key.strip():
        raise OpenDVError(
            "section_key must be non-empty.", error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT
        )
    offset = _parse_cursor(cursor)
    recs, resolved_ids = _doc_filter_records(index, doc_ids)
    matched = [(r, 1.0) for r in recs if r.section_key == section_key]
    if not matched:
        raise OpenDVError(
            f"Section '{section_key}' was not found in the indexed documents.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    hits, truncated, next_cursor, dropped, shrunk, ctrl = _materialize_hits(
        index, matched, offset=offset, limit=limit, max_chars_per_block=max_chars_per_block
    )
    return DocumentBrowseResp(
        action="read",
        doc_ids=resolved_ids,
        readiness_status=index.readiness_status,
        unapproved_scan_pages=list(index.unapproved_scan_pages),
        hits=hits,
        truncated=truncated,
        next_cursor=next_cursor,
        metrics=_browse_metrics(
            index,
            returned=len(hits),
            dropped_pii=dropped,
            shrunk_pii=shrunk,
            ctrl_scrubbed=ctrl,
        ),
    )


def browse_document_index(
    index: DocumentBlockIndex,
    *,
    action: Literal["sections", "search", "read"],
    query: str | None = None,
    section_key: str | None = None,
    doc_ids: Sequence[str] | None = None,
    limit: int | None = None,
    cursor: str | None = None,
    scorer: BlockScorerFn | None = None,
) -> DocumentBrowseResp:
    """Dispatch sections/search/read document browsing uniformly."""
    if action == "sections":
        return list_index_sections(index, doc_ids=doc_ids, limit=limit or 25, cursor=cursor)
    if action == "search":
        if not query or not query.strip():
            raise OpenDVError(
                "query is required for action='search'.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        return search_index_blocks(
            index, query, doc_ids=doc_ids, limit=limit or 8, cursor=cursor, scorer=scorer
        )
    if action == "read":
        if not section_key or not section_key.strip():
            raise OpenDVError(
                "section_key is required for action='read'.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        return read_index_section(
            index, section_key, doc_ids=doc_ids, limit=limit or 16, cursor=cursor
        )
    raise OpenDVError(
        f"Unsupported browse action '{action}'.",
        error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
    )


__all__ = [
    "BlockScorerFn",
    "browse_document_index",
    "list_index_sections",
    "read_index_section",
    "search_index_blocks",
]

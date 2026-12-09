"""Layer-2a 3-channel intact DocumentBlock index and PII-safe structured retriever.

Imports ONLY stdlib, ``opendv.models.*``, ``opendv.grounding.{spi, kernel}``, and
``opendv.grounding.unstructured._anchors``.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from opendv.grounding.kernel.lexical import LexicalIndex
from opendv.grounding.kernel.pii_core import (
    REDACTED_LEAK_RE,
    find_pii_spans,
    sanitize_untrusted_text_with_count,
)
from opendv.grounding.unstructured._anchors import (
    AnchorQueryBundle,
    build_cluster_anchor_queries,
    split_identifier_tokens,
)
from opendv.models.document_ir import (
    DocumentBlock,
    ParsedDocumentIR,
    compute_canonical_text_sha256,
    normalize_page_text,
)
from opendv.models.enrichment import (
    ClusterAnchorInventory,
    EnrichmentRetrievalMetrics,
    RetrievedDocumentBlock,
    StructuredEnrichmentPacket,
)
from opendv.models.grounding_spi import KnowledgeItem

_IDENT_TOK_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
_UPPER_CODE_RE: Final[re.Pattern[str]] = re.compile(r"\b[A-Z][A-Z0-9_]{1,23}\b")
_LITERAL_CODE_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9_\-./]{2,24}")
_PAREN_DEF_RE: Final[re.Pattern[str]] = re.compile(
    r"\b([A-Za-z][A-Za-z0-9 /&\-]{2,50}?)\s*\(([A-Za-z0-9_]{2,24})\)"
)
_SENTENCE_SPLIT_RE: Final[re.Pattern[str]] = re.compile(r"(?<=[.!?])\s+")


@dataclass(frozen=True, slots=True)
class _IndexedBlock:
    entry_id: str
    doc_id: str
    filename: str
    page_number: int
    order_idx: int
    block: DocumentBlock
    heading_path: tuple[str, ...]
    section_key: str
    norm_page: str
    page_content_sha256: str
    lower_text: str
    ident_raw_set: frozenset[str]
    ident_subtokens: frozenset[str]
    upper_codes: frozenset[str]
    literal_codes: frozenset[str]


def _extract_subtokens(text: str) -> set[str]:
    return {tok for tok in split_identifier_tokens(text) if len(tok) >= 2}


def _block_index_text(block: DocumentBlock) -> str:
    parts: list[str] = [block.text]
    if block.caption:
        parts.append(block.caption)
    if block.table_headers:
        parts.append(" ".join(block.table_headers))
    if block.table_rows:
        parts.extend(" ".join(row) for row in block.table_rows)
    return " ".join(p for p in parts if p)


def _extract_block_channels(
    index_text: str, heading_path: tuple[str, ...]
) -> tuple[frozenset[str], frozenset[str], frozenset[str], frozenset[str]]:
    combined = " ".join((*heading_path, index_text))
    ident_raw: set[str] = set()
    ident_sub: set[str] = set()
    for match in _IDENT_TOK_RE.finditer(combined):
        tok = match.group(0)
        ident_raw.add(tok.lower())
        ident_sub.update(_extract_subtokens(tok))
    for match in _PAREN_DEF_RE.finditer(combined):
        g1, g2 = match.group(1).strip(), match.group(2).strip()
        ident_raw.update((g1.lower(), g2.lower()))
        ident_sub.update(_extract_subtokens(g1), _extract_subtokens(g2))
    return (
        frozenset(ident_raw),
        frozenset(ident_sub),
        frozenset(_UPPER_CODE_RE.findall(index_text)),
        frozenset(_LITERAL_CODE_RE.findall(index_text)),
    )


class DocumentBlockIndex:
    """Single-pass cached 3-channel index over intact ParsedDocumentIR.blocks (REQ-35)."""

    def __init__(
        self,
        *,
        docs_indexed: int,
        blocks_scanned: int,
        pages_skipped_unapproved_scan: int,
        records: tuple[_IndexedBlock, ...],
        lexical: LexicalIndex,
    ) -> None:
        self.docs_indexed = docs_indexed
        self.blocks_scanned = blocks_scanned
        self.pages_skipped_unapproved_scan = pages_skipped_unapproved_scan
        self._records = records
        self._records_by_doc: dict[str, list[_IndexedBlock]] = {}
        for rec in records:
            self._records_by_doc.setdefault(rec.doc_id, []).append(rec)
        self._lexical = lexical

    @classmethod
    def build(
        cls,
        parsed_docs: (
            Sequence[tuple[str, str, ParsedDocumentIR]]
            | Mapping[str, tuple[str, ParsedDocumentIR]]
        ),
        approved_scan_pages: Mapping[str, Collection[int]] | None = None,
    ) -> DocumentBlockIndex:
        """Build a deterministic 3-channel DocumentBlockIndex once per run or CLI call."""
        doc_entries = (
            [(doc_id, pair[0], pair[1]) for doc_id, pair in sorted(parsed_docs.items())]
            if isinstance(parsed_docs, Mapping)
            else list(parsed_docs)
        )
        records: list[_IndexedBlock] = []
        lexical_items: list[KnowledgeItem] = []
        pages_skipped = 0

        for doc_idx, (doc_id, filename, ir) in enumerate(doc_entries):
            approved: set[int] = set()
            if approved_scan_pages is not None:
                approved.update(
                    approved_scan_pages.get(doc_id, ()),
                    approved_scan_pages.get(filename, ()),
                )

            readable_pages: dict[int, tuple[str, str]] = {}
            unapproved_pages: set[int] = set()
            for page in ir.pages:
                if page.needs_ocr and page.page_number not in approved:
                    pages_skipped += 1
                    unapproved_pages.add(page.page_number)
                else:
                    norm_page = normalize_page_text(page.canonical_text)
                    readable_pages[page.page_number] = (
                        norm_page,
                        compute_canonical_text_sha256(norm_page),
                    )

            heading_stack: list[tuple[int, str]] = []
            doc_order = 0
            for block in sorted(ir.blocks, key=lambda b: (b.reading_order, b.block_id)):
                page_no = block.spans[0].page_number if block.spans else 1
                if page_no not in readable_pages or any(
                    sp.page_number in unapproved_pages for sp in block.spans
                ):
                    continue

                if block.kind == "heading":
                    lvl = block.heading_level or 1
                    raw_title = normalize_page_text(block.text).strip("#* \t")
                    while heading_stack and heading_stack[-1][0] >= lvl:
                        heading_stack.pop()
                    safe_title, n_title_pii = sanitize_untrusted_text_with_count(
                        raw_title, max_len=200
                    )
                    if safe_title and n_title_pii == 0 and not _has_pii_or_leak(raw_title):
                        heading_stack.append((lvl, safe_title))

                heading_path = tuple(title for _, title in heading_stack)
                norm_page, page_sha = readable_pages[page_no]
                index_text = _block_index_text(block)
                ident_raw, ident_sub, upper_codes, literal_codes = _extract_block_channels(
                    index_text, heading_path
                )

                entry_id = f"{doc_idx}:{page_no}:{block.block_id}:{doc_order}"
                sec_suffix = "/".join(heading_path) if heading_path else f"p{page_no}"
                records.append(
                    _IndexedBlock(
                        entry_id=entry_id,
                        doc_id=doc_id,
                        filename=filename,
                        page_number=page_no,
                        order_idx=doc_order,
                        block=block,
                        heading_path=heading_path,
                        section_key=f"{doc_id}:p{page_no}:{sec_suffix}",
                        norm_page=norm_page,
                        page_content_sha256=page_sha,
                        lower_text=" ".join((*heading_path, index_text)).lower(),
                        ident_raw_set=ident_raw,
                        ident_subtokens=ident_sub,
                        upper_codes=upper_codes,
                        literal_codes=literal_codes,
                    )
                )
                label_parts = [
                    *heading_path,
                    *(block.table_headers or ()),
                    *([block.caption] if block.caption else ()),
                ]
                lexical_items.append(
                    KnowledgeItem(
                        entry_id=entry_id,
                        label=" ".join(p for p in label_parts if p),
                        entry_kind="class",
                        definition=index_text,
                        aliases=sorted({*upper_codes, *(t for t in ident_raw if "_" in t)}),
                    )
                )
                doc_order += 1

        lexical = LexicalIndex()
        lexical.index_items(lexical_items)
        return cls(
            docs_indexed=len(doc_entries),
            blocks_scanned=len(records),
            pages_skipped_unapproved_scan=pages_skipped,
            records=tuple(records),
            lexical=lexical,
        )


def _score_bm25_channel(index: DocumentBlockIndex, bundle: AnchorQueryBundle) -> dict[str, float]:
    scores: dict[str, float] = {}
    if index.blocks_scanned == 0:
        return scores
    primary = " ".join((
        *bundle.raw_identifiers,
        *bundle.expanded_terms,
        *bundle.enum_literals,
        *bundle.semantic_terms,
        *bundle.blind_spot_terms,
    ))
    cross = " ".join(bundle.cross_cluster_terms)
    for query, min_k, weight, cap, rate in (
        (primary, 64, 1.0, 1.2, 0.04),
        (cross, 32, 0.35, 1.0, 0.03),
    ):
        if not query.strip():
            continue
        for hit, raw_bm25, _ in index._lexical.match_detailed(
            query, top_k=max(min_k, index.blocks_scanned)
        ):
            scores[hit.entry_id] = scores.get(hit.entry_id, 0.0) + weight * (
                float(hit.raw_score) + min(cap, float(raw_bm25) * rate)
            )
    return scores


def _term_matches_block(term: str, rec: _IndexedBlock) -> bool:
    low = term.lower().strip()
    if not low:
        return False
    if " " in low:
        return low in rec.lower_text
    if low in rec.ident_raw_set or low in rec.ident_subtokens:
        return True
    subtoks = _extract_subtokens(term)
    return bool(subtoks and subtoks.issubset(rec.ident_subtokens))


def _score_single_block(
    rec: _IndexedBlock,
    bundle: AnchorQueryBundle,
    bm25_score: float,
) -> tuple[float, list[str]]:
    ident_score = 0.0
    code_score = 0.0
    anchors: dict[str, None] = {}

    for raw_id in bundle.raw_identifiers:
        if raw_id.lower() in rec.ident_raw_set:
            ident_score += 1.25
            anchors.setdefault(raw_id, None)

    for term in bundle.expanded_terms:
        low = term.lower()
        if " " in low:
            if low in rec.lower_text:
                ident_score += 1.1
                anchors.setdefault(term, None)
        elif low in rec.ident_raw_set or low in rec.ident_subtokens:
            ident_score += 0.65
            anchors.setdefault(term, None)

    for sem in bundle.semantic_terms:
        if _term_matches_block(sem, rec):
            ident_score += 0.9
            anchors.setdefault(sem, None)
        elif overlap := (_extract_subtokens(sem) & rec.ident_subtokens):
            ident_score += 0.35 * len(overlap)
            anchors.setdefault(sem, None)

    for terms, weight in ((bundle.blind_spot_terms, 0.4), (bundle.cross_cluster_terms, 0.25)):
        for t in terms:
            if _term_matches_block(t, rec):
                ident_score += weight
                anchors.setdefault(t, None)

    for code in bundle.enum_literals:
        matched = (
            code in rec.upper_codes
            if code.isupper()
            else (code in rec.literal_codes or code.lower() in rec.ident_raw_set)
        )
        if matched:
            code_score += 1.65
            anchors.setdefault(code, None)

    return bm25_score + ident_score + code_score, list(anchors)


def _has_pii_or_leak(text: str) -> bool:
    return bool(find_pii_spans(text, include_redacted_leaks=True) or REDACTED_LEAK_RE.search(text))


def _segment_has_anchor(seg: str, anchors: Sequence[str]) -> bool:
    if not anchors:
        return True
    seg_low = seg.lower()
    seg_sub = _extract_subtokens(seg)
    for anc in anchors:
        if anc == "sibling_expansion":
            continue
        low = anc.lower()
        if low in seg_low:
            return True
        sub = _extract_subtokens(anc)
        if sub and sub.issubset(seg_sub):
            return True
    return False


def _overlaps(spans: Sequence[tuple[int, int]], start: int, end: int) -> bool:
    return any(ps < end and start < pe for ps, pe in spans)


def _keep_clean_line_segments(
    stripped_line: str,
    line_start: int,
    pii_spans: Sequence[tuple[int, int]],
    out: list[str],
) -> None:
    line_end = line_start + len(stripped_line)
    if not _overlaps(pii_spans, line_start, line_end) and not REDACTED_LEAK_RE.search(
        stripped_line
    ):
        if stripped_line.strip():
            out.append(stripped_line.strip())
        return
    s_pos = 0
    slices = [(m.start(), m.end()) for m in _SENTENCE_SPLIT_RE.finditer(stripped_line)]
    for seg_end, next_pos in [*slices, (len(stripped_line), len(stripped_line))]:
        seg = stripped_line[s_pos:seg_end].strip()
        if (
            seg
            and not _overlaps(pii_spans, line_start + s_pos, line_start + seg_end)
            and not _has_pii_or_leak(seg)
        ):
            out.append(seg)
        s_pos = next_pos


def _sanitize_block_for_egress(
    rec: _IndexedBlock,
    anchors: Sequence[str],
    *,
    max_chars_per_block: int,
) -> tuple[str, list[str], int | None, int | None] | None:
    """Apply PII core-drop vs peripheral boundary-shrink and untrusted text scrubbing."""
    raw_text = normalize_page_text(rec.block.text)
    pii_spans = find_pii_spans(raw_text, include_redacted_leaks=True)
    had_pii = bool(pii_spans or REDACTED_LEAK_RE.search(raw_text))

    if had_pii:
        clean_segments: list[str] = []
        pos = 0
        for line in raw_text.splitlines(keepends=True):
            _keep_clean_line_segments(line.rstrip("\r\n"), pos, pii_spans, clean_segments)
            pos += len(line)
        kept_text = "\n".join(clean_segments)
        if not clean_segments or not _segment_has_anchor(kept_text, anchors):
            return None
    else:
        kept_text = raw_text

    sanitized, n_scrubbed = sanitize_untrusted_text_with_count(
        kept_text, max_len=max_chars_per_block
    )
    if not sanitized or (not had_pii and n_scrubbed > 0) or _has_pii_or_leak(sanitized):
        return None

    clean_headings: list[str] = []
    for hp in rec.heading_path:
        if not _has_pii_or_leak(hp):
            scrubbed, n_hp = sanitize_untrusted_text_with_count(hp, max_len=200)
            if scrubbed and n_hp == 0 and not _has_pii_or_leak(scrubbed):
                clean_headings.append(scrubbed)

    char_start: int | None = None
    char_end: int | None = None
    if not had_pii:
        span = next((s for s in rec.block.spans if s.page_number == rec.page_number), None)
        if (
            span is not None
            and span.char_start is not None
            and span.char_end is not None
            and 0 <= span.char_start <= span.char_end <= len(rec.norm_page)
        ):
            char_start, char_end = span.char_start, span.char_end

    return sanitized, clean_headings, char_start, char_end


def _collect_sibling_expansions(
    index: DocumentBlockIndex,
    ranked_direct: Sequence[tuple[_IndexedBlock, float, list[str]]],
    *,
    max_seeds: int,
) -> dict[str, tuple[_IndexedBlock, float, list[str]]]:
    """Identify enclosing headings and adjacent sibling list/table/body blocks."""
    expanded: dict[str, tuple[_IndexedBlock, float, list[str]]] = {}
    direct_ids = {rec.entry_id for rec, _, _ in ranked_direct}

    for rec, parent_score, parent_anchors in ranked_direct[:max_seeds]:
        doc_recs = index._records_by_doc.get(rec.doc_id, [])
        if not doc_recs:
            continue
        parent_heading = rec.heading_path[-1] if rec.heading_path else None
        exp_score = min(0.15, round(0.1 * parent_score, 6))
        exp_anchors = list(parent_anchors[:3]) or ["sibling_expansion"]

        # Nearest preceding enclosing heading
        if parent_heading is not None:
            for cand in reversed(doc_recs[: rec.order_idx]):
                if (
                    cand.block.kind == "heading"
                    and cand.heading_path
                    and cand.heading_path[-1] == parent_heading
                ):
                    if cand.entry_id not in direct_ids and cand.entry_id not in expanded:
                        expanded[cand.entry_id] = (cand, exp_score, exp_anchors)
                    break

        # Adjacent same-section blocks within +-2 reading positions on same page
        lo = max(0, rec.order_idx - 2)
        hi = min(len(doc_recs), rec.order_idx + 3)
        for cand in doc_recs[lo:hi]:
            if cand.entry_id == rec.entry_id or cand.entry_id in direct_ids:
                continue
            if cand.page_number != rec.page_number or cand.section_key != rec.section_key:
                continue
            if cand.block.kind in ("heading", "table", "list", "paragraph"):
                prev = expanded.get(cand.entry_id)
                if prev is None or exp_score > prev[1]:
                    expanded[cand.entry_id] = (cand, exp_score, exp_anchors)

    return expanded


def retrieve_for_cluster(
    index: DocumentBlockIndex,
    inventory: ClusterAnchorInventory,
    *,
    max_blocks_per_cluster: int = 8,
    max_chars_per_block: int = 1_200,
    seen_block_keys: set[tuple[str, int, str]] | None = None,
) -> StructuredEnrichmentPacket:
    """Retrieve ranked, PII-safe intact structural blocks anchored to a table cluster."""
    bundle = build_cluster_anchor_queries(inventory)
    bm25_scores = _score_bm25_channel(index, bundle)

    direct_hits: list[tuple[_IndexedBlock, float, list[str]]] = []
    for rec in index._records:
        score, anchors = _score_single_block(
            rec, bundle, bm25_scores.get(rec.entry_id, 0.0)
        )
        if score > 0.0 and (anchors or bm25_scores.get(rec.entry_id, 0.0) > 0.0):
            direct_hits.append((rec, score, anchors))

    direct_hits.sort(
        key=lambda row: (-row[1], row[0].doc_id, row[0].page_number, row[0].order_idx)
    )

    expansions = _collect_sibling_expansions(
        index, direct_hits, max_seeds=max(1, max_blocks_per_cluster)
    )
    combined = list(direct_hits) + list(expansions.values())
    combined.sort(
        key=lambda row: (-row[1], row[0].doc_id, row[0].page_number, row[0].order_idx)
    )

    returned: list[RetrievedDocumentBlock] = []
    blocks_dropped_pii = 0

    for rec, score, anchors in combined:
        if len(returned) >= max_blocks_per_cluster:
            break
        block_key = (rec.doc_id, rec.page_number, rec.block.block_id)
        if seen_block_keys is not None and block_key in seen_block_keys:
            continue

        egress = _sanitize_block_for_egress(
            rec, anchors, max_chars_per_block=max_chars_per_block
        )
        if egress is None:
            blocks_dropped_pii += 1
            continue

        text_sanitized, clean_headings, char_start, char_end = egress
        returned.append(
            RetrievedDocumentBlock(
                doc_id=rec.doc_id,
                filename=rec.filename,
                page_number=rec.page_number,
                block_id=rec.block.block_id,
                block_kind=rec.block.kind,
                heading_path=clean_headings,
                text_sanitized=text_sanitized,
                matched_anchors=list(anchors),
                score=round(score, 6),
                raw_char_start=char_start,
                raw_char_end=char_end,
                page_content_sha256=rec.page_content_sha256,
            )
        )
        if seen_block_keys is not None:
            seen_block_keys.add(block_key)

    return StructuredEnrichmentPacket(
        cluster_id=inventory.cluster_id,
        blind_spots=list(inventory.blind_spots),
        blocks=returned,
        metrics=EnrichmentRetrievalMetrics(
            docs_indexed=index.docs_indexed,
            blocks_scanned=index.blocks_scanned,
            blocks_returned=len(returned),
            blocks_dropped_pii=blocks_dropped_pii,
            pages_skipped_unapproved_scan=index.pages_skipped_unapproved_scan,
        ),
    )


__all__ = [
    "DocumentBlockIndex",
    "retrieve_for_cluster",
]

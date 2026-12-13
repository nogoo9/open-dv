"""Layer-2a 3-channel intact DocumentBlock index and PII-safe structured retriever."""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Final

from opendv.grounding.kernel.lexical import LexicalIndex
from opendv.grounding.kernel.pii_core import sanitize_untrusted_text_detailed
from opendv.grounding.unstructured._anchors import (
    ExpandQueryFn,
    _extract_subtokens,
    build_cluster_anchor_queries,
)
from opendv.grounding.unstructured._index_prep import (
    build_topical_windows,
    detect_boilerplate_block_ids,
    extract_structured_one_char_codes,
    mine_corpus_abbreviations,
)
from opendv.grounding.unstructured._pii_egress import (
    has_pii_or_leak,
    sanitize_block_for_egress,
)
from opendv.grounding.unstructured._retriever_scoring import (
    candidate_entry_ids,
    collect_sibling_expansions,
    merge_domain_expansions,
    score_bm25_channel,
    score_single_block,
)
from opendv.models.document_ir import (
    DocumentBlock,
    ParsedDocumentIR,
    compute_canonical_text_sha256,
    normalize_page_text,
)
from opendv.models.enrichment import (
    ClusterAnchorInventory,
    DocumentReadinessStatus,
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
    one_char_codes: dict[str, tuple[str, ...]]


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
        blocks_stripped_boilerplate: int = 0,
        windows_synthesized: int = 0,
        abbreviations_mined_count: int = 0,
        ocr_pages_hydrated: int = 0,
        ocr_pages_approved_missing_receipt: int = 0,
        unapproved_scan_pages: tuple[int, ...] = (),
        readiness_status: DocumentReadinessStatus = "READY",
        mined_abbreviations: Mapping[str, Sequence[tuple[str, str]]] | None = None,
        records: tuple[_IndexedBlock, ...],
        lexical: LexicalIndex,
    ) -> None:
        self.docs_indexed = docs_indexed
        self.blocks_scanned = blocks_scanned
        self.pages_skipped_unapproved_scan = pages_skipped_unapproved_scan
        self.blocks_stripped_boilerplate = blocks_stripped_boilerplate
        self.windows_synthesized = windows_synthesized
        self.abbreviations_mined_count = abbreviations_mined_count
        self.ocr_pages_hydrated = ocr_pages_hydrated
        self.ocr_pages_approved_missing_receipt = ocr_pages_approved_missing_receipt
        self.unapproved_scan_pages = unapproved_scan_pages
        self.readiness_status = readiness_status
        self.mined_abbreviations = {k: list(v) for k, v in (mined_abbreviations or {}).items()}
        self._records = records
        self._lexical = lexical
        self._pii_cache: dict[str, tuple[tuple[int, int], ...]] = {}
        self._records_by_doc: dict[str, list[_IndexedBlock]] = {}
        self._record_by_entry_id: dict[str, _IndexedBlock] = {}
        self._post_ident_raw: dict[str, set[str]] = {}
        self._post_ident_sub: dict[str, set[str]] = {}
        self._post_upper: dict[str, set[str]] = {}
        self._post_literal: dict[str, set[str]] = {}
        self._post_one_char: dict[str, set[str]] = {}
        for rec in records:
            self._records_by_doc.setdefault(rec.doc_id, []).append(rec)
            self._record_by_entry_id[rec.entry_id] = rec
            for tok in rec.ident_raw_set:
                self._post_ident_raw.setdefault(tok, set()).add(rec.entry_id)
            for tok in rec.ident_subtokens:
                self._post_ident_sub.setdefault(tok, set()).add(rec.entry_id)
            for code in rec.upper_codes:
                self._post_upper.setdefault(code, set()).add(rec.entry_id)
            for lit in rec.literal_codes:
                self._post_literal.setdefault(lit, set()).add(rec.entry_id)
            for code in rec.one_char_codes:
                self._post_one_char.setdefault(code, set()).add(rec.entry_id)

    @classmethod
    def build(
        cls,
        parsed_docs: (
            Sequence[tuple[str, str, ParsedDocumentIR]]
            | Mapping[str, tuple[str, ParsedDocumentIR]]
        ),
        approved_scan_pages: Mapping[str, Collection[int]] | None = None,
        *,
        conditional_acronyms: (
            Mapping[str, tuple[Sequence[str], AbstractSet[str], AbstractSet[str]]] | None
        ) = None,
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
        boilerplate_stripped = 0
        windows_synthesized = 0
        ocr_hydrated = 0
        ocr_missing_receipt = 0
        unapproved_all: set[int] = set()
        any_readable_page = False
        doc_texts: list[tuple[str, str]] = []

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
                is_scan = page.needs_ocr or page.extracted_via == "ocr_text"
                if is_scan and page.page_number not in approved:
                    pages_skipped += 1
                    unapproved_pages.add(page.page_number)
                    unapproved_all.add(page.page_number)
                else:
                    any_readable_page = True
                    if page.needs_ocr and page.page_number in approved:
                        ocr_missing_receipt += 1
                    elif page.extracted_via == "ocr_text" and page.page_number in approved:
                        ocr_hydrated += 1
                    norm_page = normalize_page_text(page.canonical_text)
                    readable_pages[page.page_number] = (
                        norm_page,
                        compute_canonical_text_sha256(norm_page),
                    )

            ordered_blocks = [
                blk
                for blk in sorted(ir.blocks, key=lambda b: (b.reading_order, b.block_id))
                if (blk.spans[0].page_number if blk.spans else 1) in readable_pages
                and not any(sp.page_number in unapproved_pages for sp in blk.spans)
            ]
            boilerplate_ids = detect_boilerplate_block_ids(
                ordered_blocks, page_count=len(ir.pages)
            )
            boilerplate_stripped += len(boilerplate_ids)

            heading_stack: list[tuple[int, str]] = []
            doc_stage: list[tuple[int, DocumentBlock, tuple[str, ...]]] = []
            for block in ordered_blocks:
                if block.block_id in boilerplate_ids:
                    continue
                page_no = block.spans[0].page_number if block.spans else 1
                if block.kind == "heading":
                    lvl = block.heading_level or 1
                    raw_title = normalize_page_text(block.text).strip("#* \t")
                    while heading_stack and heading_stack[-1][0] >= lvl:
                        heading_stack.pop()
                    safe_title, n_title_pii, _ = sanitize_untrusted_text_detailed(
                        raw_title, max_len=200
                    )
                    if safe_title and n_title_pii == 0 and not has_pii_or_leak(raw_title):
                        heading_stack.append((lvl, safe_title))
                doc_stage.append((page_no, block, tuple(title for _, title in heading_stack)))

            win_by_block, doc_wins = build_topical_windows(doc_stage, doc_id=doc_id)
            windows_synthesized += doc_wins

            for doc_order, (page_no, block, heading_path) in enumerate(doc_stage):
                norm_page, page_sha = readable_pages[page_no]
                index_text = _block_index_text(block)
                doc_texts.append((doc_id, index_text))
                ident_raw, ident_sub, upper_codes, literal_codes = _extract_block_channels(
                    index_text, heading_path
                )
                code_map: dict[str, list[str]] = {}
                for code, lbl in extract_structured_one_char_codes(block):
                    code_map.setdefault(code, []).append(lbl)
                one_char_frozen = {c: tuple(lbls) for c, lbls in code_map.items()}

                entry_id = f"{doc_idx}:{page_no}:{block.block_id}:{doc_order}"
                section_key = win_by_block.get(block.block_id) or (
                    f"{doc_id}:p{page_no}:{'/'.join(heading_path)}"
                    if heading_path
                    else f"{doc_id}:p{page_no}:p{page_no}"
                )
                records.append(
                    _IndexedBlock(
                        entry_id=entry_id,
                        doc_id=doc_id,
                        filename=filename,
                        page_number=page_no,
                        order_idx=doc_order,
                        block=block,
                        heading_path=heading_path,
                        section_key=section_key,
                        norm_page=norm_page,
                        page_content_sha256=page_sha,
                        lower_text=" ".join((*heading_path, index_text)).lower(),
                        ident_raw_set=ident_raw,
                        ident_subtokens=ident_sub,
                        upper_codes=upper_codes,
                        literal_codes=literal_codes,
                        one_char_codes=one_char_frozen,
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

        mined_abbrs, abbr_count = mine_corpus_abbreviations(doc_texts)
        if not any_readable_page and unapproved_all:
            readiness: DocumentReadinessStatus = "SCAN_UNAPPROVED"
        elif unapproved_all:
            readiness = "PARTIAL_SCAN_UNAPPROVED"
        elif not records:
            readiness = "EMPTY_TEXT"
        else:
            readiness = "READY"

        lexical = LexicalIndex(conditional_acronyms=conditional_acronyms)
        lexical.index_items(lexical_items)
        return cls(
            docs_indexed=len(doc_entries),
            blocks_scanned=len(records),
            pages_skipped_unapproved_scan=pages_skipped,
            blocks_stripped_boilerplate=boilerplate_stripped,
            windows_synthesized=windows_synthesized,
            abbreviations_mined_count=abbr_count,
            ocr_pages_hydrated=ocr_hydrated,
            ocr_pages_approved_missing_receipt=ocr_missing_receipt,
            unapproved_scan_pages=tuple(sorted(unapproved_all)),
            readiness_status=readiness,
            mined_abbreviations=mined_abbrs,
            records=tuple(records),
            lexical=lexical,
        )


def retrieve_for_cluster(
    index: DocumentBlockIndex,
    inventory: ClusterAnchorInventory,
    *,
    max_blocks_per_cluster: int = 8,
    max_chars_per_block: int = 1_200,
    seen_block_keys: set[tuple[str, int, str]] | None = None,
    domain_expansions: Mapping[str, Sequence[str]] | None = None,
    extra_query_terms: Sequence[str] = (),
    extra_expand_fn: ExpandQueryFn | None = None,
) -> StructuredEnrichmentPacket:
    """Retrieve ranked, PII-safe intact structural blocks anchored to a table cluster."""
    eff_expansions = merge_domain_expansions(index, inventory, domain_expansions)
    bundle = build_cluster_anchor_queries(
        inventory,
        domain_expansions=eff_expansions,
        extra_query_terms=extra_query_terms,
        extra_expand_fn=extra_expand_fn,
    )
    bm25_scores = score_bm25_channel(index, bundle)

    direct_hits: list[tuple[_IndexedBlock, float, list[str], list[str]]] = []
    for entry_id in candidate_entry_ids(index, bundle, bm25_scores):
        rec = index._record_by_entry_id[entry_id]
        score, anchors, channels = score_single_block(
            rec, bundle, bm25_scores.get(rec.entry_id, 0.0)
        )
        if score > 0.0 and (anchors or bm25_scores.get(rec.entry_id, 0.0) > 0.0):
            direct_hits.append((rec, score, anchors, channels))

    direct_hits.sort(
        key=lambda row: (-row[1], row[0].doc_id, row[0].page_number, row[0].order_idx)
    )
    expansions = collect_sibling_expansions(
        index, direct_hits, max_seeds=max(1, max_blocks_per_cluster)
    )
    combined = list(direct_hits) + list(expansions.values())
    combined.sort(
        key=lambda row: (-row[1], row[0].doc_id, row[0].page_number, row[0].order_idx)
    )

    returned: list[RetrievedDocumentBlock] = []
    blocks_dropped_pii = 0
    blocks_shrunk_pii = 0
    ctrl_scrubbed = 0

    for rec, score, anchors, channels in combined:
        if len(returned) >= max_blocks_per_cluster:
            break
        block_key = (rec.doc_id, rec.page_number, rec.block.block_id)
        if seen_block_keys is not None and block_key in seen_block_keys:
            continue

        out = sanitize_block_for_egress(
            rec.block,
            rec.norm_page,
            rec.page_number,
            rec.heading_path,
            anchors,
            cache_key=rec.entry_id,
            pii_cache=index._pii_cache,
            max_chars_per_block=max_chars_per_block,
        )
        ctrl_scrubbed += out.control_chars_scrubbed
        if not out.accepted:
            blocks_dropped_pii += 1
            continue
        if out.shrunk_pii:
            blocks_shrunk_pii += 1

        returned.append(
            RetrievedDocumentBlock(
                doc_id=rec.doc_id,
                filename=rec.filename,
                page_number=rec.page_number,
                block_id=rec.block.block_id,
                block_kind=rec.block.kind,
                heading_path=list(out.heading_path),
                text_sanitized=out.text_sanitized,
                matched_anchors=list(anchors),
                score=round(score, 6),
                raw_char_start=out.raw_char_start,
                raw_char_end=out.raw_char_end,
                page_content_sha256=rec.page_content_sha256,
                span_modified_by_pii_shrink=out.span_modified_by_pii_shrink,
                matched_channels=list(channels),
            )
        )
        if seen_block_keys is not None:
            seen_block_keys.add(block_key)

    return StructuredEnrichmentPacket(
        cluster_id=inventory.cluster_id,
        blind_spots=list(inventory.blind_spots),
        blocks=returned,
        approx_fd_clusters=[
            fd.model_copy(update={"table_id": fd.table_id or tbl.table_id})
            for tbl in inventory.tables
            for fd in tbl.approx_fd_clusters
        ],
        metrics=EnrichmentRetrievalMetrics(
            docs_indexed=index.docs_indexed,
            blocks_scanned=index.blocks_scanned,
            blocks_returned=len(returned),
            blocks_dropped_pii=blocks_dropped_pii,
            pages_skipped_unapproved_scan=index.pages_skipped_unapproved_scan,
            blocks_stripped_boilerplate=index.blocks_stripped_boilerplate,
            windows_synthesized=index.windows_synthesized,
            abbreviations_mined_count=index.abbreviations_mined_count,
            ocr_pages_hydrated=index.ocr_pages_hydrated,
            ocr_pages_approved_missing_receipt=index.ocr_pages_approved_missing_receipt,
            blocks_shrunk_pii=blocks_shrunk_pii,
            control_chars_scrubbed=ctrl_scrubbed,
            zero_match_clusters=[] if returned else [inventory.cluster_id],
        ),
    )


__all__ = [
    "DocumentBlockIndex",
    "retrieve_for_cluster",
]

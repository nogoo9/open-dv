"""Layer-2a Module 1B deterministic mention & embedded-table extraction (zero parsing imports)."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from opendv.grounding.kernel.pii_core import (
    REDACTED_LEAK_RE,
    find_pii_spans,
    find_pipe_table_aba_spans,
)
from opendv.models.diagnostics import DocumentCitationRef
from opendv.models.document_ir import (
    DocumentBlock,
    PageSlice,
    ParsedDocumentIR,
    compute_canonical_text_sha256,
    normalize_page_text,
)
from opendv.models.grounding import DocumentReadinessStatus
from opendv.models.grounding_spi import DocumentCalibrationParams, DocumentGroundingInput
from opendv.models.pii_tokenizer import table_has_aba_context

_BOILERPLATE_HEADINGS: frozenset[str] = frozenset(
    {
        "introduction",
        "scope",
        "overview",
        "table of contents",
        "contents",
        "revision history",
        "appendix",
        "appendices",
        "references",
        "glossary",
        "summary",
    }
)
_NP_STOP_PREFIXES: frozenset[str] = frozenset(
    {"the", "a", "an", "this", "that", "these", "those", "such", "each", "any", "all", "no"}
)
_DEF_VERB_RE = re.compile(
    r"\b([A-Za-z][A-Za-z0-9 /&\-]{2,60}?)\s+(?:is defined as|shall mean|means|refers to)\b"
)
_ABBR_DEF_RE = re.compile(r"\b([A-Za-z][A-Za-z0-9 /&\-]{2,50}?)\s*\(([A-Z]{2,8})\)")
_LEADING_BOLD_RE = re.compile(r"^\s*\*\*([^*]{3,50})\*\*|^\s*([A-Z][A-Za-z0-9 /&\-]{2,45}):\s")
_CAP_NP_RE = re.compile(r"\b([A-Z][A-Za-z0-9\-]*(?:\s+[A-Z][A-Za-z0-9\-]*){0,4})\b")
_WORD_SPAN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-/&]*")


@dataclass(frozen=True, slots=True)
class ExtractedMention:
    """PII-safe candidate mention anchored to raw normalized page text."""

    surface_form: str
    citation: DocumentCitationRef
    section_heading_path: tuple[str, ...]
    context_text: str
    is_structural_anchor: bool
    section_key: str


@dataclass(frozen=True, slots=True)
class ExtractedTable:
    """PII-safe embedded DocumentBlock(kind='table') candidate anchored to raw page text."""

    table_caption: str | None
    headers: tuple[str, ...]
    citation: DocumentCitationRef
    context_text: str
    page_number: int


def _has_pii(text: str) -> bool:
    return bool(find_pii_spans(text, include_redacted_leaks=True))


def _spans_overlap(spans: Sequence[tuple[int, int]], start: int, end: int) -> bool:
    return any(ps < end and pe > start for ps, pe in spans)


def _find_exact_occurrence(norm_page: str, quote: str, target_start: int) -> int | None:
    """Compute 1-based Gate V4 occurrence matching citations._find_nth_occurrence."""
    if not quote:
        return None
    occ = 0
    pos = 0
    while True:
        found = norm_page.find(quote, pos)
        if found == -1 or found > target_start:
            return None
        occ += 1
        if found == target_start:
            return occ
        pos = found + len(quote)


def _resolve_citation(
    doc_id: str,
    page_number: int,
    norm_page: str,
    page_sha: str,
    surf_start: int,
    surf_end: int,
    pii_spans: Sequence[tuple[int, int]],
) -> DocumentCitationRef | None:
    """Build Gate-V4-safe DocumentCitationRef shrinking away from PII at token boundaries."""
    if surf_end <= surf_start or _spans_overlap(pii_spans, surf_start, surf_end):
        return None
    surface_len = surf_end - surf_start
    if surface_len < 4:
        return None

    left_lim = max(0, surf_start - 90)
    right_lim = min(len(norm_page), left_lim + 240)
    q_start = norm_page.rfind("\n", left_lim, surf_start)
    q_start = q_start + 1 if q_start != -1 else left_lim
    if q_start == left_lim and left_lim > 0:
        while q_start < surf_start and not norm_page[q_start - 1].isspace():
            q_start += 1
    nl_right = norm_page.find("\n", surf_end, right_lim)
    q_end = nl_right if nl_right != -1 else right_lim
    if q_end == right_lim and right_lim < len(norm_page):
        while q_end > surf_end and not norm_page[q_end].isspace():
            q_end -= 1

    for ps, pe in pii_spans:
        if pe <= surf_start and pe > q_start:
            q_start = pe
            while q_start < surf_start and not norm_page[q_start].isspace():
                q_start += 1
        elif ps >= surf_end and ps < q_end:
            q_end = ps
            while q_end > surf_end and not norm_page[q_end - 1].isspace():
                q_end -= 1

    while q_start < surf_start and norm_page[q_start].isspace():
        q_start += 1
    while q_end > surf_end and norm_page[q_end - 1].isspace():
        q_end -= 1

    quote = norm_page[q_start:q_end]
    min_q_len = max(surface_len, 12)
    occ = _find_exact_occurrence(norm_page, quote, q_start) if len(quote) >= min_q_len else None
    if occ is None:
        q_start, q_end = surf_start, surf_end
        quote = norm_page[q_start:q_end]
        occ = _find_exact_occurrence(norm_page, quote, q_start)
        if occ is None:
            return None

    if _has_pii(quote) or REDACTED_LEAK_RE.search(quote):
        return None
    return DocumentCitationRef(
        doc_id=doc_id,
        page_number=page_number,
        char_start=q_start,
        char_end=q_end,
        verbatim_quote=quote,
        occurrence=occ,
        content_sha256=page_sha,
    )


def _locate_in_page(
    norm_page: str,
    needle: str,
    cursor: int,
    pii_spans: Sequence[tuple[int, int]],
) -> tuple[int, int] | None:
    clean = normalize_page_text(needle).strip()
    if len(clean) < 4:
        return None
    pos = norm_page.find(clean, cursor)
    if pos == -1:
        pos = norm_page.find(clean)
    while pos != -1:
        end = pos + len(clean)
        if not _spans_overlap(pii_spans, pos, end):
            return pos, end
        pos = norm_page.find(clean, pos + 1)
    return None


def _extract_vocab_ngrams(
    norm_block: str,
    vocabulary_terms: frozenset[str],
) -> list[tuple[str, bool]]:
    if not vocabulary_terms:
        return []
    matches: list[tuple[int, int, str]] = []
    tokens = [(m.group(0), m.start(), m.end()) for m in _WORD_SPAN_RE.finditer(norm_block)]
    for i in range(len(tokens)):
        for n in range(1, 5):
            if i + n > len(tokens):
                break
            span_start = tokens[i][1]
            span_end = tokens[i + n - 1][2]
            raw_phrase = norm_block[span_start:span_end]
            norm_key = " ".join(raw_phrase.split()).casefold()
            if norm_key in vocabulary_terms:
                matches.append((span_start, span_end, raw_phrase))
    return [(phrase, False) for _, _, phrase in matches]


def _extract_block_mentions(
    block: DocumentBlock,
    heading_path: tuple[str, ...],
    vocabulary_terms: frozenset[str],
) -> list[tuple[str, bool]]:
    """Return ordered (surface_form, is_structural_anchor) candidates from a block."""
    raw_text = normalize_page_text(block.text)
    if block.kind == "heading":
        clean = raw_text.strip("#* \t")
        if (
            len(clean) >= 4
            and clean.casefold() not in _BOILERPLATE_HEADINGS
            and not _has_pii(clean)
        ):
            return [(clean, True)]
        return []

    candidates: list[tuple[str, bool]] = []
    seen_norm: set[str] = set()

    def _add(term: str, is_anchor: bool) -> None:
        cleaned = " ".join(term.strip(" \t.:;,-*").split())
        if len(cleaned) < 4:
            return
        norm = cleaned.casefold()
        if norm in _NP_STOP_PREFIXES or norm in _BOILERPLATE_HEADINGS or norm in seen_norm:
            return
        if heading_path and norm == heading_path[-1].casefold():
            return
        seen_norm.add(norm)
        candidates.append((cleaned, is_anchor))

    for pat in (_DEF_VERB_RE, _ABBR_DEF_RE, _LEADING_BOLD_RE):
        for match in pat.finditer(raw_text):
            grp = next((g for g in match.groups() if g), "")
            if grp:
                _add(grp, True)

    for match in _CAP_NP_RE.finditer(raw_text):
        phrase = match.group(1)
        first_word = phrase.split()[0].casefold()
        if first_word in _NP_STOP_PREFIXES:
            continue
        _add(phrase, False)

    for phrase, is_anchor in _extract_vocab_ngrams(raw_text, vocabulary_terms):
        _add(phrase, is_anchor)

    return candidates


def _scrub_table_block(
    block: DocumentBlock,
    prev_block: DocumentBlock | None,
) -> tuple[str | None, tuple[str, ...]]:
    """Extract and PII-scrub table_caption and headers on an embedded table block."""
    raw_cap = block.caption
    if raw_cap is None and prev_block is not None and prev_block.kind in ("heading", "paragraph"):
        prev_txt = normalize_page_text(prev_block.text).strip("#* \t")
        if (
            4 <= len(prev_txt) <= 120
            and not (prev_block.kind == "paragraph" and prev_txt.endswith((".", "!", "?")))
        ):
            raw_cap = prev_txt
    if raw_cap is None and block.text:
        first_line = normalize_page_text(block.text).splitlines()[0].strip()
        if first_line and not first_line.startswith("|") and len(first_line) <= 120:
            raw_cap = first_line
    clean_cap: str | None = None
    if raw_cap is not None:
        cand_cap = normalize_page_text(raw_cap).strip()
        if len(cand_cap) >= 4 and not _has_pii(cand_cap):
            clean_cap = cand_cap

    raw_headers = list(block.table_headers or ())
    aba_table = table_has_aba_context(raw_headers, block.table_rows)
    pipe_aba = find_pipe_table_aba_spans(normalize_page_text(block.text)) if block.text else []
    clean_headers: list[str] = []
    for hdr in raw_headers:
        clean_h = normalize_page_text(hdr).strip()
        if not clean_h or _has_pii(clean_h):
            continue
        if aba_table and any(ch.isdigit() for ch in clean_h) and pipe_aba:
            continue
        clean_headers.append(clean_h)
    return clean_cap, tuple(clean_headers)


def _classify_readiness(
    ir: ParsedDocumentIR | None,
    approved_pages: set[int],
    metadata_only_binary_absent: bool,
) -> tuple[DocumentReadinessStatus, list[int], dict[int, PageSlice]]:
    if metadata_only_binary_absent or ir is None:
        return "BINARY_ABSENT", [], {}
    unapproved: list[int] = []
    readable: dict[int, PageSlice] = {}
    for page in ir.pages:
        if page.needs_ocr and page.page_number not in approved_pages:
            unapproved.append(page.page_number)
            continue
        if normalize_page_text(page.canonical_text).strip():
            readable[page.page_number] = page
    unapproved.sort()
    if unapproved and not readable:
        return "SCAN_UNAPPROVED", unapproved, readable
    if unapproved and readable:
        return "PARTIAL_SCAN_UNAPPROVED", unapproved, readable
    if not readable:
        return "EMPTY_TEXT", [], readable
    return "READY", [], readable


def extract_document_candidates(
    doc_input: DocumentGroundingInput,
    vocabulary_terms: frozenset[str],
    calibration: DocumentCalibrationParams,
) -> tuple[DocumentReadinessStatus, list[int], list[ExtractedMention], list[ExtractedTable]]:
    """Extract PII-safe mentions & embedded table candidates bounded by calibration limits."""
    approved = set(doc_input.approved_scan_pages)
    readiness, unapproved, readable_pages = _classify_readiness(
        doc_input.parsed_ir,
        approved,
        doc_input.metadata_only_binary_absent,
    )
    if doc_input.parsed_ir is None or not readable_pages:
        return readiness, unapproved, [], []

    ir = doc_input.parsed_ir
    norm_pages = {pno: normalize_page_text(pg.canonical_text) for pno, pg in readable_pages.items()}
    page_shas = {
        pno: compute_canonical_text_sha256(pg.canonical_text) for pno, pg in readable_pages.items()
    }
    page_pii = {
        pno: find_pii_spans(txt, include_redacted_leaks=True) for pno, txt in norm_pages.items()
    }

    mentions: list[ExtractedMention] = []
    tables: list[ExtractedTable] = []
    mentions_on_page: dict[int, int] = {}
    heading_stack: list[tuple[int, str]] = []
    cursors: dict[int, int] = {}
    prev_block: DocumentBlock | None = None

    for block in sorted(ir.blocks, key=lambda b: b.reading_order):
        page_no = block.spans[0].page_number if block.spans else 1
        if block.kind == "heading":
            lvl = block.heading_level or 1
            clean_title = normalize_page_text(block.text).strip("#* \t")
            while heading_stack and heading_stack[-1][0] >= lvl:
                heading_stack.pop()
            if clean_title and not _has_pii(clean_title):
                heading_stack.append((lvl, clean_title))

        if page_no not in readable_pages:
            prev_block = block
            continue
        norm_page = norm_pages[page_no]
        page_sha = page_shas[page_no]
        pii_spans = page_pii[page_no]
        clean_path = tuple(title for _, title in heading_stack if not _has_pii(title))
        section_suffix = "/".join(clean_path) if clean_path else f"b{block.block_id}"
        section_key = f"p{page_no}:{section_suffix}"

        if block.kind == "table":
            if len(tables) < calibration.max_tables_per_doc:
                cap, hdrs = _scrub_table_block(block, prev_block)
                anchors = ([cap] if cap else []) + sorted(hdrs, key=len, reverse=True)
                cit: DocumentCitationRef | None = None
                for anchor_txt in anchors:
                    loc = _locate_in_page(norm_page, anchor_txt, 0, pii_spans)
                    if loc is not None:
                        cit = _resolve_citation(
                            doc_input.doc_id,
                            page_no,
                            norm_page,
                            page_sha,
                            loc[0],
                            loc[1],
                            pii_spans,
                        )
                        if cit is not None:
                            break
                if cit is not None and (cap is not None or hdrs):
                    ctx_txt = " ".join(([cap] if cap else []) + list(hdrs))
                    tables.append(
                        ExtractedTable(
                            table_caption=cap,
                            headers=hdrs,
                            citation=cit,
                            context_text=ctx_txt,
                            page_number=page_no,
                        )
                    )
            prev_block = block
            continue

        cur_pg_cnt = mentions_on_page.get(page_no, 0)
        if (
            len(mentions) >= calibration.max_mentions_per_doc
            or cur_pg_cnt >= calibration.max_mentions_per_page
        ):
            prev_block = block
            continue

        cursor = cursors.get(page_no, 0)
        block_ctx = normalize_page_text(block.text)
        for surface_form, is_anchor in _extract_block_mentions(block, clean_path, vocabulary_terms):
            if (
                len(mentions) >= calibration.max_mentions_per_doc
                or cur_pg_cnt >= calibration.max_mentions_per_page
            ):
                break
            loc = _locate_in_page(norm_page, surface_form, cursor, pii_spans)
            if loc is None:
                continue
            cit = _resolve_citation(
                doc_input.doc_id, page_no, norm_page, page_sha, loc[0], loc[1], pii_spans
            )
            if cit is None:
                continue
            cursors[page_no] = max(cursor, loc[0])
            cur_pg_cnt += 1
            mentions_on_page[page_no] = cur_pg_cnt
            mentions.append(
                ExtractedMention(
                    surface_form=surface_form,
                    citation=cit,
                    section_heading_path=clean_path,
                    context_text=block_ctx,
                    is_structural_anchor=is_anchor,
                    section_key=section_key,
                )
            )
        prev_block = block

    return readiness, unapproved, mentions, tables


__all__ = ["ExtractedMention", "ExtractedTable", "extract_document_candidates"]

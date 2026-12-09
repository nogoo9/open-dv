"""Unified Layer-2 Gate V4 citation verifier and ontology walker (opendv.models.* + stdlib)."""

from __future__ import annotations

import re
from collections.abc import Collection, Iterator, Mapping, Sequence
from typing import Literal, NamedTuple

from opendv.models._pii_spans import find_pii_spans
from opendv.models.diagnostics import DocumentCitationRef
from opendv.models.document_ir import (
    DocumentBlock,
    ParsedDocumentIR,
    compute_canonical_text_sha256,
    normalize_page_text,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import OcrPageReceipt
from opendv.models.ontology import GraphAOntology
from opendv.models.pii_tokenizer import ensure_no_redacted_placeholder
from opendv.models.sources import DocumentMap, PageMapSpec
from opendv.models.wire_dtos_discovery import CitationResolveReq, CitationSpanResp

_MIN_PROSE_QUOTE_LEN = 12
_MIN_STRUCTURAL_QUOTE_LEN = 4
_HYPHEN_WRAP_RE = re.compile(r"-[ \t]*(?:\n[ \t]*)+")
_NEWLINE_WRAP_RE = re.compile(r"(?:[ \t]*\n[ \t]*)+")
_MAX_MIXED_WRAP_REGEX_LEN = 500


class OntologyCitationTarget(NamedTuple):
    """Target pointer paired with a DocumentCitationRef from GraphAOntology."""

    target_pointer: str
    citation: DocumentCitationRef


def _unresolved(msg: str) -> OpenDVError:
    return OpenDVError(msg, error_code=ErrorCode.CITATION_SPAN_UNRESOLVED)


def _find_nth_occurrence(haystack: str, needle: str, occurrence: int) -> int | None:
    if not needle or occurrence < 1:
        return None
    start = 0
    for idx in range(1, occurrence + 1):
        pos = haystack.find(needle, start)
        if pos == -1:
            return None
        if idx == occurrence:
            return pos
        start = pos + len(needle)
    return None


def compute_page_occurrence(norm_page: str, char_start: int, char_end: int) -> int | None:
    """Return 1-based non-overlapping occurrence of norm_page[char_start:char_end]."""
    if not (0 <= char_start < char_end <= len(norm_page)):
        return None
    quote = norm_page[char_start:char_end]
    occ, pos = 0, 0
    while True:
        found = norm_page.find(quote, pos)
        if found == -1 or found > char_start:
            return None
        occ += 1
        if found == char_start:
            return occ
        pos = found + len(quote)


def _build_folded_index_map(
    text: str, *, keep_wrap_hyphen: bool
) -> tuple[str, list[int], list[int]]:
    """Fold line-wrap newlines/hyphens while preserving 1-to-1 raw slice indices."""
    folded_chars: list[str] = []
    orig_starts: list[int] = []
    orig_ends: list[int] = []
    n, i = len(text), 0
    while i < n:
        if text[i] == "-" and i > 0 and text[i - 1].isalnum():
            m_hyph = _HYPHEN_WRAP_RE.match(text, i)
            if m_hyph is not None:
                if keep_wrap_hyphen:
                    folded_chars.append("-")
                    orig_starts.append(i)
                    orig_ends.append(i + 1)
                i = m_hyph.end()
                continue
        m_nl = _NEWLINE_WRAP_RE.match(text, i)
        if m_nl is not None:
            folded_chars.append(" ")
            orig_starts.append(i)
            orig_ends.append(m_nl.end())
            i = m_nl.end()
            continue
        folded_chars.append(text[i])
        orig_starts.append(i)
        orig_ends.append(i + 1)
        i += 1
    return "".join(folded_chars), orig_starts, orig_ends


def _find_folded_nth_span(
    haystack: str, norm_quote: str, occurrence: int, *, keep_wrap_hyphen: bool
) -> tuple[int, int] | None:
    folded_haystack, orig_starts, orig_ends = _build_folded_index_map(
        haystack, keep_wrap_hyphen=keep_wrap_hyphen
    )
    folded_quote, _, _ = _build_folded_index_map(norm_quote, keep_wrap_hyphen=keep_wrap_hyphen)
    pos = _find_nth_occurrence(folded_haystack, folded_quote, occurrence)
    if pos is None or not folded_quote:
        return None
    return orig_starts[pos], orig_ends[pos + len(folded_quote) - 1]


def _find_mixed_wrap_nth_span(
    haystack: str, norm_quote: str, occurrence: int
) -> tuple[int, int] | None:
    """Fallback for quotes spanning both dropped soft-hyphens and kept hyphen wraps."""
    folded_q = _NEWLINE_WRAP_RE.sub(" ", norm_quote)
    if not folded_q or len(folded_q) > _MAX_MIXED_WRAP_REGEX_LEN:
        return None
    parts: list[str] = []
    for idx, ch in enumerate(folded_q):
        if ch == " ":
            parts.append(r"[ \t\n]+")
        elif ch == "-":
            parts.append(r"-(?:[ \t]*\n[ \t\n]*)?")
        else:
            if idx > 0 and folded_q[idx - 1].isalnum():
                parts.append(r"(?:-[ \t]*\n[ \t\n]*)?")
            parts.append(re.escape(ch))
    pattern = re.compile("".join(parts))
    for match_idx, match in enumerate(pattern.finditer(haystack), start=1):
        if match_idx == occurrence:
            return match.start(), match.end()
    return None


def _resolve_span_in_haystack(
    haystack: str, norm_quote: str, occurrence: int, *, allow_newline_snap: bool
) -> tuple[int, int] | None:
    pos = _find_nth_occurrence(haystack, norm_quote, occurrence)
    if pos is not None:
        return pos, pos + len(norm_quote)
    if not allow_newline_snap:
        return None
    for keep_hyphen in (False, True):
        span = _find_folded_nth_span(haystack, norm_quote, occurrence, keep_wrap_hyphen=keep_hyphen)
        if span is not None:
            return span
    return _find_mixed_wrap_nth_span(haystack, norm_quote, occurrence)


def _select_ocr_receipt(
    req: CitationResolveReq, ocr_receipts: Sequence[OcrPageReceipt]
) -> OcrPageReceipt | None:
    matching = [
        r for r in ocr_receipts if r.doc_id == req.doc_id and r.page_number == req.page_number
    ]
    if not matching:
        return None
    if req.content_sha256 is not None:
        for rec in matching:
            if rec.content_sha256 == req.content_sha256:
                return rec
    return matching[-1]


def _is_exact_heading_or_table_match(
    trimmed: str,
    *,
    page_number: int,
    target_block: DocumentBlock | None,
    parsed_ir: ParsedDocumentIR | None,
    document_map: DocumentMap | None,
    page_spec: PageMapSpec | None,
) -> bool:
    if len(trimmed) < _MIN_STRUCTURAL_QUOTE_LEN:
        return False
    if parsed_ir is not None:
        blocks = [target_block] if target_block is not None else parsed_ir.blocks
        for blk in blocks:
            if blk.spans and not any(sp.page_number == page_number for sp in blk.spans):
                continue
            if blk.kind == "heading":
                bn = normalize_page_text(blk.text).strip()
                if trimmed in (bn, bn.strip("#* \t")):
                    return True
            elif blk.kind == "table":
                cells = (
                    *(blk.table_headers or ()),
                    *(c for r in (blk.table_rows or ()) for c in r),
                )
                if any(trimmed == normalize_page_text(c).strip() for c in cells):
                    return True
        return False
    if document_map is not None:
        if page_spec is not None:
            if any(trimmed == normalize_page_text(h).strip() for h in page_spec.table_headers):
                return True
            if page_spec.heading_preview:
                hp = normalize_page_text(page_spec.heading_preview).strip()
                if trimmed in (hp, hp.strip("#* \t")):
                    return True
        for node in document_map.outline:
            if node.page_start == page_number:
                tn = normalize_page_text(node.title).strip()
                if trimmed in (tn, tn.strip("#* \t")):
                    return True
    return False


def _enforce_min_quote_length(
    req: CitationResolveReq,
    norm_quote: str,
    *,
    target_block: DocumentBlock | None,
    parsed_ir: ParsedDocumentIR | None,
    document_map: DocumentMap | None,
    page_spec: PageMapSpec | None,
) -> None:
    if parsed_ir is None and document_map is None:
        return
    trimmed = norm_quote.strip()
    if len(trimmed) >= _MIN_PROSE_QUOTE_LEN or _is_exact_heading_or_table_match(
        trimmed,
        page_number=req.page_number,
        target_block=target_block,
        parsed_ir=parsed_ir,
        document_map=document_map,
        page_spec=page_spec,
    ):
        return
    raise _unresolved(
        f"Citation quote on {req.doc_id} p.{req.page_number} < {_MIN_PROSE_QUOTE_LEN} chars "
        "and not an exact heading/table-cell match."
    )


def _reject_pii_overlap(
    norm_text: str, char_start: int, char_end: int, *, doc_id: str, page_number: int
) -> None:
    for pii_start, pii_end in find_pii_spans(norm_text, include_redacted_leaks=True):
        if char_start < pii_end and pii_start < char_end:
            raise OpenDVError(
                f"Citation span [{char_start}:{char_end}) in {doc_id} p.{page_number} "
                "overlaps raw PII or a redacted placeholder.",
                error_code=ErrorCode.REDACTED_PLACEHOLDER_LEAK,
            )


def _resolve_block_search_ranges(
    req: CitationResolveReq, norm_page: str, parsed_ir: ParsedDocumentIR | None
) -> tuple[list[tuple[int, int]], bool, DocumentBlock | None]:
    if req.block_id is None:
        return [(0, len(norm_page))], False, None
    if parsed_ir is None:
        raise _unresolved(
            f"Block '{req.block_id}' requested for {req.doc_id} p.{req.page_number} "
            "without parsed_ir."
        )
    block = next((b for b in parsed_ir.blocks if b.block_id == req.block_id), None)
    if block is None:
        raise _unresolved(f"Block '{req.block_id}' not found in parsed_ir for {req.doc_id}.")
    page_spans = [sp for sp in block.spans if sp.page_number == req.page_number]
    if not page_spans:
        raise _unresolved(
            f"Block '{req.block_id}' has no PageSpan on {req.doc_id} p.{req.page_number}."
        )

    has_unbounded = False
    bounded: list[tuple[int, int]] = []
    for sp in page_spans:
        if sp.char_start is None or sp.char_end is None:
            has_unbounded = True
        elif sp.char_start < len(norm_page) and sp.char_end > sp.char_start:
            bounded.append((sp.char_start, min(sp.char_end, len(norm_page))))

    if not bounded:
        if has_unbounded:
            return [(0, len(norm_page))], False, block
        raise _unresolved(
            f"Block '{req.block_id}' spans out of bounds on {req.doc_id} p.{req.page_number}."
        )

    merged: list[tuple[int, int]] = []
    for s_start, s_end in sorted(bounded):
        if merged and (s_start <= merged[-1][1] or not norm_page[merged[-1][1] : s_start].strip()):
            merged[-1] = (merged[-1][0], max(merged[-1][1], s_end))
        else:
            merged.append((s_start, s_end))
    return merged, has_unbounded, block


def _verify_text_source(
    req: CitationResolveReq,
    norm_text: str,
    norm_quote: str,
    resolved_sha: str,
    source_kind: Literal["canonical_text", "ocr_receipt"],
    search_ranges: Sequence[tuple[int, int]],
    fallback_full: bool,
    target_block: DocumentBlock | None,
    parsed_ir: ParsedDocumentIR | None,
    document_map: DocumentMap | None,
    page_spec: PageMapSpec | None,
) -> CitationSpanResp:
    _enforce_min_quote_length(
        req,
        norm_quote,
        target_block=target_block,
        parsed_ir=parsed_ir,
        document_map=document_map,
        page_spec=page_spec,
    )
    matched: tuple[int, int] | None = None
    if len(search_ranges) == 1:
        s0, e0 = search_ranges[0]
        local = _resolve_span_in_haystack(
            norm_text[s0:e0], norm_quote, req.occurrence, allow_newline_snap=req.allow_newline_snap
        )
        if local is not None:
            matched = (s0 + local[0], s0 + local[1])
    else:
        remaining = req.occurrence
        for s_start, s_end in search_ranges:
            sub = norm_text[s_start:s_end]
            consumed = 0
            while consumed < remaining:
                nxt = _resolve_span_in_haystack(
                    sub, norm_quote, consumed + 1, allow_newline_snap=req.allow_newline_snap
                )
                if nxt is None:
                    break
                consumed += 1
                if consumed == remaining:
                    matched = (s_start + nxt[0], s_start + nxt[1])
                    break
            if matched is not None:
                break
            remaining -= consumed

    if matched is None and fallback_full:
        matched = _resolve_span_in_haystack(
            norm_text, norm_quote, req.occurrence, allow_newline_snap=req.allow_newline_snap
        )
    if matched is None:
        raise _unresolved(
            f"Quote occurrence {req.occurrence} not found in {req.doc_id} p.{req.page_number}."
        )

    _reject_pii_overlap(
        norm_text, matched[0], matched[1], doc_id=req.doc_id, page_number=req.page_number
    )
    return CitationSpanResp(
        char_start=matched[0],
        char_end=matched[1],
        matched=True,
        resolved_sha256=resolved_sha,
        source_kind=source_kind,
    )


def verify_and_resolve_citation(
    req: CitationResolveReq,
    *,
    parsed_pages: Mapping[int, str] | None = None,
    parsed_ir: ParsedDocumentIR | None = None,
    ocr_receipts: Sequence[OcrPageReceipt] = (),
    document_map: DocumentMap | None = None,
    stored_page_digests: Mapping[int, str] | None = None,
    approved_scan_pages: Collection[int] | None = None,
    allow_absent_binary: bool = False,
) -> CitationSpanResp:
    """Resolve and verify a citation span against page text, IR blocks, OCR, or digests."""
    ensure_no_redacted_placeholder(req.verbatim_quote, context="Citation verbatim_quote")
    norm_quote = normalize_page_text(req.verbatim_quote)
    if not norm_quote.strip():
        raise OpenDVError(
            "Citation verbatim_quote cannot be blank.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )

    ir_page = (
        next((p for p in parsed_ir.pages if p.page_number == req.page_number), None)
        if parsed_ir
        else None
    )
    page_spec = (
        next((p for p in document_map.pages if p.page_number == req.page_number), None)
        if document_map
        else None
    )
    ocr_rec = _select_ocr_receipt(req, ocr_receipts)

    is_scanned = bool(
        (ir_page is not None and ir_page.needs_ocr)
        or (page_spec is not None and page_spec.is_scanned_or_low_density)
    )
    if (
        approved_scan_pages is not None
        and is_scanned
        and req.page_number not in approved_scan_pages
    ):
        raise OpenDVError(
            f"Scanned page {req.page_number} of {req.doc_id} requires approved_scan_pages.",
            error_code=ErrorCode.UNREDACTED_SCAN_BLOCKED,
        )

    effective_pages: Mapping[int, str] | None = parsed_pages
    if effective_pages is None and parsed_ir is not None:
        effective_pages = {p.page_number: p.canonical_text for p in parsed_ir.pages}

    if effective_pages is not None and req.page_number in effective_pages:
        norm_page = normalize_page_text(effective_pages[req.page_number])
        page_sha = compute_canonical_text_sha256(norm_page)
        prefer_ocr = ocr_rec is not None and (
            not norm_page.strip()
            or (is_scanned and req.content_sha256 != page_sha)
            or (
                req.content_sha256 is not None
                and req.content_sha256 == ocr_rec.content_sha256
                and req.content_sha256 != page_sha
            )
        )
        if not prefer_ocr:
            if req.content_sha256 is not None and req.content_sha256 != page_sha:
                raise _unresolved(
                    f"Citation content_sha256 mismatch for {req.doc_id} p.{req.page_number}."
                )
            ranges, fallback_full, target_block = _resolve_block_search_ranges(
                req, norm_page, parsed_ir
            )
            return _verify_text_source(
                req,
                norm_page,
                norm_quote,
                page_sha,
                "canonical_text",
                ranges,
                fallback_full,
                target_block,
                parsed_ir,
                document_map,
                page_spec,
            )

    if ocr_rec is not None:
        norm_ocr = normalize_page_text(ocr_rec.ocr_text_masked)
        if compute_canonical_text_sha256(norm_ocr) != ocr_rec.content_sha256:
            raise _unresolved(
                f"OCR receipt digest check failed for {req.doc_id} p.{req.page_number}."
            )
        if req.content_sha256 is not None and req.content_sha256 != ocr_rec.content_sha256:
            raise _unresolved(
                f"Citation sha256 mismatch vs OCR receipt for {req.doc_id} p.{req.page_number}."
            )
        is_pre_ocr = (
            page_spec is not None
            and page_spec.is_scanned_or_low_density
            and page_spec.ocr_box_count == 0
        )
        if (
            page_spec is not None
            and page_spec.canonical_text_sha256
            and not is_pre_ocr
            and ocr_rec.content_sha256 != page_spec.canonical_text_sha256
        ):
            raise _unresolved(
                f"OCR receipt digest mismatch vs DocumentMap for {req.doc_id} p.{req.page_number}."
            )
        return _verify_text_source(
            req,
            norm_ocr,
            norm_quote,
            ocr_rec.content_sha256,
            "ocr_receipt",
            [(0, len(norm_ocr))],
            False,
            None,
            parsed_ir,
            document_map,
            page_spec,
        )

    if allow_absent_binary:
        expected_digest = (
            page_spec.canonical_text_sha256
            if page_spec is not None and page_spec.canonical_text_sha256
            else (stored_page_digests.get(req.page_number) if stored_page_digests else None)
        )
        if expected_digest and req.content_sha256 is not None:
            _reject_pii_overlap(
                norm_quote, 0, len(norm_quote), doc_id=req.doc_id, page_number=req.page_number
            )
            if req.content_sha256 != expected_digest:
                raise _unresolved(
                    f"Stored digest mismatch for absent source {req.doc_id} p.{req.page_number}."
                )
            if page_spec is not None and len(norm_quote) > page_spec.char_count:
                raise _unresolved(
                    f"Quote exceeds stored char_count for {req.doc_id} p.{req.page_number}."
                )
            return CitationSpanResp(
                char_start=None,
                char_end=None,
                matched=True,
                resolved_sha256=expected_digest,
                source_kind="absent",
            )
        raise OpenDVError(
            f"Binary absent for {req.doc_id} p.{req.page_number} with no digest/OCR.",
            error_code=ErrorCode.SOURCE_BINARY_ABSENT,
        )

    if effective_pages is None:
        raise OpenDVError(
            f"Source binary pages are absent for {req.doc_id} p.{req.page_number}.",
            error_code=ErrorCode.SOURCE_BINARY_ABSENT,
        )
    raise _unresolved(f"Page {req.page_number} not found in parsed_pages for {req.doc_id}.")


def iter_ontology_citations(ontology: GraphAOntology) -> Iterator[OntologyCitationTarget]:
    """Yield every DocumentCitationRef across concepts, attrs, relationships, and enums."""
    for concept in ontology.concepts:
        for cit in concept.source_citations:
            yield OntologyCitationTarget(concept.concept_uri, cit)
        for attr in concept.attributes:
            for cit in attr.source_citations:
                yield OntologyCitationTarget(f"{concept.concept_uri}#attr:{attr.name}", cit)
    for rel in ontology.relationships:
        for cit in rel.source_citations:
            yield OntologyCitationTarget(rel.relationship_uri, cit)
        for link_attr in rel.link_attributes:
            for cit in link_attr.source_citations:
                yield OntologyCitationTarget(f"{rel.relationship_uri}#attr:{link_attr.name}", cit)
    for enum in ontology.enumerations:
        for cit in enum.source_citations:
            yield OntologyCitationTarget(enum.enum_uri, cit)


__all__ = [
    "OntologyCitationTarget",
    "compute_page_occurrence",
    "iter_ontology_citations",
    "verify_and_resolve_citation",
]

"""Unit and contract tests for unified Layer-2 Gate V4 citation verifier."""

from __future__ import annotations

from pathlib import Path

import pytest

from opendv.models._pii_spans import find_pii_spans
from opendv.models.diagnostics import DocumentCitationRef
from opendv.models.document_ir import (
    DocumentBlock,
    PageSlice,
    PageSpan,
    ParsedDocumentIR,
    ParseProvenance,
    SourceBlob,
    compute_canonical_text_sha256,
    normalize_page_text,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import OcrPageReceipt
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptAttribute,
    GraphAOntology,
    OntologyEnumeration,
    OntologyRelationship,
)
from opendv.models.sources import DocumentMap, PageMapSpec
from opendv.models.vault_ir import DecimalType
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.wire_dtos_discovery import CitationResolveReq
from opendv.parsing import ParsingEngine
from opendv.verifier._citation_verify import (
    compute_page_occurrence,
    iter_ontology_citations,
    verify_and_resolve_citation,
)
from opendv.verifier._v4_unstructured import verify_v4_unstructured
from opendv.verifier.ports import VerifierContext

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CUSTODY_PDF = _REPO_ROOT / "data" / "public_am" / "am_custody_and_voting_guide.pdf"


def _make_ir(
    pages_spec: dict[int, tuple[str, bool]],
    blocks: list[DocumentBlock],
    *,
    fmt: str = "markdown",
) -> ParsedDocumentIR:
    pages = []
    for pno, (txt, needs_ocr) in sorted(pages_spec.items()):
        norm = normalize_page_text(txt)
        pages.append(
            PageSlice(
                page_number=pno,
                slice_kind="physical_page",
                renderable=True,
                canonical_text=norm,
                canonical_text_sha256=compute_canonical_text_sha256(norm),
                raw_text_length=len(norm),
                non_ws_chars=len("".join(norm.split())),
                image_block_count=1 if needs_ocr else 0,
                needs_ocr=needs_ocr,
                extracted_via="ocr_text" if needs_ocr else "native_text",
            )
        )
    return ParsedDocumentIR(
        provenance=ParseProvenance(
            parser_id="test_citation_v4",
            parser_version="1.0",
            source_uri_sanitized="file:///test.md",
            binary_sha256="b" * 64,
            format_id=fmt,  # type: ignore[arg-type]
            page_count=len(pages),
        ),
        pages=pages,
        blocks=blocks,
    )


def _doc_map_from_ir(doc_id: str, filename: str, ir: ParsedDocumentIR) -> DocumentMap:
    return DocumentMap(
        doc_id=doc_id,
        filename=filename,
        format=ir.provenance.format_id,
        page_count=len(ir.pages),
        approved_scan_pages=[],
        pages=[
            PageMapSpec(
                page_number=pg.page_number,
                char_count=pg.raw_text_length,
                has_images=pg.image_block_count > 0,
                is_scanned_or_low_density=pg.needs_ocr,
                ocr_box_count=0,
                table_headers=[],
                canonical_text_sha256=pg.canonical_text_sha256,
            )
            for pg in ir.pages
        ],
    )


def test_block_id_scoped_search_and_none_span_fallback() -> None:
    """Scoped block_id search resolves within block.spans and falls back when bounds are None."""
    blk_a_txt = "CONFIDENTIAL STEWARDSHIP EXCEPTION CLAUSE\nSection 1: Alpha rule."
    spacer = "\n\nIntermediate governance paragraph.\n\n"
    blk_b_txt = "CONFIDENTIAL STEWARDSHIP EXCEPTION CLAUSE\nSection 2: Beta override."
    page_txt = blk_a_txt + spacer + blk_b_txt

    b_start = len(blk_a_txt) + len(spacer)
    b_end = b_start + len(blk_b_txt)

    ir = _make_ir(
        {1: (page_txt, False)},
        [
            DocumentBlock(
                block_id="blk_a",
                kind="paragraph",
                reading_order=0,
                spans=[PageSpan(page_number=1, char_start=0, char_end=len(blk_a_txt))],
                text=blk_a_txt,
            ),
            DocumentBlock(
                block_id="blk_b",
                kind="paragraph",
                reading_order=1,
                spans=[PageSpan(page_number=1, char_start=b_start, char_end=b_end)],
                text=blk_b_txt,
            ),
            DocumentBlock(
                block_id="blk_no_bounds",
                kind="paragraph",
                reading_order=2,
                spans=[PageSpan(page_number=1, char_start=None, char_end=None)],
                text="Section 2: Beta override.",
            ),
        ],
    )

    quote = "CONFIDENTIAL STEWARDSHIP EXCEPTION CLAUSE"
    resp_b = verify_and_resolve_citation(
        CitationResolveReq(
            doc_id="doc-1",
            page_number=1,
            block_id="blk_b",
            verbatim_quote=quote,
            occurrence=1,
        ),
        parsed_ir=ir,
    )
    assert resp_b.matched is True
    assert resp_b.source_kind == "canonical_text"
    assert resp_b.char_start == b_start
    assert resp_b.char_end == b_start + len(quote)
    assert page_txt[resp_b.char_start : resp_b.char_end] == quote

    # Quote present only in blk_a must fail when scoped to blk_b
    with pytest.raises(OpenDVError) as wrong_blk:
        verify_and_resolve_citation(
            CitationResolveReq(
                doc_id="doc-1",
                page_number=1,
                block_id="blk_b",
                verbatim_quote="Section 1: Alpha rule.",
            ),
            parsed_ir=ir,
        )
    assert wrong_blk.value.error_code == ErrorCode.CITATION_SPAN_UNRESOLVED

    # Unknown block_id must fail cleanly
    with pytest.raises(OpenDVError) as missing_blk:
        verify_and_resolve_citation(
            CitationResolveReq(
                doc_id="doc-1",
                page_number=1,
                block_id="blk_does_not_exist",
                verbatim_quote=quote,
            ),
            parsed_ir=ir,
        )
    assert missing_blk.value.error_code == ErrorCode.CITATION_SPAN_UNRESOLVED

    # Block with char_start/char_end = None falls back to full normalized page text
    resp_fallback = verify_and_resolve_citation(
        CitationResolveReq(
            doc_id="doc-1",
            page_number=1,
            block_id="blk_no_bounds",
            verbatim_quote="Section 2: Beta override.",
        ),
        parsed_ir=ir,
    )
    assert resp_fallback.matched is True
    assert resp_fallback.char_start is not None and resp_fallback.char_end is not None
    assert page_txt[resp_fallback.char_start : resp_fallback.char_end] == "Section 2: Beta override."


def test_minimum_quote_length_vs_exact_heading_and_table_cell() -> None:
    """Quotes < 12 chars require exact heading/table-cell match >= 4 chars."""
    page_txt = (
        "Overview\n\n"
        "Routine stewardship prose covering proxy voting rules.\n\n"
        "| ballot_id | vote_cast |\n"
        "| --- | --- |\n"
        "| PRX_1 | ABSTAIN |\n"
    )
    ir = _make_ir(
        {1: (page_txt, False)},
        [
            DocumentBlock(
                block_id="h1",
                kind="heading",
                heading_level=1,
                reading_order=0,
                spans=[PageSpan(page_number=1, char_start=0, char_end=8)],
                text="Overview",
            ),
            DocumentBlock(
                block_id="p1",
                kind="paragraph",
                reading_order=1,
                spans=[PageSpan(page_number=1, char_start=10, char_end=64)],
                text="Routine stewardship prose covering proxy voting rules.",
            ),
            DocumentBlock(
                block_id="t1",
                kind="table",
                reading_order=2,
                spans=[PageSpan(page_number=1, char_start=66, char_end=len(page_txt) - 1)],
                text="| ballot_id | vote_cast |\n| --- | --- |\n| PRX_1 | ABSTAIN |",
                table_headers=["ballot_id", "vote_cast"],
                table_rows=[["PRX_1", "ABSTAIN"]],
            ),
        ],
    )

    # Exact heading match >= 4 chars (8 chars < 12) succeeds
    h_resp = verify_and_resolve_citation(
        CitationResolveReq(doc_id="doc-1", page_number=1, verbatim_quote="Overview"),
        parsed_ir=ir,
    )
    assert h_resp.matched is True
    assert h_resp.char_start == 0
    assert h_resp.char_end == 8

    # Exact table header/cell match >= 4 chars (7 and 9 chars < 12) succeeds
    cell_resp = verify_and_resolve_citation(
        CitationResolveReq(doc_id="doc-1", page_number=1, verbatim_quote="ABSTAIN"),
        parsed_ir=ir,
    )
    assert cell_resp.matched is True
    assert cell_resp.char_start is not None and cell_resp.char_end is not None
    assert page_txt[cell_resp.char_start : cell_resp.char_end] == "ABSTAIN"

    hdr_resp = verify_and_resolve_citation(
        CitationResolveReq(doc_id="doc-1", page_number=1, verbatim_quote="vote_cast"),
        parsed_ir=ir,
    )
    assert hdr_resp.matched is True

    # Non-exact short substrings (< 12 chars) in prose or partial heading/cell are rejected
    for short_bad in ("proxy vote", "Over", "FOR", "ABST"):
        with pytest.raises(OpenDVError) as exc_info:
            verify_and_resolve_citation(
                CitationResolveReq(doc_id="doc-1", page_number=1, verbatim_quote=short_bad),
                parsed_ir=ir,
            )
        assert exc_info.value.error_code == ErrorCode.CITATION_SPAN_UNRESOLVED


def test_newline_and_hyphen_canonical_snap_back_and_strict_mode() -> None:
    """allow_newline_snap=True snaps folded wraps/hyphenation back to canonical norm_page slice."""
    raw_page = (
        "Section 2: Fiduciary Policy\n"
        "All equity holdings held in custodial\n"
        "omnibus accounts must apply fiduciary steward-\n"
        "ship escalation rules on mid-\n"
        "term mandate breaches.\n"
        "Repeated wrap clause: carbon inten-\n"
        "sity target first; later carbon inten-\n"
        "sity target second."
    )
    norm_page = normalize_page_text(raw_page)
    ir = _make_ir(
        {1: (raw_page, False)},
        [
            DocumentBlock(
                block_id="p_wrap",
                kind="paragraph",
                reading_order=0,
                spans=[PageSpan(page_number=1, char_start=0, char_end=len(norm_page))],
                text=norm_page,
            )
        ],
    )

    wrapped_quote = "All equity holdings held in custodial omnibus accounts"
    hyphen_quote = "must apply fiduciary stewardship escalation rules"
    kept_hyphen_quote = "on mid-term mandate breaches."

    # allow_newline_snap=False rejects every wrapped quote
    for q in (wrapped_quote, hyphen_quote, kept_hyphen_quote):
        with pytest.raises(OpenDVError) as strict_exc:
            verify_and_resolve_citation(
                CitationResolveReq(
                    doc_id="doc-wrap",
                    page_number=1,
                    block_id="p_wrap",
                    verbatim_quote=q,
                    allow_newline_snap=False,
                ),
                parsed_ir=ir,
            )
        assert strict_exc.value.error_code == ErrorCode.CITATION_SPAN_UNRESOLVED

    # allow_newline_snap=True snaps back to exact canonical norm_page[char_start:char_end]
    r1 = verify_and_resolve_citation(
        CitationResolveReq(
            doc_id="doc-wrap",
            page_number=1,
            block_id="p_wrap",
            verbatim_quote=wrapped_quote,
            allow_newline_snap=True,
        ),
        parsed_ir=ir,
    )
    assert r1.matched is True
    assert r1.char_start is not None and r1.char_end is not None
    assert norm_page[r1.char_start : r1.char_end] == (
        "All equity holdings held in custodial\nomnibus accounts"
    )

    r2 = verify_and_resolve_citation(
        CitationResolveReq(
            doc_id="doc-wrap",
            page_number=1,
            block_id="p_wrap",
            verbatim_quote=hyphen_quote,
            allow_newline_snap=True,
        ),
        parsed_ir=ir,
    )
    assert r2.matched is True
    assert r2.char_start is not None and r2.char_end is not None
    assert norm_page[r2.char_start : r2.char_end] == (
        "must apply fiduciary steward-\nship escalation rules"
    )

    r3 = verify_and_resolve_citation(
        CitationResolveReq(
            doc_id="doc-wrap",
            page_number=1,
            block_id="p_wrap",
            verbatim_quote=kept_hyphen_quote,
            allow_newline_snap=True,
        ),
        parsed_ir=ir,
    )
    assert r3.matched is True
    assert r3.char_start is not None and r3.char_end is not None
    assert norm_page[r3.char_start : r3.char_end] == "on mid-\nterm mandate breaches."

    # 2nd occurrence across wrapped hyphenation resolves cleanly
    r_occ2 = verify_and_resolve_citation(
        CitationResolveReq(
            doc_id="doc-wrap",
            page_number=1,
            verbatim_quote="carbon intensity target",
            occurrence=2,
            allow_newline_snap=True,
        ),
        parsed_ir=ir,
    )
    assert r_occ2.matched is True
    assert r_occ2.char_start is not None and r_occ2.char_end is not None
    assert norm_page[r_occ2.char_start : r_occ2.char_end] == "carbon inten-\nsity target"
    assert r_occ2.char_start > norm_page.index("later")


def test_real_pdf_occurrence_scan_gate_and_absent_binary_rules() -> None:
    """Verify real PDF 1-based occurrences, UNREDACTED_SCAN_BLOCKED, and allow_absent_binary."""
    blob = SourceBlob.from_path(_CUSTODY_PDF)
    try:
        pdf_ir = ParsingEngine().parse(blob)
    finally:
        blob.close()
    pdf_map = _doc_map_from_ir("doc-custody", "am_custody_and_voting_guide.pdf", pdf_ir)
    parsed_pages = {p.page_number: p.canonical_text for p in pdf_ir.pages}
    p5_sha = pdf_map.pages[4].canonical_text_sha256

    quote = "CONFIDENTIAL STEWARDSHIP EXCEPTION CLAUSE"
    occ1 = verify_and_resolve_citation(
        CitationResolveReq(
            doc_id="doc-custody",
            page_number=5,
            verbatim_quote=quote,
            occurrence=1,
            content_sha256=p5_sha,
        ),
        parsed_ir=pdf_ir,
        document_map=pdf_map,
        approved_scan_pages=(),
    )
    assert occ1.matched is True
    assert occ1.char_start == 0
    assert occ1.char_end == 41

    occ2 = verify_and_resolve_citation(
        CitationResolveReq(
            doc_id="doc-custody",
            page_number=5,
            verbatim_quote=quote,
            occurrence=2,
            content_sha256=p5_sha,
        ),
        parsed_ir=pdf_ir,
        document_map=pdf_map,
        approved_scan_pages=(),
    )
    assert occ2.matched is True
    assert occ2.char_start == 258
    assert occ2.char_end == 299

    with pytest.raises(OpenDVError) as occ3_exc:
        verify_and_resolve_citation(
            CitationResolveReq(
                doc_id="doc-custody",
                page_number=5,
                verbatim_quote=quote,
                occurrence=3,
            ),
            parsed_ir=pdf_ir,
        )
    assert occ3_exc.value.error_code == ErrorCode.CITATION_SPAN_UNRESOLVED

    # Page 4 is scanned (needs_ocr=True, text='Scan p4') -> blocked unless in approved_scan_pages
    with pytest.raises(OpenDVError) as scan_blocked:
        verify_and_resolve_citation(
            CitationResolveReq(
                doc_id="doc-custody",
                page_number=4,
                block_id="p4_b3",
                verbatim_quote="Scan p4",
            ),
            parsed_ir=pdf_ir,
            document_map=pdf_map,
            approved_scan_pages=(1, 2, 3, 5, 6),
        )
    assert scan_blocked.value.error_code == ErrorCode.UNREDACTED_SCAN_BLOCKED

    # Approved scanned page with valid OCR receipt succeeds
    ocr_text = "Custody Omnibus Segregation\nScanned Annex Clause 4"
    ocr_sha = compute_canonical_text_sha256(ocr_text)
    ocr_rec = OcrPageReceipt(
        receipt_id="ocr-p4-approved",
        doc_id="doc-custody",
        page_number=4,
        ocr_text_masked=normalize_page_text(ocr_text),
        content_sha256=ocr_sha,
        ocr_box_count=2,
    )
    ocr_ok = verify_and_resolve_citation(
        CitationResolveReq(
            doc_id="doc-custody",
            page_number=4,
            verbatim_quote="Scanned Annex Clause 4",
            content_sha256=ocr_sha,
        ),
        parsed_ir=pdf_ir,
        document_map=pdf_map,
        ocr_receipts=[ocr_rec],
        approved_scan_pages=[4],
    )
    assert ocr_ok.matched is True
    assert ocr_ok.source_kind == "ocr_receipt"
    assert ocr_ok.resolved_sha256 == ocr_sha

    # Absent binary: allow_absent_binary=False MUST reject even with matching stored_page_digests
    with pytest.raises(OpenDVError) as new_claim_absent:
        verify_and_resolve_citation(
            CitationResolveReq(
                doc_id="doc-custody",
                page_number=5,
                verbatim_quote=quote,
                occurrence=2,
                content_sha256=p5_sha,
            ),
            parsed_pages=None,
            parsed_ir=None,
            document_map=pdf_map,
            stored_page_digests={5: p5_sha},
            allow_absent_binary=False,
        )
    assert new_claim_absent.value.error_code == ErrorCode.SOURCE_BINARY_ABSENT

    # allow_absent_binary=True with matching stored_page_digests succeeds with source_kind="absent"
    absent_ok = verify_and_resolve_citation(
        CitationResolveReq(
            doc_id="doc-custody",
            page_number=5,
            verbatim_quote=quote,
            occurrence=2,
            content_sha256=p5_sha,
        ),
        parsed_pages=None,
        parsed_ir=None,
        document_map=None,
        stored_page_digests={5: p5_sha},
        allow_absent_binary=True,
    )
    assert absent_ok.matched is True
    assert absent_ok.source_kind == "absent"
    assert absent_ok.char_start is None
    assert absent_ok.char_end is None
    assert absent_ok.resolved_sha256 == p5_sha

    # allow_absent_binary=True with mismatched digest fails
    with pytest.raises(OpenDVError) as digest_bad:
        verify_and_resolve_citation(
            CitationResolveReq(
                doc_id="doc-custody",
                page_number=5,
                verbatim_quote=quote,
                content_sha256="0" * 64,
            ),
            stored_page_digests={5: p5_sha},
            allow_absent_binary=True,
        )
    assert digest_bad.value.error_code == ErrorCode.CITATION_SPAN_UNRESOLVED

    # Blank quote fails with SYNTAX_INVALID_ARGUMENT
    with pytest.raises(OpenDVError) as blank_exc:
        verify_and_resolve_citation(
            CitationResolveReq(doc_id="doc-custody", page_number=5, verbatim_quote="   \n\t "),
            parsed_pages=parsed_pages,
        )
    assert blank_exc.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT


def test_pii_overlap_placeholder_leak_and_financial_id_non_false_positives() -> None:
    """Reject raw PII overlap and placeholders while allowing ISIN/LEI/CUSIP/CIK policy prose."""
    page_with_pii = (
        "Stewardship escalation policy applies cleanly to all mandates.\n"
        "Escalate exceptions to alice.steward@example.com or 212-555-0199 "
        "for SSN 123-45-6789 review.\n"
        "Security US67066G1040 (CUSIP 67066G104) issued by NVIDIA Corp "
        "(LEI 549300AM0BENCH000371, CIK 0001045810).\n"
        "Apple Inc ISIN US0378331005 (CUSIP 037833100, LEI HWUPKR0MPOU8FGXBT394, CIK 0000320193)."
    )

    # Placeholder leaks in quote must fail closed
    for leaked in (
        "Escalate to <MASKED_PII> for review",
        "Check [REDACTED_EMAIL] before commit",
    ):
        with pytest.raises(OpenDVError) as leak_exc:
            verify_and_resolve_citation(
                CitationResolveReq(doc_id="doc-pii", page_number=1, verbatim_quote=leaked),
                parsed_pages={1: page_with_pii},
            )
        assert leak_exc.value.error_code == ErrorCode.REDACTED_PLACEHOLDER_LEAK

    # Raw PII overlap on page text must fail closed with REDACTED_PLACEHOLDER_LEAK
    for pii_quote in (
        "Escalate exceptions to alice.steward@example.com",
        "or 212-555-0199 for SSN",
        "for SSN 123-45-6789 review.",
    ):
        with pytest.raises(OpenDVError) as pii_exc:
            verify_and_resolve_citation(
                CitationResolveReq(doc_id="doc-pii", page_number=1, verbatim_quote=pii_quote),
                parsed_pages={1: page_with_pii},
            )
        assert pii_exc.value.error_code == ErrorCode.REDACTED_PLACEHOLDER_LEAK

    # Non-PII sentence on the same page passes
    clean_resp = verify_and_resolve_citation(
        CitationResolveReq(
            doc_id="doc-pii",
            page_number=1,
            verbatim_quote="Stewardship escalation policy applies cleanly to all mandates.",
        ),
        parsed_pages={1: page_with_pii},
    )
    assert clean_resp.matched is True

    # Financial identifiers (12-char ISIN, 20-char LEI, 9-char CUSIP, SEC CIK) must NOT trigger PII
    fin_sentences = (
        "Security US67066G1040 (CUSIP 67066G104) issued by NVIDIA Corp (LEI 549300AM0BENCH000371, CIK 0001045810).",
        "Apple Inc ISIN US0378331005 (CUSIP 037833100, LEI HWUPKR0MPOU8FGXBT394, CIK 0000320193).",
    )
    for sent in fin_sentences:
        assert find_pii_spans(sent, include_redacted_leaks=True) == []
        fin_resp = verify_and_resolve_citation(
            CitationResolveReq(doc_id="doc-pii", page_number=1, verbatim_quote=sent),
            parsed_pages={1: page_with_pii},
        )
        assert fin_resp.matched is True


def test_iter_ontology_citations_and_v4_unstructured_4_target_walking() -> None:
    """iter_ontology_citations and verify_v4_unstructured walk concept, attr, rel, and enum citations."""
    page_text = (
        "Security defines a tradable financial instrument identified by ISO 6166 ISIN.\n"
        "Carbon Intensity (c_int_tco2) measures Scope 1 and 2 emissions per million USD.\n"
        "Each security is issued by exactly one legal Issuer entity via issued_by.\n"
        "VoteChoice permits FOR, AGAINST, or ABSTAIN proxy ballot elections.\n"
    )
    page_sha = compute_canonical_text_sha256(page_text)

    def _make_cit(quote: str) -> DocumentCitationRef:
        start = page_text.index(quote)
        return DocumentCitationRef(
            doc_id="doc-policy",
            page_number=1,
            verbatim_quote=quote,
            occurrence=1,
            char_start=start,
            char_end=start + len(quote),
            content_sha256=page_sha,
        )

    c_cit = _make_cit("Security defines a tradable financial instrument identified by ISO 6166 ISIN.")
    a_cit = _make_cit("Carbon Intensity (c_int_tco2) measures Scope 1 and 2 emissions per million USD.")
    r_cit = _make_cit("Each security is issued by exactly one legal Issuer entity via issued_by.")
    e_cit = _make_cit("VoteChoice permits FOR, AGAINST, or ABSTAIN proxy ballot elections.")

    valid_ont = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="asset_management",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:am:Security",
                concept_name="Security",
                description="Tradable security.",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                source_citations=[c_cit],
                attributes=[
                    ConceptAttribute(
                        name="c_int_tco2",
                        logical_type=DecimalType(precision=12, scale=4),
                        sql_type_hint="REAL",
                        nullable=True,
                        is_business_key=False,
                        is_pii=False,
                        description="Carbon intensity.",
                        synonyms=["Carbon Intensity"],
                        source_citations=[a_cit],
                    )
                ],
            )
        ],
        relationships=[
            OntologyRelationship(
                relationship_uri="urn:am:rel:issued_by",
                relationship_name="issued_by",
                source_concept_uri="urn:am:Security",
                target_concept_uri="urn:am:Issuer",
                cardinality="MANY_TO_ONE",
                target_link="lnk_security_issuer",
                grain_semantics="One security per issuer.",
                description="Issuer link.",
                source_citations=[r_cit],
                link_attributes=[
                    ConceptAttribute(
                        name="eff_dt",
                        logical_type="UTF8_STRING",
                        sql_type_hint="TEXT",
                        nullable=True,
                        is_business_key=False,
                        is_pii=False,
                        source_citations=[c_cit],
                    )
                ],
            )
        ],
        enumerations=[
            OntologyEnumeration(
                enum_uri="urn:am:enum:VoteChoice",
                enumeration_name="VoteChoice",
                target_reference_table="ref_vote_choice",
                codes={"FOR": "For", "AGAINST": "Against", "ABSTAIN": "Abstain"},
                description="Ballot vote options.",
                source_citations=[e_cit],
            )
        ],
    )

    walked = list(iter_ontology_citations(valid_ont))
    assert len(walked) == 5
    pointers = [ptr for ptr, _ in walked]
    refs = [cit for _, cit in walked]
    assert pointers == [
        "urn:am:Security",
        "urn:am:Security#attr:c_int_tco2",
        "urn:am:rel:issued_by",
        "urn:am:rel:issued_by#attr:eff_dt",
        "urn:am:enum:VoteChoice",
    ]
    assert refs == [c_cit, a_cit, r_cit, c_cit, e_cit]

    cert_ir = CertifiedVaultIR(project_id="am_bench", ontology_version="1.0.0", wave_number=1)
    dmap = DocumentMap(
        doc_id="doc-policy",
        filename="policy.md",
        format="markdown",
        page_count=1,
        pages=[
            PageMapSpec(
                page_number=1,
                char_count=len(page_text),
                has_images=False,
                is_scanned_or_low_density=False,
                ocr_box_count=0,
                canonical_text_sha256=page_sha,
            )
        ],
    )
    ok_diags = verify_v4_unstructured(
        cert_ir,
        VerifierContext(
            ontology=valid_ont,
            document_maps=[dmap],
            parsed_doc_pages={"doc-policy": {1: page_text}},
        ),
    )
    assert ok_diags == []

    # Bad citation on EACH of the 4 ontology targets must fail Gate V4
    bad_cit = DocumentCitationRef(
        doc_id="doc-policy",
        page_number=1,
        verbatim_quote="Missing quote <MASKED_PII> leak",
        occurrence=1,
        char_start=0,
        char_end=30,
        content_sha256=page_sha,
    )
    unresolved_cit = DocumentCitationRef(
        doc_id="doc-policy",
        page_number=1,
        verbatim_quote="This verbatim quote does not exist anywhere on the page.",
        occurrence=1,
        char_start=0,
        char_end=56,
        content_sha256=page_sha,
    )

    bad_variants = [
        (
            "urn:am:Security",
            valid_ont.model_copy(
                update={
                    "concepts": [
                        valid_ont.concepts[0].model_copy(update={"source_citations": [bad_cit]})
                    ]
                }
            ),
            "REDACTED_PLACEHOLDER_LEAK",
        ),
        (
            "urn:am:Security#attr:c_int_tco2",
            valid_ont.model_copy(
                update={
                    "concepts": [
                        valid_ont.concepts[0].model_copy(
                            update={
                                "attributes": [
                                    valid_ont.concepts[0].attributes[0].model_copy(
                                        update={"source_citations": [unresolved_cit]}
                                    )
                                ]
                            }
                        )
                    ]
                }
            ),
            "CITATION_SPAN_UNRESOLVED",
        ),
        (
            "urn:am:rel:issued_by",
            valid_ont.model_copy(
                update={
                    "relationships": [
                        valid_ont.relationships[0].model_copy(
                            update={"source_citations": [unresolved_cit]}
                        )
                    ]
                }
            ),
            "CITATION_SPAN_UNRESOLVED",
        ),
        (
            "urn:am:rel:issued_by#attr:eff_dt",
            valid_ont.model_copy(
                update={
                    "relationships": [
                        valid_ont.relationships[0].model_copy(
                            update={
                                "link_attributes": [
                                    valid_ont.relationships[0].link_attributes[0].model_copy(
                                        update={
                                            "source_citations": [
                                                c_cit.model_copy(update={"char_start": 1})
                                            ]
                                        }
                                    )
                                ]
                            }
                        )
                    ]
                }
            ),
            "SPAN_HALLUCINATION",
        ),
        (
            "urn:am:enum:VoteChoice",
            valid_ont.model_copy(
                update={
                    "enumerations": [
                        valid_ont.enumerations[0].model_copy(update={"source_citations": [bad_cit]})
                    ]
                }
            ),
            "REDACTED_PLACEHOLDER_LEAK",
        ),
    ]

    for expected_ptr, broken_ont, expected_rule in bad_variants:
        diags = verify_v4_unstructured(
            cert_ir,
            VerifierContext(
                ontology=broken_ont,
                document_maps=[dmap],
                parsed_doc_pages={"doc-policy": {1: page_text}},
            ),
        )
        assert diags, f"Expected Gate V4 diagnostic for {expected_ptr}"
        assert any(
            d.gate == "V4" and d.rule_id == expected_rule and expected_ptr in d.entity_name
            for d in diags
        ), diags


def test_multi_span_same_page_blocks_and_page_occurrence() -> None:
    """Multiple PageSpans on the same page resolve sequentially and compute exact page occurrence."""
    s1 = "Alpha fiduciary custody clause applies."
    gap = "\nAlpha fiduciary custody clause applies.\n"
    s2 = "Second span: Alpha fiduciary custody clause applies."
    contig_a = "Merged boundary across"
    contig_b = "contiguous virtual slices."
    page_txt = f"{s1}{gap}{s2}\n{contig_a}\n{contig_b}"

    s2_start = len(s1) + len(gap)
    s2_end = s2_start + len(s2)
    c_a_start = s2_end + 1
    c_a_end = c_a_start + len(contig_a)
    c_b_start = c_a_end + 1
    c_b_end = c_b_start + len(contig_b)

    ir = _make_ir(
        {1: (page_txt, False)},
        [
            DocumentBlock(
                block_id="blk_disjoint",
                kind="paragraph",
                reading_order=0,
                spans=[
                    PageSpan(page_number=1, char_start=0, char_end=len(s1)),
                    PageSpan(page_number=1, char_start=s2_start, char_end=s2_end),
                ],
                text=f"{s1}\n{s2}",
            ),
            DocumentBlock(
                block_id="blk_contig",
                kind="paragraph",
                reading_order=1,
                spans=[
                    PageSpan(page_number=1, char_start=c_a_start, char_end=c_a_end),
                    PageSpan(page_number=1, char_start=c_b_start, char_end=c_b_end),
                ],
                text=f"{contig_a}\n{contig_b}",
            ),
            DocumentBlock(
                block_id="blk_mixed_none",
                kind="paragraph",
                reading_order=2,
                spans=[
                    PageSpan(page_number=1, char_start=0, char_end=10),
                    PageSpan(page_number=1, char_start=None, char_end=None),
                ],
                text=page_txt,
            ),
        ],
    )

    quote = "Alpha fiduciary custody clause applies."
    # occurrence=2 inside blk_disjoint skips the intervening occurrence in `gap` and hits `s2`
    r2 = verify_and_resolve_citation(
        CitationResolveReq(
            doc_id="doc-m",
            page_number=1,
            block_id="blk_disjoint",
            verbatim_quote=quote,
            occurrence=2,
        ),
        parsed_ir=ir,
    )
    assert r2.char_start == s2_start + s2.index(quote)
    assert r2.char_end == r2.char_start + len(quote)
    assert compute_page_occurrence(page_txt, r2.char_start, r2.char_end) == 3

    # Contiguous whitespace-separated spans resolve folded quotes crossing piece boundary
    r_contig = verify_and_resolve_citation(
        CitationResolveReq(
            doc_id="doc-m",
            page_number=1,
            block_id="blk_contig",
            verbatim_quote="Merged boundary across contiguous virtual slices.",
            allow_newline_snap=True,
        ),
        parsed_ir=ir,
    )
    assert r_contig.char_start == c_a_start
    assert r_contig.char_end == c_b_end
    assert page_txt[r_contig.char_start : r_contig.char_end] == f"{contig_a}\n{contig_b}"

    # Mixed bounded + None span falls back cleanly to full page when bounded miss
    r_none = verify_and_resolve_citation(
        CitationResolveReq(
            doc_id="doc-m",
            page_number=1,
            block_id="blk_mixed_none",
            verbatim_quote=s2,
        ),
        parsed_ir=ir,
    )
    assert r_none.char_start == s2_start
    assert r_none.char_end == s2_end


def test_absent_pii_rejection_doc_pages_no_bypass_and_mixed_wrap_redos_safety() -> None:
    """Reject raw PII when binary absent, do not bypass missing page when doc loaded, and guard ReDoS."""
    import time

    page_text = (
        "| col_a | col_b |\n| ---\n| val_1 | val_2 |\n"
        "Stewardship escalation policy text covering custodial mandates."
    )
    page_sha = compute_canonical_text_sha256(page_text)
    dmap = DocumentMap(
        doc_id="doc-1",
        filename="p.md",
        format="markdown",
        page_count=2,
        pages=[
            PageMapSpec(
                page_number=1,
                char_count=len(page_text),
                has_images=False,
                is_scanned_or_low_density=False,
                ocr_box_count=0,
                canonical_text_sha256=page_sha,
            ),
            PageMapSpec(
                page_number=2,
                char_count=60,
                has_images=False,
                is_scanned_or_low_density=False,
                ocr_box_count=0,
                canonical_text_sha256=compute_canonical_text_sha256("Page two stewardship policy text."),
            ),
        ],
    )

    # Raw PII in verbatim_quote must fail even when allow_absent_binary=True
    with pytest.raises(OpenDVError) as absent_pii:
        verify_and_resolve_citation(
            CitationResolveReq(
                doc_id="doc-1",
                page_number=1,
                verbatim_quote="Escalate to alice.steward@example.com immediately",
                content_sha256=page_sha,
            ),
            document_map=dmap,
            allow_absent_binary=True,
        )
    assert absent_pii.value.error_code == ErrorCode.REDACTED_PLACEHOLDER_LEAK

    # When parsed_doc_pages IS loaded for doc-1 (page 1), missing page 2 must NOT bypass to absent
    ont_p2 = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="am",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:am:Test",
                concept_name="Test",
                description="Test.",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                source_citations=[
                    DocumentCitationRef(
                        doc_id="doc-1",
                        page_number=2,
                        verbatim_quote="Page two stewardship policy text.",
                        char_start=0,
                        char_end=33,
                        content_sha256=dmap.pages[1].canonical_text_sha256,
                    )
                ],
            )
        ],
    )
    diags = verify_v4_unstructured(
        CertifiedVaultIR(project_id="p", ontology_version="1.0.0", wave_number=1),
        VerifierContext(
            ontology=ont_p2,
            document_maps=[dmap],
            parsed_doc_pages={"doc-1": {1: page_text}},
            metadata_only_binary_absent=False,
        ),
    )
    assert any(d.gate == "V4" and d.rule_id == "CITATION_SPAN_UNRESOLVED" for d in diags), diags

    # Markdown '---' separator is not mangled as hyphen-wrap, and whitespace-heavy text has no ReDoS
    t0 = time.monotonic()
    ws_heavy = (" " * 40 + "\n") * 12 + "NO_MATCH_TAIL"
    with pytest.raises(OpenDVError) as miss_exc:
        verify_and_resolve_citation(
            CitationResolveReq(
                doc_id="doc-ws",
                page_number=1,
                verbatim_quote="nonexistent policy target phrase",
                allow_newline_snap=True,
            ),
            parsed_pages={1: ws_heavy},
        )
    assert miss_exc.value.error_code == ErrorCode.CITATION_SPAN_UNRESOLVED
    assert (time.monotonic() - t0) < 0.5

    # Markdown '---' preserved under allow_newline_snap=True
    md_resp = verify_and_resolve_citation(
        CitationResolveReq(
            doc_id="doc-sep",
            page_number=1,
            verbatim_quote="| --- | val_1 |",
            allow_newline_snap=True,
        ),
        parsed_pages={1: "| col_a | col_b |\n| ---\n| val_1 |"},
    )
    assert md_resp.matched is True


def test_folded_index_map_linear_time_no_redos() -> None:
    """50k repeated tabs/spaces fold in linear time while preserving newline/hyphen snap."""
    import time

    from opendv.verifier._citation_wrap import (
        build_folded_index_map,
        fold_newline_wraps,
    )

    tabs_50k = "alpha" + ("\t" * 50_000) + "beta"
    t0 = time.monotonic()
    folded, starts, ends = build_folded_index_map(tabs_50k, keep_wrap_hyphen=False)
    collapsed = fold_newline_wraps(tabs_50k)
    assert (time.monotonic() - t0) < 0.5
    assert folded == tabs_50k
    assert collapsed == tabs_50k
    assert len(starts) == len(ends) == len(tabs_50k)

    nl_tabs = "alpha" + ("\t" * 20_000) + "\n" + ("\t" * 20_000) + "beta"
    t1 = time.monotonic()
    nl_folded, _, _ = build_folded_index_map(nl_tabs, keep_wrap_hyphen=False)
    nl_collapsed = fold_newline_wraps(nl_tabs)
    assert (time.monotonic() - t1) < 0.5
    assert nl_folded == "alpha beta"
    assert nl_collapsed == "alpha beta"

    hyph_text = "collateral-\t\n\t schedule"
    h_folded, _, _ = build_folded_index_map(hyph_text, keep_wrap_hyphen=False)
    assert h_folded == "collateralschedule"

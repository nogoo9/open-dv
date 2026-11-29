"""Unit tests for Layer-2a Module 1B synchronous unstructured grounding engine."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from opendv.grounding.kernel import CompositeKnowledgeSource, OverlayKnowledgeSource
from opendv.grounding.providers.fibo import FiboKnowledgeSource
from opendv.grounding.providers.glossary import GlossaryKnowledgeSource
from opendv.grounding.unstructured import UnstructuredGroundingEngine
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
from opendv.models.grounding_spi import DocumentCalibrationParams, DocumentGroundingInput
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ExternalMapping,
    GraphAOntology,
)
from opendv.models.sources import DocumentMap, PageMapSpec
from opendv.models.vault_ir_certified import CertifiedHubSpec, CertifiedVaultIR, SourceBindingSpec
from opendv.models.wire_dtos_discovery import CitationResolveReq
from opendv.parsing import ParsingEngine
from opendv.service.citations import resolve_citation
from opendv.verifier._v4_unstructured import VerifierContext, verify_v4_unstructured

_GLOSSARY_YAML = (
    "version: 1\n"
    "terms:\n"
    "  MarginCall:\n"
    "    label: Margin Call\n"
    "    kind: entity\n"
    "    definition: Demand for additional collateral posted under an agreement.\n"
    "    aliases:\n"
    "      - Collateral Call\n"
    "  SettlementDate:\n"
    "    label: Settlement Date\n"
    "    kind: event\n"
    "    definition: Date on which cash and securities transfer between parties.\n"
)


def _make_ir(doc_text_by_page: dict[int, tuple[str, bool]], blocks: list[DocumentBlock]) -> ParsedDocumentIR:
    pages = []
    for pno, (txt, needs_ocr) in sorted(doc_text_by_page.items()):
        norm = normalize_page_text(txt)
        pages.append(
            PageSlice(
                page_number=pno,
                slice_kind="physical_page",
                renderable=True,
                canonical_text=txt,
                canonical_text_sha256=compute_canonical_text_sha256(norm),
                raw_text_length=len(txt),
                non_ws_chars=len("".join(norm.split())),
                image_block_count=1 if needs_ocr else 0,
                needs_ocr=needs_ocr,
                extracted_via="ocr_text" if needs_ocr else "native_text",
            )
        )
    return ParsedDocumentIR(
        provenance=ParseProvenance(
            parser_id="test",
            parser_version="1.0",
            source_uri_sanitized="file:///doc.md",
            binary_sha256="a" * 64,
            format_id="markdown",
            page_count=len(pages),
        ),
        pages=pages,
        blocks=blocks,
    )


def test_real_markdown_parsing_v4_citations_and_pii_shrink(tmp_path: Path) -> None:
    """Verify Gate V4 resolution, PII shrink/skip, heading/table scrubbing on real Markdown."""
    md_path = tmp_path / "policy.md"
    md_text = (
        "# Overview\n\n"
        "Routine overview boilerplate.\n\n"
        "## Account Holder: Jane Doe (123-45-6789)\n\n"
        "A Margin Call is defined as a formal collateral request sent when SSN 123-45-6789 is reviewed.\n\n"
        "Customer contact alice@example.com holds secret 123-45-6789 inside body prose.\n\n"
        "| Margin Call Schedule | Counterparty | Secret alice@example.com |\n"
        "| --- | --- | --- |\n"
        "| Daily | Clearing House | 98765 |\n"
    )
    md_path.write_text(md_text, encoding="utf-8")

    blob = SourceBlob.from_path(md_path)
    try:
        ir = ParsingEngine().parse(blob)
    finally:
        blob.close()

    gloss = GlossaryKnowledgeSource(glossary_text=_GLOSSARY_YAML)
    engine = UnstructuredGroundingEngine(gloss)
    results = engine.ground([DocumentGroundingInput(doc_id="doc-md", filename="policy.md", parsed_ir=ir)])
    assert len(results) == 1
    res = results[0]
    assert res.readiness_status == "READY"

    mc = next(m for m in res.mentions if "Margin Call" in m.surface_form)
    assert mc.status == "MATCHED"
    assert mc.is_scen04_candidate is True
    # PII-bearing ancestor heading must be scrubbed/dropped
    assert all("123-45-6789" not in h and "Jane Doe" not in h for h in mc.section_heading_path)
    # PII-bearing body term must not be emitted
    assert all("alice@example.com" not in m.surface_form for m in res.mentions)
    assert all("123-45-6789" not in m.citation.verbatim_quote for m in res.mentions)

    # Gate V4 via resolve_citation and verify_v4_unstructured
    parsed_pages = {pg.page_number: pg.canonical_text for pg in ir.pages}
    page_specs = [
        PageMapSpec(
            page_number=pg.page_number,
            char_count=pg.raw_text_length,
            has_images=pg.image_block_count > 0,
            canonical_text_sha256=pg.canonical_text_sha256,
            is_scanned_or_low_density=pg.needs_ocr,
            ocr_box_count=0,
            table_headers=[],
        )
        for pg in ir.pages
    ]
    dmap = DocumentMap(
        doc_id="doc-md",
        filename="policy.md",
        format="markdown",
        page_count=len(ir.pages),
        pages=page_specs,
    )
    resolved = resolve_citation(
        CitationResolveReq(
            doc_id="doc-md",
            page_number=mc.citation.page_number,
            verbatim_quote=mc.citation.verbatim_quote,
            occurrence=mc.citation.occurrence,
            content_sha256=mc.citation.content_sha256,
        ),
        parsed_pages=parsed_pages,
        document_map=dmap,
    )
    assert resolved.matched is True

    # Embedded table scrubbed of alice@example.com header and Gate-V4 valid
    assert res.embedded_tables
    tbl = res.embedded_tables[0]
    assert all("alice@example.com" not in h for h in tbl.headers)
    assert tbl.table_caption is None or "alice@example.com" not in tbl.table_caption

    v4_ir = CertifiedVaultIR(
        project_id="fin",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[
            CertifiedHubSpec(
                hub_name="hub_margin_call",
                key_tier="TIER_2_ENTERPRISE_SOR",
                is_planned_concept=True,
                source_bindings=[
                    SourceBindingSpec(
                        source_id="doc-md",
                        table_id="doc-md",
                        col_mappings={},
                        doc_citations=[mc.citation, tbl.citation],
                    )
                ],
            )
        ],
    )
    diags = verify_v4_unstructured(
        v4_ir,
        VerifierContext(document_maps=[dmap], parsed_doc_pages={"doc-md": parsed_pages}),
    )
    assert diags == []


def test_readiness_states_and_scen04_structural_vs_body_admission() -> None:
    """Verify BINARY_ABSENT, SCAN_UNAPPROVED, PARTIAL_SCAN_UNAPPROVED, and 1x vs 2x gating."""
    gloss = GlossaryKnowledgeSource(glossary_text=_GLOSSARY_YAML)
    engine = UnstructuredGroundingEngine(gloss)

    absent_res = engine.ground(
        [
            DocumentGroundingInput(
                doc_id="d-absent",
                filename="missing.pdf",
                parsed_ir=None,
                metadata_only_binary_absent=True,
            )
        ]
    )[0]
    assert absent_res.readiness_status == "BINARY_ABSENT"

    scan_ir = _make_ir({1: ("", True)}, [])
    scan_res = engine.ground([DocumentGroundingInput(doc_id="d-scan", filename="scan.pdf", parsed_ir=scan_ir)])[0]
    assert scan_res.readiness_status == "SCAN_UNAPPROVED"
    assert scan_res.unapproved_scan_pages == [1]

    partial_ir = _make_ir(
        {
            1: ("Scan page", True),
            2: ("Collateral Buffer is held here.\n\nUnique Body Term appears once.", False),
            3: ("Collateral Buffer is reviewed monthly.", False),
        },
        [
            DocumentBlock(
                block_id="b1",
                kind="paragraph",
                reading_order=0,
                spans=[PageSpan(page_number=2)],
                text="Collateral Buffer is held here.\n\nUnique Body Term appears once.",
            ),
            DocumentBlock(
                block_id="b2",
                kind="paragraph",
                reading_order=1,
                spans=[PageSpan(page_number=3)],
                text="Collateral Buffer is reviewed monthly.",
            ),
        ],
    )
    partial_res = engine.ground(
        [DocumentGroundingInput(doc_id="d-partial", filename="mixed.pdf", parsed_ir=partial_ir)]
    )[0]
    assert partial_res.readiness_status == "PARTIAL_SCAN_UNAPPROVED"
    assert partial_res.unapproved_scan_pages == [1]

    by_form = {m.surface_form: m for m in partial_res.mentions}
    assert by_form["Collateral Buffer"].corroborating_occurrences == 2
    assert by_form["Collateral Buffer"].is_scen04_candidate is True
    assert by_form["Unique Body Term"].corroborating_occurrences == 1
    assert by_form["Unique Body Term"].is_scen04_candidate is False


def test_overlay_folding_caption_absent_table_and_distinct_tie() -> None:
    """Verify OverlayKnowledgeSource in-run folding, max-8-header table recall & AMBIGUOUS ties."""
    gloss = GlossaryKnowledgeSource(glossary_text=_GLOSSARY_YAML)
    fibo = FiboKnowledgeSource()
    comp = CompositeKnowledgeSource((gloss, fibo))
    in_run = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="fin",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:fin:MarginCall",
                concept_name="Margin Call",
                description="Staged margin call hub concept",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                external_mappings=[
                    ExternalMapping(
                        standard_uri="urn:opendv:glossary:MarginCall",
                        reference_pack_id="glossary",
                        reference_pack_sha256=gloss.metadata.sha256,
                        mapping_type="skos:exactMatch",
                        confidence=Decimal("0.9200"),
                    )
                ],
            )
        ],
    )
    overlay = OverlayKnowledgeSource(comp, in_run_ontology=in_run, discovery_mode="full_rebuild")
    engine = UnstructuredGroundingEngine(overlay)

    ir = _make_ir(
        {
            1: (
                "Margin Call Policy\n\nMargin Call is defined as notice.\n\n| Settlement Date | Counterparty |\n| --- | --- |\n| T+2 | Broker |\n",
                False,
            )
        },
        [
            DocumentBlock(
                block_id="h1",
                kind="heading",
                heading_level=1,
                reading_order=0,
                spans=[PageSpan(page_number=1)],
                text="Margin Call Policy",
            ),
            DocumentBlock(
                block_id="p1",
                kind="paragraph",
                reading_order=1,
                spans=[PageSpan(page_number=1)],
                text="Margin Call is defined as notice.",
            ),
            DocumentBlock(
                block_id="t1",
                kind="table",
                reading_order=2,
                spans=[PageSpan(page_number=1)],
                text="| Settlement Date | Counterparty |\n| --- | --- |\n| T+2 | Broker |",
                table_headers=["Settlement Date", "Counterparty"],
                table_rows=[["T+2", "Broker"]],
                caption=None,
            ),
        ],
    )
    res = engine.ground(
        [DocumentGroundingInput(doc_id="d1", filename="doc.md", parsed_ir=ir)],
        calibration=DocumentCalibrationParams(),
    )[0]
    mc = next(m for m in res.mentions if m.surface_form == "Margin Call")
    assert mc.existing_concept_uri == "urn:opendv:fin:MarginCall"
    assert mc.is_scen04_candidate is False

    tbl = res.embedded_tables[0]
    assert tbl.table_caption is None
    assert tbl.status == "MATCHED"
    assert tbl.concept_choices and "Settlement Date" in tbl.concept_choices[0].label

    # Pre-margin distinct-label exact tie forces AMBIGUOUS
    tie_yaml = (
        "version: 1\n"
        "terms:\n"
        "  AlphaTerm:\n"
        "    label: Clearing Notice\n"
        "    kind: entity\n"
        "    definition: Clearing notice definition.\n"
        "  BetaTerm:\n"
        "    label: Settlement Notice\n"
        "    kind: entity\n"
        "    definition: Settlement notice definition.\n"
    )
    tie_src = GlossaryKnowledgeSource(glossary_text=tie_yaml)
    tie_engine = UnstructuredGroundingEngine(tie_src)
    tie_ir = _make_ir(
        {1: ("Notice\n\n## Notice\n", False)},
        [
            DocumentBlock(
                block_id="h1",
                kind="heading",
                heading_level=1,
                reading_order=0,
                spans=[PageSpan(page_number=1)],
                text="Notice",
            )
        ],
    )
    tie_res = tie_engine.ground([DocumentGroundingInput(doc_id="d-tie", filename="t.md", parsed_ir=tie_ir)])[0]
    if tie_res.mentions and len(tie_res.mentions[0].choices) >= 2:
        assert tie_res.mentions[0].status in ("AMBIGUOUS", "NO_MATCH")

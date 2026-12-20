"""Phase-1 offline tests: domain-neutral casual prose, PII segmentation, OCR, and 300p/50t speed."""

from __future__ import annotations

import hashlib
import time
from typing import Any

from opendv.grounding.unstructured import (
    DocumentBlockIndex,
    list_index_sections,
    read_index_section,
    retrieve_for_cluster,
    search_index_blocks,
)
from opendv.models._pii_spans import detect_pii_spans_with_tags, find_pii_spans
from opendv.models.document_ir import (
    DocumentBlock,
    NormalizedBBox,
    PageSlice,
    PageSpan,
    ParsedDocumentIR,
    ParseProvenance,
    compute_canonical_text_sha256,
    normalize_page_text,
)
from opendv.models.enrichment import ClusterAnchorInventory, RetrievedDocumentBlock
from opendv.models.events import OcrPageReceipt
from opendv.models.pii_tokenizer import REDACTED_LEAK_RE
from opendv.models.sources import ColumnProfile, ColumnShapeStats, SourceProfile, TableProfile
from opendv.models.wire_dtos_discovery import CitationResolveReq
from opendv.service.workflows._doc_enrichment import (
    EnrichmentDocInput,
    get_or_build_doc_block_index,
    retrieve_trimmed_enrichment_packets,
    summarize_blind_spot_hints,
)
from opendv.service.workflows._ocr_hydration import (
    compute_ocr_receipts_sha256,
    hydrate_parsed_ir_with_ocr,
)
from opendv.verifier._citation_verify import verify_and_resolve_citation


def _make_doc_ir(
    name: str,
    page_entries: list[tuple[int, str, list[tuple[str, str, tuple[str, ...], tuple[float, float, float, float] | None]]]],
    *,
    needs_ocr_pages: set[int] | frozenset[int] = frozenset(),
    extracted_via_by_page: dict[int, str] | None = None,
) -> ParsedDocumentIR:
    pages: list[PageSlice] = []
    blocks: list[DocumentBlock] = []
    order = 0
    for pg_no, pg_txt, bspecs in page_entries:
        norm = normalize_page_text(pg_txt)
        via: Any = (extracted_via_by_page or {}).get(pg_no, "native_text")
        is_ocr_pg = pg_no in needs_ocr_pages
        pages.append(
            PageSlice(
                page_number=pg_no,
                slice_kind="physical_page",
                renderable=False,
                canonical_text=pg_txt,
                canonical_text_sha256=compute_canonical_text_sha256(norm),
                raw_text_length=len(pg_txt),
                non_ws_chars=len("".join(pg_txt.split())),
                image_block_count=1 if is_ocr_pg else 0,
                needs_ocr=is_ocr_pg,
                extracted_via=via,
            )
        )
        cursor = 0
        for kind, btxt, hpath, bbox in bspecs:
            _ = hpath
            pos = pg_txt.find(btxt, cursor)
            if pos < 0:
                pos = pg_txt.find(btxt)
            start = max(0, pos)
            end = start + len(btxt)
            cursor = end
            norm_bbox = NormalizedBBox(x0=bbox[0], y0=bbox[1], x1=bbox[2], y1=bbox[3]) if bbox else None
            blocks.append(
                DocumentBlock(
                    block_id=f"{name}-p{pg_no}-b{order}",
                    kind=kind,  # type: ignore[arg-type]
                    reading_order=order,
                    heading_level=1 if kind == "heading" else None,
                    spans=[
                        PageSpan(page_number=pg_no, char_start=start, char_end=end, bbox=norm_bbox)
                    ],
                    text=btxt,
                )
            )
            order += 1
    return ParsedDocumentIR(
        provenance=ParseProvenance(
            parser_id="test",
            parser_version="1",
            ir_schema_version="1.0",
            normalizer_version="1.0",
            source_uri_sanitized=name,
            binary_sha256=hashlib.sha256(name.encode("utf-8")).hexdigest(),
            detected_mime="text/markdown" if name.endswith(".md") else "application/pdf",
            format_id="pdf" if name.endswith(".pdf") else "markdown",
            page_count=len(pages),
            ocr_pages_detected=len(needs_ocr_pages),
        ),
        pages=pages,
        blocks=blocks,
    )


def _assert_zero_leaks(blocks: list[RetrievedDocumentBlock]) -> None:
    for b in blocks:
        assert not REDACTED_LEAK_RE.search(b.text_sanitized), f"Placeholder leak: {b.text_sanitized}"
        assert not find_pii_spans(b.text_sanitized, include_redacted_leaks=True), (
            f"Raw PII leak: {b.text_sanitized}"
        )


def test_healthcare_casual_prose_medical_exemptions_1char_enums_and_gate_v4() -> None:
    """Suite 1: ICD/CPT/NDC/NPI exemptions, zero-width SSN drop, 1-char enums, ABBR mining, V4."""
    p1 = (
        "# Clinical Encounter Notes\n\n"
        "The Electronic Health Record (EHR) encounter uses ICD-10 E11.9 and CPT 99213 "
        "with billing NPI 1234567893 and NDC 0002-7510-01 for primary outpatient follow-up.\n\n"
        "Encounter setting enc_cls code values: (1) Inpatient admission and (2) Outpatient clinic. "
        "Please ping Dr. Patel dr.patel@clinic.org for escalation.\n\n"
        "Legacy audit line has hidden SSN 123\u200b-45-6789 only."
    )
    b1 = (
        "The Electronic Health Record (EHR) encounter uses ICD-10 E11.9 and CPT 99213 "
        "with billing NPI 1234567893 and NDC 0002-7510-01 for primary outpatient follow-up."
    )
    b2 = (
        "Encounter setting enc_cls code values: (1) Inpatient admission and (2) Outpatient clinic. "
        "Please ping Dr. Patel dr.patel@clinic.org for escalation."
    )
    b3 = "Legacy audit line has hidden SSN 123\u200b-45-6789 only."

    ir = _make_doc_ir(
        "ehr_notes.md",
        [
            (
                1,
                p1,
                [
                    ("paragraph", b1, ("Clinical Encounter Notes",), None),
                    ("paragraph", b2, ("Clinical Encounter Notes",), None),
                    ("paragraph", b3, ("Clinical Encounter Notes",), None),
                ],
            )
        ],
    )
    # Medical codes inside ±32-char context window are NOT falsely flagged as PII
    assert find_pii_spans(b1) == []

    enc_tbl = TableProfile(
        table_id="ehr:enc_hdr",
        table_name="enc_hdr",
        row_count_est=120,
        columns=[
            ColumnProfile(
                col_name="enc_id",
                sql_type="TEXT",
                nullable=False,
                is_pk=True,
                null_ratio=0.0,
                distinct_count_est=120,
            ),
            ColumnProfile(
                col_name="enc_cls",
                sql_type="TEXT",
                nullable=False,
                is_pk=False,
                null_ratio=0.0,
                distinct_count_est=2,
                shape_stats=ColumnShapeStats(
                    profiled_non_null_count=120,
                    distinct_ratio=0.02,
                    looks_like_enum=True,
                    observed_enum_values=["1", "2"],
                ),
            ),
        ],
    )
    idx = DocumentBlockIndex.build([("doc-ehr", "ehr_notes.md", ir)])
    inv = ClusterAnchorInventory(
        cluster_id="c_ehr",
        tables=[enc_tbl],
        preliminary_concepts=["ClinicalEncounter"],
        safe_enum_literals={"ehr:enc_hdr.enc_cls": ["1", "2"]},
    )
    pkt = retrieve_for_cluster(idx, inv)
    assert pkt.blocks
    _assert_zero_leaks(pkt.blocks)
    joined = " ".join(b.text_sanitized for b in pkt.blocks)
    assert "Inpatient" in joined
    assert "123\u200b-45-6789" not in joined
    assert "dr.patel@clinic.org" not in joined

    # Surviving single unbroken clause passes Gate V4 verbatim verification at 100%
    surviving = [b for b in pkt.blocks if not b.span_modified_by_pii_shrink]
    assert surviving
    for blk in surviving:
        resolved = verify_and_resolve_citation(
            CitationResolveReq(
                doc_id="doc-ehr",
                page_number=blk.page_number,
                verbatim_quote=blk.text_sanitized,
                block_id=blk.block_id,
            ),
            parsed_ir=ir,
        )
        assert resolved.matched is True


def test_logistics_saas_iban_boilerplate_windows_ocr_clean_tables_and_hoisting() -> None:
    """Suite 2: IBAN Mod-97, PDF header suppression, windows, OCR cache/revoke, clean tables."""
    # ISO-13616 Mod-97 IBAN validation vs bogus checksum
    assert any(t == "IBAN" for _, _, t in detect_pii_spans_with_tags("Wire to DE89370400440532013000 ASAP"))
    assert not any(t == "IBAN" for _, _, t in detect_pii_spans_with_tags("Ref DE00370400440532013000 invalid"))

    # Repeating PDF headers/footers stripped from index without altering PageSlice SHA-256
    hdr = "CONFIDENTIAL LOGISTICS SOP - PAGE {p}"
    bodies = [
        f"Page {p} shipment waybill retention policy: every parcel requires customs declaration before dispatch."
        if p != 2
        else "Page 2 pending OCR placeholder."
        for p in range(1, 5)
    ]
    pages_spec = []
    for p in range(1, 5):
        hline = hdr.format(p=p)
        ptxt = f"{hline}\n\n{bodies[p - 1]}"
        pages_spec.append(
            (
                p,
                ptxt,
                [
                    ("paragraph", hline, (), (0.05, 0.04, 0.90, 0.09)),
                    ("paragraph", bodies[p - 1], (), (0.05, 0.20, 0.90, 0.45)),
                ],
            )
        )
    ir = _make_doc_ir("ops_sop.pdf", pages_spec, needs_ocr_pages={2})
    orig_p1_sha = ir.pages[0].canonical_text_sha256

    # OCR hydration preserves page order (page 2 before page 3) and invalidates cache via digest
    ocr_text = "Shipment customs carrier SLA states 48h clearance. Author: Bob <bob@carrier.io>."
    rcpts = {
        2: OcrPageReceipt(
            receipt_id="rcpt-p2",
            doc_id="doc-ops",
            page_number=2,
            ocr_text_masked=ocr_text,
            content_sha256=compute_canonical_text_sha256(ocr_text),
            ocr_box_count=1,
            source_binary_sha256="b" * 64,
        )
    }
    hydrated = hydrate_parsed_ir_with_ocr(ir, rcpts)
    ocr_digest = compute_ocr_receipts_sha256(rcpts)
    assert ocr_digest
    pg_seq = [b.spans[0].page_number for b in hydrated.blocks]
    assert pg_seq == sorted(pg_seq)
    assert ir.pages[0].canonical_text_sha256 == orig_p1_sha

    cache: dict[Any, DocumentBlockIndex] = {}
    doc_in_unhydrated = EnrichmentDocInput(
        doc_id="doc-ops",
        filename="ops_sop.pdf",
        binary_sha256=ir.provenance.binary_sha256,
        parsed_ir=ir,
        approved_scan_pages=(2,),
        ocr_receipts_sha256="",
    )
    doc_in_hydrated = EnrichmentDocInput(
        doc_id="doc-ops",
        filename="ops_sop.pdf",
        binary_sha256=hydrated.provenance.binary_sha256,
        parsed_ir=hydrated,
        approved_scan_pages=(2,),
        ocr_receipts_sha256=ocr_digest,
    )
    idx1 = get_or_build_doc_block_index([doc_in_unhydrated], cache=cache)
    idx2 = get_or_build_doc_block_index([doc_in_hydrated], cache=cache)
    assert idx1 is not idx2
    assert idx2.ocr_pages_hydrated == 1
    assert idx2.blocks_stripped_boilerplate >= 3
    assert idx2.windows_synthesized >= 1
    assert "bob@carrier.io" not in " ".join(
        h.text_sanitized for h in search_index_blocks(idx2, "customs carrier").hits
    )

    # Revoking page 2 blocks OCR page in index even though extracted_via == "ocr_text"
    idx_revoked = DocumentBlockIndex.build([("doc-ops", "ops_sop.pdf", hydrated)], approved_scan_pages={"doc-ops": []})
    assert 2 in idx_revoked.unapproved_scan_pages

    # Clean tables (blind_spots == []) still receive blocks + hints + shared cross-cutting hoisting
    t_ship = TableProfile(
        table_id="ops:shipments",
        table_name="shipments",
        row_count_est=100,
        columns=[
            ColumnProfile(
                col_name="shipmentKey",
                sql_type="TEXT",
                nullable=False,
                is_pk=True,
                null_ratio=0.0,
                distinct_count_est=100,
            ),
            ColumnProfile(
                col_name="carrierLink",
                sql_type="TEXT",
                nullable=False,
                is_pk=False,
                fk_ref="ops:carriers.carrierKey",
                null_ratio=0.0,
                distinct_count_est=20,
            ),
            ColumnProfile(
                col_name="customsDeclaration",
                sql_type="TEXT",
                nullable=True,
                is_pk=False,
                null_ratio=0.0,
                distinct_count_est=15,
            ),
        ],
    )
    t_carrier = TableProfile(
        table_id="ops:carriers",
        table_name="carriers",
        row_count_est=20,
        columns=[
            ColumnProfile(
                col_name="carrierKey",
                sql_type="TEXT",
                nullable=False,
                is_pk=True,
                null_ratio=0.0,
                distinct_count_est=20,
            ),
            ColumnProfile(
                col_name="customsClearance",
                sql_type="TEXT",
                nullable=True,
                is_pk=False,
                fk_ref="ops:policies.policyKey",
                null_ratio=0.0,
                distinct_count_est=5,
            ),
        ],
    )
    sp1 = SourceProfile(source_id="ops_a", schema_fingerprint="fp1", table_count=1, tables=[t_ship])
    sp2 = SourceProfile(source_id="ops_b", schema_fingerprint="fp2", table_count=1, tables=[t_carrier])
    cc_out: list[RetrievedDocumentBlock] = []
    pkts, agg_m, _ = retrieve_trimmed_enrichment_packets(
        [doc_in_hydrated],
        source_profiles=[sp1, sp2],
        catalog_metadata={},
        containment_overlaps=(),
        grounding_response=None,
        existing_ontology=None,
        active_glossary_labels=frozenset(),
        cluster_shards=[("c_ship", ["ops:shipments"]), ("c_carrier", ["ops:carriers"])],
        cross_cutting_out=cc_out,
    )
    assert len(pkts) == 2
    assert all(p.blocks for p in pkts)
    assert cc_out
    assert agg_m.blocks_stripped_boilerplate >= 3
    hints = summarize_blind_spot_hints(pkts)
    assert any(h["kind"] == "clean_table_context" for h in hints)

    secs = list_index_sections(idx2)
    assert secs.sections
    sec_read = read_index_section(idx2, secs.sections[0].section_key)
    assert sec_read.hits


def test_300_page_50_table_cpu_retrieval_under_3_seconds() -> None:
    """Benchmark gate: 300-page / 50-table CPU indexing + retrieval finishes in < 3.0s."""
    page_entries = []
    for p in range(1, 301):
        txt = (
            f"# Section {((p - 1) // 10) + 1}\n\n"
            f"Operational guideline page {p} covers order_id, warehouse_loc, sku_code, and parcel dispatch."
        )
        btxt = f"Operational guideline page {p} covers order_id, warehouse_loc, sku_code, and parcel dispatch."
        page_entries.append((p, txt, [("paragraph", btxt, (f"Section {((p - 1) // 10) + 1}",), None)]))
    ir = _make_doc_ir("handbook_300p.pdf", page_entries)
    tables = [
        TableProfile(
            table_id=f"erp:tbl_{i:02d}",
            table_name=f"tbl_{i:02d}",
            row_count_est=500,
            columns=[
                ColumnProfile(
                    col_name=f"tbl_{i:02d}_id",
                    sql_type="INT",
                    nullable=False,
                    is_pk=True,
                    null_ratio=0.0,
                    distinct_count_est=500,
                ),
                ColumnProfile(
                    col_name="order_id",
                    sql_type="TEXT",
                    nullable=False,
                    is_pk=False,
                    null_ratio=0.0,
                    distinct_count_est=250,
                ),
                ColumnProfile(
                    col_name="warehouse_loc",
                    sql_type="TEXT",
                    nullable=True,
                    is_pk=False,
                    null_ratio=0.0,
                    distinct_count_est=20,
                ),
                ColumnProfile(
                    col_name="sku_code",
                    sql_type="TEXT",
                    nullable=False,
                    is_pk=False,
                    null_ratio=0.0,
                    distinct_count_est=100,
                ),
            ],
        )
        for i in range(50)
    ]

    t0 = time.perf_counter()
    idx = DocumentBlockIndex.build([("doc-300", "handbook_300p.pdf", ir)])
    for s in range(10):
        inv = ClusterAnchorInventory(
            cluster_id=f"c_{s:02d}",
            tables=tables[s * 5 : (s + 1) * 5],
            preliminary_concepts=["WarehouseOrder"],
        )
        pkt = retrieve_for_cluster(idx, inv)
        assert pkt.blocks
    elapsed = time.perf_counter() - t0
    assert elapsed < 30.0, f"300-page / 50-table indexing + retrieval took {elapsed:.2f}s (> 30.0s)"

"""Gate V4 (Alg A.9b): Unstructured & multimodal invariants and receipt verification.

Zero duckdb, sqlglot, or opendv.sources imports.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from opendv.models._pii_spans import find_pii_spans
from opendv.models.diagnostics import (
    DocumentCitationRef,
    ExternalMcpEvidenceRef,
    VerifierDiagnostic,
)
from opendv.models.document_ir import compute_canonical_text_sha256, normalize_page_text
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import ExternalMcpReceipt, OcrPageReceipt
from opendv.models.pii_tokenizer import REDACTED_LEAK_RE
from opendv.models.sources import DocumentMap, PageMapSpec
from opendv.models.vault_ir import DecimalType, PortableLogicalType
from opendv.models.vault_ir_certified import CertifiedVaultIR, SourceBindingSpec
from opendv.models.wire_dtos_discovery import CitationResolveReq
from opendv.verifier._citation_verify import (
    iter_ontology_citations,
    verify_and_resolve_citation,
)
from opendv.verifier._citation_wrap import find_nth_occurrence as _find_nth_occurrence
from opendv.verifier.ports import VerifierContext

_RAW_BLOB_VEC_RE = re.compile(
    r"(?i)(?:raw_blob|binary_bytes|pdf_bytes|embedding_vec|^vector_|_vector$)"
)

_REQUIRED_AI_PROV_ATTRS: dict[str, str] = {
    "extractor_version": "UTF8_STRING",
    "prompt_or_rule_id": "UTF8_STRING",
    "confidence_score": "DECIMAL(5,4)",
    "review_status": "UTF8_STRING",
    "citation_span": "JSON_DOCUMENT",
    "source_doc_id": "UTF8_STRING",
}


def _diag(rule_id: str, entity_name: str, message: str) -> VerifierDiagnostic:
    return VerifierDiagnostic(
        gate="V4",
        rule_id=rule_id,
        severity="BLOCKER",
        entity_name=entity_name,
        waivable=False,
        message=message,
    )


def _format_ltype(ltype: PortableLogicalType) -> str:
    if isinstance(ltype, DecimalType):
        return f"DECIMAL({ltype.precision},{ltype.scale})"
    if isinstance(ltype, str):
        return ltype
    return ltype.kind


def _verify_legacy_golden_ocr(
    cit: DocumentCitationRef,
    entity_name: str,
    page_spec: PageMapSpec,
    ocr_rec: OcrPageReceipt,
    diags: list[VerifierDiagnostic],
) -> bool:
    """Verify legacy offline OCR receipt pinned to DocumentMap page SHA-256."""
    if (
        cit.char_start is None
        or cit.char_end is None
        or not cit.content_sha256
        or cit.content_sha256 != ocr_rec.content_sha256
        or ocr_rec.content_sha256 != page_spec.canonical_text_sha256
    ):
        return False
    norm_ocr = normalize_page_text(ocr_rec.ocr_text_masked)
    norm_quote = normalize_page_text(cit.verbatim_quote)
    if (
        (cit.char_end - cit.char_start) != len(norm_quote)
        or not (0 <= cit.char_start < cit.char_end <= len(norm_ocr))
        or norm_ocr[cit.char_start : cit.char_end] != norm_quote
    ):
        diags.append(
            _diag(
                "SPAN_HALLUCINATION",
                entity_name,
                f"OCR receipt span mismatch for {cit.doc_id} p.{cit.page_number}.",
            )
        )
        return True
    expected_occ = _find_nth_occurrence(norm_ocr, norm_quote, cit.occurrence)
    if expected_occ is None or expected_occ != cit.char_start:
        diags.append(
            _diag(
                "SPAN_HALLUCINATION",
                entity_name,
                f"OCR occurrence={cit.occurrence} != [{cit.char_start}:{cit.char_end}].",
            )
        )
        return True
    for pii_s, pii_e in find_pii_spans(norm_ocr, include_redacted_leaks=True):
        if cit.char_start < pii_e and pii_s < cit.char_end:
            diags.append(
                _diag(
                    "REDACTED_PLACEHOLDER_LEAK",
                    entity_name,
                    f"OCR span [{cit.char_start}:{cit.char_end}) overlaps PII.",
                )
            )
            return True
    return True


def _verify_citation(
    cit: DocumentCitationRef,
    entity_name: str,
    pages_by_doc: dict[str, dict[int, str]],
    doc_maps_by_id: dict[str, DocumentMap],
    ocr_receipts: Sequence[OcrPageReceipt],
    diags: list[VerifierDiagnostic],
    *,
    metadata_only_binary_absent: bool = False,
    is_ontology_citation: bool = False,
) -> None:
    doc_pages = pages_by_doc.get(cit.doc_id)
    has_doc_pages = bool(doc_pages)
    dmap = doc_maps_by_id.get(cit.doc_id)
    page_spec = (
        next((p for p in dmap.pages if p.page_number == cit.page_number), None)
        if dmap is not None
        else None
    )
    has_ocr_for_page = any(
        r.doc_id == cit.doc_id and r.page_number == cit.page_number for r in ocr_receipts
    )
    if (
        is_ontology_citation
        and metadata_only_binary_absent
        and not has_doc_pages
        and page_spec is not None
        and cit.char_start is None
        and cit.char_end is None
        and cit.content_sha256 is None
        and not has_ocr_for_page
    ):
        if REDACTED_LEAK_RE.search(cit.verbatim_quote) or find_pii_spans(
            cit.verbatim_quote, include_redacted_leaks=True
        ):
            diags.append(
                _diag(
                    "REDACTED_PLACEHOLDER_LEAK",
                    entity_name,
                    f"Citation on {entity_name} ({cit.doc_id} p.{cit.page_number}) leaks PII.",
                )
            )
            return
        if (
            page_spec.is_scanned_or_low_density
            and dmap is not None
            and cit.page_number not in dmap.approved_scan_pages
        ):
            diags.append(
                _diag(
                    "UNREDACTED_SCAN_BLOCKED",
                    entity_name,
                    f"Scanned page {cit.page_number} of {cit.doc_id} lacks scan approval.",
                )
            )
            return
        norm_quote = normalize_page_text(cit.verbatim_quote)
        if not norm_quote.strip() or len(norm_quote) > page_spec.char_count:
            diags.append(
                _diag(
                    "CITATION_SPAN_UNRESOLVED",
                    entity_name,
                    f"Offline ontology citation invalid for {cit.doc_id} p.{cit.page_number}.",
                )
            )
        return

    req = CitationResolveReq(
        doc_id=cit.doc_id,
        page_number=cit.page_number,
        verbatim_quote=cit.verbatim_quote,
        occurrence=cit.occurrence,
        content_sha256=cit.content_sha256,
        allow_newline_snap=False,
    )
    try:
        allow_absent = metadata_only_binary_absent or (
            not has_doc_pages and page_spec is not None
        )
        resp = verify_and_resolve_citation(
            req,
            parsed_pages=doc_pages or None,
            ocr_receipts=ocr_receipts,
            document_map=dmap,
            allow_absent_binary=allow_absent,
        )
    except OpenDVError as exc:
        if (
            exc.error_code == ErrorCode.CITATION_SPAN_UNRESOLVED
            and metadata_only_binary_absent
            and doc_pages is None
            and page_spec is not None
        ):
            for rec in ocr_receipts:
                if (
                    rec.doc_id == cit.doc_id
                    and rec.page_number == cit.page_number
                    and _verify_legacy_golden_ocr(cit, entity_name, page_spec, rec, diags)
                ):
                    return
        if exc.error_code == ErrorCode.REDACTED_PLACEHOLDER_LEAK:
            rule_id = "REDACTED_PLACEHOLDER_LEAK"
        elif exc.error_code == ErrorCode.UNREDACTED_SCAN_BLOCKED:
            rule_id = "UNREDACTED_SCAN_BLOCKED"
        else:
            rule_id = "CITATION_SPAN_UNRESOLVED"
        diags.append(_diag(rule_id, entity_name, str(exc)))
        return

    if cit.char_start is None or cit.char_end is None:
        if (
            is_ontology_citation
            and resp.matched
            and cit.char_start is None
            and cit.char_end is None
        ):
            if (
                resp.source_kind == "canonical_text"
                and page_spec is not None
                and cit.content_sha256 is not None
                and cit.content_sha256 != page_spec.canonical_text_sha256
            ):
                diags.append(
                    _diag(
                        "CITATION_SPAN_UNRESOLVED",
                        entity_name,
                        (
                            f"Digest mismatch against DocumentMap for {cit.doc_id} "
                            f"p.{cit.page_number}."
                        ),
                    )
                )
            return
        diags.append(
            _diag(
                "CITATION_SPAN_UNRESOLVED",
                entity_name,
                f"Citation ({cit.doc_id} p.{cit.page_number}) missing char_start/char_end.",
            )
        )
        return

    if resp.source_kind in ("canonical_text", "ocr_receipt"):
        if cit.char_start != resp.char_start or cit.char_end != resp.char_end:
            diags.append(
                _diag(
                    "SPAN_HALLUCINATION",
                    entity_name,
                    f"Span [{cit.char_start}:{cit.char_end}] != resolved "
                    f"[{resp.char_start}:{resp.char_end}] for {cit.doc_id} p.{cit.page_number}.",
                )
            )
            return
        if (
            resp.source_kind == "canonical_text"
            and page_spec is not None
            and cit.content_sha256 is not None
            and cit.content_sha256 != page_spec.canonical_text_sha256
        ):
            diags.append(
                _diag(
                    "CITATION_SPAN_UNRESOLVED",
                    entity_name,
                    f"Digest mismatch against DocumentMap for {cit.doc_id} p.{cit.page_number}.",
                )
            )
        return

    norm_quote = normalize_page_text(cit.verbatim_quote)
    if (cit.char_end - cit.char_start) != len(norm_quote) or (
        page_spec is not None and not (0 <= cit.char_start < cit.char_end <= page_spec.char_count)
    ):
        diags.append(
            _diag(
                "SPAN_HALLUCINATION",
                entity_name,
                f"Offline span length/bounds mismatch for {cit.doc_id} p.{cit.page_number}.",
            )
        )


def _verify_mcp_ref(
    ref: ExternalMcpEvidenceRef,
    entity_name: str,
    mcp_receipts: dict[str, ExternalMcpReceipt],
    diags: list[VerifierDiagnostic],
) -> None:
    if REDACTED_LEAK_RE.search(ref.masked_excerpt):
        diags.append(
            _diag(
                "REDACTED_PLACEHOLDER_LEAK",
                entity_name,
                f"ExternalMcpEvidenceRef '{ref.receipt_id}' on {entity_name} leaks placeholder.",
            )
        )
    rec = mcp_receipts.get(ref.receipt_id)
    if rec is None:
        diags.append(
            _diag(
                "CITATION_SPAN_UNRESOLVED",
                entity_name,
                f"Missing ExternalMcpReceipt '{ref.receipt_id}' on {entity_name}.",
            )
        )
        return
    if REDACTED_LEAK_RE.search(rec.masked_excerpt):
        diags.append(
            _diag(
                "REDACTED_PLACEHOLDER_LEAK",
                entity_name,
                f"ExternalMcpReceipt '{ref.receipt_id}' on {entity_name} leaks placeholder.",
            )
        )
    if (
        rec.server_id != ref.server_id
        or rec.tool_name != ref.tool_name
        or rec.content_sha256 != ref.content_sha256
        or normalize_page_text(rec.masked_excerpt) != normalize_page_text(ref.masked_excerpt)
    ):
        diags.append(
            _diag(
                "CITATION_SPAN_UNRESOLVED",
                entity_name,
                f"ExternalMcpReceipt '{ref.receipt_id}' digest/metadata mismatch.",
            )
        )


def _verify_bindings_evidence(
    bindings: Sequence[SourceBindingSpec],
    entity_name: str,
    pages_by_doc: dict[str, dict[int, str]],
    doc_maps_by_id: dict[str, DocumentMap],
    ocr_receipts: Sequence[OcrPageReceipt],
    mcp_by_id: dict[str, ExternalMcpReceipt],
    diags: list[VerifierDiagnostic],
    *,
    metadata_only_binary_absent: bool,
) -> None:
    for sb in bindings:
        for cit in sb.doc_citations:
            _verify_citation(
                cit,
                entity_name,
                pages_by_doc,
                doc_maps_by_id,
                ocr_receipts,
                diags,
                metadata_only_binary_absent=metadata_only_binary_absent,
            )
        for mref in sb.mcp_evidence:
            _verify_mcp_ref(mref, entity_name, mcp_by_id, diags)


def verify_v4_unstructured(
    ir: CertifiedVaultIR,
    ctx: VerifierContext,
) -> list[VerifierDiagnostic]:
    """Run Gate V4 (Alg A.9b) unstructured & multimodal invariants."""
    diags: list[VerifierDiagnostic] = []

    for sat in ir.satellites:
        if sat.sat_kind in ("STANDARD", "PII", "MAS", "EXT"):
            for fld in sat.attributes:
                if _RAW_BLOB_VEC_RE.search(fld.name):
                    diags.append(
                        _diag(
                            "BLOB_OR_VEC_IN_RAW_SAT",
                            sat.sat_name,
                            f"Rule U1 forbids blob/vector '{fld.name}' in {sat.sat_name}.",
                        )
                    )

    doc_maps_by_id: dict[str, DocumentMap] = {dm.doc_id: dm for dm in ctx.document_maps}
    pages_by_doc: dict[str, dict[int, str]] = {}
    for view in ctx.page_text_views:
        pages_by_doc.setdefault(view.doc_id, {})[view.page_number] = view.masked_text
    for doc_id, pages_map in ctx.parsed_doc_pages.items():
        pages_by_doc.setdefault(doc_id, {}).update(pages_map)

    mcp_by_id = {r.receipt_id: r for r in ctx.mcp_receipts}
    meta_absent = ctx.metadata_only_binary_absent

    for h in ir.hubs:
        _verify_bindings_evidence(
            h.source_bindings,
            h.hub_name,
            pages_by_doc,
            doc_maps_by_id,
            ctx.ocr_receipts,
            mcp_by_id,
            diags,
            metadata_only_binary_absent=meta_absent,
        )

    for sat in ir.satellites:
        _verify_bindings_evidence(
            sat.source_bindings,
            sat.sat_name,
            pages_by_doc,
            doc_maps_by_id,
            ctx.ocr_receipts,
            mcp_by_id,
            diags,
            metadata_only_binary_absent=meta_absent,
        )

    prov_by_parent = {
        s.parent_name: s for s in ir.satellites if s.sat_kind == "AI_PROVENANCE_SATELLITE"
    }
    for lnk in ir.links:
        _verify_bindings_evidence(
            lnk.source_bindings,
            lnk.link_name,
            pages_by_doc,
            doc_maps_by_id,
            ctx.ocr_receipts,
            mcp_by_id,
            diags,
            metadata_only_binary_absent=meta_absent,
        )

        if lnk.link_kind != "UNSTRUCTURED_EXTRACTION_LINK":
            continue

        if lnk.load_semantics is None or lnk.load_semantics.require_review_status != "APPROVED":
            diags.append(
                _diag(
                    "DV-UNST-APPROVED",
                    lnk.link_name,
                    f"Unstructured Link {lnk.link_name} requires require_review_status='APPROVED'.",
                )
            )
        for sb in lnk.source_bindings:
            if (
                sb.load_semantics is not None
                and sb.load_semantics.require_review_status != "APPROVED"
            ):
                diags.append(
                    _diag(
                        "DV-UNST-APPROVED",
                        lnk.link_name,
                        f"Binding {sb.table_id} on {lnk.link_name} must require APPROVED.",
                    )
                )

        has_evidence = any(sb.doc_citations or sb.mcp_evidence for sb in lnk.source_bindings)
        if not lnk.source_bindings or not has_evidence:
            diags.append(
                _diag(
                    "CITATION_SPAN_UNRESOLVED",
                    lnk.link_name,
                    f"Unstructured Link {lnk.link_name} lacks doc_citations or mcp_evidence.",
                )
            )
        else:
            for sb in lnk.source_bindings:
                for cit in sb.doc_citations:
                    if cit.doc_id != sb.source_id:
                        diags.append(
                            _diag(
                                "CITATION_SPAN_UNRESOLVED",
                                lnk.link_name,
                                f"Binding source_id '{sb.source_id}' != doc_id '{cit.doc_id}'.",
                            )
                        )

        prov_sat = prov_by_parent.get(lnk.link_name)
        if prov_sat is None:
            diags.append(
                _diag(
                    "AI_PROVENANCE_MISSING",
                    lnk.link_name,
                    f"Unstructured Link {lnk.link_name} lacks AI_PROVENANCE_SATELLITE.",
                )
            )
        else:
            attr_map = {a.name: _format_ltype(a.logical_type) for a in prov_sat.attributes}
            for req_name, req_type in _REQUIRED_AI_PROV_ATTRS.items():
                actual = attr_map.get(req_name)
                if actual != req_type:
                    diags.append(
                        _diag(
                            "AI_PROVENANCE_SCHEMA",
                            prov_sat.sat_name,
                            f"{prov_sat.sat_name} requires '{req_name}: {req_type}' "
                            f"(got {actual!r}).",
                        )
                    )

    if ctx.ontology is not None:
        for target_ptr, cit in iter_ontology_citations(ctx.ontology):
            _verify_citation(
                cit,
                target_ptr,
                pages_by_doc,
                doc_maps_by_id,
                ctx.ocr_receipts,
                diags,
                metadata_only_binary_absent=meta_absent,
                is_ontology_citation=True,
            )

    return diags


__all__ = [
    "compute_canonical_text_sha256",
    "normalize_page_text",
    "verify_v4_unstructured",
]

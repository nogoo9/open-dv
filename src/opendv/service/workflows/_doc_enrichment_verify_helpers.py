"""Layer-4 pure helper functions for Gate V4 enrichment delta verification."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from opendv.models.diagnostics import DocumentCitationRef
from opendv.models.document_ir import ParsedDocumentIR, normalize_page_text
from opendv.models.enrichment import EnrichmentCitationProposal
from opendv.models.errors import ErrorCode
from opendv.models.ontology_deltas import (
    AddAttribute,
    AddConcept,
    AddEnumeration,
    AddMcpEvidence,
    AddRelationship,
    OntologyDelta,
)
from opendv.models.pii_tokenizer import ensure_no_redacted_placeholder
from opendv.models.wire_dtos_discovery import CitationSpanResp
from opendv.service.workflows._ontology_grounding import _inline_citations, map_op_citations
from opendv.verifier._citation_verify import compute_page_occurrence


def _target_pointer(op: OntologyDelta) -> str:
    if op.op_type == "AddSourceCitation":
        if op.relationship_uri:
            return op.relationship_uri
        if op.enum_uri:
            return op.enum_uri
        if op.attribute_name and op.concept_uri:
            return f"{op.concept_uri}#attr:{op.attribute_name}"
        return op.concept_uri or "citation"
    if op.op_type == "UpdateAttributeMetadata":
        return f"{op.concept_uri}#attr:{op.attribute_name}"
    if op.op_type == "AddAttribute":
        return f"{op.concept_uri}#attr:{op.attribute.name}"
    if op.op_type == "AddRelationship":
        return op.relationship.relationship_uri
    if op.op_type == "UpdateRelationshipMetadata":
        return op.relationship_uri
    if op.op_type == "AddEnumeration":
        return op.enumeration.enum_uri
    if op.op_type == "AddEnumerationCode":
        return op.enum_uri
    return str(getattr(op, "concept_uri", None) or op.op_type)


def check_op_no_leaks(
    op: OntologyDelta, proposals: Sequence[EnrichmentCitationProposal] = ()
) -> None:
    """Enforce zero redacted-placeholder leaks across proposals, citations, and op text."""
    ot = op.op_type
    for prop in proposals:
        ensure_no_redacted_placeholder(
            prop.verbatim_quote, context="citation_proposals.verbatim_quote"
        )
    for cit in _inline_citations(op):
        ensure_no_redacted_placeholder(cit.verbatim_quote, context=f"{ot}.source_citations")
    for fld in ("description", "grain_semantics", "synonym", "code_label"):
        if isinstance(val := getattr(op, fld, None), str) and val:
            ensure_no_redacted_placeholder(val, context=f"{ot}.{fld}")
    for syn in getattr(op, "synonyms", ()) or getattr(op, "synonyms_add", ()):
        ensure_no_redacted_placeholder(syn, context=f"{ot}.synonyms")
    ev_it = (
        op.mcp_evidence if isinstance(op, AddConcept)
        else ([op.evidence] if isinstance(op, AddMcpEvidence) else ())
    )
    for ev in ev_it:
        ensure_no_redacted_placeholder(ev.masked_excerpt, context=f"{ot}.mcp_evidence")
    nested: list[Any] = (
        list(op.attributes) if isinstance(op, AddConcept)
        else [op.attribute] if isinstance(op, AddAttribute)
        else [op.relationship, *op.relationship.link_attributes] if isinstance(op, AddRelationship)
        else [op.enumeration] if isinstance(op, AddEnumeration)
        else []
    )
    for obj in nested:
        for fld in ("description", "grain_semantics"):
            if isinstance(val := getattr(obj, fld, None), str) and val:
                ensure_no_redacted_placeholder(val, context=f"{ot}.{fld}")
        for syn in getattr(obj, "synonyms", ()):
            ensure_no_redacted_placeholder(syn, context=f"{ot}.synonyms")


def snap_citation_ref(
    cit: DocumentCitationRef,
    sp: CitationSpanResp,
    *,
    parsed_ir: ParsedDocumentIR | None = None,
    parsed_pages: Mapping[int, str] | None = None,
) -> DocumentCitationRef:
    """Snap `cit` to verified canonical quote, occurrence, offsets, and sha256."""
    upd_q, upd_occ = cit.verbatim_quote, cit.occurrence
    if sp.source_kind == "canonical_text" and sp.char_start is not None and sp.char_end is not None:
        raw_pg = (
            next(
                (p.canonical_text for p in parsed_ir.pages if p.page_number == cit.page_number),
                None,
            )
            if parsed_ir is not None
            else (parsed_pages.get(cit.page_number) if parsed_pages is not None else None)
        )
        if raw_pg is not None:
            pg_txt = normalize_page_text(raw_pg)
            if 0 <= sp.char_start <= sp.char_end <= len(pg_txt):
                upd_q = pg_txt[sp.char_start : sp.char_end]
                if (occ := compute_page_occurrence(pg_txt, sp.char_start, sp.char_end)) is not None:
                    upd_occ = occ
    return cit.model_copy(
        update={
            "verbatim_quote": upd_q,
            "occurrence": upd_occ,
            "char_start": sp.char_start,
            "char_end": sp.char_end,
            "content_sha256": sp.resolved_sha256 or cit.content_sha256,
        }
    )


def _apply_inline_resolutions(
    op: OntologyDelta, resolved: Mapping[str, DocumentCitationRef]
) -> OntologyDelta:
    def _replace(cit: DocumentCitationRef) -> DocumentCitationRef:
        return resolved.get(cit.model_dump_json(), cit)

    return map_op_citations(op, _replace)


def _fix_hint(code: ErrorCode, doc_id: str, page_number: int) -> str:
    if code == ErrorCode.UNREDACTED_SCAN_BLOCKED:
        return (
            f"Run 'opendv source scan-approve {doc_id} --pages {page_number}' "
            "or remove the scanned-page citation."
        )
    if code == ErrorCode.SOURCE_BINARY_ABSENT:
        return f"Attach readable document source for doc_id '{doc_id}' before verifying claims."
    return (
        f"Copy an exact substring (>=12 chars or exact heading/cell) from '{doc_id}' "
        f"page {page_number} with matching occurrence and block_id."
    )

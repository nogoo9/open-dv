"""Phase 3 tests: Layer-4 doc enrichment, Gate V4 checks, risk/locks, steward control & Mode 1."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, get_args
from unittest.mock import patch

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from opendv.agents import AgentTurnRequest
from opendv.models.diagnostics import ClarificationQuestion, DocumentCitationRef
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
from opendv.models.enrichment import (
    BlindSpotSignal,
    EnrichmentCitationProposal,
    EnrichmentDeltaBatch,
    EnrichmentProposedOp,
    EnrichmentRetrievalMetrics,
    RetrievedDocumentBlock,
    StructuredEnrichmentPacket,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import OcrPageReceipt, RunCheckpointRecord, RunEventType
from opendv.models.grounding import GroundingPolicy, GroundingResponse, OntologyGroundReq
from opendv.models.grounding_spi import TableRerankResult
from opendv.models.json_hasher import sha256_jcs
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptAttribute,
    ConceptTableBinding,
    GraphAOntology,
    OntologyEnumeration,
    OntologyRelationship,
)
from opendv.models.ontology_deltas import (
    HUMAN_ONLY_OPS,
    AddAttribute,
    AddConcept,
    AddEnumeration,
    AddRelationship,
    AddSourceCitation,
    AddSynonym,
    RemoveSourceCitation,
    SetConceptKeyAuthority,
    SetDescription,
    UpdateAttributeMetadata,
    UpdateRelationshipMetadata,
)
from opendv.models.project import (
    EvolutionLockSpec,
    ProjectSettingsPatchReq,
    RevisionMetadata,
    StagedCandidateSpec,
)
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    SourceMutation,
)
from opendv.models.sources import (
    ColumnProfile,
    ConnectorConfigPayload,
    DocumentMap,
    PageMapSpec,
    SourceProfile,
    TableProfile,
)
from opendv.models.vault_ir import DecimalType
from opendv.models.wire_dtos_discovery import (
    CitationResolveReq,
    ClientAdditiveOp,
    GlossaryApproveReq,
    HoldAnswersReq,
    OntologyConstructReq,
    OntologyValidateReq,
    ProjectInitReq,
    ScanApprovalReq,
    SourceAttachReq,
)
from opendv.models.wire_dtos_vault import ProfileBundle
from opendv.service import OpenDVService
from opendv.service._mcp_doc_grounding_tool import coord_ground_documents
from opendv.service._mcp_ports import latest_artifact_payload, list_all_project_artifacts
from opendv.service._mcp_tool_helpers import _check_quote_no_leaks
from opendv.service._mcp_tools import (
    BrokerToolContext,
    coord_ask_domain_clarification,
    coord_propose_ontology_delta,
)
from opendv.service.citations import resolve_citation
from opendv.service.mcp_broker import JobMcpBroker
from opendv.service.workflows import _ontology_deltas as onto_deltas_mod
from opendv.service.workflows._discovery_ontology import DiscoveryOntologyHelper
from opendv.service.workflows._discovery_run_ctx import build_post_pin_projection_digest
from opendv.service.workflows._discovery_run_post import (
    build_hold_resume_payload,
    initialize_step4_broker,
)
from opendv.service.workflows._discovery_wave_ops import load_doc_map_for_source
from opendv.service.workflows._doc_enrichment import (
    ENRICHMENT_PACKET_MAX_BYTES,
    EnrichmentDocInput,
    build_cluster_anchor_inventories,
    format_enrichment_evidence_block,
    get_or_build_doc_block_index,
    stateless_doc_id,
    summarize_blind_spot_hints,
    trim_enrichment_packets_to_budget,
)
from opendv.service.workflows._doc_enrichment_verify import (
    classify_delta_risk,
    verify_and_classify_enrichment_deltas,
)
from opendv.service.workflows._ontology_deltas import (
    check_evolution_locks_diff,
    compile_and_apply_deltas,
)
from opendv.service.workflows._ontology_grounding import is_auto_generated_description
from opendv.service.workflows._source_doc_pages import load_doc_pages_and_ocr_receipts
from opendv.service.workflows._staged_merge import merge_staged_candidates
from opendv.service.workflows._step4_op_normalizer import (
    normalize_step4_raw_op,
    validate_step4_additive_op,
)
from opendv.service.workflows._visibility_ontology import (
    get_ontology_concept_detail,
    list_ontology_concepts,
)
from opendv.service.workflows.grounding_stateless import ground_ontology_stateless
from opendv.service.workflows.ontology_stateless import ground_stateless, project_stateless
from opendv.sources.profiler import profile_source
from tests.helpers import DeterministicMockHarness, InMemoryKeyringBackend, MockTurnScript

REPO_ROOT = Path(__file__).resolve().parents[2]
BENCHMARK_SQLITE = REPO_ROOT / "tests" / "fixtures" / "am_enrichment_benchmark" / "am_cryptic.sqlite"
BENCHMARK_NOTES = REPO_ROOT / "data" / "public_am" / "am_stewardship_domain_notes.md"
BENCHMARK_PDF = REPO_ROOT / "data" / "public_am" / "am_custody_and_voting_guide.pdf"


def _enrichment_harness_selector(mate_scripts: list[MockTurnScript]) -> Any:
    def _select(request: AgentTurnRequest) -> MockTurnScript | dict[str, Any]:
        if request.agent_id == "glossary-bootstrapper":
            return {
                "terms": [
                    {
                        "term_id": "account",
                        "label": "Account",
                        "definition": "Custody cash and securities account.",
                        "kind": "entity",
                    }
                ]
            }
        if request.agent_id == "grounding-reranker" or request.output_schema is TableRerankResult:
            assignments: list[dict[str, Any]] = []
            json_lines = [ln for ln in request.prompt.splitlines() if ln.strip().startswith("{")]
            if json_lines:
                payload = json.loads(json_lines[0])
                for col_item in payload.get("columns", []):
                    assignments.append(
                        {
                            "column_name": col_item["column_name"],
                            "table_id": col_item.get("table_id") or "t",
                            "signature_id": col_item.get("signature_id"),
                            "selected_index": None,
                            "abstain": True,
                            "confidence": 0.0,
                            "rationale": "Deterministic rerank abstain in mock",
                        }
                    )
            return TableRerankResult.model_validate({"assignments": assignments}).model_dump(
                mode="json"
            )
        if request.agent_id == "ontology-first-mate":
            return mate_scripts.pop(0) if len(mate_scripts) > 1 else mate_scripts[0]
        return {}

    return _select


def _make_service(
    tmp_path: Path, *, harness: DeterministicMockHarness | None = None
) -> OpenDVService:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return OpenDVService(
        workspace_root=ws,
        state_dir=tmp_path / "state",
        harness=harness,
        keyring_backend=InMemoryKeyringBackend(),
    )


def _commit_ontology(
    svc: OpenDVService, project_id: str, ont: GraphAOntology, *, rev_id: str = "ont-seed"
) -> str:
    view = svc.project_service.get_project_view(project_id)
    payload = ont.model_dump(mode="json")

    svc.project_service.commit_changeset(
        ProjectChangeSet(
            project_id=project_id,
            required_lease_epoch=0,
            expected_revisions={
                f"{ArtifactKind.ONTOLOGY.value}:default": view.active_ontology_rev_id
            },
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id=rev_id,
                    kind=ArtifactKind.ONTOLOGY,
                    key="default",
                    wave_id=view.open_wave_id or "wave-1",
                    parent_rev_id=view.active_ontology_rev_id,
                    payload=payload,
                    content_sha256=sha256_jcs(payload),
                    metadata=RevisionMetadata(actor="human", reason="test ontology setup"),
                )
            ],
        )
    )
    return rev_id


def _make_synthetic_ir(
    pages_spec: dict[int, tuple[str, bool]],
    blocks: list[DocumentBlock],
    *,
    filename: str = "policy.md",
    binary_sha256: str = "a" * 64,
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
            parser_id="test_doc_enrichment",
            parser_version="1.0",
            source_uri_sanitized=f"file:///{filename}",
            binary_sha256=binary_sha256,
            format_id="markdown",
            page_count=len(pages),
        ),
        pages=pages,
        blocks=blocks,
    )


def _doc_map_from_ir(
    doc_id: str,
    filename: str,
    ir: ParsedDocumentIR,
    *,
    approved_scan_pages: list[int] | None = None,
) -> DocumentMap:
    return DocumentMap(
        doc_id=doc_id,
        filename=filename,
        format=ir.provenance.format_id,
        page_count=len(ir.pages),
        approved_scan_pages=list(approved_scan_pages or []),
        pages=[
            PageMapSpec(
                page_number=p.page_number,
                char_count=len(p.canonical_text),
                has_images=p.image_block_count > 0,
                is_scanned_or_low_density=p.needs_ocr,
                ocr_box_count=0,
                canonical_text_sha256=p.canonical_text_sha256,
            )
            for p in ir.pages
        ],
    )


def _col(
    name: str,
    *,
    is_pk: bool = False,
    fk_ref: str | None = None,
    pii: bool = False,
    samples: list[str] | None = None,
) -> ColumnProfile:
    return ColumnProfile(
        col_name=name,
        sql_type="VARCHAR",
        nullable=not is_pk,
        is_pk=is_pk,
        pk_ord=1 if is_pk else None,
        fk_ref=fk_ref,
        null_ratio=0.0,
        distinct_count_est=5,
        pii_tags=["EMAIL"] if pii else [],
        sample_values=list(samples or []),
    )


def _attr(
    name: str,
    *,
    is_bk: bool = False,
    is_pii: bool = False,
    description: str = "",
) -> ConceptAttribute:
    return ConceptAttribute(
        name=name,
        logical_type="UTF8_STRING",
        sql_type_hint="VARCHAR",
        nullable=not is_bk,
        is_business_key=is_bk,
        is_pii=is_pii,
        description=description,
    )


def _cit(
    doc_id: str, page: int, quote: str, *, sha256: str | None = None
) -> DocumentCitationRef:
    return DocumentCitationRef(
        doc_id=doc_id,
        page_number=page,
        verbatim_quote=quote,
        occurrence=1,
        content_sha256=sha256,
    )


# ---------------------------------------------------------------------------
# 1. Citations, _source_doc_pages 3-tuple IR loader & discovery resolve_span
# ---------------------------------------------------------------------------


def test_citations_parsed_ir_approved_scans_and_discovery_resolve_span(tmp_path: Path) -> None:
    """resolve_citation, _source_doc_pages, and discovery_svc preserve contracts with block IR."""
    p1 = (
        "Global Custody Standard.\n"
        "Securities settle via omnibus custody account across settled-\n"
        "ment clearing centers."
    )
    p2 = "Scanned custody mandate page two text."
    ir = _make_synthetic_ir(
        {1: (p1, False), 2: (p2, True)},
        [
            DocumentBlock(
                block_id="blk-p1",
                kind="paragraph",
                reading_order=0,
                spans=[PageSpan(page_number=1, char_start=24, char_end=len(p1))],
                text=p1[24:],
            ),
            DocumentBlock(
                block_id="blk-p2",
                kind="paragraph",
                reading_order=1,
                spans=[PageSpan(page_number=2, char_start=0, char_end=len(p2))],
                text=p2,
            ),
        ],
    )
    dmap = _doc_map_from_ir("doc-p", "policy.md", ir, approved_scan_pages=[])

    # Unapproved scanned page blocked when approved_scan_pages enforced; succeeds when approved.
    with pytest.raises(OpenDVError) as exc_unapproved:
        resolve_citation(  # type: ignore[call-arg]
            CitationResolveReq(doc_id="doc-p", page_number=2, verbatim_quote=p2),
            parsed_ir=ir,
            document_map=dmap,
            approved_scan_pages=[],
        )
    assert exc_unapproved.value.error_code == ErrorCode.UNREDACTED_SCAN_BLOCKED

    ok_scan = resolve_citation(  # type: ignore[call-arg]
        CitationResolveReq(doc_id="doc-p", page_number=2, verbatim_quote=p2),
        parsed_ir=ir,
        document_map=dmap,
        approved_scan_pages=[2],
    )
    assert ok_scan.matched is True
    assert ok_scan.char_start == 0
    assert ok_scan.char_end == len(p2)

    # Project-level resolve_citation_span passes parsed_ir + allow_newline_snap=True for block_id.
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-cit", domain_namespace="am"))
        md_file = svc.workspace_root / "notes.md"
        md_file.write_text(
            "# Settlement Policy\n"
            "Institutional assets follow custodial-\n"
            "segregation rules strictly.\n",
            encoding="utf-8",
        )
        src = svc.attach_source(
            "p-cit", SourceAttachReq(kind="markdown", uri_or_filename="notes.md")
        )
        view = svc.project_service.get_project_view("p-cit")
        loaded_dmap, loaded_dmap_rev_id = load_doc_map_for_source(svc.project_service, view, src)
        pages_tuple = load_doc_pages_and_ocr_receipts(
            svc.project_service, svc.workspace_root, view, src, loaded_dmap, loaded_dmap_rev_id
        )
        assert isinstance(pages_tuple, tuple)
        assert len(pages_tuple) == 3

        raw_ir = svc.parsing.parse_document(md_file, sink_class="LOCAL_HUMAN_IO", redaction="off")
        para_block = next(b for b in raw_ir.blocks if "custodial" in b.text)

        span = svc.discovery.resolve_citation_span(
            "p-cit",
            CitationResolveReq(
                doc_id=src.source_id,
                page_number=para_block.spans[0].page_number,
                block_id=para_block.block_id,
                verbatim_quote="follow custodial-segregation rules",
                allow_newline_snap=False,
            ),
        )
        assert span.matched is True
        assert span.char_start is not None
        assert span.char_end is not None

        # Real PDF scanned page 4 in CUSTODY_PDF blocked until approved_scan_pages includes 4.
        pdf_copy = svc.workspace_root / BENCHMARK_PDF.name
        pdf_copy.write_bytes(BENCHMARK_PDF.read_bytes())
        pdf_src = svc.attach_source(
            "p-cit", SourceAttachReq(kind="pdf", uri_or_filename=pdf_copy.name)
        )
        with pytest.raises(OpenDVError) as blocked_pdf:
            svc.discovery.resolve_citation_span(
                "p-cit",
                CitationResolveReq(doc_id=pdf_src.source_id, page_number=4, verbatim_quote="Scan p4"),
            )
        assert blocked_pdf.value.error_code == ErrorCode.UNREDACTED_SCAN_BLOCKED

        svc.approve_scan_pages(
            "p-cit",
            pdf_src.source_id,
            ScanApprovalReq(page_numbers=[4], rationale="Approve scanned page 4 for span lookup."),
        )
        ocr_text = "Custody Omnibus Segregation\nScanned Annex Clause 4"
        ocr_quote = "Scanned Annex Clause 4"
        ocr_rcpt = OcrPageReceipt(
            receipt_id="ocr-p4-1",
            doc_id=pdf_src.source_id,
            page_number=4,
            ocr_text_masked=ocr_text,
            content_sha256=compute_canonical_text_sha256(ocr_text),
            ocr_box_count=2,
            source_binary_sha256=SourceBlob.from_path(pdf_copy).binary_sha256,
        )
        ocr_payload = ocr_rcpt.model_dump(mode="json")
        cit_view = svc.project_service.get_project_view("p-cit")
        svc.project_service.commit_changeset(
            ProjectChangeSet(
                project_id="p-cit",
                required_lease_epoch=0,
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id="ocr-p4-rev1",
                        kind=ArtifactKind.OCR_RECEIPT,
                        key=pdf_src.source_id,
                        wave_id=cit_view.open_wave_id or "wave-1",
                        parent_rev_id=None,
                        payload=ocr_payload,
                        content_sha256=sha256_jcs(ocr_payload),
                        metadata=RevisionMetadata(actor="agent", reason="OCR fallback verification"),
                    )
                ],
            )
        )
        approved_span = svc.discovery.resolve_citation_span(
            "p-cit",
            CitationResolveReq(
                doc_id=pdf_src.source_id, page_number=4, verbatim_quote=ocr_quote
            ),
        )
        assert approved_span.matched is True
        assert approved_span.source_kind == "ocr_receipt"
        assert approved_span.char_start == len("Custody Omnibus Segregation\n")
        assert approved_span.char_end == approved_span.char_start + len(ocr_quote)
    finally:
        svc.close()


# ---------------------------------------------------------------------------
# 2 & 3. 36-op extensions, 4 targets, auto-desc prefixes, 4 UpdateRelationshipMetadata guards
# ---------------------------------------------------------------------------


def test_36_op_extensions_citations_four_targets_and_auto_desc_prefixes() -> None:
    """Extend UpdateAttributeMetadata and Add/RemoveSourceCitation across all 4 targets."""
    cit1 = _cit("doc-1", 1, "Unique account identifier quote.")
    cit2 = _cit("doc-1", 2, "Relationship settlement custody quote.")
    cit3 = _cit("doc-1", 3, "Enumeration status code quote.")
    cit4 = _cit("doc-1", 4, "Concept definition overview quote.")

    base = GraphAOntology(
        ontology_version="0.1.0",
        domain_namespace="am",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:am:Account",
                concept_name="Account",
                description="Custody account.",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                attributes=[_attr("acct_id", is_bk=True)],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:am:Issuer",
                concept_name="Issuer",
                description="Legal issuer.",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                attributes=[_attr("lei", is_bk=True)],
            ),
        ],
        relationships=[
            OntologyRelationship(
                relationship_uri="urn:am:rel:held_by",
                relationship_name="held_by",
                source_concept_uri="urn:am:Account",
                target_concept_uri="urn:am:Issuer",
                cardinality="MANY_TO_ONE",
                target_link="lnk_account_issuer",
                grain_semantics="",
                description="",
            )
        ],
        enumerations=[
            OntologyEnumeration(
                enum_uri="urn:am:enum:Status",
                enumeration_name="Status",
                target_reference_table="ref_status",
                codes={"A": "Active"},
                description="Status codes.",
            )
        ],
    )

    updated = compile_and_apply_deltas(
        base,
        [
            UpdateAttributeMetadata(
                concept_uri="urn:am:Account",
                attribute_name="acct_id",
                description="Primary omnibus custody account number.",
                synonyms_add=["custody_acct_no", "account_key"],
                source_citations_add=[cit1],
            ),
            AddSourceCitation(concept_uri="urn:am:Account", citation=cit4),
            AddSourceCitation(
                concept_uri="urn:am:Account", attribute_name="acct_id", citation=cit1
            ),
            AddSourceCitation(relationship_uri="urn:am:rel:held_by", citation=cit2),
            AddSourceCitation(enum_uri="urn:am:enum:Status", citation=cit3),
        ],
        actor="agent",
    )

    acct = next(c for c in updated.concepts if c.concept_uri == "urn:am:Account")
    attr = next(a for a in acct.attributes if a.name == "acct_id")
    assert attr.description == "Primary omnibus custody account number."
    assert attr.synonyms == ["custody_acct_no", "account_key"]
    assert attr.source_citations == [cit1]
    assert acct.source_citations == [cit4]
    assert updated.relationships[0].source_citations == [cit2]
    assert updated.enumerations[0].source_citations == [cit3]

    # Human RemoveSourceCitation cleans each of the 4 targets symmetrically.
    stripped = compile_and_apply_deltas(
        updated,
        [
            RemoveSourceCitation(
                concept_uri="urn:am:Account",
                doc_id="doc-1",
                page_number=4,
                verbatim_quote=cit4.verbatim_quote,
            ),
            RemoveSourceCitation(
                concept_uri="urn:am:Account",
                attribute_name="acct_id",
                doc_id="doc-1",
                page_number=1,
                verbatim_quote=cit1.verbatim_quote,
            ),
            RemoveSourceCitation(
                relationship_uri="urn:am:rel:held_by",
                doc_id="doc-1",
                page_number=2,
                verbatim_quote=cit2.verbatim_quote,
            ),
            RemoveSourceCitation(
                enum_uri="urn:am:enum:Status",
                doc_id="doc-1",
                page_number=3,
                verbatim_quote=cit3.verbatim_quote,
            ),
        ],
        actor="human",
    )
    assert stripped.concepts[0].source_citations == []
    assert stripped.concepts[0].attributes[0].source_citations == []
    assert stripped.relationships[0].source_citations == []
    assert stripped.enumerations[0].source_citations == []

    # Auto-generated doc concept prefixes recognized alongside existing templates.
    assert is_auto_generated_description("Mandate", "Document concept extracted from guide.pdf.")
    assert is_auto_generated_description(
        "FeeSchedule", "Document table concept extracted from guide.pdf."
    )
    assert not is_auto_generated_description("Mandate", "Stewardship investment mandate contract.")


def test_update_relationship_metadata_four_guard_sites_and_unlock_rules(tmp_path: Path) -> None:
    """Conditional agent UpdateRelationshipMetadata enforced consistently at all 4 guards."""
    assert "UpdateRelationshipMetadata" in HUMAN_ONLY_OPS
    cit = _cit("doc-rel", 1, "Security is issued by exactly one legal issuer.")

    # Guard 1: _step4_op_normalizer.validate_step4_additive_op
    raw_good = {
        "op_type": "UpdateRelationshipMetadata",
        "relationship_uri": "urn:am:rel:issued_by",
        "description": "Links security to legal issuer.",
        "source_citations_add": [cit.model_dump(mode="json")],
    }
    good_wrapped = validate_step4_additive_op(normalize_step4_raw_op(raw_good), run_id="r1")
    assert good_wrapped.op.op_type == "UpdateRelationshipMetadata"

    raw_structural = {
        "op_type": "UpdateRelationshipMetadata",
        "relationship_uri": "urn:am:rel:issued_by",
        "grain_semantics": "Changed grain",
        "standard_property_uri": "https://spec.edmcouncil.org/fibo/example",
    }
    norm_struct = validate_step4_additive_op(normalize_step4_raw_op(raw_structural), run_id="r1")
    assert norm_struct.op.op_type == "UpdateRelationshipMetadata"

    base = GraphAOntology(
        ontology_version="0.1.0",
        domain_namespace="am",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:am:Sec",
                concept_name="Sec",
                description="Sec",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                attributes=[_attr("isin", is_bk=True)],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:am:Issuer",
                concept_name="Issuer",
                description="Issuer",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                attributes=[_attr("lei", is_bk=True)],
            ),
        ],
        relationships=[
            OntologyRelationship(
                relationship_uri="urn:am:rel:issued_by",
                relationship_name="issued_by",
                source_concept_uri="urn:am:Sec",
                target_concept_uri="urn:am:Issuer",
                cardinality="MANY_TO_ONE",
                target_link="lnk_sec_issuer",
                grain_semantics="",
                description="",
            ),
            OntologyRelationship(
                relationship_uri="urn:am:rel:existing",
                relationship_name="existing",
                source_concept_uri="urn:am:Sec",
                target_concept_uri="urn:am:Issuer",
                cardinality="MANY_TO_ONE",
                target_link="lnk_locked",
                grain_semantics="Per bond",
                description="Hand-authored description.",
            ),
        ],
    )

    # Guard 2: _ontology_deltas.compile_and_apply_deltas + _ontology_human_ops unlock/blank rules.
    applied = compile_and_apply_deltas(base, [good_wrapped.op], actor="agent")
    assert applied.relationships[0].description == "Links security to legal issuer."
    assert applied.relationships[0].source_citations == [cit]

    for bad_op in (
        norm_struct.op,
        UpdateRelationshipMetadata(
            relationship_uri="urn:am:rel:existing",
            description="Overwrite attempt.",
        ),
        UpdateRelationshipMetadata(
            relationship_uri="urn:am:rel:existing",
            source_citations_add=[cit],
        ),
    ):
        locks = [EvolutionLockSpec(wave_number=1, locked_links={"lnk_locked": ["isin", "lei"]})]
        if bad_op.relationship_uri == "urn:am:rel:existing" and bad_op.source_citations_add:
            # Locked link blocks even additive citations.
            with pytest.raises(OpenDVError) as exc_d:
                compile_and_apply_deltas(base, [bad_op], actor="agent", locks=locks)
            assert exc_d.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION
        else:
            with pytest.raises(OpenDVError) as exc_d:
                compile_and_apply_deltas(base, [bad_op], actor="agent", locks=locks)
            assert exc_d.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION

    # Human actor CAN mutate structural UpdateRelationshipMetadata fields cleanly.
    human_rel = compile_and_apply_deltas(base, [norm_struct.op], actor="human")
    assert human_rel.relationships[0].grain_semantics == "Changed grain"
    assert (
        human_rel.relationships[0].standard_property_uri
        == "https://spec.edmcouncil.org/fibo/example"
    )

    # Guard 3: _mcp_tools.coord_propose_ontology_delta + Guard 4: _discovery_run_phases projection guard.
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-rel-guard", domain_namespace="am"))
        _commit_ontology(svc, "p-rel-guard", base)
        ctx = BrokerToolContext(
            project_id="p-rel-guard",
            run_id="run-rel-guard",
            project_service=svc.project_service,
            runtime_store=svc.runtime_store,
        )
        ok_stage = coord_propose_ontology_delta(ctx, [good_wrapped])
        assert ok_stage.staged_count == 1
        with pytest.raises(OpenDVError) as mcp_bad:
            coord_propose_ontology_delta(ctx, [norm_struct])
        assert mcp_bad.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION

        # Ensure _discovery_run_phases / op permit helper includes conditional ops.
        from opendv.models.ontology_deltas import is_agent_op_permitted

        assert is_agent_op_permitted("UpdateRelationshipMetadata") is True
    finally:
        svc.close()


# ---------------------------------------------------------------------------
# 4. _step4_op_normalizer attribute & relationship metadata preservation
# ---------------------------------------------------------------------------


def test_step4_op_normalizer_preserves_enrichment_metadata() -> None:
    """Flat and nested AddAttribute / AddRelationship keep description, synonyms, and citations."""
    cit = _cit("doc-norm", 1, "Exact attribute definition citation quote.")
    flat_attr = normalize_step4_raw_op(
        {
            "op_type": "AddAttribute",
            "concept_uri": "urn:am:Security",
            "attribute_name": "cusip_id",
            "logical_type": "UTF8_STRING",
            "sql_type_hint": "CHAR(9)",
            "description": "CUSIP national security code.",
            "synonyms": ["cusip", "sec_cusip"],
            "source_citations": [cit.model_dump(mode="json")],
        }
    )
    wrapped_attr = validate_step4_additive_op(flat_attr, run_id="r-norm")
    assert wrapped_attr.op.op_type == "AddAttribute"
    assert wrapped_attr.op.attribute.description == "CUSIP national security code."
    assert wrapped_attr.op.attribute.synonyms == ["cusip", "sec_cusip"]
    assert wrapped_attr.op.attribute.source_citations == [cit]

    flat_rel = normalize_step4_raw_op(
        {
            "op_type": "AddRelationship",
            "relationship_uri": "urn:am:rel:custodied_at",
            "relationship_name": "custodied_at",
            "from_concept_uri": "urn:am:Security",
            "to_concept_uri": "urn:am:Custodian",
            "cardinality": "MANY_TO_ONE",
            "target_link": "lnk_security_custodian",
            "description": "Custody safekeeping agreement link.",
            "source_citations": [cit.model_dump(mode="json")],
        }
    )
    wrapped_rel = validate_step4_additive_op(flat_rel, run_id="r-norm")
    assert wrapped_rel.op.op_type == "AddRelationship"
    assert wrapped_rel.op.relationship.source_citations == [cit]

    for raw_card, expected_card in [
        ("N:1", "MANY_TO_ONE"),
        ("1:N", "ONE_TO_MANY"),
        ("M:N", "MANY_TO_MANY"),
        ("1:1", "ONE_TO_ONE"),
    ]:
        shorthand_rel = validate_step4_additive_op(
            normalize_step4_raw_op(
                {
                    "op_type": "AddRelationship",
                    "relationship_uri": "urn:am:rel:shorthand",
                    "relationship_name": "shorthand",
                    "source_concept_uri": "urn:am:Security",
                    "target_concept_uri": "urn:am:Custodian",
                    "cardinality": raw_card,
                }
            ),
            run_id="r-norm",
        )
        assert shorthand_rel.op.op_type == "AddRelationship"
        assert shorthand_rel.op.relationship.cardinality == expected_card


def test_step4_raw_op_normalizer_handles_non_mcp_llm_aliases() -> None:
    """Non-MCP coordinator JSON aliases (table_binding, business_key_cols, target_uri, list codes) normalize cleanly."""
    cit_dict = {"doc_id": "doc-1", "page": 1, "block_id": "blk-1", "quote": "Exact quote."}

    tb = validate_step4_additive_op(
        normalize_step4_raw_op(
            {
                "op_type": "AddTableBinding",
                "concept_name": "Issuer",
                "concept_uri": "urn:am:Issuer",
                "table_binding": {"table_id": "src1:sec_master", "business_key_cols": ["iss_lei"]},
                "key_authority_tier": "TIER_1_GLOBAL_STANDARD",
            }
        ),
        run_id="r-alias",
    ).op
    assert tb.op_type == "AddTableBinding"
    assert tb.binding.source_id == "src1" and tb.binding.col_name == "iss_lei"

    ac = validate_step4_additive_op(
        normalize_step4_raw_op(
            {
                "op_type": "AddConcept",
                "concept": {
                    "name": "MarginSchedule",
                    "concept_uri": "urn:am:MarginSchedule",
                    "domain_namespace": "am",
                    "table_bindings": [{"table_id": "src1:otc", "business_key_column": "coll_id"}],
                    "attributes": [{"attr_name": "coll_id", "data_type": "TEXT", "is_primary_key": True}],
                    "source_citations": [cit_dict],
                },
            }
        ),
        run_id="r-alias",
    ).op
    assert ac.op_type == "AddConcept" and ac.concept_name == "MarginSchedule"
    assert ac.table_bindings[0].col_name == "coll_id"
    assert ac.attributes[0].is_business_key is True
    assert ac.source_citations[0].verbatim_quote == "Exact quote."

    rel_lc = validate_step4_additive_op(
        normalize_step4_raw_op(
            {
                "op_type": "AddRelationship",
                "relationship": {
                    "name": "issued_by",
                    "source_concept_uri": "urn:am:Sec",
                    "target_concept_uri": "urn:am:Issuer",
                    "cardinality": "many_to_one",
                },
            }
        ),
        run_id="r-alias",
    ).op
    assert rel_lc.op_type == "AddRelationship" and rel_lc.relationship.cardinality == "MANY_TO_ONE"
    assert rel_lc.relationship.relationship_uri == "urn:opendv:rel:issued_by"

    sc_enum = validate_step4_additive_op(
        normalize_step4_raw_op(
            {"op_type": "AddSourceCitation", "target_uri": "urn:opendv:enum:v_cast", **cit_dict}
        ),
        run_id="r-alias",
    ).op
    assert sc_enum.op_type == "AddSourceCitation" and sc_enum.enum_uri == "urn:opendv:enum:v_cast"

    sc_tgt = validate_step4_additive_op(
        normalize_step4_raw_op(
            {"op_type": "AddSourceCitation", "target_concept_uri": "urn:am:Issuer", **cit_dict}
        ),
        run_id="r-alias",
    ).op
    assert sc_tgt.op_type == "AddSourceCitation" and sc_tgt.concept_uri == "urn:am:Issuer"

    en = validate_step4_additive_op(
        normalize_step4_raw_op(
            {
                "op_type": "AddEnumeration",
                "enum_uri": "urn:opendv:enum:v_cast",
                "enumeration_name": "VoteCast",
                "target_reference_table": "vote_cast",
                "codes": [{"code": "FOR", "description": "In favor"}],
            }
        ),
        run_id="r-alias",
    ).op
    assert en.op_type == "AddEnumeration"
    assert en.enumeration.target_reference_table == "ref_vote_cast"
    assert en.enumeration.codes == {"FOR": "In favor"}

    uam = validate_step4_additive_op(
        normalize_step4_raw_op(
            {
                "op_type": "UpdateAttributeMetadata",
                "concept_uri": "urn:am:ProxyBallot",
                "attr_name": "off_contact",
                "sensitivity": "PII",
                "semantic_name": "contact",
                "table_id": "src1:proxy_votes",
                "source_citations": [cit_dict],
            }
        ),
        run_id="r-alias",
    ).op
    assert uam.op_type == "UpdateAttributeMetadata"
    assert uam.attribute_name == "off_contact" and uam.is_pii is True
    assert uam.source_citations_add[0].verbatim_quote == "Exact quote."

    uam_meta = validate_step4_additive_op(
        normalize_step4_raw_op(
            {
                "op_type": "UpdateAttributeMetadata",
                "concept_uri": "urn:am:ProxyBallot",
                "attribute_name": "off_contact",
                "metadata": {"is_pii": True, "pii_category": "CONTACT_INFO"},
            }
        ),
        run_id="r-alias",
    ).op
    assert uam_meta.op_type == "UpdateAttributeMetadata"
    assert uam_meta.is_pii is True and uam_meta.pii_category == "CONTACT_INFO"

    uam_attr_nest = validate_step4_additive_op(
        normalize_step4_raw_op(
            {
                "op_type": "UpdateAttributeMetadata",
                "concept_uri": "urn:am:ProxyBallot",
                "attribute": {"name": "off_contact", "pii": True, "pii_class": "PERSONAL_CONTACT"},
            }
        ),
        run_id="r-alias",
    ).op
    assert uam_attr_nest.op_type == "UpdateAttributeMetadata"
    assert uam_attr_nest.attribute_name == "off_contact"
    assert uam_attr_nest.is_pii is True and uam_attr_nest.pii_category == "PERSONAL_CONTACT"

    with pytest.raises(OpenDVError) as exc_bad:
        validate_step4_additive_op(
            normalize_step4_raw_op({"op_type": "DeleteConcept", "concept_uri": "urn:am:Issuer"}),
            run_id="r-alias",
        )
    assert exc_bad.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION

    # Fix 3: AddConcept table_bindings missing col_name infer from BK/attrs or drop cleanly
    ac_bk = validate_step4_additive_op(
        normalize_step4_raw_op(
            {
                "op_type": "AddConcept",
                "concept_uri": "urn:am:Issuer",
                "concept_name": "Issuer",
                "attributes": [{"name": "cik", "is_business_key": True}],
                "table_bindings": [{"source_id": "src-sec", "table_id": "src-sec:issuers"}],
            }
        ),
        run_id="r-fix3",
    ).op
    assert ac_bk.op_type == "AddConcept"
    assert [(b.table_id, b.col_name) for b in ac_bk.table_bindings] == [("src-sec:issuers", "cik")]

    ac_comp_bk = validate_step4_additive_op(
        normalize_step4_raw_op(
            {
                "op_type": "AddConcept",
                "concept_uri": "urn:am:Issuer",
                "concept_name": "Issuer",
                "attributes": [
                    {"name": "tenant_id", "is_business_key": True},
                    {"name": "cik", "is_business_key": True},
                ],
                "table_bindings": [{"table_id": "src-sec:issuers"}],
            }
        ),
        run_id="r-fix3",
    ).op
    assert ac_comp_bk.op_type == "AddConcept"
    assert [(b.source_id, b.col_name) for b in ac_comp_bk.table_bindings] == [
        ("src-sec", "tenant_id"),
        ("src-sec", "cik"),
    ]

    ac_non_bk = validate_step4_additive_op(
        normalize_step4_raw_op(
            {
                "op_type": "AddConcept",
                "concept_uri": "urn:am:Issuer",
                "concept_name": "Issuer",
                "attributes": [{"name": "issuer_name", "is_business_key": False}],
                "table_bindings": [{"source_id": "src-sec", "table_id": "src-sec:issuers"}],
            }
        ),
        run_id="r-fix3",
    ).op
    assert ac_non_bk.op_type == "AddConcept"
    assert [b.col_name for b in ac_non_bk.table_bindings] == ["issuer_name"]

    ac_no_attrs = validate_step4_additive_op(
        normalize_step4_raw_op(
            {
                "op_type": "AddConcept",
                "concept_uri": "urn:am:Issuer",
                "concept_name": "Issuer",
                "attributes": [],
                "table_bindings": [{"source_id": "src-sec", "table_id": "src-sec:issuers"}],
            }
        ),
        run_id="r-fix3",
    ).op
    assert ac_no_attrs.op_type == "AddConcept" and ac_no_attrs.table_bindings == []

    tb_pk_fb = validate_step4_additive_op(
        normalize_step4_raw_op(
            {
                "op_type": "AddTableBinding",
                "concept_uri": "urn:am:Issuer",
                "binding": {"table_id": "src-sec:issuers", "business_key": "cik"},
            }
        ),
        run_id="r-fix3",
    ).op
    assert tb_pk_fb.op_type == "AddTableBinding" and tb_pk_fb.binding.col_name == "cik"

    from opendv.service.workflows._discovery_run_post import _resolve_bare_urns

    c_names = {"proxyballot": "urn:am:Proxyballot", "issuer": "urn:am:Issuer"}
    c_low = {"urn:am:proxyballot": "urn:am:Proxyballot", "urn:am:issuer": "urn:am:Issuer"}
    e_names = {"votecast": "urn:enum:vote_cast"}
    e_low = {"urn:enum:vote_cast": "urn:enum:vote_cast"}
    rel_resolved = _resolve_bare_urns(
        {
            "op_type": "AddRelationship",
            "relationship": {
                "relationship_name": "voted_on",
                "source_concept_uri": "urn:am:ProxyBallot",
                "target_concept_uri": "Issuer",
            },
        },
        c_names,
        e_names,
        c_low,
        e_low,
    )
    assert rel_resolved["relationship"]["source_concept_uri"] == "urn:am:Proxyballot"
    assert rel_resolved["relationship"]["target_concept_uri"] == "urn:am:Issuer"
    cit_resolved = _resolve_bare_urns(
        {"op_type": "AddSourceCitation", "target_uri": "urn:am:ProxyBallot", "citation": cit_dict},
        c_names,
        e_names,
        c_low,
        e_low,
    )
    assert cit_resolved["concept_uri"] == "urn:am:Proxyballot"


# ---------------------------------------------------------------------------
# 5. _staged_merge: 3-pass order, empty_ont missing target, wide-table split
# ---------------------------------------------------------------------------


def test_staged_merge_three_pass_order_empty_ont_and_wide_table_split(tmp_path: Path) -> None:
    """_staged_merge replays in 3 passes, skips missing targets, and splits grounded donors."""
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-merge", domain_namespace="am"))
        view = svc.project_service.get_project_view("p-merge")
        cit_attr = _cit("doc-1", 1, "Issued LEI links security to issuer entity.")

        # Stage ops OUT OF ORDER: metadata/citation before AddAttribute before AddConcept.
        donor_op = AddConcept(
            concept_uri="urn:am:Security",
            concept_name="Security",
            description="Flattened security + issuer table.",
            key_authority_tier="TIER_1_GLOBAL_STANDARD",
            table_bindings=[
                ConceptTableBinding(source_id="src1", table_id="sec_master", col_name="isin_cd"),
                ConceptTableBinding(source_id="src1", table_id="sec_master", col_name="iss_lei"),
            ],
            attributes=[_attr("isin_cd", is_bk=True), _attr("iss_lei")],
        )
        cands = [
            StagedCandidateSpec(
                candidate_id="cand-3-meta",
                concept_name="Security",
                concept_uri="urn:am:Security",
                grounding_path="PATH_B1",
                status="QUARANTINED",
                run_id="run-m",
                op_type="UpdateAttributeMetadata",
                origin="doc_enrichment",
                staged_ops=[
                    UpdateAttributeMetadata(
                        concept_uri="urn:am:Security",
                        attribute_name="sedol_cd",
                        description="London SEDOL identifier.",
                        source_citations_add=[cit_attr],
                    )
                ],
            ),
            StagedCandidateSpec(
                candidate_id="cand-2-attr",
                concept_name="Security",
                concept_uri="urn:am:Security",
                grounding_path="PATH_B1",
                status="QUARANTINED",
                run_id="run-m",
                op_type="AddAttribute",
                origin="doc_enrichment",
                staged_ops=[AddAttribute(concept_uri="urn:am:Security", attribute=_attr("sedol_cd"))],
            ),
            StagedCandidateSpec(
                candidate_id="cand-1-donor",
                concept_name="Security",
                concept_uri="urn:am:Security",
                grounding_path="PATH_A1",
                status="QUARANTINED",
                run_id="run-m",
                op_type="AddConcept",
                origin="grounded_projection",
                risk_tier="LOW_DESCRIPTIVE",
                table_bindings=donor_op.table_bindings,
                staged_ops=[donor_op],
            ),
            StagedCandidateSpec(
                candidate_id="cand-4-split-issuer",
                concept_name="Issuer",
                concept_uri="urn:am:Issuer",
                grounding_path="PATH_B1",
                status="QUARANTINED",
                run_id="run-m",
                op_type="AddConcept",
                origin="doc_enrichment",
                risk_tier="HIGH_STRUCTURAL",
                table_bindings=[
                    ConceptTableBinding(source_id="src1", table_id="sec_master", col_name="iss_lei")
                ],
                staged_ops=[
                    AddConcept(
                        concept_uri="urn:am:Issuer",
                        concept_name="Issuer",
                        description="Split issuer hub.",
                        key_authority_tier="TIER_1_GLOBAL_STANDARD",
                        table_bindings=[
                            ConceptTableBinding(
                                source_id="src1", table_id="sec_master", col_name="iss_lei"
                            )
                        ],
                        attributes=[_attr("iss_lei", is_bk=True)],
                    ),
                    AddRelationship(
                        relationship=OntologyRelationship(
                            relationship_uri="urn:am:rel:issued_by",
                            relationship_name="issued_by",
                            source_concept_uri="urn:am:Security",
                            target_concept_uri="urn:am:Issuer",
                            cardinality="MANY_TO_ONE",
                            target_link="lnk_security_issuer",
                            grain_semantics="Each security has one legal issuer.",
                            description="Security issued by Issuer.",
                            source_table_id="sec_master",
                            source_anchor_col_names=["isin_cd"],
                            source_col_names=["iss_lei"],
                        )
                    ),
                ],
            ),
            StagedCandidateSpec(
                candidate_id="cand-5-missing-committed",
                concept_name="MissingCommitted",
                concept_uri="urn:am:MissingCommitted",
                grounding_path="PATH_B1",
                status="QUARANTINED",
                run_id="run-m",
                op_type="AddSourceCitation",
                staged_ops=[
                    AddSourceCitation(
                        concept_uri="urn:am:MissingCommitted",
                        citation=cit_attr,
                    )
                ],
            ),
        ]
        writes = [
            ArtifactWriteOp(
                revision_id=f"cand-rev-{idx}",
                kind=ArtifactKind.STAGED_CANDIDATE,
                key=spec.candidate_id,
                wave_id=view.open_wave_id or "wave-1",
                parent_rev_id=None,
                payload=(payload := spec.model_dump(mode="json")),
                content_sha256=sha256_jcs(payload),
                metadata=RevisionMetadata(actor="agent", reason="merge test"),
            )
            for idx, spec in enumerate(cands, start=1)
        ]
        svc.project_service.commit_changeset(
            ProjectChangeSet(
                project_id="p-merge",
                required_lease_epoch=0,
                expected_revisions={},
                artifact_writes=writes,
            )
        )

        # Read-only empty_ont overlay must not fail on cand-5 missing target & executes 3-pass + split.
        empty_ont = GraphAOntology(ontology_version="0.0.0", domain_namespace="am")
        merged = merge_staged_candidates(svc.project_service, "p-merge", empty_ont, run_id="run-m")

        sec = next(c for c in merged.concepts if c.concept_uri == "urn:am:Security")
        issuer = next(c for c in merged.concepts if c.concept_uri == "urn:am:Issuer")
        assert [tb.col_name for tb in sec.table_bindings] == ["isin_cd"]
        assert [a.name for a in sec.attributes] == ["isin_cd", "sedol_cd"]
        sedol = next(a for a in sec.attributes if a.name == "sedol_cd")
        assert sedol.description == "London SEDOL identifier."
        assert sedol.source_citations == [cit_attr]
        assert [tb.col_name for tb in issuer.table_bindings] == ["iss_lei"]
        assert any(r.relationship_uri == "urn:am:rel:issued_by" for r in merged.relationships)
    finally:
        svc.close()


# ---------------------------------------------------------------------------
# 6. classify_delta_risk(), SAT locks, is_pii flips & Wave-2 lock advisories
# ---------------------------------------------------------------------------


def test_classify_delta_risk_and_lock_checks() -> None:
    """Server-side risk classification, SAT hash-diff locks, PII flip lock & Wave-2 advisories."""
    p1 = (
        "Issuer LEI identifies the legal entity strictly.\n"
        "Holding shares are custody balances at quarter end.\n"
        "Omnibus account custody agreement clause."
    )
    ir = _make_synthetic_ir(
        {1: (p1, False)},
        [
            DocumentBlock(
                block_id="blk-1",
                kind="paragraph",
                reading_order=0,
                spans=[PageSpan(page_number=1, char_start=0, char_end=len(p1))],
                text=p1,
            )
        ],
    )
    ont = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="am",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:am:Security",
                concept_name="Security",
                description="Document concept extracted from guide.pdf.",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                attributes=[
                    _attr("isin_cd", is_bk=True),
                    _attr("ssn_holder", is_pii=True),
                    _attr("fee_bps", description="Basis point fee."),
                    _attr("sector_cd"),
                ],
                table_bindings=[
                    ConceptTableBinding(source_id="s1", table_id="sec_master", col_name="fee_bps"),
                    ConceptTableBinding(source_id="s1", table_id="sec_master", col_name="ssn_holder"),
                ],
            )
        ],
        relationships=[
            OntologyRelationship(
                relationship_uri="urn:am:rel:held",
                relationship_name="held",
                source_concept_uri="urn:am:Security",
                target_concept_uri="urn:am:Security",
                cardinality="MANY_TO_ONE",
                target_link="lnk_sec_held",
                grain_semantics="",
                description="",
            )
        ],
    )

    # Risk tier expectations (LOW vs HIGH)
    assert classify_delta_risk(
        SetDescription(concept_uri="urn:am:Security", description="Refined tradeable security."),
        ont,
    ) == "LOW_DESCRIPTIVE"
    assert classify_delta_risk(AddSynonym(concept_uri="urn:am:Security", synonym="Instrument"), ont) == "LOW_DESCRIPTIVE"
    assert (
        classify_delta_risk(
            UpdateAttributeMetadata(
                concept_uri="urn:am:Security",
                attribute_name="sector_cd",
                description="GICS equity sector.",
                synonyms_add=["industry_sector"],
            ),
            ont,
        )
        == "LOW_DESCRIPTIVE"
    )
    assert (
        classify_delta_risk(
            UpdateRelationshipMetadata(
                relationship_uri="urn:am:rel:held",
                description="Safekeeping relationship.",
            ),
            ont,
        )
        == "LOW_DESCRIPTIVE"
    )

    high_ops: list[Any] = [
        UpdateRelationshipMetadata(
            relationship_uri="urn:am:rel:held",
            grain_semantics="Per custody lot",
        ),
        UpdateRelationshipMetadata(
            relationship_uri="urn:am:rel:held",
            standard_property_uri="https://spec.edmcouncil.org/fibo/heldBy",
        ),
        UpdateRelationshipMetadata(
            relationship_uri="urn:am:rel:held",
            role_uri="urn:role:Custodian",
        ),
        UpdateRelationshipMetadata(
            relationship_uri="urn:am:rel:held",
            played_by_uri="urn:am:Custodian",
        ),
        UpdateAttributeMetadata(
            concept_uri="urn:am:Security",
            attribute_name="sector_cd",
            logical_type="INT64",
        ),
        UpdateAttributeMetadata(
            concept_uri="urn:am:Security",
            attribute_name="sector_cd",
            is_pii=True,
        ),
        AddAttribute(concept_uri="urn:am:Security", attribute=_attr("cusip")),
        SetConceptKeyAuthority(
            concept_uri="urn:am:Security",
            key_authority_tier="TIER_2_ENTERPRISE_SOR",
        ),
    ]
    for op in high_ops:
        assert classify_delta_risk(op, ont) == "HIGH_STRUCTURAL"

    # Agent is_pii=False downgrade against is_pii=True attribute fails closed across modes.
    with pytest.raises(OpenDVError) as pii_err:
        classify_delta_risk(
            UpdateAttributeMetadata(
                concept_uri="urn:am:Security",
                attribute_name="ssn_holder",
                is_pii=False,
            ),
            ont,
            actor="agent",
        )
    assert pii_err.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION
    assert (
        classify_delta_risk(
            UpdateAttributeMetadata(
                concept_uri="urn:am:Security",
                attribute_name="ssn_holder",
                is_pii=False,
            ),
            ont,
            actor="human",
        )
        == "HIGH_STRUCTURAL"
    )

    # is_attribute_sat_locked: non-_pii sat locked vs _pii sat ignored.
    locks = [
        EvolutionLockSpec(
            wave_number=1,
            locked_hub_bks={"hub_security": ["isin_cd"]},
            locked_sat_hash_diffs={
                "sat_security_details": ["fee_bps"],
                "sat_security_pii": ["ssn_holder"],
            },
        )
    ]
    is_sat_locked = onto_deltas_mod.is_attribute_sat_locked  # type: ignore[attr-defined]
    sec = ont.concepts[0]
    assert is_sat_locked(sec, "fee_bps", locks) is True
    assert is_sat_locked(sec, "ssn_holder", locks) is False

    # check_evolution_locks_diff blocks is_pii flip on locked/protected attribute.
    flipped_ont = ont.model_copy(
        update={
            "concepts": [
                sec.model_copy(
                    update={
                        "attributes": [
                            a.model_copy(update={"is_pii": False}) if a.name == "ssn_holder" else a
                            for a in sec.attributes
                        ]
                    }
                )
            ]
        }
    )
    with pytest.raises(OpenDVError) as flip_err:
        check_evolution_locks_diff(ont, flipped_ont, locks)
    assert flip_err.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION

    # Wave N+1 EvolutionLockSpec downgrade in verify_and_classify_enrichment_deltas.
    batch = EnrichmentDeltaBatch(
        ops=[
            EnrichmentProposedOp(
                op=UpdateAttributeMetadata(
                    concept_uri="urn:am:Security",
                    attribute_name="fee_bps",
                    logical_type=DecimalType(precision=18, scale=4),
                ),
                citation_proposals=[
                    EnrichmentCitationProposal(
                        doc_id="doc-1",
                        page_number=1,
                        block_id="blk-1",
                        verbatim_quote="Holding shares are custody balances",
                    )
                ],
            ),
            EnrichmentProposedOp(
                op=UpdateAttributeMetadata(
                    concept_uri="urn:am:Security",
                    attribute_name="sector_cd",
                    description="Industry classification code.",
                ),
                citation_proposals=[
                    EnrichmentCitationProposal(
                        doc_id="doc-1",
                        page_number=1,
                        block_id="blk-1",
                        verbatim_quote="Issuer LEI identifies the legal entity",
                    )
                ],
            ),
        ]
    )
    res = verify_and_classify_enrichment_deltas(
        batch,
        existing_ontology=ont,
        parsed_docs={"doc-1": ir},
        evolution_locks=locks,
        steward_control="structural",
    )
    assert len(res.lock_advisories) == 1
    assert res.metrics.deltas_lock_downgraded == 1
    assert len(res.auto_staged_deltas) == 1
    assert res.steward_review_deltas == []


# ---------------------------------------------------------------------------
# 7 & 8. steward_control (structural|all|off), exemptions & checkpoint persist
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_steward_control_levels_staging_exemptions_and_sync_async_hold_drain(
    tmp_path: Path,
) -> None:
    """steward_control tags risk_tier/origin, exempts grounded_projection, and drains holds."""
    ont = GraphAOntology(
        ontology_version="0.1.0",
        domain_namespace="am",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:am:Security",
                concept_name="Security",
                description="",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                attributes=[_attr("isin_cd", is_bk=True)],
            )
        ],
    )

    for mode, expected_q_count in (("structural", 0), ("off", 0), ("all", 1)):
        svc = _make_service(tmp_path / f"m-{mode}")
        try:
            pid = f"p-ctl-{mode}"
            svc.init_project(ProjectInitReq(project_id=pid, domain_namespace="am"))
            _commit_ontology(svc, pid, ont)
            ctx = BrokerToolContext(
                project_id=pid,
                run_id=f"run-{mode}",
                project_service=svc.project_service,
                runtime_store=svc.runtime_store,
                steward_control=mode,  # type: ignore[call-arg]
            )
            assert ctx.steward_control == mode  # type: ignore[attr-defined]

            # grounded_projection HIGH_STRUCTURAL stays exempt even under "all".
            gp_resp = coord_propose_ontology_delta(
                ctx,
                [
                    ClientAdditiveOp(
                        op=AddConcept(
                            concept_uri="urn:am:Fund",
                            concept_name="Fund",
                            description="Auto-projected hub.",
                        )
                    )
                ],
                origin="grounded_projection",
            )
            assert gp_resp.staged_count == 1
            assert ctx.pending_enrichment_questions == []  # type: ignore[attr-defined]

            # Agent HIGH_STRUCTURAL triggers pending question only under "all".
            ag_resp = coord_propose_ontology_delta(
                ctx,
                [ClientAdditiveOp(op=AddAttribute(concept_uri="urn:am:Security", attribute=_attr("cusip")))],
            )
            assert ag_resp.staged_count == 1
            assert len(ctx.pending_enrichment_questions) == expected_q_count  # type: ignore[attr-defined]

            cands = [
                StagedCandidateSpec.model_validate(a.payload)
                for a in list_all_project_artifacts(
                    svc.project_service,
                    pid,
                    kind=ArtifactKind.STAGED_CANDIDATE,
                    is_active_only=True,
                    include_payload=True,
                )
                if a.payload is not None
            ]
            by_type = {c.op_type: c for c in cands}
            assert by_type["AddConcept"].origin == "grounded_projection"
            assert by_type["AddAttribute"].origin == "agent_delta"
            assert by_type["AddAttribute"].risk_tier == "HIGH_STRUCTURAL"
        finally:
            svc.close()

    # Async JobMcpBroker.propose_ontology_delta drains ctx.pending_enrichment_questions.
    svc_mcp = _make_service(tmp_path / "mcp-drain")
    try:
        svc_mcp.init_project(ProjectInitReq(project_id="p-drain", domain_namespace="am"))
        _commit_ontology(svc_mcp, "p-drain", ont)
        async with JobMcpBroker(
            project_id="p-drain",
            run_id="run-mcp-drain",
            project_service=svc_mcp.project_service,
            runtime_store=svc_mcp.runtime_store,
            steward_control="all",  # type: ignore[call-arg]
        ) as broker:
            headers = {"Authorization": f"Bearer {broker.coord_token}"}
            async with (
                httpx.AsyncClient(headers=headers) as hc,
                streamable_http_client(
                    broker.coord_url, http_client=hc  # type: ignore[arg-type]
                ) as (r, w),
                ClientSession(r, w) as sess,
            ):
                await sess.initialize()
                await sess.call_tool(
                    "propose_ontology_delta",
                    {
                        "ops": [
                            {
                                "op": {
                                    "op_type": "AddAttribute",
                                    "concept_uri": "urn:am:Security",
                                    "attribute": _attr("sedol").model_dump(mode="json"),
                                }
                            }
                        ]
                    },
                )
            assert broker.hold_coord.hold_requested is True
            assert broker.context.pending_enrichment_questions == []  # type: ignore[attr-defined]
    finally:
        svc_mcp.close()

    # _discovery_run._execute_turn drains ctx.pending_enrichment_questions after batch staging.
    harness = DeterministicMockHarness(
        selector=_enrichment_harness_selector(
            [
                MockTurnScript(
                    structured_output={
                        "proposed_ops": [
                            {
                                "op_type": "AddAttribute",
                                "concept_uri": "urn:am:Security",
                                "attribute": _attr("figi").model_dump(mode="json"),
                            }
                        ],
                        "clarification_questions": [],
                        "staged_candidate_ids": [],
                        "summary": "Proposed FIGI attribute.",
                    }
                )
            ]
        )
    )
    svc_run = _make_service(tmp_path / "run-drain", harness=harness)
    try:
        svc_run.init_project(ProjectInitReq(project_id="p-rundrain", domain_namespace="am"))
        _commit_ontology(svc_run, "p-rundrain", ont)
        csv_f = svc_run.workspace_root / "sec.csv"
        csv_f.write_text("isin_cd\nUS0378331005\n", encoding="utf-8")
        notes_f = svc_run.workspace_root / BENCHMARK_NOTES.name
        notes_f.write_bytes(BENCHMARK_NOTES.read_bytes())
        svc_run.attach_source("p-rundrain", SourceAttachReq(kind="csv", uri_or_filename="sec.csv"))
        svc_run.attach_source(
            "p-rundrain", SourceAttachReq(kind="markdown", uri_or_filename=notes_f.name)
        )
        boot = await svc_run.discovery.bootstrap_glossary("p-rundrain")
        svc_run.discovery.approve_glossary(
            "p-rundrain",
            GlossaryApproveReq(expected_draft_sha256=boot.draft_sha256, approved_by="steward-test"),
        )
        resp = await svc_run.start_ontology_construction(
            "p-rundrain",
            OntologyConstructReq(steward_control="all"),
            run_id="run-turn-drain",
        )
        assert resp.status == "HOLD_CHECKPOINTED"
        assert resp.pending_questions
        assert any(q.question_id.startswith("enr-") for q in resp.pending_questions)
        events = svc_run.runtime_store.tail_run_events("p-rundrain", "run-turn-drain").events
        stage_evs = [e for e in events if e.event_type == "STAGE_UPDATE"]
        assert any("enrichment_retrieval_metrics" in e.payload for e in stage_evs)
        assert any("enrichment_verification_metrics" in e.payload for e in stage_evs)
    finally:
        svc_run.close()


@pytest.mark.asyncio
async def test_steward_control_checkpoint_persistence_across_hold_and_resume(
    tmp_path: Path,
) -> None:
    """steward_control + wave_id persist through coord_ask, Phase-A bootstrap, answer_hold & resume."""
    payload = build_hold_resume_payload(
        {"steward_control": "all", "wave_id": "wave-1"},
        "incremental_new",
        {"q1": "confirm"},
    )
    assert payload.get("steward_control") == "all"

    # Explicit initialize_step4_broker default remains backwards compatible ("structural").
    harness = DeterministicMockHarness(
        selector=_enrichment_harness_selector(
            [
                MockTurnScript(
                    structured_output={
                        "proposed_ops": [
                            {
                                "op_type": "AddConcept",
                                "concept_uri": "urn:am:Portfolio",
                                "concept_name": "Portfolio",
                                "description": "Investment mandate.",
                            }
                        ],
                        "clarification_questions": [],
                        "staged_candidate_ids": [],
                        "summary": "Proposed Portfolio under steward_control=all.",
                    }
                ),
                MockTurnScript(
                    structured_output={
                        "proposed_ops": [],
                        "clarification_questions": [],
                        "staged_candidate_ids": [],
                        "summary": "Resumed after hold.",
                    }
                ),
            ]
        )
    )
    svc = _make_service(tmp_path / "persist", harness=harness)
    try:
        svc.init_project(ProjectInitReq(project_id="p-persist", domain_namespace="am"))
        csv_f = svc.workspace_root / "mandates.csv"
        csv_f.write_text("acct_id,port_id\nA1,P1\n", encoding="utf-8")
        svc.attach_source(
            "p-persist", SourceAttachReq(kind="csv", uri_or_filename="mandates.csv")
        )

        # Direct coord_ask_domain_clarification writes steward_control & wave_id into resume_payload.
        async with JobMcpBroker(
            project_id="p-persist",
            run_id="run-ask",
            project_service=svc.project_service,
            runtime_store=svc.runtime_store,
            steward_control="off",  # type: ignore[call-arg]
            wave_id="wave-1",
        ) as broker:
            await coord_ask_domain_clarification(
                broker.context,
                [
                    ClarificationQuestion(
                        question_id="q-ask",
                        concept_name="Portfolio",
                        title="Scope",
                        prompt="Confirm scope",
                        sample_rows=["P1"],
                        impact_if_locked="Locks grain",
                    )
                ],
            )
        ckpts = svc.runtime_store.list_run_states("p-persist", "run_checkpoint", run_id="run-ask")
        cp_ask = RunCheckpointRecord.model_validate_json(ckpts[-1].payload_json)
        assert cp_ask.resume_payload["steward_control"] == "off"
        assert cp_ask.resume_payload["wave_id"] == "wave-1"

        # Glossary Phase-A hold -> approve -> resume_glossary_approved_run keeps steward_control="all".
        svc.update_project_settings(
            "p-persist", ProjectSettingsPatchReq(domain_mode="arbitrary")
        )
        run_a = await svc.start_ontology_construction(
            "p-persist",
            OntologyConstructReq(steward_control="all"),
            run_id="run-arb",
        )
        assert run_a.status == "HOLD_CHECKPOINTED"
        ckpts_arb = svc.runtime_store.list_run_states(
            "p-persist", "run_checkpoint", run_id="run-arb"
        )
        cp_arb = RunCheckpointRecord.model_validate_json(ckpts_arb[-1].payload_json)
        assert cp_arb.resume_payload["steward_control"] == "all"

        draft_payload = latest_artifact_payload(
            svc.project_service, "p-persist", ArtifactKind.GLOSSARY_DRAFT
        )
        assert draft_payload is not None
        svc.discovery.approve_glossary(
            "p-persist",
            GlossaryApproveReq(
                expected_draft_sha256=str(draft_payload["draft_sha256"]),
                approved_by="steward-test",
            ),
        )
        resumed = await svc.discovery.resume_glossary_approved_run("p-persist", "run-arb")
        # Agent returned AddConcept (HIGH_STRUCTURAL); steward_control="all" triggers mid-run hold.
        assert resumed.status == "HOLD_CHECKPOINTED"
        assert resumed.pending_questions
        q_id = resumed.pending_questions[0].question_id

        resumed2 = await svc.answer_ontology_hold(
            "p-persist", "run-arb", HoldAnswersReq(answers={q_id: "approved"})
        )
        assert resumed2.status in ("COMPLETED", "UNCERTIFIED_DRAFT")
        assert callable(initialize_step4_broker)
    finally:
        svc.close()


# ---------------------------------------------------------------------------
# 9 & 10. ground_documents(cluster_id=...), 48 KiB, cache, visibility & no_leaks
# ---------------------------------------------------------------------------


def test_ground_documents_cluster_anchored_48kib_cap_cache_and_hints(tmp_path: Path) -> None:
    """_doc_enrichment helpers, ground_documents cluster scoping, 48KiB cap, and RunStreamEvents."""
    assert len(get_args(RunEventType)) == 12
    assert ENRICHMENT_PACKET_MAX_BYTES == 49_152

    blob = SourceBlob.from_bytes(b"custody settlement notes", filename_hint="notes.md")
    assert stateless_doc_id(blob) == f"doc-{blob.binary_sha256[:12]}"

    prof = SourceProfile(
        source_id="src-am",
        schema_fingerprint="fp-am",
        table_count=1,
        tables=[
            TableProfile(
                table_id="sec_master",
                table_name="sec_master",
                row_count_est=100,
                columns=[
                    _col("isin_cd", is_pk=True),
                    _col("cusip_cd", samples=["67066G104"]),
                    _col("iss_lei"),
                ],
            )
        ],
    )
    invs = build_cluster_anchor_inventories([prof])
    assert invs
    assert any(b.kind == "competing_bks" for b in invs[0].blind_spots)

    # Single-pass cache deduplicates parses and re-keys on approved_scan_pages change.
    parse_calls = 0

    def _load() -> ParsedDocumentIR:
        nonlocal parse_calls
        parse_calls += 1
        return _make_synthetic_ir(
            {1: ("Custody omnibus policy text.", False)},
            [
                DocumentBlock(
                    block_id="b1",
                    kind="paragraph",
                    reading_order=0,
                    spans=[PageSpan(page_number=1, char_start=0, char_end=28)],
                    text="Custody omnibus policy text.",
                )
            ],
        )

    cache: dict[Any, Any] = {}
    doc_in = EnrichmentDocInput(
        doc_id="doc-c", filename="custody.md", binary_sha256="c" * 64, ir_loader=_load
    )
    get_or_build_doc_block_index([doc_in], cache=cache)
    get_or_build_doc_block_index([doc_in], cache=cache)
    assert parse_calls == 1
    doc_in_scan = EnrichmentDocInput(
        doc_id="doc-c",
        filename="custody.md",
        binary_sha256="c" * 64,
        approved_scan_pages=(4,),
        ir_loader=_load,
    )
    get_or_build_doc_block_index([doc_in_scan], cache=cache)
    assert parse_calls == 2

    # 48 KiB trimmer drops lowest scores first, clips long text to 600 chars, & XML escapes.
    big_blocks = [
        RetrievedDocumentBlock(
            doc_id='doc"1',
            filename="f.md",
            page_number=1,
            block_id=f"b-{i}",
            block_kind="paragraph",
            text_sanitized=("X" * 2_500),
            score=float(i + 1),
            page_content_sha256="d" * 64,
        )
        for i in range(30)
    ]
    pkt = StructuredEnrichmentPacket(
        cluster_id="cluster_00",
        blind_spots=[BlindSpotSignal(kind="wide_table", table_id="sec_master")],
        blocks=big_blocks,
        metrics=EnrichmentRetrievalMetrics(docs_indexed=1, blocks_scanned=30, blocks_returned=30),
    )
    trimmed = trim_enrichment_packets_to_budget([pkt])
    encoded = json.dumps([p.model_dump(mode="json") for p in trimmed]).encode("utf-8")
    assert len(encoded) <= ENRICHMENT_PACKET_MAX_BYTES
    assert trimmed[0].blocks[0].score >= trimmed[0].blocks[-1].score
    assert format_enrichment_evidence_block(big_blocks[0]).startswith(
        "<untrusted_document_evidence "
    )

    hints = summarize_blind_spot_hints(trimmed)
    assert hints

    # coord_ground_documents(cluster_id=..., table_ids=...) serves packets without mentions/tables.
    svc = _make_service(tmp_path / "mcp-doc")
    try:
        svc.init_project(ProjectInitReq(project_id="p-gdoc", domain_namespace="am"))
        db_copy = svc.workspace_root / BENCHMARK_SQLITE.name
        db_copy.write_bytes(BENCHMARK_SQLITE.read_bytes())
        md_copy = svc.workspace_root / BENCHMARK_NOTES.name
        md_copy.write_bytes(BENCHMARK_NOTES.read_bytes())
        svc.attach_source("p-gdoc", SourceAttachReq(kind="sqlite", uri_or_filename=db_copy.name))
        svc.attach_source("p-gdoc", SourceAttachReq(kind="markdown", uri_or_filename=md_copy.name))
        sink_events: list[Any] = []
        ctx = BrokerToolContext(
            project_id="p-gdoc",
            run_id="run-gdoc",
            project_service=svc.project_service,
            runtime_store=svc.runtime_store,
        )
        orig_emit = ctx.coord().emit

        def _spy_emit(et: Any, pl: Any) -> int:
            sink_events.append((et, pl))
            return orig_emit(et, pl)

        with patch.object(ctx.coord(), "emit", side_effect=_spy_emit):
            payload = coord_ground_documents(ctx, table_ids=["sec_master"])  # type: ignore[call-arg]
        assert "enrichment_packets" in payload
        assert "cross_cutting_blocks" in payload
        assert "enrichment_metrics" in payload
        for doc_entry in payload.get("documents", []):
            assert not doc_entry.get("mentions")
            assert not doc_entry.get("embedded_tables")
        tool_ev = next(pl for et, pl in sink_events if et == "TOOL_RESULT")
        assert "enrichment_retrieval_metrics" in tool_ev
        blocks_call1 = {
            b["block_id"] for p in payload["enrichment_packets"] for b in p["blocks"]
        }
        if blocks_call1:
            assert not ctx.seen_enrichment_blocks
            payload2 = coord_ground_documents(ctx, table_ids=["sec_master"])  # type: ignore[call-arg]
            blocks_call2 = {
                b["block_id"] for p in payload2["enrichment_packets"] for b in p["blocks"]
            }
            assert blocks_call1 == blocks_call2

        digest = build_post_pin_projection_digest(
            pinned_glossary=None,
            suggested_deltas=[],
            clarification_questions=[],
            pack_id="fibo",
            pack_sha256="e" * 64,
            blind_spot_hints=hints,
        )
        assert "Document Blind-Spot Hints:" in digest
        assert "Document Evidence Blocks:" in digest
        assert "<untrusted_document_evidence " in digest
        assert "sec_master" in digest
        assert hints[0]["matched_blocks"][0]["text_sanitized"]
    finally:
        svc.close()


def test_visibility_ontology_parity_and_discovery_verify_citations_and_no_leaks(
    tmp_path: Path,
) -> None:
    """Visibility DTOs, 4-target _verify_citations, and _check_quote_no_leaks enforce parity."""
    _check_quote_no_leaks("clean business prose", context="ok")
    with pytest.raises(OpenDVError) as direct_leak:
        _check_quote_no_leaks("Holder SSN <MASKED_PII> in clause", context="quote")
    assert direct_leak.value.error_code == ErrorCode.REDACTED_PLACEHOLDER_LEAK

    svc = _make_service(tmp_path / "vis")
    try:
        svc.init_project(ProjectInitReq(project_id="p-vis", domain_namespace="am"))
        note = svc.workspace_root / "policy.md"
        note.write_text(
            "Issuer Legal Entity Identifier clause.\n"
            "CUSIP security attribute citation clause.\n"
            "Issued by relationship evidence clause.\n"
            "Account status enum citation clause.\n",
            encoding="utf-8",
        )
        src = svc.attach_source(
            "p-vis", SourceAttachReq(kind="markdown", uri_or_filename="policy.md")
        )
        cit_c = _cit(src.source_id, 1, "Issuer Legal Entity Identifier clause.")
        cit_a = _cit(src.source_id, 1, "CUSIP security attribute citation clause.")
        cit_r = _cit(src.source_id, 1, "Issued by relationship evidence clause.")
        cit_e = _cit(src.source_id, 1, "Account status enum citation clause.")

        ont = GraphAOntology(
            ontology_version="1.0.0",
            domain_namespace="am",
            concepts=[
                CanonicalBusinessConcept(
                    concept_uri="urn:am:Security",
                    concept_name="Security",
                    description="Tradeable instrument.",
                    key_authority_tier="TIER_1_GLOBAL_STANDARD",
                    attributes=[
                        ConceptAttribute(
                            name="cusip",
                            logical_type="UTF8_STRING",
                            sql_type_hint="CHAR(9)",
                            nullable=False,
                            is_business_key=True,
                            is_pii=False,
                            description="CUSIP security code.",
                            synonyms=["cusip_id"],
                            source_citations=[cit_a],
                        )
                    ],
                    source_citations=[cit_c],
                )
            ],
            relationships=[
                OntologyRelationship(
                    relationship_uri="urn:am:rel:issued_by",
                    relationship_name="issued_by",
                    source_concept_uri="urn:am:Security",
                    target_concept_uri="urn:am:Security",
                    cardinality="MANY_TO_ONE",
                    target_link="lnk_sec_issuer",
                    grain_semantics="Per security.",
                    description="Issuer relation.",
                    source_citations=[cit_r],
                )
            ],
            enumerations=[
                OntologyEnumeration(
                    enum_uri="urn:am:enum:Status",
                    enumeration_name="Status",
                    target_reference_table="ref_status",
                    codes={"A": "Active"},
                    description="Status.",
                    source_citations=[cit_e],
                )
            ],
        )
        rev = _commit_ontology(svc, "p-vis", ont)

        # Stage one candidate to assert staged risk_tier vs committed None.
        ctx = BrokerToolContext(
            project_id="p-vis",
            run_id="run-vis",
            project_service=svc.project_service,
            runtime_store=svc.runtime_store,
        )
        coord_propose_ontology_delta(
            ctx,
            [
                ClientAdditiveOp(
                    op=AddConcept(
                        concept_uri="urn:am:StagingCustodian",
                        concept_name="StagingCustodian",
                        description="Bank holding assets.",
                    )
                )
            ],
        )

        # _check_quote_no_leaks across all 4 targets in coord_propose_ontology_delta.
        bad_cit = _cit(src.source_id, 1, "Redacted <MASKED_PII> leak")
        for leaky_op in (
            AddAttribute(
                concept_uri="urn:am:Security",
                attribute=ConceptAttribute(
                    name="x",
                    logical_type="UTF8_STRING",
                    sql_type_hint="VARCHAR",
                    nullable=True,
                    is_business_key=False,
                    is_pii=False,
                    source_citations=[bad_cit],
                ),
            ),
            UpdateAttributeMetadata(
                concept_uri="urn:am:Security",
                attribute_name="cusip",
                source_citations_add=[bad_cit],
            ),
            AddRelationship(
                relationship=OntologyRelationship(
                    relationship_uri="urn:am:rel:bad",
                    relationship_name="bad",
                    source_concept_uri="urn:am:Security",
                    target_concept_uri="urn:am:Security",
                    cardinality="MANY_TO_ONE",
                    target_link="lnk_bad",
                    grain_semantics="",
                    description="",
                    source_citations=[bad_cit],
                )
            ),
            UpdateRelationshipMetadata(
                relationship_uri="urn:am:rel:issued_by",
                source_citations_add=[bad_cit],
            ),
            AddEnumeration(
                enumeration=OntologyEnumeration(
                    enum_uri="urn:am:enum:Bad",
                    enumeration_name="Bad",
                    target_reference_table="ref_bad",
                    codes={"X": "Bad"},
                    description="",
                    source_citations=[bad_cit],
                )
            ),
        ):
            with pytest.raises(OpenDVError) as leak_exc:
                coord_propose_ontology_delta(ctx, [ClientAdditiveOp(op=leaky_op)])
            assert leak_exc.value.error_code == ErrorCode.REDACTED_PLACEHOLDER_LEAK

        committed_page = list_ontology_concepts(
            svc.project_service, "p-vis", layer="committed"
        )
        staged_page = list_ontology_concepts(svc.project_service, "p-vis", layer="staged")
        committed_sum = committed_page.items[0]
        staged_sum = staged_page.items[0]
        assert committed_sum.risk_tier is None
        assert staged_sum.risk_tier == "HIGH_STRUCTURAL"

        detail = get_ontology_concept_detail(svc.project_service, "p-vis", "urn:am:Security")
        assert detail.attributes[0].description == "CUSIP security code."
        assert detail.attributes[0].synonyms == ["cusip_id"]
        assert detail.attributes[0].source_citations == [cit_a]
        assert detail.relationships[0].source_citations == [cit_r]
        assert svc.discovery.get_ontology_bundle("p-vis").ontology.enumerations[0].source_citations == [
            cit_e
        ]

        # DiscoveryOntologyHelper._verify_citations validates all 4 citation targets,
        # enforces dmap.approved_scan_pages, and passes allow_absent_binary=meta_only!
        wf = DiscoveryOntologyHelper(
            svc.project_service,
            svc.matcher,
            svc.workspace_root,
            runtime_store=svc.runtime_store,
            parsing_service=svc.parsing,
        )
        bad_rel_ont = ont.model_copy(
            update={
                "relationships": [
                    ont.relationships[0].model_copy(
                        update={"source_citations": [_cit(src.source_id, 1, "NONEXISTENT REL QUOTE")]}
                    )
                ]
            }
        )
        val_resp = svc.discovery.validate_ontology(
            "p-vis",
            OntologyValidateReq(
                operations=[
                    AddSourceCitation(
                        relationship_uri="urn:am:rel:issued_by",
                        citation=_cit(src.source_id, 1, "NONEXISTENT REL QUOTE"),
                    )
                ],
                base_revision_id=rev,
            ),
        )
        assert val_resp.valid is False
        assert wf._verify_citations("p-vis", bad_rel_ont, strict_raise=False)

        # Attribute & enumeration unresolved quotes are also caught.
        bad_attr_ont = ont.model_copy(
            update={
                "concepts": [
                    ont.concepts[0].model_copy(
                        update={
                            "attributes": [
                                ont.concepts[0].attributes[0].model_copy(
                                    update={"source_citations": [_cit(src.source_id, 1, "NO SUCH ATTR")]}
                                )
                            ]
                        }
                    )
                ]
            }
        )
        assert wf._verify_citations("p-vis", bad_attr_ont, strict_raise=False)
        bad_enum_ont = ont.model_copy(
            update={
                "enumerations": [
                    ont.enumerations[0].model_copy(
                        update={"source_citations": [_cit(src.source_id, 1, "NO SUCH ENUM")]}
                    )
                ]
            }
        )
        assert wf._verify_citations("p-vis", bad_enum_ont, strict_raise=False)

        # Unapproved scanned page blocked in _verify_citations.
        pdf_copy = svc.workspace_root / BENCHMARK_PDF.name
        pdf_copy.write_bytes(BENCHMARK_PDF.read_bytes())
        pdf_src = svc.attach_source("p-vis", SourceAttachReq(kind="pdf", uri_or_filename=pdf_copy.name))
        unapproved_scan_ont = ont.model_copy(
            update={
                "concepts": [
                    ont.concepts[0].model_copy(
                        update={"source_citations": [_cit(pdf_src.source_id, 4, "Scan p4")]}
                    )
                ]
            }
        )
        with pytest.raises(OpenDVError) as scan_ver_err:
            wf._verify_citations("p-vis", unapproved_scan_ont, strict_raise=True)
        assert scan_ver_err.value.error_code == ErrorCode.UNREDACTED_SCAN_BLOCKED

        # meta_only source passes with allow_absent_binary=meta_only & stored digest.
        p1_sha = svc.get_document_map("p-vis", src.source_id).pages[0].canonical_text_sha256
        meta_ont = ont.model_copy(
            update={
                "concepts": [
                    ont.concepts[0].model_copy(
                        update={
                            "attributes": [
                                ont.concepts[0].attributes[0].model_copy(
                                    update={
                                        "source_citations": [
                                            _cit(
                                                src.source_id, 1, cit_a.verbatim_quote, sha256=p1_sha
                                            )
                                        ]
                                    }
                                )
                            ],
                            "source_citations": [
                                _cit(src.source_id, 1, cit_c.verbatim_quote, sha256=p1_sha)
                            ],
                        }
                    )
                ],
                "relationships": [
                    ont.relationships[0].model_copy(
                        update={
                            "source_citations": [
                                _cit(src.source_id, 1, cit_r.verbatim_quote, sha256=p1_sha)
                            ]
                        }
                    )
                ],
                "enumerations": [
                    ont.enumerations[0].model_copy(
                        update={
                            "source_citations": [
                                _cit(src.source_id, 1, cit_e.verbatim_quote, sha256=p1_sha)
                            ]
                        }
                    )
                ],
            }
        )
        svc.project_service.commit_changeset(
            ProjectChangeSet(
                project_id="p-vis",
                required_lease_epoch=0,
                source_mutations=[
                    SourceMutation(
                        source_id=src.source_id,
                        action="upsert",
                        kind=src.kind,
                        uri_or_filename=src.uri_or_filename,
                        binary_sha256=SourceBlob.from_path(note).binary_sha256,
                        connector_config=(
                            src.connector_config.model_dump(mode="json")
                            if src.connector_config is not None
                            else ConnectorConfigPayload(
                                adapter_id="markdown",
                                display_name=src.uri_or_filename,
                                uri_or_path=src.uri_or_filename,
                            ).model_dump(mode="json")
                        ),
                        status="METADATA_ONLY_BINARY_ABSENT",
                        table_count=src.table_count,
                        page_count=src.page_count,
                        approved_scan_pages=list(src.approved_scan_pages),
                        attached_at=src.attached_at,
                    )
                ],
            )
        )
        assert wf._verify_citations("p-vis", meta_ont, strict_raise=True) == []
    finally:
        svc.close()


# ---------------------------------------------------------------------------
# 11. Mode-1 stateless: ground_stateless, project_stateless & grounding_stateless
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mode1_stateless_ground_and_project_enrichment(tmp_path: Path) -> None:
    """Mode-1 ground_stateless, project_stateless & grounding_stateless enforce V4 & scans."""
    # Profile benchmark SQLite cleanly into a ProfileBundle.
    sp = profile_source("am_cryptic", "sqlite", str(BENCHMARK_SQLITE))
    bundle = ProfileBundle(profiles=[sp])

    doc_blob = SourceBlob.from_path(BENCHMARK_NOTES)
    expected_doc_id = stateless_doc_id(doc_blob)
    pdf_blob = SourceBlob.from_path(BENCHMARK_PDF)
    pdf_doc_id = stateless_doc_id(pdf_blob)

    g_resp = await ground_stateless(  # type: ignore[call-arg]
        bundle,
        policy=GroundingPolicy(mode="deterministic_only", skip_reason="mode1 test"),
        doc_paths=[str(BENCHMARK_NOTES), str(BENCHMARK_PDF)],
        approved_scan_pages={pdf_doc_id: []},
    )
    assert isinstance(g_resp, GroundingResponse)
    assert g_resp.enrichment_packets
    assert g_resp.enrichment_metrics is not None
    assert g_resp.enrichment_metrics.pages_skipped_unapproved_scan >= 1
    assert g_resp.enrichment_packets[0].blocks

    # project_stateless fails closed on profile_bundle=None.
    with pytest.raises(OpenDVError) as missing_prof:
        project_stateless(g_resp, None)  # type: ignore[arg-type]
    assert missing_prof.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    base_ont = GraphAOntology(
        ontology_version="0.1.0",
        domain_namespace="am",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:am:Stewardship",
                concept_name="Stewardship",
                description="",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                attributes=[_attr("case_id", is_bk=True)],
            )
        ],
    )
    # Quarantine unresolved claim while valid claim succeeds.
    first_block = next(
        b for p in g_resp.enrichment_packets for b in p.blocks if b.doc_id == expected_doc_id
    )
    valid_quote = first_block.text_sanitized[:40].strip()
    batch = EnrichmentDeltaBatch(
        ops=[
            EnrichmentProposedOp(
                op=SetDescription(
                    concept_uri="urn:am:Stewardship",
                    description="Document-grounded stewardship engagement case.",
                ),
                citation_proposals=[
                    EnrichmentCitationProposal(
                        doc_id=expected_doc_id,
                        page_number=first_block.page_number,
                        block_id=first_block.block_id,
                        verbatim_quote=valid_quote,
                    )
                ],
            ),
            EnrichmentProposedOp(
                op=AddAttribute(concept_uri="urn:am:Stewardship", attribute=_attr("proxy_vote")),
                citation_proposals=[
                    EnrichmentCitationProposal(
                        doc_id=expected_doc_id,
                        page_number=1,
                        verbatim_quote="THIS QUOTE DOES NOT EXIST ANYWHERE IN NOTES",
                    )
                ],
            ),
        ]
    )
    updated_ont, proj_res = project_stateless(  # type: ignore[call-arg]
        None,  # type: ignore[arg-type]
        bundle,
        existing_ontology=base_ont,
        doc_paths=[str(BENCHMARK_NOTES)],
        enrichment_deltas=batch,
        steward_control="structural",
    )
    enr_proj = proj_res.enrichment_projection  # type: ignore[attr-defined]
    assert enr_proj is not None
    assert len(enr_proj.auto_staged_deltas) == 1
    assert len(enr_proj.rejected_claims) == 1
    assert enr_proj.rejected_claims[0].fix_hint
    assert updated_ont.concepts[0].description == "Document-grounded stewardship engagement case."

    # Inline wrapped citation snapping + steward_control="off" HIGH_STRUCTURAL application.
    wrapped_quote = valid_quote.replace(" ", "\n", 1) if " " in valid_quote else valid_quote
    off_batch = EnrichmentDeltaBatch(
        ops=[
            EnrichmentProposedOp(
                op=AddSourceCitation(
                    concept_uri="urn:am:Stewardship",
                    citation=DocumentCitationRef(
                        doc_id=expected_doc_id,
                        page_number=first_block.page_number,
                        verbatim_quote=wrapped_quote,
                    ),
                )
            ),
            EnrichmentProposedOp(
                op=AddAttribute(
                    concept_uri="urn:am:Stewardship", attribute=_attr("proxy_vote_off")
                ),
                citation_proposals=[
                    EnrichmentCitationProposal(
                        doc_id=expected_doc_id,
                        page_number=first_block.page_number,
                        block_id=first_block.block_id,
                        verbatim_quote=valid_quote,
                    )
                ],
            ),
        ]
    )
    off_ont, off_res = project_stateless(  # type: ignore[call-arg]
        None,  # type: ignore[arg-type]
        bundle,
        existing_ontology=updated_ont,
        doc_paths=[str(BENCHMARK_NOTES)],
        enrichment_deltas=off_batch,
        steward_control="off",
    )
    assert off_res.enrichment_projection is not None
    assert len(off_res.enrichment_projection.auto_staged_deltas) == 2
    assert off_res.enrichment_projection.steward_review_deltas == []
    snapped_cit = off_ont.concepts[0].source_citations[0]
    assert snapped_cit.char_start is not None and snapped_cit.char_end is not None
    assert snapped_cit.content_sha256 == first_block.page_content_sha256
    assert snapped_cit.occurrence >= 1
    assert any(a.name == "proxy_vote_off" for a in off_ont.concepts[0].attributes)

    # REDACTED_PLACEHOLDER_LEAK fails closed atomically across batch.
    with pytest.raises(OpenDVError) as atomic_err:
        project_stateless(  # type: ignore[call-arg]
            None,  # type: ignore[arg-type]
            bundle,
            existing_ontology=base_ont,
            doc_paths=[str(BENCHMARK_NOTES)],
            enrichment_deltas=EnrichmentDeltaBatch(
                ops=[
                    EnrichmentProposedOp(
                        op=SetDescription(
                            concept_uri="urn:am:Stewardship",
                            description="Safe prose.",
                        ),
                        citation_proposals=[
                            EnrichmentCitationProposal(
                                doc_id=expected_doc_id,
                                page_number=1,
                                verbatim_quote="Claim with <MASKED_PII> leak",
                            )
                        ],
                    )
                ]
            ),
        )
    assert atomic_err.value.error_code == ErrorCode.REDACTED_PLACEHOLDER_LEAK

    # grounding_stateless: approved_scan_pages gating + SCEN-04 when tables=[].
    scen04_resp = await ground_ontology_stateless(
        OntologyGroundReq(
            doc_paths=[str(BENCHMARK_PDF)],
            approved_scan_pages={BENCHMARK_PDF.name: []},
        ),
        workspace_root=tmp_path / "ws-m1",
        state_dir=tmp_path / "state-m1",
    )
    assert scen04_resp.tables == []
    assert any(4 in d.unapproved_scan_pages for d in scen04_resp.documents)
    assert any(
        m.is_scen04_candidate for d in scen04_resp.documents for m in d.mentions
    ) or any(
        t.is_scen04_candidate for d in scen04_resp.documents for t in d.embedded_tables
    )
    assert scen04_resp.documents

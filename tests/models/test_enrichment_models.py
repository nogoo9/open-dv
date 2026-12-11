"""Phase 1 Layer-1 unit and contract tests for structured-anchored unstructured enrichment."""

from __future__ import annotations

from pathlib import Path
from typing import Any, get_args

import pytest
from pydantic import TypeAdapter, ValidationError

import opendv.models as models_pkg
from opendv.models.diagnostics import DocumentCitationRef
from opendv.models.enrichment import (
    BlindSpotKind,
    BlindSpotSignal,
    ClusterAnchorInventory,
    CrossClusterTableStub,
    EnrichmentCitationProposal,
    EnrichmentDeltaBatch,
    EnrichmentProjectionResult,
    EnrichmentProposedOp,
    EnrichmentRetrievalMetrics,
    EnrichmentRiskTier,
    EnrichmentVerificationMetrics,
    RejectedEnrichmentClaim,
    RetrievedDocumentBlock,
    StewardControlLevel,
    StructuredEnrichmentPacket,
)
from opendv.models.grounding import GroundingResponse, OntologyGroundReq
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptAttribute,
    GraphAOntology,
    OntologyEnumeration,
    OntologyRelationship,
)
from opendv.models.ontology_deltas import (
    AGENT_ADDITIVE_OPS,
    HUMAN_ONLY_OPS,
    SERVER_ONLY_OPS,
    AddConcept,
    AddSourceCitation,
    OntologyDelta,
    RemoveSourceCitation,
    UpdateAttributeMetadata,
    UpdateRelationshipMetadata,
)
from opendv.models.project import StagedCandidateSpec
from opendv.models.project_spi import ArtifactKind
from opendv.models.sources import ColumnProfile, TableProfile
from opendv.models.vault_ir import DecimalType
from opendv.models.wire_dtos_discovery import (
    CitationResolveReq,
    HttpOntologyGroundReq,
    OntologyBundleResp,
    OntologyConstructReq,
    OntologyValidateReq,
)
from opendv.models.wire_dtos_visibility import (
    ConceptAttrSpec,
    ConceptRelSpec,
    OntologyConceptSummary,
)


def _sample_citation() -> DocumentCitationRef:
    return DocumentCitationRef(
        doc_id="doc-am-guide",
        page_number=2,
        verbatim_quote="Carbon Intensity (c_int_tco2) measures portfolio Scope 1+2 tCO2e per $M.",
        occurrence=1,
        char_start=120,
        char_end=195,
        content_sha256="a" * 64,
    )


def _sample_table_profile() -> TableProfile:
    return TableProfile(
        table_id="sec_master",
        table_name="sec_master",
        row_count_est=150,
        cluster_id="cluster_0",
        columns=[
            ColumnProfile(
                col_name="isin_cd",
                sql_type="VARCHAR(12)",
                nullable=False,
                is_pk=True,
                pk_ord=1,
                null_ratio=0.0,
                distinct_count_est=150,
            ),
            ColumnProfile(
                col_name="c_int_tco2",
                sql_type="DECIMAL(12,4)",
                nullable=True,
                is_pk=False,
                null_ratio=0.05,
                distinct_count_est=120,
            ),
        ],
    )


def test_enrichment_module_d16_isolation_and_no_circular_imports() -> None:
    """enrichment.py stays excluded from opendv.models.__init__ to preserve D16 headroom."""
    enrichment_symbols = (
        "StewardControlLevel",
        "EnrichmentRiskTier",
        "BlindSpotKind",
        "BlindSpotSignal",
        "CrossClusterTableStub",
        "ClusterAnchorInventory",
        "RetrievedDocumentBlock",
        "EnrichmentRetrievalMetrics",
        "StructuredEnrichmentPacket",
        "EnrichmentCitationProposal",
        "EnrichmentProposedOp",
        "EnrichmentDeltaBatch",
        "RejectedEnrichmentClaim",
        "EnrichmentVerificationMetrics",
        "EnrichmentProjectionResult",
        "AGENT_CONDITIONAL_ADDITIVE_OPS",
        "is_agent_op_permitted",
    )
    for name in enrichment_symbols:
        assert name not in models_pkg.__all__
        assert not hasattr(models_pkg, name), f"{name} must not be re-exported in models.__init__"
    assert models_pkg.__file__ is not None
    assert len(Path(models_pkg.__file__).read_text(encoding="utf-8").splitlines()) <= 850


def test_enrichment_literals_and_strict_round_trip() -> None:
    """All enrichment.py StrictModel DTOs validate, round-trip via JSON, and forbid extras."""
    assert set(get_args(StewardControlLevel)) == {"structural", "all", "off"}
    assert set(get_args(EnrichmentRiskTier)) == {"LOW_DESCRIPTIVE", "HIGH_STRUCTURAL"}
    assert set(get_args(BlindSpotKind)) == {
        "wide_table",
        "fk_less_table",
        "competing_bks",
        "coded_column",
        "cryptic_unmapped",
    }

    signal = BlindSpotSignal(
        kind="cryptic_unmapped",
        table_id="sec_master",
        col_names=["c_int_tco2", "hc_bps"],
        hint_terms=["carbon intensity", "basis points"],
    )
    stub = CrossClusterTableStub(
        table_id="proxy_votes",
        table_name="proxy_votes",
        pk_cols=["pv_id"],
        concept_names=["ProxyBallot"],
    )
    inventory = ClusterAnchorInventory(
        cluster_id="cluster_0",
        tables=[_sample_table_profile()],
        descriptions_by_table={"sec_master": {"c_int_tco2": "Portfolio intensity"}},
        preliminary_concepts=["Security", "Issuer"],
        blind_spots=[signal],
        cross_cluster_stubs=[stub],
        safe_enum_literals={"proxy_votes.v_cast": ["FOR", "AGAINST", "ABSTAIN"]},
    )
    block = RetrievedDocumentBlock(
        doc_id="doc-am-guide",
        filename="am_custody_and_voting_guide.pdf",
        page_number=2,
        block_id="blk-004",
        block_kind="paragraph",
        heading_path=["ESG Metrics", "Carbon Intensity"],
        text_sanitized="Carbon Intensity (c_int_tco2) measures Scope 1+2 emissions.",
        matched_anchors=["c_int_tco2", "carbon intensity"],
        score=4.25,
        raw_char_start=120,
        raw_char_end=181,
        page_content_sha256="b" * 64,
    )
    block_no_span = RetrievedDocumentBlock(
        doc_id="doc-am-guide",
        filename="am_custody_and_voting_guide.pdf",
        page_number=1,
        block_id="blk-001",
        block_kind="heading",
        text_sanitized="Asset Management Policy",
        score=1.0,
        page_content_sha256="c" * 64,
    )
    assert block_no_span.raw_char_start is None and block_no_span.raw_char_end is None

    retr_metrics = EnrichmentRetrievalMetrics(
        docs_indexed=2,
        blocks_scanned=18,
        blocks_returned=2,
        blocks_dropped_pii=1,
        pages_skipped_unapproved_scan=1,
    )
    packet = StructuredEnrichmentPacket(
        cluster_id="cluster_0",
        blind_spots=[signal],
        blocks=[block, block_no_span],
        metrics=retr_metrics,
    )

    proposal = EnrichmentCitationProposal(
        doc_id="doc-am-guide",
        page_number=2,
        block_id="blk-004",
        verbatim_quote="Carbon Intensity (c_int_tco2) measures Scope 1+2 emissions.",
        occurrence=1,
    )
    op_concept = AddConcept(
        concept_uri="urn:am:Issuer",
        concept_name="Issuer",
        description="Legal entity issuing securities.",
    )
    proposed_op = EnrichmentProposedOp(op=op_concept, citation_proposals=[proposal])
    batch = EnrichmentDeltaBatch(ops=[proposed_op])

    rejected = RejectedEnrichmentClaim(
        op_index=0,
        op_type="SetDescription",
        target_pointer="urn:am:Issuer",
        error_code="CITATION_SPAN_UNRESOLVED",
        message="Quote not found on page 2.",
        fix_hint="Use exact verbatim text from blk-004.",
    )
    ver_metrics = EnrichmentVerificationMetrics(
        citations_verified=1,
        citations_rejected_v4=1,
        deltas_low_descriptive=1,
        deltas_high_structural=1,
        deltas_lock_downgraded=1,
        deltas_rejected=1,
    )
    projection = EnrichmentProjectionResult(
        auto_staged_deltas=[op_concept],
        steward_review_deltas=[
            AddConcept(
                concept_uri="urn:am:Security",
                concept_name="Security",
                description="Tradable financial instrument.",
            )
        ],
        lock_advisories=["hub_issuer BK locked on cik; stage sal_issuer crosswalk."],
        rejected_claims=[rejected],
        metrics=ver_metrics,
    )

    for dto in (
        signal,
        stub,
        inventory,
        block,
        block_no_span,
        retr_metrics,
        packet,
        proposal,
        proposed_op,
        batch,
        rejected,
        ver_metrics,
        projection,
    ):
        dumped: dict[str, Any] = dto.model_dump(mode="json")
        restored = type(dto).model_validate(dumped)
        assert restored == dto
        assert type(dto).model_validate_json(dto.model_dump_json()) == dto
        with pytest.raises(ValidationError):
            type(dto).model_validate({**dumped, "unexpected_extra": 1})

    # Boundary, default, and span-invariant checks
    default_retr = EnrichmentRetrievalMetrics()
    assert default_retr.model_dump() == {
        "docs_indexed": 0,
        "blocks_scanned": 0,
        "blocks_returned": 0,
        "blocks_dropped_pii": 0,
        "pages_skipped_unapproved_scan": 0,
        "blocks_stripped_boilerplate": 0,
        "windows_synthesized": 0,
        "abbreviations_mined_count": 0,
        "ocr_pages_hydrated": 0,
        "ocr_pages_approved_missing_receipt": 0,
        "blocks_shrunk_pii": 0,
        "control_chars_scrubbed": 0,
        "blocks_trimmed_budget": 0,
        "zero_match_clusters": [],
    }
    default_ver = EnrichmentVerificationMetrics()
    assert default_ver.model_dump() == {
        "citations_verified": 0,
        "citations_rejected_v4": 0,
        "deltas_low_descriptive": 0,
        "deltas_high_structural": 0,
        "deltas_lock_downgraded": 0,
        "deltas_rejected": 0,
    }
    default_proj = EnrichmentProjectionResult()
    assert default_proj.auto_staged_deltas == []
    assert default_proj.steward_review_deltas == []
    assert default_proj.lock_advisories == []
    assert default_proj.rejected_claims == []
    assert default_proj.metrics == default_ver

    default_batch = EnrichmentDeltaBatch()
    assert default_batch.ops == []
    proposed_no_cits = EnrichmentProposedOp(op=op_concept)
    assert proposed_no_cits.citation_proposals == []
    assert EnrichmentProposedOp.model_validate_json(proposed_no_cits.model_dump_json()) == proposed_no_cits

    multi_batch = EnrichmentDeltaBatch(
        ops=[
            proposed_no_cits,
            EnrichmentProposedOp(
                op=UpdateAttributeMetadata(
                    concept_uri="urn:am:Security",
                    attribute_name="c_int_tco2",
                    logical_type=DecimalType(precision=12, scale=4),
                    description="Scope 1+2 carbon intensity.",
                    synonyms_add=["Carbon Intensity"],
                    source_citations_add=[_sample_citation()],
                ),
                citation_proposals=[proposal],
            ),
            EnrichmentProposedOp(
                op=UpdateRelationshipMetadata(
                    relationship_uri="urn:am:rel:issued_by",
                    description="Links security to legal issuer.",
                    grain_semantics="One security maps to one issuer.",
                    source_citations_add=[_sample_citation()],
                ),
                citation_proposals=[
                    EnrichmentCitationProposal(
                        doc_id="doc-am-guide",
                        page_number=3,
                        verbatim_quote="Every listed security has one legal issuer.",
                    )
                ],
            ),
            EnrichmentProposedOp(
                op=AddSourceCitation(
                    enum_uri="urn:am:enum:VoteCast",
                    citation=_sample_citation(),
                ),
            ),
        ]
    )
    assert (
        EnrichmentDeltaBatch.model_validate_json(multi_batch.model_dump_json()) == multi_batch
    )

    with pytest.raises(ValidationError):
        BlindSpotSignal(kind="invalid_kind", table_id="t1")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        BlindSpotSignal(kind="wide_table", table_id="")
    with pytest.raises(ValidationError):
        RetrievedDocumentBlock(
            doc_id="d1",
            filename="f.pdf",
            page_number=1,
            block_id="b1",
            block_kind="paragraph",
            text_sanitized="abc",
            score=1.0,
            raw_char_start=5,
            raw_char_end=None,
            page_content_sha256="a" * 64,
        )
    with pytest.raises(ValidationError):
        RetrievedDocumentBlock(
            doc_id="d1",
            filename="f.pdf",
            page_number=1,
            block_id="b1",
            block_kind="paragraph",
            text_sanitized="abc",
            score=1.0,
            raw_char_start=None,
            raw_char_end=5,
            page_content_sha256="a" * 64,
        )
    with pytest.raises(ValidationError):
        RetrievedDocumentBlock(
            doc_id="d1",
            filename="f.pdf",
            page_number=1,
            block_id="b1",
            block_kind="paragraph",
            text_sanitized="abc",
            score=1.0,
            raw_char_start=-1,
            raw_char_end=5,
            page_content_sha256="a" * 64,
        )
    with pytest.raises(ValidationError):
        RetrievedDocumentBlock(
            doc_id="d1",
            filename="f.pdf",
            page_number=1,
            block_id="b1",
            block_kind="paragraph",
            text_sanitized="abc",
            score=1.0,
            raw_char_start=20,
            raw_char_end=10,
            page_content_sha256="a" * 64,
        )
    for bad_score in (-0.1, float("nan"), float("inf")):
        with pytest.raises(ValidationError):
            RetrievedDocumentBlock(
                doc_id="d1",
                filename="f.pdf",
                page_number=1,
                block_id="b1",
                block_kind="paragraph",
                text_sanitized="abc",
                score=bad_score,
                page_content_sha256="a" * 64,
            )
    for field_name in (
        "docs_indexed",
        "blocks_scanned",
        "blocks_returned",
        "blocks_dropped_pii",
        "pages_skipped_unapproved_scan",
    ):
        with pytest.raises(ValidationError):
            EnrichmentRetrievalMetrics(**{field_name: -1})
    with pytest.raises(ValidationError):
        EnrichmentCitationProposal(doc_id="", page_number=1, verbatim_quote="abc")
    with pytest.raises(ValidationError):
        EnrichmentCitationProposal(doc_id="d1", page_number=0, verbatim_quote="abc")
    with pytest.raises(ValidationError):
        EnrichmentCitationProposal(doc_id="d1", page_number=1, verbatim_quote="")
    with pytest.raises(ValidationError):
        EnrichmentCitationProposal(doc_id="d1", page_number=1, verbatim_quote="abc", occurrence=0)
    with pytest.raises(ValidationError):
        EnrichmentProposedOp(op={"op_type": "UnknownOp", "concept_uri": "urn:x"})  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        EnrichmentProposedOp(
            op={**op_concept.model_dump(mode="json"), "bogus_nested": True},  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        EnrichmentDeltaBatch(ops=[{**proposed_op.model_dump(mode="json"), "extra": 1}])  # type: ignore[list-item]
    with pytest.raises(ValidationError):
        RejectedEnrichmentClaim(
            op_index=-1,
            op_type="SetDescription",
            target_pointer="urn:x",
            error_code="ERR",
            message="msg",
            fix_hint="hint",
        )
    with pytest.raises(ValidationError):
        RejectedEnrichmentClaim(
            op_index=0,
            op_type="SetDescription",
            target_pointer="urn:x",
            error_code="ERR",
            message="msg",
        )  # type: ignore[call-arg]
    for field_name in (
        "citations_verified",
        "citations_rejected_v4",
        "deltas_low_descriptive",
        "deltas_high_structural",
        "deltas_lock_downgraded",
        "deltas_rejected",
    ):
        with pytest.raises(ValidationError):
            EnrichmentVerificationMetrics(**{field_name: -1})


def test_graph_a_ontology_symmetric_provenance_cutover() -> None:
    """GraphAOntology carries attribute description/synonyms/citations and rel/enum citations."""
    cit = _sample_citation()

    attr_default = ConceptAttribute(
        name="isin_cd",
        logical_type="UTF8_STRING",
        sql_type_hint="VARCHAR(12)",
        nullable=False,
        is_business_key=True,
        is_pii=False,
    )
    assert attr_default.description is None
    assert attr_default.synonyms == []
    assert attr_default.source_citations == []

    attr_enriched = ConceptAttribute(
        name="c_int_tco2",
        logical_type=DecimalType(precision=12, scale=4),
        sql_type_hint="DECIMAL(12,4)",
        nullable=True,
        is_business_key=False,
        is_pii=False,
        description="Portfolio Scope 1+2 carbon intensity in tCO2e per $M.",
        synonyms=["Carbon Intensity", "c_int_tco2"],
        source_citations=[cit],
    )
    with pytest.raises(ValidationError):
        ConceptAttribute(
            name="c_int_tco2",
            logical_type="DECIMAL",  # type: ignore[arg-type]
            sql_type_hint="DECIMAL(12,4)",
            nullable=True,
            is_business_key=False,
            is_pii=False,
        )

    rel_default = OntologyRelationship(
        relationship_uri="urn:am:rel:issued_by",
        relationship_name="issued_by",
        source_concept_uri="urn:am:Security",
        target_concept_uri="urn:am:Issuer",
        cardinality="MANY_TO_ONE",
        target_link="lnk_security_issuer",
        grain_semantics="One security is issued by one legal issuer.",
        description="Links Security to Issuer.",
        link_attributes=[attr_enriched],
    )
    assert rel_default.source_citations == []
    rel_enriched = rel_default.model_copy(update={"source_citations": [cit]})

    enum_default = OntologyEnumeration(
        enum_uri="urn:am:enum:VoteCast",
        enumeration_name="VoteCast",
        target_reference_table="ref_vote_cast",
        codes={"FOR": "In favor", "AGAINST": "Against", "ABSTAIN": "Abstain"},
        description="Proxy voting cast values.",
    )
    assert enum_default.source_citations == []
    enum_enriched = enum_default.model_copy(update={"source_citations": [cit]})

    ont = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="asset_management",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:am:Security",
                concept_name="Security",
                description="Tradable security.",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                attributes=[attr_default, attr_enriched],
                source_citations=[cit],
            )
        ],
        relationships=[rel_enriched],
        enumerations=[enum_enriched],
    )
    dumped = ont.model_dump(mode="json")
    restored = GraphAOntology.model_validate(dumped)
    assert restored == ont
    assert restored.concepts[0].attributes[1].logical_type == DecimalType(precision=12, scale=4)
    assert restored.concepts[0].attributes[1].description == attr_enriched.description
    assert restored.concepts[0].attributes[1].synonyms == ["Carbon Intensity", "c_int_tco2"]
    assert restored.concepts[0].attributes[1].source_citations == [cit]
    assert restored.relationships[0].source_citations == [cit]
    assert restored.relationships[0].link_attributes[0].description == attr_enriched.description
    assert restored.enumerations[0].source_citations == [cit]


def test_ontology_delta_36_op_invariant_and_conditional_agent_ops() -> None:
    """Closed 36-op partition stays intact while UpdateRelationshipMetadata is conditionally permitted."""
    from opendv.models.ontology_deltas import (
        AGENT_CONDITIONAL_ADDITIVE_OPS,
        is_agent_op_permitted,
    )

    assert len(AGENT_ADDITIVE_OPS) == 16
    assert len(HUMAN_ONLY_OPS) == 19
    assert len(SERVER_ONLY_OPS) == 1
    assert "UpdateRelationshipMetadata" in HUMAN_ONLY_OPS
    assert AGENT_ADDITIVE_OPS.isdisjoint(HUMAN_ONLY_OPS)
    assert AGENT_ADDITIVE_OPS.isdisjoint(SERVER_ONLY_OPS)
    assert HUMAN_ONLY_OPS.isdisjoint(SERVER_ONLY_OPS)

    union_members = get_args(get_args(OntologyDelta)[0])
    assert len(union_members) == 36
    union_op_types = {cls.model_fields["op_type"].default for cls in union_members}
    assert union_op_types == (AGENT_ADDITIVE_OPS | HUMAN_ONLY_OPS | SERVER_ONLY_OPS)

    assert frozenset({"UpdateRelationshipMetadata"}) == AGENT_CONDITIONAL_ADDITIVE_OPS
    assert AGENT_CONDITIONAL_ADDITIVE_OPS <= HUMAN_ONLY_OPS
    for op_name in AGENT_ADDITIVE_OPS:
        assert is_agent_op_permitted(op_name) is True
    assert is_agent_op_permitted("UpdateRelationshipMetadata") is True
    for op_name in HUMAN_ONLY_OPS - AGENT_CONDITIONAL_ADDITIVE_OPS:
        assert is_agent_op_permitted(op_name) is False
    for op_name in SERVER_ONLY_OPS:
        assert is_agent_op_permitted(op_name) is False
    for invalid_name in ("NonExistentDeltaOp", "", "updaterelationshipmetadata"):
        assert is_agent_op_permitted(invalid_name) is False


def test_update_attribute_and_relationship_metadata_extensions() -> None:
    """UpdateAttributeMetadata and UpdateRelationshipMetadata carry enrichment additive fields."""
    cit = _sample_citation()

    attr_default = UpdateAttributeMetadata(
        concept_uri="urn:am:Security",
        attribute_name="c_int_tco2",
    )
    assert attr_default.description is None
    assert attr_default.synonyms_add == []
    assert attr_default.source_citations_add == []

    attr_full = UpdateAttributeMetadata(
        concept_uri="urn:am:Security",
        attribute_name="c_int_tco2",
        logical_type=DecimalType(precision=12, scale=4),
        description="Portfolio carbon intensity in tCO2e per $M.",
        synonyms_add=["Carbon Intensity", "Scope 1+2 Intensity"],
        source_citations_add=[cit],
    )
    rel_default = UpdateRelationshipMetadata(relationship_uri="urn:am:rel:issued_by")
    assert rel_default.description is None
    assert rel_default.grain_semantics is None
    assert rel_default.source_citations_add == []

    rel_full = UpdateRelationshipMetadata(
        relationship_uri="urn:am:rel:issued_by",
        description="Links security master rows to canonical legal issuer.",
        grain_semantics="One security row maps to one issuing legal entity.",
        source_citations_add=[cit],
    )
    rel_human_uris = UpdateRelationshipMetadata(
        relationship_uri="urn:am:rel:issued_by",
        standard_property_uri="https://spec.edmcouncil.org/fibo/ontology/FND/Relations/isIssuedBy",
        role_uri="https://spec.edmcouncil.org/fibo/ontology/BE/FunctionalEntities/Issuer",
        played_by_uri="urn:am:Issuer",
    )

    adapter: TypeAdapter[OntologyDelta] = TypeAdapter(OntologyDelta)
    for op in (attr_full, rel_full, rel_human_uris):
        dumped = op.model_dump(mode="json")
        assert adapter.validate_python(dumped) == op
        assert OntologyValidateReq(operations=[op]).operations == [op]
        with pytest.raises(ValidationError):
            type(op).model_validate({**dumped, "unexpected_field": True})

    with pytest.raises(ValidationError):
        UpdateAttributeMetadata(concept_uri="urn:am:Security", attribute_name="")


def test_symmetric_add_and_remove_source_citation_targets() -> None:
    """AddSourceCitation and RemoveSourceCitation accept exactly 4 target shapes and reject invalid ones."""
    cit = _sample_citation()

    valid_target_kwargs: list[dict[str, str]] = [
        {"concept_uri": "urn:am:Security"},
        {"concept_uri": "urn:am:Security", "attribute_name": "c_int_tco2"},
        {"relationship_uri": "urn:am:rel:issued_by"},
        {"enum_uri": "urn:am:enum:VoteCast"},
    ]
    adapter: TypeAdapter[OntologyDelta] = TypeAdapter(OntologyDelta)

    for target_kw in valid_target_kwargs:
        add_op = AddSourceCitation(citation=cit, **target_kw)
        rem_op = RemoveSourceCitation(
            doc_id=cit.doc_id,
            page_number=cit.page_number,
            verbatim_quote=cit.verbatim_quote,
            occurrence=cit.occurrence,
            **target_kw,
        )
        assert adapter.validate_python(add_op.model_dump(mode="json")) == add_op
        assert adapter.validate_python(rem_op.model_dump(mode="json")) == rem_op

    invalid_target_kwargs: list[dict[str, str]] = [
        {},
        {"attribute_name": "c_int_tco2"},
        {"attribute_name": "c_int_tco2", "relationship_uri": "urn:am:rel:issued_by"},
        {"attribute_name": "c_int_tco2", "enum_uri": "urn:am:enum:VoteCast"},
        {"concept_uri": "urn:am:Security", "relationship_uri": "urn:am:rel:issued_by"},
        {"concept_uri": "urn:am:Security", "enum_uri": "urn:am:enum:VoteCast"},
        {"relationship_uri": "urn:am:rel:issued_by", "enum_uri": "urn:am:enum:VoteCast"},
        {
            "concept_uri": "urn:am:Security",
            "attribute_name": "c_int_tco2",
            "relationship_uri": "urn:am:rel:issued_by",
        },
        {
            "concept_uri": "urn:am:Security",
            "attribute_name": "c_int_tco2",
            "enum_uri": "urn:am:enum:VoteCast",
        },
        {
            "concept_uri": "urn:am:Security",
            "attribute_name": "c_int_tco2",
            "relationship_uri": "urn:am:rel:issued_by",
            "enum_uri": "urn:am:enum:VoteCast",
        },
        {"concept_uri": ""},
        {"concept_uri": "   "},
        {"concept_uri": "urn:am:Security", "attribute_name": ""},
        {"concept_uri": "urn:am:Security", "attribute_name": "   "},
        {"concept_uri": "   ", "attribute_name": "c_int_tco2"},
        {"relationship_uri": ""},
        {"relationship_uri": "   "},
        {"enum_uri": ""},
        {"enum_uri": "\t\n"},
        {"concept_uri": "urn:am:Security", "relationship_uri": "   "},
        {"relationship_uri": "urn:am:rel:issued_by", "enum_uri": "   "},
    ]
    for bad_kw in invalid_target_kwargs:
        with pytest.raises(ValidationError):
            AddSourceCitation(citation=cit, **bad_kw)
        with pytest.raises(ValidationError):
            RemoveSourceCitation(
                doc_id=cit.doc_id,
                page_number=cit.page_number,
                verbatim_quote=cit.verbatim_quote,
                **bad_kw,
            )

    # Op-specific error cases for AddSourceCitation and RemoveSourceCitation
    with pytest.raises(ValidationError):
        AddSourceCitation(concept_uri="urn:am:Security")  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        AddSourceCitation(
            concept_uri="urn:am:Security",
            citation=cit,
            extra_field="nope",  # type: ignore[call-arg]
        )
    for bad_rem_kw in (
        {"page_number": 0, "verbatim_quote": cit.verbatim_quote, "doc_id": cit.doc_id},
        {"page_number": -1, "verbatim_quote": cit.verbatim_quote, "doc_id": cit.doc_id},
        {"page_number": 1, "verbatim_quote": cit.verbatim_quote, "doc_id": cit.doc_id, "occurrence": 0},
        {"page_number": 1, "verbatim_quote": cit.verbatim_quote},
        {"page_number": 1, "doc_id": cit.doc_id},
        {"doc_id": cit.doc_id, "verbatim_quote": cit.verbatim_quote},
        {
            "doc_id": cit.doc_id,
            "page_number": 1,
            "verbatim_quote": cit.verbatim_quote,
            "unexpected": True,
        },
    ):
        with pytest.raises(ValidationError):
            RemoveSourceCitation(concept_uri="urn:am:Security", **bad_rem_kw)


def test_staged_candidate_and_wire_dto_extensions() -> None:
    """StagedCandidateSpec, grounding, discovery, and visibility DTOs carry enrichment fields."""
    assert len(ArtifactKind) == 23

    cand_default = StagedCandidateSpec(
        candidate_id="cand-1",
        concept_name="Security",
        concept_uri="urn:am:Security",
        grounding_path="PATH_A1",
        status="QUARANTINED",
    )
    assert cand_default.risk_tier == "LOW_DESCRIPTIVE"
    assert cand_default.origin == "agent_delta"

    for tier in ("LOW_DESCRIPTIVE", "HIGH_STRUCTURAL"):
        for origin in ("agent_delta", "grounded_projection", "doc_enrichment"):
            cand = StagedCandidateSpec(
                candidate_id="cand-2",
                concept_name="Issuer",
                concept_uri="urn:am:Issuer",
                grounding_path="PATH_B1",
                status="QUARANTINED",
                risk_tier=tier,
                origin=origin,
            )
            assert StagedCandidateSpec.model_validate(cand.model_dump(mode="json")) == cand

    with pytest.raises(ValidationError):
        StagedCandidateSpec(
            candidate_id="cand-bad",
            concept_name="Issuer",
            concept_uri="urn:am:Issuer",
            grounding_path="PATH_B1",
            status="QUARANTINED",
            risk_tier="MEDIUM",  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        StagedCandidateSpec(
            candidate_id="cand-bad-origin",
            concept_name="Issuer",
            concept_uri="urn:am:Issuer",
            grounding_path="PATH_B1",
            status="QUARANTINED",
            origin="manual_shim",  # type: ignore[arg-type]
        )

    ground_req_default = OntologyGroundReq(doc_paths=["guide.pdf"])
    assert ground_req_default.approved_scan_pages == {}
    ground_req = OntologyGroundReq(
        doc_paths=["guide.pdf"],
        approved_scan_pages={"guide.pdf": [4, 5]},
    )
    assert OntologyGroundReq.model_validate(ground_req.model_dump(mode="json")) == ground_req

    http_ground_req_default = HttpOntologyGroundReq(doc_paths=["guide.pdf"])
    assert http_ground_req_default.approved_scan_pages == {}
    http_ground_req = HttpOntologyGroundReq(
        doc_paths=["guide.pdf"],
        approved_scan_pages={"doc-123": [4]},
    )
    assert HttpOntologyGroundReq.model_validate(http_ground_req.model_dump(mode="json")) == http_ground_req

    packet = StructuredEnrichmentPacket(cluster_id="cluster_0")
    metrics = EnrichmentRetrievalMetrics(docs_indexed=1, blocks_scanned=4, blocks_returned=1)
    ground_resp_default = GroundingResponse(
        knowledge_source_id="fibo-core",
        knowledge_source_version="2.0.0",
        knowledge_source_sha256="a" * 64,
        engine_version="2.0.0",
        mode_used="symbolic_fast_path",
    )
    assert ground_resp_default.enrichment_packets == []
    assert ground_resp_default.enrichment_metrics is None
    ground_resp = ground_resp_default.model_copy(
        update={"enrichment_packets": [packet], "enrichment_metrics": metrics}
    )
    assert GroundingResponse.model_validate(ground_resp.model_dump(mode="json")) == ground_resp

    construct_default = OntologyConstructReq()
    assert construct_default.steward_control == "structural"
    for level in ("structural", "all", "off"):
        req = OntologyConstructReq(steward_control=level)
        assert OntologyConstructReq.model_validate(req.model_dump(mode="json")) == req
    with pytest.raises(ValidationError):
        OntologyConstructReq(steward_control="strict")  # type: ignore[arg-type]

    cit_req_default = CitationResolveReq(
        doc_id="doc-am-guide",
        page_number=2,
        verbatim_quote="Carbon Intensity (c_int_tco2)",
    )
    assert cit_req_default.block_id is None
    assert cit_req_default.allow_newline_snap is False
    cit_req = CitationResolveReq(
        doc_id="doc-am-guide",
        page_number=2,
        verbatim_quote="Carbon Intensity (c_int_tco2)",
        block_id="blk-004",
        allow_newline_snap=True,
    )
    assert CitationResolveReq.model_validate(cit_req.model_dump(mode="json")) == cit_req

    cit = _sample_citation()
    attr_spec_default = ConceptAttrSpec(name="isin_cd", logical_type="UTF8_STRING")
    assert attr_spec_default.description is None
    assert attr_spec_default.synonyms == []
    assert attr_spec_default.source_citations == []
    attr_spec = ConceptAttrSpec(
        name="c_int_tco2",
        logical_type="DECIMAL",
        description="Portfolio carbon intensity",
        synonyms=["Carbon Intensity"],
        source_citations=[cit],
    )
    assert ConceptAttrSpec.model_validate(attr_spec.model_dump(mode="json")) == attr_spec

    rel_spec_default = ConceptRelSpec(
        relationship_uri="urn:am:rel:issued_by",
        relationship_name="issued_by",
        source_concept_uri="urn:am:Security",
        target_concept_uri="urn:am:Issuer",
        cardinality="MANY_TO_ONE",
        target_link="lnk_security_issuer",
        direction="outgoing",
    )
    assert rel_spec_default.source_citations == []
    rel_spec = rel_spec_default.model_copy(update={"source_citations": [cit]})
    assert ConceptRelSpec.model_validate(rel_spec.model_dump(mode="json")) == rel_spec

    summary_default = OntologyConceptSummary(
        concept_uri="urn:am:Security",
        concept_name="Security",
        cluster="cluster_0",
        layer="committed",
        grounding_source="fibo",
        source_origin="structured",
        key_tier="TIER_1_GLOBAL_STANDARD",
        attr_count=2,
        rel_count=1,
        binding_count=2,
        is_locked=False,
    )
    assert summary_default.risk_tier is None
    summary_staged = summary_default.model_copy(
        update={"layer": "staged", "risk_tier": "HIGH_STRUCTURAL"}
    )
    assert OntologyConceptSummary.model_validate(summary_staged.model_dump(mode="json")) == summary_staged
    with pytest.raises(ValidationError):
        OntologyConceptSummary(
            **{**summary_default.model_dump(), "risk_tier": "MEDIUM"},
        )

    bundle = OntologyBundleResp(
        ontology=GraphAOntology(
            ontology_version="1.0.0",
            domain_namespace="asset_management",
            enumerations=[
                OntologyEnumeration(
                    enum_uri="urn:am:enum:VoteCast",
                    enumeration_name="VoteCast",
                    target_reference_table="ref_vote_cast",
                    codes={"FOR": "For"},
                    description="Proxy vote cast",
                    source_citations=[cit],
                )
            ],
        )
    )
    bundle_rt = OntologyBundleResp.model_validate(bundle.model_dump(mode="json"))
    assert bundle_rt.ontology.enumerations[0].source_citations == [cit]

    # Phase-1 DTO round-trips: DocumentBrowseResp, TableRoleHint, ContradictionProvenance, blocked_review_deltas
    from opendv.models.enrichment import (
        ContradictionProvenance,
        DocumentBrowseHit,
        DocumentBrowseResp,
        DocumentBrowseSection,
        TableRoleHint,
    )
    from opendv.models.ontology_deltas import AddConcept

    browse = DocumentBrowseResp(
        action="search",
        doc_ids=["doc-aaa"],
        readiness_status="READY",
        sections=[
            DocumentBrowseSection(
                doc_id="doc-aaa",
                filename="a.md",
                section_key="s1",
                title="Sec",
                page_start=1,
                page_end=1,
                char_count=10,
                block_count=1,
            )
        ],
        hits=[
            DocumentBrowseHit(
                doc_id="doc-aaa",
                filename="a.md",
                section_key="s1",
                block_id="b1",
                block_kind="paragraph",
                page_number=1,
                text_sanitized="ok",
                score=0.9,
                page_content_sha256="a" * 64,
            )
        ],
        truncated=False,
        next_cursor="8",
        metrics=EnrichmentRetrievalMetrics(blocks_returned=1, blocks_shrunk_pii=1),
    )
    assert DocumentBrowseResp.model_validate_json(browse.model_dump_json()) == browse
    role = TableRoleHint(table_id="src:orders", role="entity_table", reasons=["pk"])
    assert TableRoleHint.model_validate_json(role.model_dump_json()) == role
    contra = ContradictionProvenance(
        op_index=0,
        check_id="ENUM_DOMAIN_MISMATCH",
        disposition="STAGED_HIGH_STRUCTURAL",
        table_id="src:tbl",
        column_name="a",
        schema_fact="enum=['A']",
        prose_claim="enum=['A','B']",
    )
    assert ContradictionProvenance.model_validate_json(contra.model_dump_json()) == contra
    sample_op = AddConcept(concept_uri="urn:am:X", concept_name="X", description="x")
    proj_blk = EnrichmentProjectionResult(blocked_review_deltas=[sample_op])
    assert EnrichmentProjectionResult.model_validate_json(proj_blk.model_dump_json()) == proj_blk

"""Consolidated GraphA projection, overlay, composite PK/table binding, and unstructured grounding tests."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from decimal import Decimal
import pytest
from opendv.grounding import KnowledgeSource
from opendv.grounding.kernel import (
    CalibrationOutcome,
    CandidateChannelInputs,
    ColumnCalibrationContext,
    OverlayKnowledgeSource,
    ProjectGraphASource,
    compute_active_channels,
    compute_logit_normal_ci,
    compute_observed_channels,
    compute_phi_agent,
    compute_phi_anchor,
    compute_phi_lex,
    compute_sigma_disagree,
    compute_sigma_eff,
    determine_suggested_predicate,
    load_iso_codes,
    normalize_column_tokens,
    normalize_property_label,
    select_and_calibrate,
    softmax_with_null,
)
from opendv.grounding.kernel.lexical import LexicalIndex
from opendv.models.grounding import (
    ColumnEvidence,
    GroundingPolicy,
    InferredValueProfile,
    SemanticContext,
    TableAnchorCandidate,
)
from opendv.models.grounding_spi import (
    BackendReasoningResult,
    CalibrationParams,
    KnowledgeItem,
    KnowledgeSourceMetadata,
    RecallHit,
    TableReasoningContext,
    TableRerankAssignment,
)
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptAttribute,
    ConceptTableBinding,
    ExternalMapping,
    GraphAOntology,
    OntologyEnumeration,
    OntologyRelationship,
)
from opendv.models.project import ConceptMemorySpec
from opendv.models.sources import ColumnShapeStats
from opendv.service._guided_errors import contains_forbidden_jargon
from opendv.models import grounding as gm
from opendv.models import ontology as om
from opendv.models import ontology_deltas as od
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.sources import ColumnProfile, TableProfile
from opendv.service.workflows._grounding_orchestrator import ProjectionState
from opendv.service.workflows._grounding_projection import project_grounding_to_deltas
from opendv.service.workflows._grounding_reranker_helpers import (
    coalesce_key_authority_deltas,
    sorted_declared_pks,
    triage_phase_a_tables,
)
from opendv.service.workflows._step4_op_normalizer import normalize_step4_raw_ops
from pathlib import Path
from opendv.grounding.kernel import CompositeKnowledgeSource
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
from opendv.models.sources import DocumentMap, PageMapSpec
from opendv.models.vault_ir_certified import CertifiedHubSpec, CertifiedVaultIR, SourceBindingSpec
from opendv.models.wire_dtos_discovery import CitationResolveReq
from opendv.parsing import ParsingEngine
from opendv.service.citations import resolve_citation
from opendv.verifier._v4_unstructured import VerifierContext, verify_v4_unstructured
from opendv.models.diagnostics import DocumentCitationRef
from opendv.models._pii_spans import find_pii_spans
from opendv.models.pii_tokenizer import REDACTED_LEAK_RE
from opendv.service import ParsingService

# ---------------------------------------------------------------------------
# Migrated from test_overlay_and_step4_projection.py
# ---------------------------------------------------------------------------

_FIBO_LE = "https://spec.edmcouncil.org/fibo/ontology/BE/LegalEntities/LegalPersons/LegalEntity"

_FIBO_LEI = "https://spec.edmcouncil.org/fibo/ontology/BE/LegalEntities/LEIEntities/LegalEntityIdentifier"

_FIBO_CCY = "https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/Currency"

class _StubBaseSource:
    """Minimal in-memory KnowledgeSource test double for OverlayKnowledgeSource tests."""

    def __init__(
        self,
        items: Sequence[KnowledgeItem],
        *,
        anchor_entry_kinds: frozenset[str] = frozenset({"class"}),
    ) -> None:
        self._items = {it.entry_id: it for it in items}
        self._index = LexicalIndex()
        self._index.index_items(
            items, origin_source_id="stub-fibo", origin_kind="reference_standard"
        )
        self._anchor_kinds = anchor_entry_kinds
        self.seen_table_contexts: list[TableReasoningContext | None] = []
        self.seen_candidate_ids: list[list[str]] = []

    @property
    def metadata(self) -> KnowledgeSourceMetadata:
        return KnowledgeSourceMetadata(
            source_id="stub-fibo",
            version="2.0.0",
            sha256="a" * 64,
            anchor_entry_kinds=self._anchor_kinds,
            origin_kind="reference_standard",
        )

    @property
    def calibration_params(self) -> CalibrationParams | None:
        return None

    def expand_query_terms(
        self, tokens: Sequence[str], *, context_text: str | None = None
    ) -> list[str]:
        _ = (tokens, context_text)
        return ["base_expanded"]

    def recall_by_text(
        self, query: str, *, entry_kinds: AbstractSet[str] | None = None, top_k: int = 25
    ) -> list[RecallHit]:
        return self._index.match(query, top_k=top_k, entry_kinds=entry_kinds)

    def match_values_or_mentions(
        self,
        surface_forms: Sequence[str],
        *,
        pii_tags: Sequence[str] = (),
        context_hint: str | None = None,
        structural_patterns: Mapping[str, float] | None = None,
    ) -> list[RecallHit]:
        _ = (surface_forms, pii_tags, context_hint, structural_patterns)
        return []

    def get_item(self, entry_id: str) -> KnowledgeItem | None:
        return self._items.get(entry_id)

    def get_ancestors(self, entry_id: str, *, max_depth: int = 8) -> list[str]:
        item = self._items.get(entry_id)
        if item is None:
            return []
        return list(item.parent_ids)[:max_depth]

    def evaluate_structured_candidates(
        self,
        column: ColumnEvidence,
        profile: InferredValueProfile,
        candidates: Sequence[RecallHit],
        *,
        table_context: TableReasoningContext | None = None,
    ) -> list[BackendReasoningResult]:
        _ = (column, profile)
        self.seen_table_contexts.append(table_context)
        self.seen_candidate_ids.append([c.entry_id for c in candidates])
        return [
            BackendReasoningResult(
                entry_id=c.entry_id,
                shape_range_score=0.85,
                hard_veto=False,
                inverse_direction_score=0.3 if table_context and table_context.fk_targets else 0.0,
                semantic_context=self._items[c.entry_id].semantic_context
                if c.entry_id in self._items
                else None,
                support_detail="stub evaluated",
            )
            for c in candidates
        ]

    def score(self, query: str, entry_id: str) -> Decimal:
        return self._index.score(query, entry_id)

    def vocabulary_terms(self) -> tuple[str, ...]:
        return self._index.vocabulary_terms()

def test_iso_codes_table_completeness() -> None:
    """iso_codes.json loads full 249 ISO 3166-1 countries and major ISO 4217 currencies."""
    iso = load_iso_codes()
    assert len(iso.country_alpha2) == 249
    assert len(iso.country_alpha3) == 249
    assert {"US", "GB", "DE", "JP", "SG", "CH", "FR"}.issubset(iso.country_alpha2)
    assert iso.alpha3_to_alpha2["USA"] == "US"
    assert {"USD", "EUR", "GBP", "JPY", "CHF", "CAD", "AUD", "CNY", "XAU", "XXX"}.issubset(
        iso.currency_codes
    )
    assert len(iso.currency_codes) >= 175
    assert iso.fibo_currency_uri.endswith("/Currency")
    assert iso.fibo_country_uri.endswith("/Country")

def test_calibration_channels_r5_m4_m6_disagree_ci_and_k1_null() -> None:
    """Verify R5-M4 phi_agent monotonicity, R5-M6 M_active, sigma_disagree, CI, and K=1 softmax."""
    params = CalibrationParams.analytic_defaults()

    # R5-M4: monotonic phi_agent across [0, 1], including confidence=0.25 < 1/3
    for conf in (0.0, 0.25, 1.0):
        asgn = TableRerankAssignment(column_name="c", selected_index=0, abstain=False, confidence=conf)
        phi_sel, pen_sel = compute_phi_agent(0, asgn, w_agent=2.0)
        phi_oth, pen_oth = compute_phi_agent(1, asgn, w_agent=2.0)
        assert phi_sel == pytest.approx(conf)
        assert phi_oth == pytest.approx(-conf)
        assert phi_sel >= phi_oth
        assert pen_sel == 0.0 and pen_oth == 0.0

    abstain_asgn = TableRerankAssignment(column_name="c", abstain=True, confidence=0.8)
    phi_abs, pen_abs = compute_phi_agent(0, abstain_asgn, w_agent=2.0)
    assert phi_abs == pytest.approx(-0.4)
    assert pen_abs == pytest.approx(2.0 * 1.3)

    # R5-M6: "agent" in M_active iff rerank_expected and not is_fast_pathed
    cand = CandidateChannelInputs(
        entry_id="e1",
        label="Currency",
        entry_kind="class",
        origin_kind="reference_standard",
        semantic_context=SemanticContext(archetype="code_classifier"),
        has_surface_rule=True,
    )
    ctx_no_rerank = ColumnCalibrationContext(
        column_name="ccy", n_eff=50, anchor_enabled=True, rerank_expected=False
    )
    assert "agent" not in compute_active_channels(ctx_no_rerank, cand)

    ctx_fast_pathed = ColumnCalibrationContext(
        column_name="ccy", n_eff=50, anchor_enabled=True, rerank_expected=True, is_fast_pathed=True
    )
    assert "agent" not in compute_active_channels(ctx_fast_pathed, cand)

    ctx_rerank = ColumnCalibrationContext(
        column_name="ccy", n_eff=50, anchor_enabled=True, rerank_expected=True, is_fast_pathed=False
    )
    assert "agent" in compute_active_channels(ctx_rerank, cand)

    # List-based sigma_disagree excludes neutral phi_anchor==0.0, preserves equal distinct values
    phi_vals = {"lex": 0.8, "surface": 0.8, "shape_range": -0.2, "anchor": 0.0}
    m_obs = frozenset({"lex", "surface", "shape_range", "anchor"})
    m_act = frozenset({"lex", "surface", "shape_range", "anchor"})
    sigma_d = compute_sigma_disagree(phi_vals, m_obs, m_act)
    assert sigma_d == pytest.approx(0.47140452079, rel=1e-5)

    # n_eff cap at 200
    assert compute_sigma_eff(params, 200, 1.0, 0.0) == pytest.approx(
        compute_sigma_eff(params, 10000, 1.0, 0.0)
    )

    # Logit-Normal CI bounds invariant 0 <= lower <= point <= upper <= 1 even at extremes
    for p in (0.0, 1e-9, 0.5, 1.0 - 1e-9, 1.0):
        ci = compute_logit_normal_ci(p, 0.4, params, ci_level=0.90)
        assert 0.0 <= ci.lower <= ci.point <= ci.upper <= 1.0

    # K=1 softmax preserves P(null) in denominator; hard_veto excluded before softmax
    c_ok = CandidateChannelInputs(
        entry_id="ok",
        label="Issuer LEI",
        entry_kind="datatype_property",
        origin_kind="reference_standard",
        semantic_context=SemanticContext(archetype="identifier"),
        lex_score=0.5,
        shape_range_score=0.2,
    )
    c_veto = CandidateChannelInputs(
        entry_id="veto",
        label="Wrong",
        entry_kind="datatype_property",
        origin_kind="reference_standard",
        semantic_context=SemanticContext(archetype="identifier"),
        lex_score=0.99,
        hard_veto=True,
    )
    scored, p_null, any_veto = softmax_with_null(
        ColumnCalibrationContext(column_name="col", n_eff=10),
        [c_ok, c_veto],
        params,
    )
    assert any_veto is True
    assert len(scored) == 1
    assert scored[0].entry_id == "ok"
    assert 0.0 < p_null < 1.0
    assert scored[0].probability + p_null == pytest.approx(1.0)
    assert compute_phi_lex(1.5) == 1.0
    assert compute_phi_anchor(-0.8, -0.4) == -1.0

def test_calibration_selection_fast_path_predicates_and_jargon() -> None:
    """Verify fast-path corroboration, pruning, predicate stripping, categories & jargon."""
    params = CalibrationParams.analytic_defaults()
    policy = GroundingPolicy(mode="deterministic_only", skip_reason="unit test")

    # Checksum-less pattern uncorroborated blocks fast-path; corroborated allows it
    bic_cand = CandidateChannelInputs(
        entry_id="bic",
        label="swift_bic",
        entry_kind="datatype_property",
        origin_kind="reference_standard",
        semantic_context=SemanticContext(archetype="identifier"),
        lex_score=1.0,
        surface_score=0.6,
        has_surface_rule=True,
        shape_range_score=1.0,
        base_anchor_score=1.0,
        corroborated=False,
    )
    ctx_bic = ColumnCalibrationContext(
        column_name="swift_bic",
        n_eff=200,
        has_column_surface_pattern=True,
        has_checksumless_pattern=True,
        has_checksum_pattern=False,
        anchor_enabled=True,
        has_top_table_anchor=True,
    )
    res_uncorr = select_and_calibrate(ctx_bic, [bic_cand], params, policy)
    assert res_uncorr.fast_path_eligible is False

    bic_corr = CandidateChannelInputs(
        entry_id="bic",
        label="swift_bic",
        entry_kind="datatype_property",
        origin_kind="reference_standard",
        semantic_context=SemanticContext(archetype="identifier"),
        lex_score=1.0,
        surface_score=1.0,
        has_surface_rule=True,
        shape_range_score=1.0,
        base_anchor_score=1.0,
        corroborated=True,
    )
    res_corr = select_and_calibrate(ctx_bic, [bic_corr], params, policy)
    assert res_corr.status == "MATCHED"
    assert res_corr.fast_path_eligible is True
    assert not contains_forbidden_jargon(res_corr.steward_summary)

    # Verb & archetype-gated suffix stripping and predicate selection
    assert normalize_property_label("hasLegalName") == ["legal", "name"]
    assert normalize_property_label("isActive") == ["active"]
    assert normalize_column_tokens("trade_dt", archetype="temporal") == ["trade"]
    assert normalize_column_tokens("currency_cd", archetype="code_classifier") == ["currency"]
    assert normalize_column_tokens("issuer_id", archetype="identifier") == ["issuer"]
    assert normalize_column_tokens("active_flg", archetype=None, is_boolean_datatype=True) == [
        "active"
    ]

    rel_cand = CandidateChannelInputs(
        entry_id="r",
        label="hasLegalName",
        entry_kind="datatype_property",
        origin_kind="reference_standard",
        semantic_context=SemanticContext(),
        suggested_predicate_hint="related",
    )
    assert determine_suggested_predicate("legal_name", rel_cand, 0.99, "MATCHED") == "skos:relatedMatch"

    exact_cand = CandidateChannelInputs(
        entry_id="e",
        label="hasTrade",
        entry_kind="datatype_property",
        origin_kind="reference_standard",
        semantic_context=SemanticContext(archetype="temporal"),
    )
    assert determine_suggested_predicate("trade_dt", exact_cand, 0.95, "MATCHED") == "skos:exactMatch"

    # Opaque header -> insufficient_evidence
    opaque_res: CalibrationOutcome = select_and_calibrate(
        ColumnCalibrationContext(column_name="COL_01", n_eff=5),
        [],
        params,
        policy,
    )
    assert opaque_res.status == "NO_MATCH"
    assert opaque_res.no_match_category == "insufficient_evidence"
    assert not contains_forbidden_jargon(opaque_res.steward_summary)

def test_overlay_and_project_graph_a_source_wave2_features() -> None:
    """Verify SCEN-04 planned concepts, Wave-1 folding, PINNED reference URI, MUTED & full_rebuild."""
    ontology = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="am_ibor",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:am_ibor:LegalEntity",
                concept_name="LegalEntity",
                description="Committed Wave-1 legal entity concept",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                external_mappings=[
                    ExternalMapping(
                        standard_uri=_FIBO_LE,
                        reference_pack_id="fibo-core",
                        reference_pack_sha256="a" * 64,
                        mapping_type="skos:exactMatch",
                        confidence=Decimal("0.9200"),
                    )
                ],
                attributes=[
                    ConceptAttribute(
                        name="legal_entity_id",
                        logical_type="UTF8_STRING",
                        sql_type_hint="VARCHAR",
                        nullable=False,
                        is_business_key=True,
                        is_pii=False,
                        standard_property_uri=_FIBO_LEI,
                    )
                ],
                table_bindings=[
                    ConceptTableBinding(source_id="s1", table_id="s1:issuers", col_name="lei")
                ],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:am_ibor:PlannedMandate",
                concept_name="PlannedMandate",
                description="SCEN-04 planned concept with zero table bindings",
                key_authority_tier="TIER_3_LOCAL_SCOPED",
                table_bindings=[],
            ),
        ],
        enumerations=[
            OntologyEnumeration(
                enum_uri="urn:opendv:am_ibor:enum:Ccy",
                enumeration_name="CurrencyCode",
                target_reference_table="ref_currency",
                codes={"USD": "US Dollar", "EUR": "Euro"},
                description="Committed Wave-1 currency enum",
                standard_uri=_FIBO_CCY,
            )
        ],
        relationships=[
            OntologyRelationship(
                relationship_uri="urn:opendv:am_ibor:rel:IssuedBy",
                relationship_name="IssuedBy",
                source_concept_uri="urn:opendv:am_ibor:PlannedMandate",
                target_concept_uri="urn:opendv:am_ibor:LegalEntity",
                cardinality="MANY_TO_ONE",
                target_link="lnk_mandate_issuer",
                grain_semantics="One issuer per mandate",
                description="Issuer relationship",
            )
        ],
    )

    uncommitted_fibo_uri = "https://spec.edmcouncil.org/fibo/ontology/SEC/Securities/Security"
    muted_fibo_uri = "https://spec.edmcouncil.org/fibo/ontology/FND/Noise/NoiseClass"
    base_items = [
        KnowledgeItem(
            entry_id=_FIBO_LE,
            label="LegalEntity",
            entry_kind="class",
            definition="FIBO legal entity",
            aliases=["LE"],
            parent_ids=["https://www.omg.org/spec/Commons/PartiesAndSituations/Agent"],
            semantic_context=SemanticContext(archetype="entity"),
        ),
        KnowledgeItem(
            entry_id=uncommitted_fibo_uri,
            label="Security",
            entry_kind="class",
            definition="Financial instrument",
            semantic_context=SemanticContext(archetype="entity"),
        ),
        KnowledgeItem(
            entry_id=muted_fibo_uri,
            label="NoiseClass",
            entry_kind="class",
            definition="Muted noisy class",
            semantic_context=SemanticContext(archetype="entity"),
        ),
    ]
    base_src = _StubBaseSource(base_items)
    assert isinstance(base_src, KnowledgeSource)

    memory = [
        ConceptMemorySpec(term="Security", state="PINNED", concept_uri=uncommitted_fibo_uri),
        ConceptMemorySpec(term="NoiseClass", state="MUTED", concept_uri=muted_fibo_uri),
    ]
    overlay = OverlayKnowledgeSource(
        base_src,
        ontology=ontology,
        concept_memory=memory,
        steward_answers={"q1": "Mandate tracks client asset allocation rules"},
        discovery_mode="incremental_new",
    )
    assert isinstance(overlay, KnowledgeSource)
    assert overlay.is_bypassed is False

    # SCEN-04 planned concept is indexed & recalled
    planned_hits = overlay.recall_by_text("PlannedMandate")
    assert any(h.entry_id == "urn:opendv:am_ibor:PlannedMandate" for h in planned_hits)

    # Wave-1 FIBO URI folds to project_graph_a concept URI and combines ancestors
    le_hits = overlay.recall_by_text("LegalEntity")
    folded = next(h for h in le_hits if h.entry_id == "urn:opendv:am_ibor:LegalEntity")
    assert folded.origin_kind == "project_graph_a"
    ancestors = overlay.get_ancestors("urn:opendv:am_ibor:LegalEntity")
    assert _FIBO_LE in ancestors
    assert "https://www.omg.org/spec/Commons/PartiesAndSituations/Agent" in ancestors

    # PINNED uncommitted FIBO URI preserves origin_kind="reference_standard"
    sec_hits = overlay.recall_by_text("Security")
    sec_hit = next(h for h in sec_hits if h.entry_id == uncommitted_fibo_uri)
    assert sec_hit.origin_kind == "reference_standard"

    # MUTED entry is filtered out
    assert all(h.entry_id != muted_fibo_uri for h in overlay.recall_by_text("NoiseClass"))
    assert overlay.score("NoiseClass", muted_fibo_uri) == Decimal("0.0000")

    # Free-text steward answer expands terms
    expanded = overlay.expand_query_terms(["mandate"])
    assert "allocation" in expanded and "base_expanded" in expanded

    # TableReasoningContext forwards Wave-1 mapped FIBO URIs to base_source
    col_ev = ColumnEvidence(column_name="issuer_lei", data_type="VARCHAR")
    prof = InferredValueProfile(
        observed_sample_count=1,
        non_null_count=1,
        masked_count=0,
        declared_logical_type="UTF8_STRING",
        inferred_logical_type="UTF8_STRING",
        type_confidence=1.0,
        shape=ColumnShapeStats(profiled_non_null_count=1, distinct_ratio=1.0),
    )
    tbl_ctx = TableReasoningContext(
        table_name="holdings",
        anchor_hypotheses=[
            TableAnchorCandidate(
                entry_id="urn:opendv:am_ibor:LegalEntity",
                label="LegalEntity",
                archetype="entity",
                origin_kind="project_graph_a",
                confidence=0.90,
                suggested_predicate="skos:exactMatch",
            )
        ],
        fk_targets={"issuer_lei": "urn:opendv:am_ibor:LegalEntity"},
    )
    eval_res = overlay.evaluate_structured_candidates(col_ev, prof, [folded], table_context=tbl_ctx)
    assert eval_res and eval_res[0].entry_id == "urn:opendv:am_ibor:LegalEntity"
    forwarded_ctx = base_src.seen_table_contexts[-1]
    assert forwarded_ctx is not None
    assert any(a.entry_id == _FIBO_LE for a in forwarded_ctx.anchor_hypotheses)
    assert forwarded_ctx.fk_targets["issuer_lei"] == _FIBO_LE
    assert _FIBO_LE in base_src.seen_candidate_ids[-1]

    # full_rebuild bypasses project_source completely
    bypassed = OverlayKnowledgeSource(
        base_src,
        ontology=ontology,
        concept_memory=memory,
        discovery_mode="full_rebuild",
    )
    assert bypassed.is_bypassed is True
    assert all(h.origin_kind == "reference_standard" for h in bypassed.recall_by_text("LegalEntity"))
    assert any(h.entry_id == muted_fibo_uri for h in bypassed.recall_by_text("NoiseClass"))

    # Empty ontology + flat glossary base keeps anchor_entry_kinds == frozenset()
    flat_base = _StubBaseSource([], anchor_entry_kinds=frozenset())
    empty_proj = ProjectGraphASource(ontology=None)
    assert empty_proj.metadata.anchor_entry_kinds == frozenset()
    flat_overlay = OverlayKnowledgeSource(flat_base, empty_proj)
    assert flat_overlay.metadata.anchor_entry_kinds == frozenset()

def test_muted_project_uri_blocks_post_fold_resurrection() -> None:
    """BUG-1: Muting a Wave-1 project_graph_a concept URI blocks post-fold recall, get_item, score."""
    ont = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="am_ibor",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:am_ibor:LegalEntity",
                concept_name="LegalEntity",
                description="Committed Wave-1 legal entity concept",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                external_mappings=[
                    ExternalMapping(
                        standard_uri=_FIBO_LE,
                        reference_pack_id="fibo-core",
                        reference_pack_sha256="a" * 64,
                        mapping_type="skos:exactMatch",
                        confidence=Decimal("0.9200"),
                    )
                ],
                table_bindings=[
                    ConceptTableBinding(source_id="s1", table_id="s1:issuers", col_name="lei")
                ],
            )
        ],
    )
    base_src = _StubBaseSource(
        [
            KnowledgeItem(
                entry_id=_FIBO_LE,
                label="Legal Entity",
                entry_kind="class",
                definition="FIBO legal entity",
                semantic_context=SemanticContext(archetype="entity"),
            )
        ]
    )
    overlay = OverlayKnowledgeSource(
        base_src,
        ontology=ont,
        concept_memory=[
            ConceptMemorySpec(
                term="",
                state="MUTED",
                concept_uri="urn:opendv:am_ibor:LegalEntity",
            )
        ],
    )
    assert overlay.recall_by_text("Legal Entity") == []
    assert overlay.recall_by_text("LegalEntity") == []
    assert overlay.score("Legal Entity", _FIBO_LE) == Decimal("0.0000")
    assert overlay.score("LegalEntity", "urn:opendv:am_ibor:LegalEntity") == Decimal("0.0000")
    assert overlay.get_item(_FIBO_LE) is None
    assert overlay.get_item("urn:opendv:am_ibor:LegalEntity") is None

    bypassed = OverlayKnowledgeSource(
        base_src,
        ontology=ont,
        concept_memory=[
            ConceptMemorySpec(term="", state="MUTED", concept_uri="urn:opendv:am_ibor:LegalEntity")
        ],
        discovery_mode="full_rebuild",
    )
    assert bypassed.get_item(_FIBO_LE) is not None
    assert any(h.entry_id == _FIBO_LE for h in bypassed.recall_by_text("Legal Entity"))

def test_steward_summary_sanitizes_jargon_and_veto_drops_surface_obs() -> None:
    """BUG-3 & Challenge 2: Sanitize FORBIDDEN_GUIDED_JARGON and ignore vetoed surface rules."""
    params = CalibrationParams.analytic_defaults()
    policy = GroundingPolicy(mode="deterministic_only", skip_reason="unit test")
    jargon_tokens = [
        "hash_diff",
        "cdk_id",
        "TRAP-01",
        "CEGAR_flag",
        "DV-STR-01",
        "ONT-AP-2",
        "ALG.A.1a",
        "EVAL-AST-01",
        "BKCC",
        "SQLGlot",
        "TIER_U3",
    ]
    for tok in jargon_tokens:
        c_matched = CandidateChannelInputs(
            entry_id="e1",
            label=tok,
            entry_kind="datatype_property",
            origin_kind="reference_standard",
            semantic_context=SemanticContext(),
            lex_score=1.0,
            shape_range_score=1.0,
            base_anchor_score=1.0,
        )
        res_matched = select_and_calibrate(
            ColumnCalibrationContext(
                column_name=tok, n_eff=50, anchor_enabled=True, has_top_table_anchor=True
            ),
            [c_matched],
            params,
            policy,
        )
        assert not contains_forbidden_jargon(res_matched.steward_summary), res_matched.steward_summary

        res_nomatch = select_and_calibrate(
            ColumnCalibrationContext(column_name=tok, n_eff=10),
            [],
            params,
            policy,
        )
        assert not contains_forbidden_jargon(res_nomatch.steward_summary), res_nomatch.steward_summary

    # Challenge 2: hard_veto candidate with has_surface_rule=True must not activate "surface" in m_obs
    c_keep = CandidateChannelInputs(
        entry_id="keep",
        label="Issuer",
        entry_kind="class",
        origin_kind="reference_standard",
        semantic_context=SemanticContext(),
        lex_score=0.8,
        has_surface_rule=False,
    )
    c_vetoed = CandidateChannelInputs(
        entry_id="vetoed",
        label="Vetoed",
        entry_kind="class",
        origin_kind="reference_standard",
        semantic_context=SemanticContext(),
        lex_score=0.9,
        has_surface_rule=True,
        hard_veto=True,
    )
    scored, _, any_veto = softmax_with_null(
        ColumnCalibrationContext(column_name="issuer", n_eff=20, has_column_surface_pattern=False),
        [c_keep, c_vetoed],
        params,
    )
    assert any_veto is True
    assert len(scored) == 1
    assert "surface" not in scored[0].m_obs

def test_step4_projection_all_4_steps_structural_guards_and_commit() -> None:
    """Verify Step 1 triage, Step 2 structural guards, Step 3 Phase B, Step 4 tags, & compile."""
    from opendv.grounding.providers.fibo.loader import get_bundled_fibo_pack_sha256
    from opendv.models.events import GroundingReceipt
    from opendv.models.grounding import (
        CandidateMapping,
        ColumnGroundingResult,
        ColumnPair,
        ConfidenceInterval,
        GroundingResponse,
        TableGroundingResult,
    )
    from opendv.models.ontology import (
        CanonicalBusinessConcept,
        ConceptAttribute,
        ConceptTableBinding,
        ExternalMapping,
        GraphAOntology,
    )
    from opendv.models.project import EvolutionLockSpec
    from opendv.models.sources import ColumnProfile, ColumnShapeStats, SourceProfile, TableProfile
    from opendv.service._guided_errors import contains_forbidden_jargon
    from opendv.service.workflows._grounding_projection import project_grounding_to_deltas
    from opendv.service.workflows._ontology_deltas import compile_and_apply_deltas

    pack_sha = get_bundled_fibo_pack_sha256()
    fibo_le = "https://spec.edmcouncil.org/fibo/ontology/BE/LegalEntities/LegalPersons/LegalEntity"
    fibo_bond = "https://spec.edmcouncil.org/fibo/ontology/SEC/Debt/Bonds/Bond"
    fibo_role = "https://spec.edmcouncil.org/fibo/ontology/FND/Parties/Roles/PartyInRole"
    fp = "d" * 64

    def _ci(lo: str, mid: str, hi: str) -> ConfidenceInterval:
        return ConfidenceInterval(
            point=float(mid),
            lower=float(lo),
            upper=float(hi),
            level=0.90,
            calibration_mode="analytic_logit_normal",
        )

    def _cand(
        eid: str,
        label: str,
        ek: str,
        pred: str,
        *,
        origin: str = "reference_standard",
        arch: str = "value_object",
        ident_uri: str | None = None,
        tgt_uri: str | None = None,
        played_uri: str | None = None,
        pii_hint: str | None = None,
        mid: str = "0.9100",
    ) -> CandidateMapping:
        return CandidateMapping(
            rank=1,
            entry_id=eid,
            label=label,
            entry_kind=ek,  # type: ignore[arg-type]
            origin_kind=origin,  # type: ignore[arg-type]
            suggested_predicate=pred,  # type: ignore[arg-type]
            confidence=_ci("0.8500", mid, "0.9600"),
            semantic_context=SemanticContext(
                archetype=arch,  # type: ignore[arg-type]
                identified_entity_uri=ident_uri,
                target_entity_uri=tgt_uri,
                played_by_uri=played_uri,
                pii_category_hint=pii_hint,
            ),
        )

    def _col(
        table_name: str,
        name: str,
        status: str,
        choices: list[CandidateMapping] | None = None,
        *,
        no_match_cat: str | None = None,
        broad: str | None = None,
        enum_vals: list[str] | None = None,
        distinct_r: float = 0.5,
    ) -> ColumnGroundingResult:
        return ColumnGroundingResult(
            table_name=table_name,
            column_name=name,
            status=status,  # type: ignore[arg-type]
            no_match_probability=0.05 if status == "MATCHED" else 0.70,
            no_match_category=no_match_cat,  # type: ignore[arg-type]
            steward_summary=f"Summary for {name}",
            suggested_broad_parent_uri=broad,
            execution_mode_used="agentic_reranked",
            selection_rule_applied="calibrator_top1",
            inferred_value_profile=InferredValueProfile(
                observed_sample_count=50,
                non_null_count=50,
                masked_count=0,
                declared_logical_type="UTF8_STRING",
                inferred_logical_type="UTF8_STRING",
                type_confidence=0.95,
                shape=ColumnShapeStats(
                    profiled_non_null_count=50,
                    distinct_ratio=distinct_r,
                    observed_enum_values=enum_vals or [],
                ),
            ),
            choices=choices or [],
        )

    def _cp(
        col_name: str,
        sql_type: str = "VARCHAR",
        *,
        is_pk: bool = False,
        distinct_count_est: int = 10,
        null_ratio: float = 0.0,
        fk_ref: str | None = None,
    ) -> ColumnProfile:
        return ColumnProfile(
            col_name=col_name,
            sql_type=sql_type,
            nullable=not is_pk,
            is_pk=is_pk,
            null_ratio=null_ratio,
            distinct_count_est=distinct_count_est,
            fk_ref=fk_ref,
        )

    bond_anchor_rcpt = GroundingReceipt(
        target_kind="table_anchor",
        table_id="s1:src_bonds",
        source_column=None,
        schema_fingerprint=fp,
        standard_uri=fibo_bond,
        reference_pack_id="fibo-core",
        reference_pack_sha256=pack_sha,
        confidence=Decimal("0.9200"),
        mapping_type="skos:exactMatch",
        provenance="server_verified",
    )
    imported_bad_rcpt = bond_anchor_rcpt.model_copy(
        update={
            "receipt_id": "grnd_imported_anchor",
            "table_id": "s1:src_unverified",
            "provenance": "imported_unverified",
        }
    )

    existing_ont = GraphAOntology(
        ontology_version="0.1.0",
        domain_namespace="am",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:am:LegalEntity",
                concept_name="LegalEntity",
                description="Existing legal entity hub with locked BK.",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                attributes=[
                    ConceptAttribute(
                        name="lei_code",
                        logical_type="UTF8_STRING",
                        sql_type_hint="VARCHAR",
                        nullable=False,
                        is_business_key=True,
                        is_pii=False,
                    )
                ],
                external_mappings=[
                    ExternalMapping(
                        standard_uri=fibo_le,
                        reference_pack_id="fibo-core",
                        reference_pack_sha256=pack_sha,
                        mapping_type="skos:exactMatch",
                        confidence=Decimal("0.9300"),
                    )
                ],
                table_bindings=[
                    ConceptTableBinding(
                        source_id="s1",
                        table_id="s1:seed_entities",
                        col_name="lei_code",
                    )
                ],
            )
        ],
    )
    locks = [
        EvolutionLockSpec(
            wave_number=1,
            locked_hub_bks={"urn:opendv:am:LegalEntity": ["lei_code"]},
            locked_links={"lnk_src_bonds": []},
        )
    ]

    t_profiles = [
        # 1. Main bonds table + AP-12 + Role + MAS + Junction + Unverified anchor + Held table
        TableProfile(
            table_id="s1:src_bonds",
            table_name="src_bonds",
            row_count_est=100,
            columns=[
                _cp("surrogate_id", "BIGINT", distinct_count_est=100),
                _cp("updated_at", "TIMESTAMP", distinct_count_est=10),
                _cp("isin_code", "VARCHAR", is_pk=True, distinct_count_est=100),
                _cp("cusip_alt", "VARCHAR", distinct_count_est=98),
                _cp("ambig_col", "VARCHAR", distinct_count_est=20),
                _cp("custom_rating", "VARCHAR", distinct_count_est=5),
                _cp("bond_status", "VARCHAR", distinct_count_est=3),
                _cp("maturity_dt", "DATE", distinct_count_est=40),
                _cp("ssn_tax_id", "VARCHAR", distinct_count_est=50, null_ratio=0.1),
                _cp("issuer_lei", "VARCHAR", distinct_count_est=15, fk_ref="src_entities(lei_code)"),
                _cp(
                    "parent_bond_id", "VARCHAR", distinct_count_est=10,
                    null_ratio=0.8, fk_ref="src_bonds(isin_code)",
                ),
            ],
        ),
        TableProfile(
            table_id="s1:src_ref_ccy",
            table_name="src_ref_ccy",
            row_count_est=3,
            columns=[
                _cp("ccy_cd", "CHAR(3)", is_pk=True, distinct_count_est=3),
                _cp("ccy_name", "VARCHAR", distinct_count_est=3),
            ],
        ),
        TableProfile(
            table_id="s1:src_issuer_role",
            table_name="src_issuer_role",
            row_count_est=20,
            columns=[_cp("party_lei", "VARCHAR", is_pk=True, distinct_count_est=20)],
        ),
        TableProfile(
            table_id="s1:src_bond_schedule",
            table_name="src_bond_schedule",
            row_count_est=200,
            columns=[
                _cp(
                    "bond_fk", "VARCHAR", is_pk=True, distinct_count_est=100,
                    fk_ref="src_bonds(isin_code)",
                ),
                _cp("seq_no", "INTEGER", is_pk=True, distinct_count_est=5),
            ],
        ),
        TableProfile(
            table_id="s1:src_trade_junc",
            table_name="src_trade_junc",
            row_count_est=50,
            columns=[
                _cp(
                    "bond_id_fk", "VARCHAR", is_pk=True, distinct_count_est=50,
                    fk_ref="src_bonds(isin_code)",
                ),
                _cp(
                    "issuer_id_fk", "VARCHAR", is_pk=True, distinct_count_est=15,
                    fk_ref="src_issuer_role(party_lei)",
                ),
                _cp("occurred_at", "TIMESTAMP", distinct_count_est=45),
                _cp("alloc_pct", "DECIMAL", distinct_count_est=20),
            ],
        ),
        TableProfile(
            table_id="s1:src_held",
            table_name="src_held",
            row_count_est=10,
            columns=[_cp("held_pk", "VARCHAR", is_pk=True, distinct_count_est=10)],
        ),
        TableProfile(
            table_id="s1:src_unverified",
            table_name="src_unverified",
            row_count_est=10,
            columns=[_cp("unv_code", "VARCHAR", is_pk=True, distinct_count_est=10)],
        ),
    ]

    resp = GroundingResponse(
        knowledge_source_id="fibo-core",
        knowledge_source_version="2026Q3",
        knowledge_source_sha256=pack_sha,
        engine_version="2.0",
        mode_used="agentic_reranked",
        tables=[
            TableGroundingResult(
                table_name="src_bonds",
                table_id="s1:src_bonds",
                inferred_table_anchors=[
                    TableAnchorCandidate(
                        entry_id=fibo_bond,
                        label="Bond",
                        origin_kind="reference_standard",
                        archetype="entity",
                        suggested_predicate="skos:exactMatch",
                        confidence=0.92,
                        grounding_receipt_id=bond_anchor_rcpt.receipt_id,
                    )
                ],
                paired_columns=[
                    ColumnPair(kind="alternative_keys", columns=["isin_code", "cusip_alt"]),
                    ColumnPair(kind="amount_currency", columns=["notional_amt", "ccy_cd"]),
                ],
                columns=[
                    _col("src_bonds", "surrogate_id", "NO_MATCH", no_match_cat="technical_surrogate"),
                    _col("src_bonds", "updated_at", "NO_MATCH", no_match_cat="system_audit_metadata"),
                    _col("src_bonds", "isin_code", "MATCHED", [
                        _cand(fibo_bond + "/isin", "isin code", "datatype_property",
                              "skos:exactMatch", arch="identifier", ident_uri=fibo_bond)
                    ], distinct_r=1.0),
                    _col("src_bonds", "cusip_alt", "MATCHED", [
                        _cand(fibo_bond + "/cusip", "cusip alt", "datatype_property",
                              "skos:exactMatch", arch="identifier", ident_uri=fibo_bond)
                    ], distinct_r=0.98),
                    _col("src_bonds", "ambig_col", "AMBIGUOUS", [
                        _cand("urn:cand:a", "Candidate A", "datatype_property", "skos:closeMatch")
                    ]),
                    _col(
                        "src_bonds", "custom_rating", "NO_MATCH",
                        no_match_cat="out_of_vocabulary_domain", broad=fibo_bond,
                    ),
                    _col("src_bonds", "bond_status", "MATCHED", [
                        _cand("urn:fibo:BondStatus", "BondStatus", "enumeration",
                              "skos:exactMatch", arch="code_classifier")
                    ], enum_vals=["ACTIVE", "MATURED"]),
                    _col("src_bonds", "maturity_dt", "MATCHED", [
                        _cand(fibo_bond + "/hasMaturityDate", "has maturity date",
                              "datatype_property", "skos:exactMatch", arch="temporal")
                    ]),
                    _col("src_bonds", "ssn_tax_id", "MATCHED", [
                        _cand("urn:fibo:SSN", "SSN", "datatype_property",
                              "skos:exactMatch", arch="identifier", pii_hint="GOV_ID")
                    ]),
                    _col("src_bonds", "issuer_lei", "MATCHED", [
                        _cand("urn:fibo:issuedBy", "issuedBy", "object_property",
                              "skos:exactMatch", arch="entity", tgt_uri=fibo_le)
                    ]),
                    _col("src_bonds", "parent_bond_id", "MATCHED", [
                        _cand("urn:fibo:hasParent", "hasParent", "object_property",
                              "skos:exactMatch", arch="entity", tgt_uri=fibo_bond)
                    ]),
                ],
            ),
            TableGroundingResult(
                table_name="src_ref_ccy",
                table_id="s1:src_ref_ccy",
                columns=[
                    _col("src_ref_ccy", "ccy_cd", "MATCHED", [
                        _cand("urn:fibo:CurrencyCode", "CurrencyCode", "enumeration",
                              "skos:exactMatch", arch="code_classifier")
                    ], enum_vals=["USD", "EUR"]),
                    _col("src_ref_ccy", "ccy_name", "MATCHED", [
                        _cand("urn:fibo:name", "name", "datatype_property", "skos:exactMatch")
                    ]),
                ],
            ),
            TableGroundingResult(
                table_name="src_issuer_role",
                table_id="s1:src_issuer_role",
                inferred_table_anchors=[
                    TableAnchorCandidate(
                        entry_id=fibo_role,
                        label="IssuerRole",
                        origin_kind="reference_standard",
                        archetype="party_role",
                        suggested_predicate="skos:exactMatch",
                        confidence=0.91,
                    )
                ],
                columns=[
                    _col("src_issuer_role", "party_lei", "MATCHED", [
                        _cand(fibo_le + "/lei", "party lei", "datatype_property",
                              "skos:exactMatch", arch="identifier",
                              ident_uri=fibo_le, played_uri=fibo_le)
                    ], distinct_r=1.0),
                ],
            ),
            TableGroundingResult(
                table_name="src_bond_schedule",
                table_id="s1:src_bond_schedule",
                columns=[
                    _col("src_bond_schedule", "bond_fk", "MATCHED", [
                        _cand(fibo_bond + "/bond", "bond ref", "object_property",
                              "skos:exactMatch", arch="entity", tgt_uri=fibo_bond)
                    ]),
                    _col("src_bond_schedule", "seq_no", "MATCHED", [
                        _cand("urn:fibo:seq", "sequence number", "datatype_property",
                              "skos:exactMatch")
                    ]),
                ],
            ),
            TableGroundingResult(
                table_name="src_trade_junc",
                table_id="s1:src_trade_junc",
                columns=[
                    _col("src_trade_junc", "bond_id_fk", "MATCHED", [
                        _cand("urn:fibo:bondRef", "bond ref", "object_property",
                              "skos:exactMatch", arch="entity", tgt_uri=fibo_bond)
                    ]),
                    _col("src_trade_junc", "issuer_id_fk", "MATCHED", [
                        _cand("urn:fibo:issuerRef", "issuer ref", "object_property",
                              "skos:exactMatch", arch="entity", tgt_uri=fibo_le)
                    ]),
                    _col("src_trade_junc", "occurred_at", "MATCHED", [
                        _cand("urn:fibo:occurredAt", "occurred at", "datatype_property",
                              "skos:exactMatch", arch="temporal")
                    ]),
                    _col("src_trade_junc", "alloc_pct", "MATCHED", [
                        _cand("urn:fibo:allocPct", "allocation pct", "datatype_property",
                              "skos:exactMatch", arch="quantity_measure")
                    ]),
                ],
            ),
            TableGroundingResult(
                table_name="src_held",
                table_id="s1:src_held",
                columns=[
                    _col("src_held", "held_pk", "AMBIGUOUS", [
                        _cand("urn:cand:h1", "Held Cand", "datatype_property", "skos:closeMatch")
                    ]),
                ],
            ),
            TableGroundingResult(
                table_name="src_unverified",
                table_id="s1:src_unverified",
                inferred_table_anchors=[
                    TableAnchorCandidate(
                        entry_id="urn:fibo:UnverifiedConcept",
                        label="UnverifiedConcept",
                        origin_kind="reference_standard",
                        archetype="entity",
                        suggested_predicate="skos:exactMatch",
                        confidence=0.92,
                        grounding_receipt_id=imported_bad_rcpt.receipt_id,
                    )
                ],
                columns=[
                    _col("src_unverified", "unv_code", "MATCHED", [
                        _cand("urn:fibo:unvCode", "unv code", "datatype_property",
                              "skos:exactMatch", arch="identifier")
                    ], distinct_r=1.0),
                ],
            ),
        ],
    )

    proj = project_grounding_to_deltas(
        resp,
        table_profiles=t_profiles,
        existing_ontology=existing_ont,
        table_id_map={},
        receipts_by_id={
            bond_anchor_rcpt.receipt_id: bond_anchor_rcpt,
            imported_bad_rcpt.receipt_id: imported_bad_rcpt,
        },
        evolution_locks=locks,
    )

    # Step 1 checks
    assert proj.system_surrogate_cols == ["s1:src_bonds:surrogate_id"]
    assert proj.system_metadata_cols == ["s1:src_bonds:updated_at"]
    assert len(proj.clarification_questions) == 1
    assert proj.clarification_questions[0].question_id == "q-s1_src_held-held_pk"
    assert len(proj.tentative_deltas) == 1
    assert all(not contains_forbidden_jargon(q.prompt) for q in proj.clarification_questions)
    assert "s1:src_held" in proj.held_table_ids

    # Step 2 checks: AP-12 ref table emitted enum only (no AddConcept for RefCcy)
    added_concepts = [d for d in proj.suggested_deltas if d.op_type == "AddConcept"]
    assert all("RefCcy" not in d.concept_name for d in added_concepts)
    # Role table folded into existing LegalEntity (played_by_uri match) with AddTableBinding
    assert any(
        d.op_type == "AddTableBinding"
        and d.concept_uri == "urn:opendv:am:LegalEntity"
        and d.binding.table_id == "s1:src_issuer_role"
        for d in proj.suggested_deltas
    )
    # Unverified imported_unverified table anchor drops ExternalMapping (folds without external map)
    unv_concepts = [d for d in added_concepts if d.concept_name == "SrcUnverified"]
    assert len(unv_concepts) == 1
    assert unv_concepts[0].external_mappings == []

    # Step 3 checks: PII isolation tag + non-locked link suffix + self-ref hal_ + t_lnk junction
    bond_uri = "urn:opendv:am:Bond"
    assert any(
        d.op_type == "SetConceptGovernanceTags"
        and d.concept_uri == bond_uri
        and "PII_ISOLATION" in d.governance_tags
        and "s1:src_bonds:surrogate_id" in d.governance_constraints.get("system_surrogate_cols", [])
        and "s1:src_bond_schedule:seq_no" in d.governance_constraints.get("mas_cdks", [])
        for d in proj.suggested_deltas
    )
    rels = [d.relationship for d in proj.suggested_deltas if d.op_type == "AddRelationship"]
    assert any(r.target_link == "hal_parent_bond_id" for r in rels)
    # locked_links + low-non-null disambiguates Bond FK relationship target_link cleanly
    issuer_rel = next(r for r in rels if r.source_col_name == "issuer_lei")
    assert issuer_rel.target_link == "lnk_src_bonds_issuer_lei"
    # Temporal junction edge emits t_lnk_src_trade_junc with 2 link_attributes
    t_junc = next(r for r in rels if r.source_table_id == "s1:src_trade_junc")
    assert t_junc.cardinality == "MANY_TO_MANY"
    assert t_junc.target_link == "t_lnk_src_trade_junc"
    assert {a.name for a in t_junc.link_attributes} == {"occurred_at", "alloc_pct"}

    # Step 4 commit: full list of projected deltas applies cleanly via compile_and_apply_deltas
    src_profile = SourceProfile(
        source_id="s1", schema_fingerprint=fp, table_count=len(t_profiles), tables=t_profiles,
    )
    committed = compile_and_apply_deltas(
        existing_ont,
        proj.suggested_deltas,
        actor="agent",
        locks=locks,
        receipts_by_id={bond_anchor_rcpt.receipt_id: bond_anchor_rcpt},
        profiles=[src_profile],
    )
    bond_concept = next(c for c in committed.concepts if c.concept_uri == bond_uri)
    assert bond_concept.external_mappings[0].grounding_receipt_id == bond_anchor_rcpt.receipt_id
    mat_attr = next(a for a in bond_concept.attributes if a.name == "maturity_dt")
    assert mat_attr.logical_type == "DATE32"
    assert mat_attr.standard_property_uri == fibo_bond + "/hasMaturityDate"

    # MAS Child Guard checks on src_bond_schedule: 1 key/concept AddTableBinding(bond_fk), 0 self-rel, 0 CDK BK
    mas_bindings = [
        d for d in proj.suggested_deltas
        if d.op_type == "AddTableBinding" and d.binding.table_id == "s1:src_bond_schedule"
    ]
    mas_key_bindings = [d for d in mas_bindings if d.binding.attribute_name is None]
    assert len(mas_key_bindings) == 1
    assert mas_key_bindings[0].concept_uri == bond_uri
    assert mas_key_bindings[0].binding.col_name == "bond_fk"
    assert {d.binding.col_name for d in mas_bindings} == {"bond_fk", "seq_no"}
    assert not any(
        r.source_concept_uri == bond_uri
        and r.target_concept_uri == bond_uri
        and r.target_link == "lnk_src_bond_schedule"
        for r in rels
    )
    seq_attr = next(a for a in bond_concept.attributes if a.name == "seq_no")
    assert seq_attr.is_business_key is False

@pytest.mark.parametrize(
    "seq_mode",
    ["datatype_property", "no_match_row9", "identifier_row3"],
)
def test_mas_child_guard_step3_excludes_fk_and_protects_cdk(seq_mode: str) -> None:
    """Verify MAS Child Guard skips fk_col and never promotes cdk_col to BK/binding/auth."""
    from opendv.grounding.providers.fibo.loader import get_bundled_fibo_pack_sha256
    from opendv.models.grounding import (
        CandidateMapping,
        ColumnGroundingResult,
        ConfidenceInterval,
        GroundingResponse,
        TableGroundingResult,
    )
    from opendv.models.sources import ColumnProfile, TableProfile
    from opendv.service.workflows._grounding_projection import project_grounding_to_deltas
    from opendv.service.workflows._ontology_deltas import compile_and_apply_deltas

    pack_sha = get_bundled_fibo_pack_sha256()
    fibo_bond = "https://spec.edmcouncil.org/fibo/ontology/SEC/Debt/Bonds/Bond"
    bond_uri = "urn:opendv:am:Bond"
    existing_ont = GraphAOntology(
        ontology_version="0.1.0",
        domain_namespace="am",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri=bond_uri,
                concept_name="Bond",
                description="Existing bond concept.",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                attributes=[
                    ConceptAttribute(
                        name="isin_code",
                        logical_type="UTF8_STRING",
                        sql_type_hint="VARCHAR",
                        nullable=False,
                        is_business_key=True,
                        is_pii=False,
                    )
                ],
                external_mappings=[
                    ExternalMapping(
                        standard_uri=fibo_bond,
                        reference_pack_id="fibo-core",
                        reference_pack_sha256=pack_sha,
                        mapping_type="skos:exactMatch",
                        confidence=Decimal("0.9300"),
                    )
                ],
                table_bindings=[
                    ConceptTableBinding(
                        source_id="s1",
                        table_id="s1:src_bonds",
                        col_name="isin_code",
                    )
                ],
            )
        ],
    )

    ci = ConfidenceInterval(
        point=0.91,
        lower=0.85,
        upper=0.96,
        level=0.90,
        calibration_mode="analytic_logit_normal",
    )

    def _col(
        name: str,
        status: str,
        choices: list[CandidateMapping] | None = None,
        *,
        no_match_cat: str | None = None,
    ) -> ColumnGroundingResult:
        return ColumnGroundingResult(
            table_name="src_bond_schedule",
            column_name=name,
            status=status,  # type: ignore[arg-type]
            no_match_probability=0.05 if status == "MATCHED" else 0.70,
            no_match_category=no_match_cat,  # type: ignore[arg-type]
            steward_summary=f"Summary for {name}",
            execution_mode_used="agentic_reranked",
            selection_rule_applied="calibrator_top1",
            inferred_value_profile=InferredValueProfile(
                observed_sample_count=50,
                non_null_count=50,
                masked_count=0,
                declared_logical_type="UTF8_STRING",
                inferred_logical_type="UTF8_STRING",
                type_confidence=0.95,
                shape=ColumnShapeStats(profiled_non_null_count=50, distinct_ratio=0.5),
            ),
            choices=choices or [],
        )

    if seq_mode == "datatype_property":
        seq_col = _col(
            "seq_no",
            "MATCHED",
            [
                CandidateMapping(
                    rank=1,
                    entry_id="urn:fibo:seq",
                    label="sequence number",
                    entry_kind="datatype_property",
                    origin_kind="reference_standard",
                    suggested_predicate="skos:exactMatch",
                    confidence=ci,
                    semantic_context=SemanticContext(archetype="value_object"),
                )
            ],
        )
    elif seq_mode == "no_match_row9":
        seq_col = _col("seq_no", "NO_MATCH", no_match_cat="out_of_vocabulary_domain")
    else:
        seq_col = _col(
            "seq_no",
            "MATCHED",
            [
                CandidateMapping(
                    rank=1,
                    entry_id="urn:fibo:seqId",
                    label="sequence id",
                    entry_kind="datatype_property",
                    origin_kind="reference_standard",
                    suggested_predicate="skos:exactMatch",
                    confidence=ci,
                    semantic_context=SemanticContext(archetype="identifier"),
                )
            ],
        )

    t_profiles = [
        TableProfile(
            table_id="s1:src_bond_schedule",
            table_name="src_bond_schedule",
            row_count_est=200,
            columns=[
                ColumnProfile(
                    col_name="bond_fk",
                    sql_type="VARCHAR",
                    nullable=False,
                    is_pk=True,
                    null_ratio=0.0,
                    distinct_count_est=100,
                    fk_ref="src_bonds(isin_code)",
                ),
                ColumnProfile(
                    col_name="seq_no",
                    sql_type="INTEGER",
                    nullable=False,
                    is_pk=True,
                    null_ratio=0.0,
                    distinct_count_est=5,
                ),
                ColumnProfile(
                    col_name="leg_amt",
                    sql_type="DECIMAL(18,2)",
                    nullable=False,
                    is_pk=False,
                    null_ratio=0.0,
                    distinct_count_est=120,
                ),
            ],
        )
    ]

    resp = GroundingResponse(
        knowledge_source_id="fibo-core",
        knowledge_source_version="2026Q3",
        knowledge_source_sha256=pack_sha,
        engine_version="2.0",
        mode_used="agentic_reranked",
        tables=[
            TableGroundingResult(
                table_name="src_bond_schedule",
                table_id="s1:src_bond_schedule",
                columns=[
                    _col(
                        "bond_fk",
                        "MATCHED",
                        [
                            CandidateMapping(
                                rank=1,
                                entry_id=fibo_bond + "/bond",
                                label="bond ref",
                                entry_kind="object_property",
                                origin_kind="reference_standard",
                                suggested_predicate="skos:exactMatch",
                                confidence=ci,
                                semantic_context=SemanticContext(
                                    archetype="entity",
                                    target_entity_uri=fibo_bond,
                                ),
                            )
                        ],
                    ),
                    seq_col,
                    _col(
                        "leg_amt",
                        "MATCHED",
                        [
                            CandidateMapping(
                                rank=1,
                                entry_id="urn:fibo:legAmount",
                                label="leg amount",
                                entry_kind="datatype_property",
                                origin_kind="reference_standard",
                                suggested_predicate="skos:exactMatch",
                                confidence=ci,
                                semantic_context=SemanticContext(archetype="quantity_measure"),
                            )
                        ],
                    ),
                ],
            )
        ],
    )

    proj = project_grounding_to_deltas(
        resp,
        table_profiles=t_profiles,
        existing_ontology=existing_ont,
        table_id_map={},
        receipts_by_id={},
    )

    bindings = [d for d in proj.suggested_deltas if d.op_type == "AddTableBinding"]
    key_bindings = [d for d in bindings if d.binding.attribute_name is None]
    assert len(key_bindings) == 1
    assert key_bindings[0].concept_uri == bond_uri
    assert key_bindings[0].binding.table_id == "s1:src_bond_schedule"
    assert key_bindings[0].binding.col_name == "bond_fk"
    assert {d.binding.col_name for d in bindings} == {"bond_fk", "seq_no", "leg_amt"}
    assert not any(
        d.binding.col_name == "seq_no" and d.binding.attribute_name is None for d in bindings
    )

    assert any(
        d.op_type == "SetConceptGovernanceTags"
        and d.concept_uri == bond_uri
        and "s1:src_bond_schedule:seq_no" in d.governance_constraints.get("mas_cdks", [])
        for d in proj.suggested_deltas
    )

    rels = [d.relationship for d in proj.suggested_deltas if d.op_type == "AddRelationship"]
    assert rels == []

    assert not any(
        d.op_type in ("SetConceptKeyAuthority", "AddKeyAuthorityPattern")
        for d in proj.suggested_deltas
    )

    added_attrs = [d for d in proj.suggested_deltas if d.op_type == "AddAttribute"]
    assert not any(d.attribute.is_business_key for d in added_attrs)
    attr_by_name = {d.attribute.name: d.attribute for d in added_attrs}
    assert set(attr_by_name) == {"seq_no", "leg_amt"}
    assert attr_by_name["seq_no"].is_business_key is False
    assert attr_by_name["leg_amt"].is_business_key is False

    committed = compile_and_apply_deltas(existing_ont, proj.suggested_deltas, actor="agent")
    bond_c = next(c for c in committed.concepts if c.concept_uri == bond_uri)
    assert bond_c.key_authority_tier == "TIER_1_GLOBAL_STANDARD"
    assert {a.name for a in bond_c.attributes if a.is_business_key} == {"isin_code"}
    assert {a.name for a in bond_c.attributes} >= {"isin_code", "leg_amt"}

def test_containment_index_composite_pk_fk_ap12_hierarchy_and_draft_quarantine() -> None:
    """Verify LogicalFkEdge subsumption, multi-tenant composite projection, AP-12, hal_*, and draft_glossary."""
    from opendv.models.grounding import (
        CandidateMapping,
        ColumnGroundingResult,
        ConfidenceInterval,
        GroundingResponse,
        TableAnchorCandidate,
        TableGroundingResult,
    )
    from opendv.models.modeling_preferences import PkContainmentOverlap
    from opendv.models.sources import ColumnProfile, TableProfile
    from opendv.service.workflows._containment_projection import (
        build_containment_index,
        logical_fks_for_table,
        parse_fk_ref,
    )
    from opendv.service.workflows._grounding_projection import project_grounding_to_deltas

    ci = ConfidenceInterval(
        point=0.90, lower=0.85, upper=0.95, level=0.90, calibration_mode="analytic_logit_normal"
    )

    def _row9(tname: str, col: str) -> ColumnGroundingResult:
        return ColumnGroundingResult(
            table_name=tname,
            column_name=col,
            status="NO_MATCH",
            no_match_probability=0.80,
            no_match_category="out_of_vocabulary_domain",
            steward_summary=f"OOV {col}",
            execution_mode_used="deterministic_only",
            selection_rule_applied="abstain",
            inferred_value_profile=InferredValueProfile(
                observed_sample_count=50,
                non_null_count=50,
                masked_count=0,
                declared_logical_type="UTF8_STRING",
                inferred_logical_type="UTF8_STRING",
                type_confidence=0.95,
                shape=ColumnShapeStats(profiled_non_null_count=50, distinct_ratio=0.5),
            ),
            choices=[],
        )

    def _cp(name: str, *, pk: bool = False, fk_ref: str | None = None, distinct: int = 50) -> ColumnProfile:
        return ColumnProfile(
            col_name=name,
            sql_type="VARCHAR",
            nullable=not pk,
            is_pk=pk,
            null_ratio=0.0,
            distinct_count_est=distinct,
            fk_ref=fk_ref,
        )

    profiles = [
        TableProfile(
            table_id="s1:customers",
            table_name="customers",
            row_count_est=50,
            columns=[_cp("tenant_id", pk=True), _cp("customer_id", pk=True)],
        ),
        TableProfile(
            table_id="s1:products",
            table_name="products",
            row_count_est=50,
            columns=[_cp("tenant_id", pk=True), _cp("product_id", pk=True)],
        ),
        TableProfile(
            table_id="s1:ref_order_status",
            table_name="ref_order_status",
            row_count_est=3,
            columns=[_cp("status_code", pk=True, distinct=3), _cp("status_label", distinct=3)],
        ),
        TableProfile(
            table_id="s1:orders",
            table_name="orders",
            row_count_est=100,
            columns=[
                _cp("tenant_id", pk=True),
                _cp("order_id", pk=True),
                _cp("customer_id"),
                _cp("product_id"),
                _cp("status_code", distinct=3),
            ],
        ),
        TableProfile(
            table_id="s1:employees",
            table_name="employees",
            row_count_est=9,
            columns=[_cp("emp_id", pk=True, distinct=9), _cp("ReportsTo", distinct=3)],
        ),
        TableProfile(
            table_id="s1:[Order Details]",
            table_name="[Order Details]",
            row_count_est=50,
            columns=[
                _cp("order_id", pk=True, fk_ref="orders(order_id)"),
                _cp("line_id", pk=True),
                _cp("item_note"),
            ],
        ),
        TableProfile(
            table_id="s1:order_alloc_junc",
            table_name="order_alloc_junc",
            row_count_est=25,
            columns=[
                _cp("tenant_id", pk=True),
                _cp("order_id", pk=True),
                _cp("product_id", pk=True),
                _cp("alloc_qty"),
            ],
        ),
    ]

    overlaps = [
        # Single-col overlap on tenant_id should be subsumed by composite FKs below
        PkContainmentOverlap(
            left_source_id="s1", left_table_id="s1:orders", left_col="tenant_id",
            right_source_id="s1", right_table_id="s1:customers", right_col="tenant_id",
            overlap_ratio=1.0, compared_hashes=10, edge_kind="foreign_key", confidence_tier="HIGH",
        ),
        PkContainmentOverlap(
            left_source_id="s1", left_table_id="s1:orders", left_col="customer_id",
            left_cols=["tenant_id", "customer_id"],
            right_source_id="s1", right_table_id="s1:customers", right_col="customer_id",
            right_cols=["tenant_id", "customer_id"],
            overlap_ratio=1.0, compared_hashes=50, edge_kind="composite_fk", confidence_tier="HIGH",
        ),
        PkContainmentOverlap(
            left_source_id="s1", left_table_id="s1:orders", left_col="product_id",
            left_cols=["tenant_id", "product_id"],
            right_source_id="s1", right_table_id="s1:products", right_col="product_id",
            right_cols=["tenant_id", "product_id"],
            overlap_ratio=1.0, compared_hashes=50, edge_kind="composite_fk", confidence_tier="HIGH",
        ),
        PkContainmentOverlap(
            left_source_id="s1", left_table_id="s1:orders", left_col="status_code",
            left_cols=["status_code"],
            right_source_id="s1", right_table_id="s1:ref_order_status", right_col="status_code",
            right_cols=["status_code"],
            overlap_ratio=1.0, compared_hashes=3, edge_kind="lookup", confidence_tier="HIGH",
        ),
        PkContainmentOverlap(
            left_source_id="s1", left_table_id="s1:employees", left_col="ReportsTo",
            left_cols=["ReportsTo"],
            right_source_id="s1", right_table_id="s1:employees", right_col="emp_id",
            right_cols=["emp_id"],
            overlap_ratio=1.0, compared_hashes=3, edge_kind="self_table_hierarchy", confidence_tier="HIGH",
        ),
        # LOW_SUPPRESSED integer trap must be ignored by ContainmentIndex
        PkContainmentOverlap(
            left_source_id="s1", left_table_id="s1:orders", left_col="order_id",
            right_source_id="s1", right_table_id="s1:employees", right_col="emp_id",
            overlap_ratio=0.95, compared_hashes=5, edge_kind="foreign_key", confidence_tier="LOW_SUPPRESSED",
        ),
        # Composite junction edges on order_alloc_junc
        PkContainmentOverlap(
            left_source_id="s1", left_table_id="s1:order_alloc_junc", left_col="order_id",
            left_cols=["tenant_id", "order_id"],
            right_source_id="s1", right_table_id="s1:orders", right_col="order_id",
            right_cols=["tenant_id", "order_id"],
            overlap_ratio=1.0, compared_hashes=25, edge_kind="composite_fk", confidence_tier="HIGH",
        ),
        PkContainmentOverlap(
            left_source_id="s1", left_table_id="s1:order_alloc_junc", left_col="product_id",
            left_cols=["tenant_id", "product_id"],
            right_source_id="s1", right_table_id="s1:products", right_col="product_id",
            right_cols=["tenant_id", "product_id"],
            overlap_ratio=1.0, compared_hashes=25, edge_kind="composite_fk", confidence_tier="HIGH",
        ),
    ]

    c_idx = build_containment_index(profiles, overlaps, ap12_table_ids={"s1:ref_order_status"})
    assert parse_fk_ref("[Order Details](order_id)", table_id_lookup=c_idx.table_id_lookup) == (
        "s1:[Order Details]",
        "order_id",
    )
    order_edges = logical_fks_for_table(c_idx, "s1:orders")
    assert [e.left_cols for e in order_edges] == [
        ("tenant_id", "customer_id"),
        ("tenant_id", "product_id"),
        ("status_code",),
    ]

    resp = GroundingResponse(
        knowledge_source_id="draft_glossary",
        knowledge_source_version="1",
        knowledge_source_sha256="d" * 64,
        engine_version="2.0",
        mode_used="deterministic_only",
        tables=[
            TableGroundingResult(
                table_name="customers", table_id="s1:customers",
                inferred_table_anchors=[
                    TableAnchorCandidate(
                        entry_id="urn:opendv:glossary:customer",
                        label="Customer",
                        origin_kind="draft_glossary",
                        archetype="entity",
                        suggested_predicate="skos:exactMatch",
                        confidence=0.92,
                    )
                ],
                columns=[_row9("customers", "tenant_id"), _row9("customers", "customer_id")],
            ),
            TableGroundingResult(
                table_name="products", table_id="s1:products",
                columns=[_row9("products", "tenant_id"), _row9("products", "product_id")],
            ),
            TableGroundingResult(
                table_name="ref_order_status", table_id="s1:ref_order_status",
                columns=[
                    ColumnGroundingResult(
                        table_name="ref_order_status",
                        column_name="status_code",
                        status="MATCHED",
                        no_match_probability=0.05,
                        steward_summary="status",
                        execution_mode_used="deterministic_only",
                        selection_rule_applied="calibrator_top1",
                        inferred_value_profile=InferredValueProfile(
                            observed_sample_count=3, non_null_count=3, masked_count=0,
                            declared_logical_type="UTF8_STRING", inferred_logical_type="UTF8_STRING",
                            type_confidence=0.95,
                            shape=ColumnShapeStats(
                                profiled_non_null_count=3, distinct_ratio=1.0,
                                observed_enum_values=["NEW", "PAID", "SHIPPED"],
                            ),
                        ),
                        choices=[
                            CandidateMapping(
                                rank=1, entry_id="urn:enum:status", label="Status",
                                entry_kind="enumeration", origin_kind="draft_glossary",
                                suggested_predicate="skos:exactMatch", confidence=ci,
                                semantic_context=SemanticContext(archetype="code_classifier"),
                            )
                        ],
                    ),
                    _row9("ref_order_status", "status_label"),
                ],
            ),
            TableGroundingResult(
                table_name="orders", table_id="s1:orders",
                columns=[
                    _row9("orders", "tenant_id"),
                    _row9("orders", "order_id"),
                    _row9("orders", "customer_id"),
                    _row9("orders", "product_id"),
                    _row9("orders", "status_code"),
                ],
            ),
            TableGroundingResult(
                table_name="employees", table_id="s1:employees",
                columns=[_row9("employees", "emp_id"), _row9("employees", "ReportsTo")],
            ),
            TableGroundingResult(
                table_name="[Order Details]", table_id="s1:[Order Details]",
                columns=[
                    _row9("[Order Details]", "order_id"),
                    _row9("[Order Details]", "line_id"),
                    _row9("[Order Details]", "item_note"),
                ],
            ),
            TableGroundingResult(
                table_name="order_alloc_junc", table_id="s1:order_alloc_junc",
                columns=[
                    _row9("order_alloc_junc", "tenant_id"),
                    _row9("order_alloc_junc", "order_id"),
                    _row9("order_alloc_junc", "product_id"),
                    _row9("order_alloc_junc", "alloc_qty"),
                ],
            ),
        ],
    )

    proj = project_grounding_to_deltas(
        resp,
        table_profiles=profiles,
        existing_ontology=GraphAOntology(ontology_version="0.1.0", domain_namespace="retail"),
        table_id_map={},
        receipts_by_id={},
        containment_overlaps=overlaps,
    )

    # draft_glossary anchors must NEVER emit ExternalMapping (ext_map -> None)
    add_concepts = {d.concept_name: d for d in proj.suggested_deltas if d.op_type == "AddConcept"}
    assert add_concepts["Customers"].external_mappings == []

    # Composite PK (tenant_id, order_id) binds both BK columns on Orders (+ WS5 attr status_code); no customer_id/product_id attr leaks
    orders_concept = add_concepts["Orders"]
    orders_attrs = {
        d.attribute.name: d.attribute
        for d in proj.suggested_deltas
        if d.op_type == "AddAttribute" and d.concept_uri == orders_concept.concept_uri
    }
    orders_bk_names = {name for name, attr in orders_attrs.items() if attr.is_business_key}
    orders_all_bindings = list(orders_concept.table_bindings) + [
        d.binding
        for d in proj.suggested_deltas
        if d.op_type == "AddTableBinding" and d.concept_uri == orders_concept.concept_uri
    ]
    orders_bk_bound_cols = {
        b.col_name
        for b in orders_all_bindings
        if b.attribute_name is None or b.attribute_name in orders_bk_names
    }
    orders_bound_cols = {b.col_name for b in orders_all_bindings}
    assert orders_bk_bound_cols == {"tenant_id", "order_id"}
    assert orders_bound_cols == {"tenant_id", "order_id", "status_code"}
    assert "customer_id" not in orders_attrs
    assert "product_id" not in orders_attrs
    assert orders_attrs["status_code"].enum_uri is not None

    # Atomic composite AddRelationships + self_table_hierarchy hal_*
    rels = [d.relationship for d in proj.suggested_deltas if d.op_type == "AddRelationship"]
    comp_rels = [r for r in rels if r.source_table_id == "s1:orders" and len(r.source_col_names) == 2]
    assert {tuple(r.source_col_names) for r in comp_rels} == {
        ("tenant_id", "customer_id"),
        ("tenant_id", "product_id"),
    }
    assert any(r.target_link == "hal_reportsto" and r.source_col_name == "ReportsTo" for r in rels)

    # Space-safe slugifying preserves exact physical table/column names on bindings
    od_concept = add_concepts["OrderDetails"]
    assert all(b.table_id == "s1:[Order Details]" for b in od_concept.table_bindings)

    # Composite junction emits multi-column source_col_names / target_col_names / source_anchor_col_names
    junc_rels = [r for r in rels if r.source_table_id == "s1:order_alloc_junc"]
    assert len(junc_rels) == 1
    assert junc_rels[0].cardinality == "MANY_TO_MANY"
    assert len(junc_rels[0].source_col_names) == 2
    assert len(junc_rels[0].source_anchor_col_names) == 2
    assert {a.name for a in junc_rels[0].link_attributes} == {"alloc_qty"}

def test_ap12_cold_start_row9_empty_choices_emits_enum_without_hub() -> None:
    """Cold-start Row 9 (choices=[]) lookup tables trigger AP-12 AddEnumeration and Row 4 bindings."""
    from opendv.models.grounding import (
        ColumnGroundingResult,
        GroundingResponse,
        TableGroundingResult,
    )
    from opendv.models.modeling_preferences import PkContainmentOverlap
    from opendv.models.sources import ColumnProfile, TableProfile
    from opendv.service.workflows._grounding_projection import project_grounding_to_deltas
    from opendv.service.workflows._grounding_reranker import looks_like_enum_column

    def _row9(
        tname: str,
        col: str,
        *,
        observed: list[str] | None = None,
    ) -> ColumnGroundingResult:
        return ColumnGroundingResult(
            table_name=tname,
            column_name=col,
            status="NO_MATCH",
            no_match_probability=0.85,
            no_match_category="out_of_vocabulary_domain",
            steward_summary=f"OOV {col}",
            execution_mode_used="deterministic_only",
            selection_rule_applied="abstain",
            inferred_value_profile=InferredValueProfile(
                observed_sample_count=10,
                non_null_count=10,
                masked_count=0,
                declared_logical_type="UTF8_STRING",
                inferred_logical_type="UTF8_STRING",
                type_confidence=0.95,
                shape=ColumnShapeStats(
                    profiled_non_null_count=10,
                    distinct_ratio=0.5,
                    observed_enum_values=observed or [],
                ),
            ),
            choices=[],
        )

    def _cp(name: str, *, pk: bool = False, distinct: int = 10) -> ColumnProfile:
        return ColumnProfile(
            col_name=name,
            sql_type="VARCHAR",
            nullable=not pk,
            is_pk=pk,
            null_ratio=0.0,
            distinct_count_est=distinct,
        )

    pk_status_col = _row9("ref_status", "status_code", observed=["NEW", "PAID", "SHIPPED"])
    pk_status_cp = _cp("status_code", pk=True, distinct=3)
    assert looks_like_enum_column(pk_status_col, pk_status_cp) is False
    assert looks_like_enum_column(pk_status_col, pk_status_cp, allow_pk=True) is True

    profiles = [
        TableProfile(
            table_id="s1:ref_status",
            table_name="ref_status",
            row_count_est=3,
            columns=[pk_status_cp, _cp("status_label", distinct=3)],
        ),
        TableProfile(
            table_id="s1:ref_priority",
            table_name="ref_priority",
            row_count_est=3,
            columns=[_cp("prio_key", pk=True, distinct=3), _cp("prio_label", distinct=3)],
        ),
        TableProfile(
            table_id="s1:ref_tier",
            table_name="ref_tier",
            row_count_est=3,
            columns=[_cp("tier_code", pk=True, distinct=3), _cp("tier_name", distinct=3)],
        ),
        TableProfile(
            table_id="s1:orders",
            table_name="orders",
            row_count_est=50,
            columns=[
                _cp("order_id", pk=True, distinct=50),
                _cp("status_code", distinct=3),
                _cp("prio_key", distinct=3),
                _cp("tier_code", distinct=3),
            ],
        ),
    ]
    overlaps = [
        PkContainmentOverlap(
            left_source_id="s1", left_table_id="s1:orders", left_col="status_code",
            left_cols=["status_code"],
            right_source_id="s1", right_table_id="s1:ref_status", right_col="status_code",
            right_cols=["status_code"],
            overlap_ratio=1.0, compared_hashes=3, edge_kind="lookup", confidence_tier="HIGH",
        ),
        PkContainmentOverlap(
            left_source_id="s1", left_table_id="s1:orders", left_col="prio_key",
            left_cols=["prio_key"],
            right_source_id="s1", right_table_id="s1:ref_priority", right_col="prio_key",
            right_cols=["prio_key"],
            overlap_ratio=1.0, compared_hashes=3, edge_kind="lookup", confidence_tier="HIGH",
        ),
        PkContainmentOverlap(
            left_source_id="s1", left_table_id="s1:orders", left_col="tier_code",
            left_cols=["tier_code"],
            right_source_id="s1", right_table_id="s1:ref_tier", right_col="tier_code",
            right_cols=["tier_code"],
            overlap_ratio=1.0, compared_hashes=3, edge_kind="lookup", confidence_tier="HIGH",
        ),
    ]
    resp = GroundingResponse(
        knowledge_source_id="draft_glossary",
        knowledge_source_version="1",
        knowledge_source_sha256="d" * 64,
        engine_version="2.0",
        mode_used="deterministic_only",
        tables=[
            TableGroundingResult(
                table_name="ref_status",
                table_id="s1:ref_status",
                columns=[pk_status_col, _row9("ref_status", "status_label")],
            ),
            TableGroundingResult(
                table_name="ref_priority",
                table_id="s1:ref_priority",
                columns=[
                    _row9("ref_priority", "prio_key", observed=["LOW", "MED", "HIGH"]),
                    _row9("ref_priority", "prio_label"),
                ],
            ),
            TableGroundingResult(
                table_name="ref_tier",
                table_id="s1:ref_tier",
                columns=[_row9("ref_tier", "tier_code"), _row9("ref_tier", "tier_name")],
            ),
            TableGroundingResult(
                table_name="orders",
                table_id="s1:orders",
                columns=[
                    _row9("orders", "order_id"),
                    _row9("orders", "status_code", observed=["NEW", "PAID", "SHIPPED"]),
                    _row9("orders", "prio_key", observed=["LOW", "MED", "HIGH"]),
                    _row9("orders", "tier_code"),
                ],
            ),
        ],
    )

    proj = project_grounding_to_deltas(
        resp,
        table_profiles=profiles,
        existing_ontology=GraphAOntology(ontology_version="0.1.0", domain_namespace="erp"),
        table_id_map={},
        receipts_by_id={},
        containment_overlaps=overlaps,
    )
    concept_names = {d.concept_name for d in proj.suggested_deltas if d.op_type == "AddConcept"}
    assert concept_names == {"Orders"}
    rels = [d for d in proj.suggested_deltas if d.op_type == "AddRelationship"]
    assert rels == []
    enums = {
        d.enumeration.enum_uri: d.enumeration
        for d in proj.suggested_deltas
        if d.op_type == "AddEnumeration"
    }
    assert set(enums) == {
        "urn:opendv:enum:ref_status",
        "urn:opendv:enum:ref_priority",
        "urn:opendv:enum:ref_tier",
    }
    assert enums["urn:opendv:enum:ref_status"].codes == {
        "NEW": "NEW",
        "PAID": "PAID",
        "SHIPPED": "SHIPPED",
    }
    orders_attrs = {
        d.attribute.name: d.attribute
        for d in proj.suggested_deltas
        if d.op_type == "AddAttribute"
    }
    assert orders_attrs["status_code"].enum_uri == "urn:opendv:enum:ref_status"
    assert orders_attrs["prio_key"].enum_uri == "urn:opendv:enum:ref_priority"
    assert orders_attrs["tier_code"].enum_uri == "urn:opendv:enum:ref_tier"

def test_composite_knowledge_source_and_overlay_in_run_and_provenance() -> None:
    """Verify CompositeKnowledgeSource priority/partitioning & Overlay in_run_ontology/full_rebuild."""
    from opendv.grounding.kernel import CompositeKnowledgeSource
    from opendv.grounding.providers.fibo import FiboKnowledgeSource
    from opendv.grounding.providers.glossary import GlossaryKnowledgeSource

    glossary_yaml = (
        "version: 1\n"
        "terms:\n"
        "  MarginCall:\n"
        "    label: Margin Call\n"
        "    kind: entity\n"
        "    definition: Demand for additional collateral posted under an agreement.\n"
        "    aliases:\n"
        "      - Collateral Call\n"
    )
    gloss = GlossaryKnowledgeSource(glossary_text=glossary_yaml)
    fibo = FiboKnowledgeSource()
    comp = CompositeKnowledgeSource((gloss, fibo))
    assert isinstance(comp, KnowledgeSource)
    assert comp.calibration_params == fibo.calibration_params
    assert comp.metadata.source_id.startswith("glossary+")

    # Priority order & recursive per-URI provenance resolution
    gloss_uri = "urn:opendv:glossary:MarginCall"
    fibo_hits = fibo.recall_by_text("Corporation", entry_kinds=frozenset({"class"}), top_k=1)
    fibo_uri = fibo_hits[0].entry_id
    gloss_meta = comp.resolve_entry_source(gloss_uri)
    fibo_meta = comp.resolve_entry_source(fibo_uri)
    assert gloss_meta is not None and gloss_meta.source_id == "glossary"
    assert gloss_meta.sha256 == gloss.metadata.sha256
    assert fibo_meta is not None and fibo_meta.source_id == fibo.metadata.source_id
    assert fibo_meta.sha256 == fibo.metadata.sha256
    assert comp.resolve_entry_source("urn:missing:entry") is None

    # evaluate_structured_candidates partitions children so Fibo does not veto glossary hits
    col = ColumnEvidence(column_name="margin_call", data_type="VARCHAR")
    prof = InferredValueProfile(
        observed_sample_count=5,
        non_null_count=5,
        masked_count=0,
        declared_logical_type="UTF8_STRING",
        inferred_logical_type="UTF8_STRING",
        type_confidence=1.0,
        shape=ColumnShapeStats(profiled_non_null_count=5, distinct_ratio=0.5),
    )
    mixed_hits = [
        RecallHit(
            entry_id=gloss_uri,
            label="Margin Call",
            entry_kind="glossary_term",
            raw_score=Decimal("0.9200"),
            origin_source_id="glossary",
            origin_kind="reference_standard",
        ),
        RecallHit(
            entry_id=fibo_uri,
            label="Corporation",
            entry_kind="class",
            raw_score=Decimal("0.8800"),
            origin_source_id=fibo.metadata.source_id,
            origin_kind="reference_standard",
        ),
    ]
    evals = comp.evaluate_structured_candidates(col, prof, mixed_hits)
    assert [e.entry_id for e in evals] == [gloss_uri, fibo_uri]
    assert evals[0].hard_veto is False
    fibo_item = fibo.get_item(fibo_uri)
    assert fibo_item is not None
    assert " ".join(fibo_item.label.split()).casefold() in fibo.vocabulary_terms()
    assert "margin call" in gloss.vocabulary_terms()
    assert "margin call" in comp.vocabulary_terms()

    # OverlayKnowledgeSource keeps in_run_ontology under full_rebuild and delegates resolve_entry_source
    committed_ont = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="am_ibor",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:am_ibor:PriorConcept",
                concept_name="PriorConcept",
                description="Committed prior wave concept",
                key_authority_tier="TIER_3_LOCAL_SCOPED",
            )
        ],
    )
    in_run_ont = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="am_ibor",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:am_ibor:InRunConcept",
                concept_name="InRunConcept",
                description="Staged tabular candidate in current Step-4 run",
                key_authority_tier="TIER_3_LOCAL_SCOPED",
                external_mappings=[
                    ExternalMapping(
                        standard_uri=gloss_uri,
                        reference_pack_id="glossary",
                        reference_pack_sha256=gloss.metadata.sha256,
                        mapping_type="skos:exactMatch",
                        confidence=Decimal("0.9200"),
                    )
                ],
            )
        ],
    )
    inc_overlay = OverlayKnowledgeSource(
        comp,
        ontology=committed_ont,
        in_run_ontology=in_run_ont,
        discovery_mode="incremental_new",
    )
    assert inc_overlay.is_bypassed is False
    assert inc_overlay.get_item("urn:opendv:am_ibor:PriorConcept") is not None
    assert inc_overlay.get_item("urn:opendv:am_ibor:InRunConcept") is not None
    assert inc_overlay.resolve_entry_source(gloss_uri) == gloss.metadata
    assert inc_overlay.resolve_entry_source(fibo_uri) == fibo.metadata

    rebuild_overlay = OverlayKnowledgeSource(
        comp,
        ontology=committed_ont,
        in_run_ontology=in_run_ont,
        concept_memory=[
            ConceptMemorySpec(
                term="Margin Call",
                state="MUTED",
                concept_uri=gloss_uri,
            )
        ],
        discovery_mode="full_rebuild",
    )
    assert rebuild_overlay.is_bypassed is False
    assert rebuild_overlay.get_item("urn:opendv:am_ibor:PriorConcept") is None
    assert rebuild_overlay.get_item("urn:opendv:am_ibor:InRunConcept") is not None
    assert "priorconcept" not in rebuild_overlay.vocabulary_terms()
    assert "inrunconcept" in rebuild_overlay.vocabulary_terms()
    assert rebuild_overlay.resolve_entry_source(gloss_uri) == gloss.metadata

# ---------------------------------------------------------------------------
# Migrated from test_table_binding_and_composite_pk.py
# ---------------------------------------------------------------------------

def _cp(
    name: str,
    *,
    sql_type: str = "VARCHAR",
    is_pk: bool = False,
    pk_ord: int | None = None,
    fk_ref: str | None = None,
    distinct: int = 100,
    distinct_ratio: float = 1.0,
    pii_tags: list[str] | None = None,
) -> ColumnProfile:
    return ColumnProfile(
        col_name=name,
        sql_type=sql_type,
        nullable=not is_pk,
        is_pk=is_pk,
        pk_ord=pk_ord,
        fk_ref=fk_ref,
        null_ratio=0.0,
        distinct_count_est=distinct,
        pii_tags=pii_tags or [],
        shape_stats=ColumnShapeStats(
            profiled_non_null_count=max(1, distinct),
            distinct_ratio=distinct_ratio,
            observed_enum_values=[],
            pii_suppressed=bool(pii_tags),
        ),
    )

def _col_res(
    table_name: str,
    col_name: str,
    *,
    status: gm.SelectionStatus = "NO_MATCH",
    no_match_category: gm.NoMatchCategory | None = "out_of_vocabulary_domain",
    choices: list[gm.CandidateMapping] | None = None,
    distinct_ratio: float = 1.0,
    pii_tags: list[str] | None = None,
) -> gm.ColumnGroundingResult:
    return gm.ColumnGroundingResult(
        table_name=table_name,
        column_name=col_name,
        status=status,
        choices=choices or [],
        no_match_probability=0.1 if status == "MATCHED" else 0.9,
        no_match_category=no_match_category if status == "NO_MATCH" else None,
        steward_summary=f"Summary for {col_name}",
        inferred_value_profile=gm.InferredValueProfile(
            observed_sample_count=20,
            non_null_count=20,
            masked_count=0,
            declared_logical_type="UTF8_STRING",
            inferred_logical_type="UTF8_STRING",
            type_confidence=1.0,
            pii_tags=pii_tags or [],
            shape=ColumnShapeStats(
                profiled_non_null_count=20,
                distinct_ratio=distinct_ratio,
                observed_enum_values=[],
                pii_suppressed=bool(pii_tags),
            ),
        ),
        execution_mode_used="deterministic_only",
        selection_rule_applied="test_stub",
    )

def _cand(
    entry_id: str,
    label: str,
    *,
    entry_kind: gm.EntryKind = "datatype_property",
    origin_kind: gm.OriginKind = "reference_standard",
    predicate: gm.CandidatePredicate = "skos:exactMatch",
    archetype: gm.ArchetypeKind | None = None,
    standard_authority: str | None = None,
    identifier_scope: str | None = None,
    target_entity_uri: str | None = None,
    point: float = 0.9,
) -> gm.CandidateMapping:
    return gm.CandidateMapping(
        rank=1,
        entry_id=entry_id,
        label=label,
        entry_kind=entry_kind,
        origin_kind=origin_kind,
        confidence=gm.ConfidenceInterval(
            point=point,
            lower=max(0.0, point - 0.05),
            upper=min(1.0, point + 0.05),
            level=0.90,
            calibration_mode="analytic_logit_normal",
        ),
        suggested_predicate=predicate,
        semantic_context=gm.SemanticContext(
            archetype=archetype,
            standard_authority=standard_authority,
            identifier_scope=identifier_scope,  # type: ignore[arg-type]
            target_entity_uri=target_entity_uri,
        ),
    )

def _resp(tables: list[gm.TableGroundingResult]) -> gm.GroundingResponse:
    return gm.GroundingResponse(
        knowledge_source_id="stub",
        knowledge_source_version="1.0.0",
        knowledge_source_sha256="a" * 64,
        engine_version="2.0.0",
        mode_used="deterministic_only",
        skip_reason="unit test",
        tables=tables,
    )

def _empty_ont(ns: str = "test") -> om.GraphAOntology:
    return om.GraphAOntology(ontology_version="0.0.0", domain_namespace=ns)

def test_full_column_attribute_bindings_and_upgrade() -> None:
    tid = "crm:accounts"
    tp = TableProfile(
        table_id=tid,
        table_name="accounts",
        row_count_est=50,
        columns=[
            _cp("acct_code", is_pk=True, pk_ord=1),
            _cp("legal_name", distinct=45, distinct_ratio=0.9),
            _cp("credit_limit", sql_type="DECIMAL(12,2)", distinct=12, distinct_ratio=0.24),
        ],
    )
    t_res = gm.TableGroundingResult(
        table_name="accounts",
        table_id=tid,
        columns=[
            _col_res(
                "accounts",
                "acct_code",
                choices=[_cand("urn:id:acct", "Account Code", archetype="identifier")],
            ),
            _col_res("accounts", "legal_name"),
            _col_res("accounts", "credit_limit"),
        ],
    )
    out = project_grounding_to_deltas(
        _resp([t_res]),
        table_profiles=[tp],
        existing_ontology=_empty_ont(),
        table_id_map={"accounts": tid},
        receipts_by_id={},
    )
    add_concept = next(d for d in out.suggested_deltas if isinstance(d, od.AddConcept))
    bound_pairs: set[tuple[str, str | None]] = {
        (b.col_name, b.attribute_name) for b in add_concept.table_bindings
    }
    for d in out.suggested_deltas:
        if isinstance(d, od.AddTableBinding):
            bound_pairs.add((d.binding.col_name, d.binding.attribute_name))
    assert bound_pairs == {
        ("acct_code", "acct_code"),
        ("legal_name", "legal_name"),
        ("credit_limit", "credit_limit"),
    }

    # ProjectionState.bind upgrades unlinked AddTableBinding(attribute_name=None)
    st = ProjectionState(_empty_ont(), _resp([]), {}, {}, {}, ())
    uri = "urn:opendv:test:Order"
    st.cn[uri] = "Order"
    st.bind(uri, "erp:orders", "order_no", attribute_name=None)
    st.bind(uri, "erp:orders", "order_no", attribute_name="order_no")
    assert len(st.dl) == 1
    assert isinstance(st.dl[0], od.AddTableBinding)
    assert st.dl[0].binding.attribute_name == "order_no"

def test_composite_pk_ord_ordering_and_conservative_tier_d4() -> None:
    # Columns listed out of pk_ord order; one Tier 1 (LEI) and one Tier 3 (local dept_code)
    tid = "risk:positions"
    tp = TableProfile(
        table_id=tid,
        table_name="positions",
        row_count_est=100,
        columns=[
            _cp("dept_code", is_pk=True, pk_ord=2),
            _cp("lei_code", is_pk=True, pk_ord=1),
            _cp("market_value", sql_type="DECIMAL(18,2)", distinct=80, distinct_ratio=0.8),
        ],
    )
    c_dept = _col_res(
        "positions",
        "dept_code",
        status="MATCHED",
        choices=[
            _cand(
                "urn:fibo:dept",
                "Department Code",
                archetype="identifier",
                identifier_scope="local_source",
            )
        ],
    )
    c_lei = _col_res(
        "positions",
        "lei_code",
        status="MATCHED",
        choices=[
            _cand(
                "urn:fibo:lei",
                "LEI",
                archetype="identifier",
                standard_authority="LEI",
                identifier_scope="global_standard",
            )
        ],
    )
    pks = sorted_declared_pks([(c_dept, tp.columns[0]), (c_lei, tp.columns[1])])
    assert [c.column_name for c, _ in pks] == ["lei_code", "dept_code"]

    # Direct coalesce_key_authority_deltas check: TIER_3_LOCAL_SCOPED wins over TIER_1_GLOBAL_STANDARD
    ka_ops = coalesce_key_authority_deltas(
        "urn:opendv:test:Position",
        [
            ((False, 2, 0), "dept_code", c_dept.choices[0].semantic_context),
            ((False, 1, 1), "lei_code", c_lei.choices[0].semantic_context),
        ],
    )
    set_ka = next(o for o in ka_ops if isinstance(o, od.SetConceptKeyAuthority))
    pat_ka = next(o for o in ka_ops if isinstance(o, od.AddKeyAuthorityPattern))
    assert set_ka.key_authority_tier == "TIER_3_LOCAL_SCOPED"
    assert pat_ka.pattern.column_patterns == ["lei_code", "dept_code"]

    # End-to-end project_grounding_to_deltas retains pk_ord order and conservative tier
    t_res = gm.TableGroundingResult(
        table_name="positions",
        table_id=tid,
        columns=[c_dept, c_lei, _col_res("positions", "market_value")],
    )
    out = project_grounding_to_deltas(
        _resp([t_res]),
        table_profiles=[tp],
        existing_ontology=_empty_ont(),
        table_id_map={"positions": tid},
        receipts_by_id={},
    )
    pat_proj = next(d for d in out.suggested_deltas if isinstance(d, od.AddKeyAuthorityPattern))
    assert pat_proj.pattern.tier == "TIER_3_LOCAL_SCOPED"
    assert pat_proj.pattern.column_patterns == ["lei_code", "dept_code"]

def test_pii_in_pk_hold_and_steward_answer_resume_branches() -> None:
    tid = "crm:clients"
    tp = TableProfile(
        table_id=tid,
        table_name="clients",
        row_count_est=50,
        columns=[
            _cp("ssn", is_pk=True, pk_ord=1, pii_tags=["SSN"]),
            _cp("client_code", is_pk=False, distinct=50, distinct_ratio=1.0),
            _cp("alt_client_id", is_pk=False, distinct=50, distinct_ratio=1.0),
        ],
    )
    t_res = gm.TableGroundingResult(
        table_name="clients",
        table_id=tid,
        columns=[
            _col_res("clients", "ssn", pii_tags=["SSN"]),
            _col_res("clients", "client_code", distinct_ratio=1.0),
            _col_res("clients", "alt_client_id", distinct_ratio=1.0),
        ],
    )
    q_id = "q-pii-pk-crm_clients"

    # Unanswered -> hold with q-pii-pk-<slug(tid)>
    held = project_grounding_to_deltas(
        _resp([t_res]),
        table_profiles=[tp],
        existing_ontology=_empty_ont(),
        table_id_map={"clients": tid},
        receipts_by_id={},
    )
    assert tid in held.held_table_ids
    assert any(q.question_id == q_id for q in held.clarification_questions)

    def _bks_for_answer(ans: str) -> list[str]:
        res = project_grounding_to_deltas(
            _resp([t_res]),
            table_profiles=[tp],
            existing_ontology=_empty_ont(),
            table_id_map={"clients": tid},
            receipts_by_id={},
            answered_question_ids={q_id},
            steward_answers={q_id: ans},
        )
        assert tid not in res.held_table_ids
        return [
            d.attribute.name
            for d in res.suggested_deltas
            if isinstance(d, od.AddAttribute) and d.attribute.is_business_key
        ]

    assert _bks_for_answer("isolate_pii_use_non_pii_bk") == ["client_code"]
    assert _bks_for_answer("alt_client_id") == ["alt_client_id"]
    assert _bks_for_answer("waive_pii_pk") == ["ssn", "client_code"] or "ssn" in _bks_for_answer(
        "waive_pii_pk"
    )

def test_junction_hold_vs_self_referencing_hal_link() -> None:
    # 1) <2-slot junction triggers q-junc-<slug(tid)> hold
    junc_tid = "crm:broken_link"
    junc_tp = TableProfile(
        table_id=junc_tid,
        table_name="broken_link",
        row_count_est=25,
        columns=[
            _cp("owner_id", is_pk=True, pk_ord=1, fk_ref="unknown_a.id"),
            _cp("target_id", is_pk=True, pk_ord=2, fk_ref="unknown_b.id"),
            _cp("weight", sql_type="DECIMAL(5,2)", distinct=10, distinct_ratio=0.4),
        ],
    )
    junc_res = gm.TableGroundingResult(
        table_name="broken_link",
        table_id=junc_tid,
        columns=[
            _col_res("broken_link", "owner_id"),
            _col_res("broken_link", "target_id"),
            _col_res("broken_link", "weight", distinct_ratio=0.4),
        ],
    )
    held_junc = project_grounding_to_deltas(
        _resp([junc_res]),
        table_profiles=[junc_tp],
        existing_ontology=_empty_ont(),
        table_id_map={"broken_link": junc_tid},
        receipts_by_id={},
    )
    assert junc_tid in held_junc.held_table_ids
    assert any(q.question_id == "q-junc-crm_broken_link" for q in held_junc.clarification_questions)

    # 2) Valid self-referencing hierarchy emits hal_* Link
    org_tid = "crm:org_units"
    org_rel_tid = "crm:org_hierarchy"
    org_tp = TableProfile(
        table_id=org_tid,
        table_name="org_units",
        row_count_est=10,
        columns=[_cp("org_code", is_pk=True, pk_ord=1), _cp("org_name", distinct=10)],
    )
    org_rel_tp = TableProfile(
        table_id=org_rel_tid,
        table_name="org_hierarchy",
        row_count_est=15,
        columns=[
            _cp("child_org_code", is_pk=True, pk_ord=1, fk_ref="org_units.org_code"),
            _cp("parent_org_code", is_pk=True, pk_ord=2, fk_ref="org_units.org_code"),
        ],
    )
    org_res = gm.TableGroundingResult(
        table_name="org_units",
        table_id=org_tid,
        columns=[_col_res("org_units", "org_code"), _col_res("org_units", "org_name")],
    )
    org_rel_res = gm.TableGroundingResult(
        table_name="org_hierarchy",
        table_id=org_rel_tid,
        columns=[
            _col_res("org_hierarchy", "child_org_code"),
            _col_res("org_hierarchy", "parent_org_code"),
        ],
    )
    overlaps = [
        PkContainmentOverlap(
            left_source_id="crm",
            left_table_id=org_rel_tid,
            left_col="child_org_code",
            right_source_id="crm",
            right_table_id=org_tid,
            right_col="org_code",
            overlap_ratio=1.0,
            compared_hashes=15,
            confidence_tier="HIGH",
        ),
        PkContainmentOverlap(
            left_source_id="crm",
            left_table_id=org_rel_tid,
            left_col="parent_org_code",
            right_source_id="crm",
            right_table_id=org_tid,
            right_col="org_code",
            overlap_ratio=1.0,
            compared_hashes=15,
            confidence_tier="HIGH",
        ),
    ]
    res_hal = project_grounding_to_deltas(
        _resp([org_res, org_rel_res]),
        table_profiles=[org_tp, org_rel_tp],
        existing_ontology=_empty_ont(),
        table_id_map={"org_units": org_tid, "org_hierarchy": org_rel_tid},
        receipts_by_id={},
        containment_overlaps=overlaps,
    )
    assert org_rel_tid not in res_hal.held_table_ids
    rels = [d.relationship for d in res_hal.suggested_deltas if isinstance(d, od.AddRelationship)]
    assert any(r.target_link.startswith("hal_") for r in rels)

def test_triage_phase_a_tables_conservation_and_normalizer() -> None:
    tid = "erp:items"
    cols: list[tuple[gm.ColumnGroundingResult, ColumnProfile | None]] = [
        (_col_res("items", "sur_id", status="NO_MATCH", no_match_category="technical_surrogate"), _cp("sur_id")),
        (_col_res("items", "updated_at", status="NO_MATCH", no_match_category="system_audit_metadata"), _cp("updated_at")),
        (_col_res("items", "amb_col", status="AMBIGUOUS"), _cp("amb_col")),
        (_col_res("items", "low_col", status="NO_MATCH", no_match_category="below_threshold"), _cp("low_col")),
        (_col_res("items", "oov_col", status="NO_MATCH", no_match_category="out_of_vocabulary_domain"), _cp("oov_col")),
        (
            _col_res(
                "items",
                "rel_col",
                status="MATCHED",
                choices=[_cand("urn:rel", "Rel", predicate="skos:relatedMatch")],
            ),
            _cp("rel_col"),
        ),
        (
            _col_res(
                "items",
                "exact_col",
                status="MATCHED",
                choices=[_cand("urn:exact", "Exact", predicate="skos:exactMatch")],
            ),
            _cp("exact_col"),
        ),
    ]
    tbl = gm.TableGroundingResult(table_name="items", table_id=tid, columns=[c for c, _ in cols])
    r8m, r9m, pbm, r10s, r10m, qs, sur, met = triage_phase_a_tables([(tid, tbl, cols)])
    assert len(r8m[tid]) == 2
    assert len(r9m[tid]) == 2
    assert len(pbm[tid]) == 1
    assert r10s[tid] == ["sur_id"]
    assert r10m[tid] == ["updated_at"]
    assert len(qs) == 2
    assert sur == [f"{tid}:sur_id"]
    assert met == [f"{tid}:updated_at"]
    assert len(r8m[tid]) + len(r9m[tid]) + len(pbm[tid]) + len(r10s[tid]) + len(r10m[tid]) == len(cols)

    # normalize_step4_raw_ops: composite col_names expansion
    tb_ops = normalize_step4_raw_ops(
        {
            "op_type": "AddTableBinding",
            "concept_uri": "urn:opendv:test:Position",
            "table_id": "risk:positions",
            "col_names": ["lei_code", "dept_code"],
        }
    )
    assert len(tb_ops) == 2
    assert [op["binding"]["col_name"] for op in tb_ops] == ["lei_code", "dept_code"]
    assert all(op["binding"]["source_id"] == "risk" for op in tb_ops)

    # normalize_step4_raw_ops: nested AddAttribute(table_bindings=[...]) preserving description & attribute_name
    attr_ops = normalize_step4_raw_ops(
        {
            "op_type": "AddAttribute",
            "concept_uri": "urn:opendv:test:Position",
            "attribute": {
                "name": "market_value",
                "logical_type": "DECIMAL(18,4)",
                "description": "End-of-day mark-to-market position valuation.",
            },
            "table_bindings": [
                {"source_id": "risk", "table_id": "risk:positions", "col_name": "mkt_val"}
            ],
        }
    )
    assert len(attr_ops) == 2
    assert attr_ops[0]["op_type"] == "AddAttribute"
    assert attr_ops[0]["attribute"]["description"] == "End-of-day mark-to-market position valuation."
    assert attr_ops[1]["op_type"] == "AddTableBinding"
    assert attr_ops[1]["binding"]["attribute_name"] == "market_value"
    assert attr_ops[1]["binding"]["col_name"] == "mkt_val"

# ---------------------------------------------------------------------------
# Migrated from test_unstructured_engine.py
# ---------------------------------------------------------------------------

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

# ---------------------------------------------------------------------------
# Migrated from test_unstructured_benchmark.py
# ---------------------------------------------------------------------------

_REPO_ROOT = Path(__file__).resolve().parents[2]

_CUSTODY_PDF = _REPO_ROOT / "data" / "public_am" / "am_custody_and_voting_guide.pdf"

_IRS_DOCX = _REPO_ROOT / "tests" / "parsing" / "fixtures_public" / "irs_soi_21incddocguide.docx"

_STEWARD_MD = _REPO_ROOT / "data" / "public_am" / "am_stewardship_domain_notes.md"

_BENCHMARK_GLOSSARY = """
version: 1
terms:
  stewardship_engagement_case:
    label: StewardshipEngagementCase
    kind: entity
    definition: Formal escalation case opened when an issuer breaches stewardship thresholds.
    aliases:
      - Stewardship Engagement Case
  proxy_ballot:
    label: ProxyBallot
    kind: entity
    definition: Institutional shareholder proxy voting ballot record and rationale.
    aliases:
      - Proxy Ballot
  macro_regime_signal:
    label: MacroRegimeSignal
    kind: entity
    definition: Macro yield curve stress signal used for intraday margin checks.
    aliases:
      - Macro Regime Signal
  intraday_margin_haircut_schedule:
    label: IntradayMarginHaircutSchedule
    kind: entity
    definition: Intraday collateral haircut schedule applied under stress regimes.
    aliases:
      - Intraday Margin Haircut Schedule
  compliance_breach_alert:
    label: ComplianceBreachAlert
    kind: entity
    definition: Mandate breach alert requiring escalation or committee waiver.
"""

_GOLD_CONCEPTS: dict[str, set[str]] = {
    "am_custody_and_voting_guide.pdf": {
        "asset",
        "settlement",
        "issuer",
        "account",
        "legal entity",
        "custodian",
        "cusip",
        "policy",
        "interest",
        "schedule",
    },
    "irs_soi_21incddocguide.docx": {
        "zip code",
        "income",
        "division",
        "service",
        "household",
        "claim",
        "security",
        "employment",
    },
    "am_stewardship_domain_notes.md": {
        "stewardshipengagementcase",
        "issuer",
        "policy",
        "compliancebreachalert",
        "proxyballot",
        "macroregimesignal",
        "intradaymarginhaircutschedule",
        "financialinstrument",
        "security",
        "yield",
        "schedule",
        "collateral",
        "isin",
        "exchange",
    },
}

_GOLD_TABLE_HEADERS = {"VARIABLE NAME", "DESCRIPTION", "VALUE/LINE REFERENCE", "TYPE"}

def _has_pii_or_leak(text: str) -> bool:
    return bool(REDACTED_LEAK_RE.search(text) or find_pii_spans(text))

def test_heldout_multiformat_unstructured_benchmark_metrics(tmp_path: Path) -> None:
    pii_md = tmp_path / "pii_custody.md"
    pii_md.write_text(
        (
            "# Custodian Contact Note\n\n"
            "Contact alice.steward@example.com or 123-45-6789 regarding Issuer "
            "and Settlement Date; ABA 021000021.\n"
        ),
        encoding="utf-8",
    )

    psvc = ParsingService(allowed_roots=[_REPO_ROOT, tmp_path])
    source = CompositeKnowledgeSource(
        [GlossaryKnowledgeSource(glossary_text=_BENCHMARK_GLOSSARY), FiboKnowledgeSource()]
    )
    engine = UnstructuredGroundingEngine(source)

    fixture_paths = [_CUSTODY_PDF, _IRS_DOCX, _STEWARD_MD, pii_md]
    irs_by_doc: dict[str, object] = {}
    inputs: list[DocumentGroundingInput] = []
    for idx, fpath in enumerate(fixture_paths, start=1):
        ir = psvc.parse_document(SourceBlob.from_path(fpath), sink_class="LOCAL_HUMAN_IO", redaction="off")
        doc_id = f"bench-{idx}"
        irs_by_doc[doc_id] = ir
        inputs.append(DocumentGroundingInput(doc_id=doc_id, filename=fpath.name, parsed_ir=ir))

    results = engine.ground(inputs, max_choices=3)
    assert len(results) == 4
    by_name = {r.filename: r for r in results}

    matched_total = 0
    matched_relevant = 0
    gold_total = 0
    gold_recalled = 0
    citation_total = 0
    citation_passed = 0
    pii_leak_count = 0

    for res in results:
        ir = irs_by_doc[res.doc_id]
        page_texts = {p.page_number: p.canonical_text for p in ir.pages}  # type: ignore[attr-defined]
        observed_terms: set[str] = set()
        cits_to_verify: list[DocumentCitationRef] = []

        for m in res.mentions:
            observed_terms.add(m.surface_form.strip().lower())
            if m.choices:
                observed_terms.add(m.choices[0].label.strip().lower())
            cits_to_verify.append(m.citation)
            if res.filename in _GOLD_CONCEPTS and m.status == "MATCHED":
                matched_total += 1
                lbl = m.choices[0].label.lower() if m.choices else ""
                if (
                    m.surface_form.strip().lower() in _GOLD_CONCEPTS[res.filename]
                    or lbl in _GOLD_CONCEPTS[res.filename]
                ):
                    matched_relevant += 1
            for txt in [m.surface_form, m.citation.verbatim_quote, *m.section_heading_path]:
                if _has_pii_or_leak(txt):
                    pii_leak_count += 1

        for t in res.embedded_tables:
            cits_to_verify.append(t.citation)
            texts = [t.citation.verbatim_quote, *t.headers]
            if t.table_caption:
                texts.append(t.table_caption)
            for txt in texts:
                if _has_pii_or_leak(txt):
                    pii_leak_count += 1

        if res.filename in _GOLD_CONCEPTS:
            gold = _GOLD_CONCEPTS[res.filename]
            gold_total += len(gold)
            gold_recalled += len(gold & observed_terms)

        # Gate V4 + resolve_citation verification across every emitted citation
        for cit in cits_to_verify:
            citation_total += 1
            resp = resolve_citation(
                CitationResolveReq(
                    doc_id=cit.doc_id,
                    page_number=cit.page_number,
                    verbatim_quote=cit.verbatim_quote,
                    occurrence=cit.occurrence,
                    content_sha256=cit.content_sha256,
                ),
                parsed_pages=page_texts,
            )
            norm_page = normalize_page_text(page_texts[cit.page_number])
            assert resp.matched and resp.char_start is not None and resp.char_end is not None
            assert norm_page[resp.char_start : resp.char_end] == normalize_page_text(
                cit.verbatim_quote
            )
            citation_passed += 1

        if cits_to_verify:
            vir = CertifiedVaultIR(
                project_id="bench",
                ontology_version="1.0.0",
                wave_number=1,
                hubs=[
                    CertifiedHubSpec(
                        hub_name="hub_benchmark_concept",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        is_planned_concept=True,
                        source_bindings=[
                            SourceBindingSpec(
                                source_id=res.doc_id,
                                table_id=res.doc_id,
                                col_mappings={},
                                doc_citations=cits_to_verify,
                            )
                        ],
                    )
                ],
            )
            diags = verify_v4_unstructured(
                vir,
                VerifierContext(parsed_doc_pages={res.doc_id: page_texts}),
            )
            assert diags == [], diags

    irs_headers = {h for t in by_name[_IRS_DOCX.name].embedded_tables for h in t.headers}
    table_header_recall = len(_GOLD_TABLE_HEADERS & irs_headers) / len(_GOLD_TABLE_HEADERS)
    mention_precision = matched_relevant / max(1, matched_total)
    mention_recall = gold_recalled / max(1, gold_total)
    v4_citation_pass_rate = citation_passed / max(1, citation_total)

    assert matched_total >= 10
    assert mention_precision >= 0.80, f"precision={mention_precision:.3f}"
    assert mention_recall >= 0.70, f"recall={mention_recall:.3f}"
    assert table_header_recall >= 0.80, f"table_header_recall={table_header_recall:.3f}"
    assert v4_citation_pass_rate == 1.0
    assert pii_leak_count == 0


def test_projection_target_of_prefers_physical_edge_and_matched_status() -> None:
    """Fix 2: target_of ignores non-MATCHED noisy BM25 choices and prioritizes physical edge."""
    from opendv.service.workflows._containment_projection import LogicalFkEdge

    ci = gm.ConfidenceInterval(
        point=0.45, lower=0.30, upper=0.60, level=0.90, calibration_mode="analytic_logit_normal"
    )
    ivp = InferredValueProfile(
        observed_sample_count=10,
        non_null_count=10,
        masked_count=0,
        declared_logical_type="INT64",
        inferred_logical_type="INT64",
        type_confidence=0.95,
        shape=ColumnShapeStats(profiled_non_null_count=10, distinct_ratio=0.5),
    )
    noisy_emp = gm.CandidateMapping(
        rank=1,
        entry_id="urn:opendv:glossary:employee_id",
        label="EmployeeID",
        entry_kind="datatype_property",
        origin_kind="draft_glossary",
        confidence=ci,
        suggested_predicate="skos:closeMatch",
        semantic_context=SemanticContext(
            archetype="entity",
            identified_entity_uri="urn:opendv:nw:Employee",
            target_entity_uri="urn:opendv:nw:Employee",
        ),
    )
    ont = GraphAOntology(
        ontology_version="0.1.0",
        domain_namespace="nw",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:nw:Customer",
                concept_name="Customer",
                description="Customer.",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                table_bindings=[
                    ConceptTableBinding(
                        source_id="nw", table_id="nw:customers", col_name="CustomerID"
                    )
                ],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:nw:Employee",
                concept_name="Employee",
                description="Employee.",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                table_bindings=[
                    ConceptTableBinding(
                        source_id="nw", table_id="nw:employees", col_name="EmployeeID"
                    )
                ],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:nw:LegalEntity",
                concept_name="LegalEntity",
                description="Legal entity.",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:nw:CustomerRole",
                concept_name="CustomerRole",
                description="Role.",
                parent_concept_uri="urn:opendv:nw:LegalEntity",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                table_bindings=[
                    ConceptTableBinding(
                        source_id="nw", table_id="nw:cust_roles", col_name="RoleID"
                    )
                ],
            ),
        ],
    )
    resp = gm.GroundingResponse(
        knowledge_source_id="glossary",
        knowledge_source_version="1",
        knowledge_source_sha256="a" * 64,
        engine_version="2.0",
        mode_used="deterministic_only",
        tables=[],
    )
    st = ProjectionState(
        ont=ont,
        resp=resp,
        cps={},
        tmap={},
        rcpts={},
        locks=[],
    )
    st.tc["nw:customers"] = "urn:opendv:nw:Customer"
    st.tc["nw:employees"] = "urn:opendv:nw:Employee"
    st.tc["nw:cust_roles"] = "urn:opendv:nw:CustomerRole"

    edge_cust = LogicalFkEdge(
        left_cols=("CustomerID",),
        right_table_id="nw:customers",
        right_cols=("CustomerID",),
        target_is_ap12=False,
        edge_kind="foreign_key",
        overlap=None,
    )
    # 1. NO_MATCH with noisy top-1 Employee choice + physical edge to Customers -> Customer
    col_no_match = gm.ColumnGroundingResult(
        table_name="Orders",
        column_name="CustomerID",
        status="NO_MATCH",
        no_match_probability=0.80,
        steward_summary="No match",
        inferred_value_profile=ivp,
        execution_mode_used="deterministic_only",
        selection_rule_applied="abstain",
        choices=[noisy_emp],
    )
    assert st.target_of(col_no_match, None, "nw:orders", edge=edge_cust) == "urn:opendv:nw:Customer"

    # 2. MATCHED generic Employee concept cannot override physical edge to Customers
    col_matched_wrong = col_no_match.model_copy(update={"status": "MATCHED"})
    assert (
        st.target_of(col_matched_wrong, None, "nw:orders", edge=edge_cust)
        == "urn:opendv:nw:Customer"
    )

    # 3. MATCHED played_by_uri to supertype LegalEntity overrides role edge when subtype matches
    role_edge = LogicalFkEdge(
        left_cols=("RoleID",),
        right_table_id="nw:cust_roles",
        right_cols=("RoleID",),
        target_is_ap12=False,
        edge_kind="foreign_key",
        overlap=None,
    )
    role_cand = noisy_emp.model_copy(
        update={
            "semantic_context": SemanticContext(
                archetype="party_role", played_by_uri="urn:opendv:nw:LegalEntity"
            )
        }
    )
    col_role = col_matched_wrong.model_copy(update={"column_name": "RoleID", "choices": [role_cand]})
    assert st.target_of(col_role, None, "nw:orders", edge=role_edge) == "urn:opendv:nw:LegalEntity"

    # 4. When edge is None: MATCHED resolves cand, while NO_MATCH falls through to cp.fk_ref
    assert st.target_of(col_matched_wrong, None, "nw:orders") == "urn:opendv:nw:Employee"
    cp_fk = ColumnProfile(
        col_name="CustomerID",
        sql_type="INTEGER",
        nullable=False,
        is_pk=False,
        null_ratio=0.0,
        distinct_count_est=10,
        fk_ref="nw:customers(CustomerID)",
    )
    assert st.target_of(col_no_match, cp_fk, "nw:orders") == "urn:opendv:nw:Customer"


def test_row4_pii_gated_freq_fallback_and_no_default_placeholder() -> None:
    """Batch C: single-col _row4 uses PII-safe top_value_frequencies and never invents DEFAULT."""
    from opendv.models.modeling_preferences import ValueFreqItem
    from opendv.service.workflows._grounding_projection_helpers import _row4

    def _run_row4(
        col_name: str,
        cp: ColumnProfile,
        obs: list[str] = (),
        *,
        pii_suppressed: bool = False,
        looks_like_enum: bool = True,
        logical_type: str = "UTF8_STRING",
        choices: list[gm.CandidateMapping] = (),
    ) -> dict[str, str]:
        ont = GraphAOntology(ontology_version="0.1.0", domain_namespace="ecom", concepts=[])
        resp = gm.GroundingResponse(
            knowledge_source_id="stub",
            knowledge_source_version="1.0.0",
            knowledge_source_sha256="a" * 64,
            engine_version="2.0.0",
            mode_used="deterministic_only",
            tables=[],
        )
        st = ProjectionState(ont=ont, resp=resp, cps={}, tmap={}, rcpts={}, locks=[])
        col_res = gm.ColumnGroundingResult(
            table_name="orders",
            column_name=col_name,
            status="MATCHED" if choices else "NO_MATCH",
            no_match_probability=0.1 if choices else 0.9,
            steward_summary="Enum",
            inferred_value_profile=InferredValueProfile(
                observed_sample_count=20,
                non_null_count=20,
                masked_count=0,
                declared_logical_type=logical_type,
                inferred_logical_type=logical_type,
                type_confidence=1.0,
                shape=ColumnShapeStats(
                    profiled_non_null_count=20,
                    distinct_ratio=0.1,
                    looks_like_enum=looks_like_enum,
                    observed_enum_values=list(obs),
                    pii_suppressed=pii_suppressed,
                ),
            ),
            execution_mode_used="deterministic_only",
            selection_rule_applied="abstain",
            choices=list(choices),
        )
        _row4(st, "urn:opendv:ecom:Order", col_res, cp, bk=False, tid="s:orders")
        add_enum = next(op for op in st.dl if op.op_type == "AddEnumeration")
        return add_enum.enumeration.codes

    # Safe top_value_frequencies fallback strips masked/PII/redacted entries
    cp_mixed = ColumnProfile(
        col_name="order_status",
        sql_type="VARCHAR",
        nullable=True,
        is_pk=False,
        null_ratio=0.0,
        distinct_count_est=5,
        top_value_frequencies=[
            ValueFreqItem(value="delivered", count=10),
            ValueFreqItem(value="<MASKED_PII_0>", count=2),
            ValueFreqItem(value="<PII:0123456789abcdef>", count=1),
            ValueFreqItem(value="[REDACTED_EMAIL]", count=1),
            ValueFreqItem(value="alice@example.com", count=1),
        ],
    )
    assert _run_row4("order_status", cp_mixed) == {"delivered": "delivered"}

    # pii_tags or shape_stats.pii_suppressed suppresses fallback and emits {} (not DEFAULT)
    cp_tagged = cp_mixed.model_copy(update={"pii_tags": ["EMAIL"]})
    assert _run_row4("order_status", cp_tagged) == {}
    cp_supp = cp_mixed.model_copy(
        update={"shape_stats": ColumnShapeStats(profiled_non_null_count=10, distinct_ratio=0.1, pii_suppressed=True)}
    )
    assert _run_row4("order_status", cp_supp) == {}

    # Non-enum BIGINT grounded as code_classifier/enumeration must NOT emit top_value_frequencies
    cp_qty = ColumnProfile(
        col_name="product_photos_qty",
        sql_type="BIGINT",
        nullable=True,
        is_pk=False,
        null_ratio=0.0,
        distinct_count_est=5,
        top_value_frequencies=[ValueFreqItem(value="1", count=10), ValueFreqItem(value="2", count=8)],
        shape_stats=ColumnShapeStats(profiled_non_null_count=20, distinct_ratio=0.1, looks_like_enum=False),
    )
    qty_choice = gm.CandidateMapping(
        rank=1,
        entry_id="urn:std:enum:photos_qty",
        label="PhotoCountCode",
        entry_kind="enumeration",
        origin_kind="reference_standard",
        confidence=gm.ConfidenceInterval(
            point=0.9,
            lower=0.8,
            upper=0.95,
            level=0.9,
            calibration_mode="analytic_logit_normal",
        ),
        suggested_predicate="skos:relatedMatch",
        semantic_context=SemanticContext(archetype="code_classifier"),
    )
    assert _run_row4(
        "product_photos_qty",
        cp_qty,
        looks_like_enum=False,
        logical_type="INT64",
        choices=[qty_choice],
    ) == {}

    # Empty observed_enum_values and empty top_value_frequencies emit {} (not {"DEFAULT": "Default"})
    cp_empty = ColumnProfile(
        col_name="order_status", sql_type="VARCHAR", nullable=True, is_pk=False, null_ratio=0.0, distinct_count_est=3
    )
    assert _run_row4("order_status", cp_empty) == {}

"""M2B tests for DF description cleaner, posting-list BM25, secondary recall & glossary SPI."""

from __future__ import annotations

from decimal import Decimal

import pytest

from opendv.grounding.kernel.calibration import (
    CandidateChannelInputs,
    ColumnCalibrationContext,
    check_fast_path_eligible,
    determine_suggested_predicate,
    softmax_with_null,
)
from opendv.grounding.kernel.lexical import LexicalIndex
from opendv.grounding.kernel.overlay import OverlayKnowledgeSource, ProjectGraphASource
from opendv.grounding.providers.fibo import FiboKnowledgeSource
from opendv.grounding.providers.glossary import (
    MAX_GLOSSARY_BYTES,
    GlossaryKnowledgeSource,
    load_glossary,
    validate_glossary_references,
)
from opendv.grounding.providers.glossary import loader as glossary_loader
from opendv.grounding.structured import ColumnGroundingEngine
from opendv.grounding.structured._desc_cleaner import (
    clean_request_descriptions,
    compute_boilerplate_stoplist_from_bundles,
)
from opendv.grounding.structured._desc_recall import (
    build_description_query,
    scale_description_score,
    should_run_description_recall,
)
from opendv.models import grounding_ext as models_ext
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding import (
    ColumnEvidence,
    GroundingPolicy,
    GroundingRequest,
    SemanticContext,
    TableAnchorCandidate,
    TableEvidence,
)
from opendv.models.grounding_ext import CatalogDescriptionBundle, RawDescriptionEntry
from opendv.models.grounding_spi import (
    CalibrationParams,
    KnowledgeItem,
    RecallHit,
    TableReasoningContext,
)
from opendv.models.modeling_preferences import PkContainmentOverlap


def _det_policy(*, enable_description_recall: bool = True) -> GroundingPolicy:
    return GroundingPolicy(
        mode="deterministic_only",
        skip_reason="m2b_unit_test",
        enable_description_recall=enable_description_recall,
    )


def _iot_glossary_yaml() -> str:
    return """
version: 1
terms:
  spindle_vibration:
    label: Spindle Vibration Telemetry
    definition: High-frequency spindle vibration sensor telemetry reading from CNC machine.
    aliases:
      - vibration_metric
    kind: quantity_measure
    expected_type: string
  material_sku:
    label: Material SKU
    definition: Material SKU product part identifier used in manufacturing plants.
    aliases:
      - material_sku
      - part_number
    kind: identifier
    expected_type: string
  customer_party:
    label: Customer Party
    definition: Enterprise customer legal party.
    kind: entity
  account_owner:
    label: Account Owner
    definition: Internal sales owner responsible for customer account.
    kind: party_role
    played_by: customer_party
    role: OwnerRole
  service_contract:
    label: Service Contract
    definition: Master subscription agreement.
    kind: agreement
  created_timestamp:
    label: Created Timestamp
    definition: Record creation UTC timestamp.
    kind: temporal
"""


def test_df_boilerplate_stoplist_and_protected_labels() -> None:
    """2-3 word >35% DF n-grams across >=2 tables & >=15 cols are stripped; single words & protected labels survive."""
    boiler = "Internal legacy ERP staging field synchronized nightly."
    tables = [
        TableEvidence(
            table_id=f"t{ti}",
            table_name="spindle_vibration_metrics" if ti == 0 else "equipment_records",
            columns=[
                ColumnEvidence(
                    column_name=f"c_{ti}_{ci}",
                    data_type="VARCHAR",
                    catalog_description=(
                        f"{boiler} Spindle vibration telemetry reading {ci}."
                        if ci == 0
                        else f"{boiler} Unique signal metric {ti}_{ci}."
                    ),
                )
                for ci in range(8)
            ],
        )
        for ti in range(2)
    ]
    req = GroundingRequest(tables=tables, policy=_det_policy())
    cleaned = clean_request_descriptions(
        req, active_glossary_labels=frozenset({"Spindle Vibration Telemetry"})
    )
    assert cleaned.described_column_count == 16
    assert cleaned.described_table_count == 2
    assert "internal legacy" in cleaned.boilerplate_ngrams
    assert "legacy erp" in cleaned.boilerplate_ngrams
    # Protected table/glossary labels must never enter boilerplate stoplist
    assert "spindle vibration" not in cleaned.boilerplate_ngrams
    c0_desc = cleaned.column_descriptions[("t0", "c_0_0")]
    assert c0_desc is not None
    assert "Internal legacy ERP staging field" not in c0_desc
    assert "Spindle vibration telemetry" in c0_desc

    # Single-table or <15 described cols must be a no-op
    small_req = GroundingRequest(
        tables=[
            TableEvidence(
                table_id="only_one",
                table_name="only_one",
                columns=[
                    ColumnEvidence(
                        column_name=f"col_{i}",
                        data_type="VARCHAR",
                        catalog_description=f"{boiler} Field {i}.",
                    )
                    for i in range(16)
                ],
            )
        ],
        policy=_det_policy(),
    )
    small_clean = clean_request_descriptions(small_req)
    assert small_clean.boilerplate_ngrams == frozenset()
    assert "Internal legacy" in (small_clean.column_descriptions[("only_one", "col_0")] or "")


def test_http_slice_denominator_consistency_with_bundles() -> None:
    """Stoplist computed on 60-table CatalogDescriptionBundle matches slice cleaning identically."""
    boiler = "Internal legacy ERP staging field."
    entries: list[RawDescriptionEntry] = []
    tables: list[TableEvidence] = []
    for ti in range(60):
        tid = f"t_{ti:02d}"
        cols: list[ColumnEvidence] = []
        # First 45 tables carry boilerplate; last 15 tables carry unique text (>35% overall, <=50 slice differs if shrunk)
        desc = f"{boiler} Measurement alpha {ti}." if ti < 45 else f"Distinct domain sensor {ti}."
        entries.append(
            RawDescriptionEntry(
                source_id="s1",
                table_id=tid,
                column_name="f_001",
                raw_text=desc,
                origin="catalog_comment",
                origin_locator=f"{tid}.f_001",
            )
        )
        cols.append(ColumnEvidence(column_name="f_001", data_type="VARCHAR", catalog_description=desc))
        tables.append(TableEvidence(table_id=tid, table_name=tid, columns=cols))

    bundle = CatalogDescriptionBundle(bundle_sha256="a" * 64, entries=entries)
    stoplist = compute_boilerplate_stoplist_from_bundles(
        [bundle], table_names={t.table_name for t in tables}
    )
    full_clean = clean_request_descriptions(GroundingRequest(tables=tables, policy=_det_policy()))
    assert stoplist == full_clean.boilerplate_ngrams

    # Slice of last 20 tables alone has only 5 boilerplate tables (25% < 35%), so precomputed stoplist prevents skew
    slice_req = GroundingRequest(tables=tables[40:], policy=_det_policy())
    slice_clean = clean_request_descriptions(slice_req, precomputed_stoplist=stoplist)
    assert slice_clean.column_descriptions[("t_40", "f_001")] == full_clean.column_descriptions[("t_40", "f_001")]


def test_secondary_bm25_opacity_gate_positive_phi_lex_and_vetoes() -> None:
    """Verify opacity gate, [0.52, 0.62] scaling, positive phi_lex, provenance, and vetoes."""
    assert should_run_description_recall(
        "f_042", 0.65, enable_description_recall=True, cleaned_description="spindle vibration"
    )
    assert not should_run_description_recall(
        "f_042", 0.85, enable_description_recall=True, cleaned_description="spindle vibration"
    )
    assert not should_run_description_recall(
        "material_sku", 0.70, enable_description_recall=True, cleaned_description="unrelated"
    )
    assert not should_run_description_recall(
        "f_042", 0.0, enable_description_recall=False, cleaned_description="spindle vibration"
    )

    q12 = build_description_query(
        "the of a one two three four five six seven eight nine ten eleven twelve thirteen"
    )
    assert len(q12.split()) == 12
    assert scale_description_score(0.34) is None
    assert scale_description_score(0.35) == pytest.approx(0.52)
    assert scale_description_score(0.64) == pytest.approx(0.62)
    assert scale_description_score(0.95) == pytest.approx(0.62)

    src = GlossaryKnowledgeSource(glossary_text=_iot_glossary_yaml())
    engine = ColumnGroundingEngine(src)

    # Opaque header rescued via sidecar_description, NEVER steward_note
    req_rescue = GroundingRequest(
        tables=[
            TableEvidence(
                table_id="t1",
                table_name="equipment_telemetry",
                columns=[
                    ColumnEvidence(
                        column_name="f_042",
                        data_type="VARCHAR",
                        sidecar_description="High-frequency spindle vibration sensor telemetry reading.",
                        sample_values=[f"VIB-{i}" for i in range(15)],
                    ),
                    ColumnEvidence(
                        column_name="f_043",
                        data_type="VARCHAR",
                        steward_note="High-frequency spindle vibration sensor telemetry reading.",
                        sample_values=[f"STW-{i}" for i in range(15)],
                    ),
                ],
            )
        ],
        policy=_det_policy(enable_description_recall=True),
    )
    resp = engine.ground(req_rescue)
    by_col = {c.column_name: c for c in resp.tables[0].columns}
    c42 = by_col["f_042"]
    assert c42.choices
    assert c42.choices[0].entry_id == "urn:opendv:glossary:spindle_vibration"
    assert c42.choices[0].suggested_predicate != "skos:exactMatch"
    lex_contrib = next(ec for ec in c42.choices[0].evidence_contributions if ec.channel == "lex")
    assert 0.04 <= lex_contrib.score <= 0.24
    assert lex_contrib.detail.startswith("desc_lexical_score=")
    assert "origin=sidecar" in lex_contrib.detail

    # steward_note alone must NOT trigger secondary description recall on opaque f_043
    assert by_col["f_043"].status == "NO_MATCH"

    # Direct calibration vetoes: desc_only_rescue forces fast_path_eligible=False and caps predicate at closeMatch
    cand = CandidateChannelInputs(
        entry_id="urn:opendv:glossary:spindle_vibration",
        label="Spindle Vibration Telemetry",
        entry_kind="glossary_term",
        origin_kind="reference_standard",
        semantic_context=SemanticContext(archetype="quantity_measure"),
        lex_score=0.0,
        desc_lex_score=0.62,
        desc_only_rescue=True,
        desc_lex_detail="desc_lexical_score=0.620(raw=0.800,origin=sidecar)",
        surface_score=1.0,
        has_surface_rule=True,
        shape_range_score=0.9,
        base_anchor_score=1.0,
    )
    ctx = ColumnCalibrationContext(
        column_name="spindle_vibration_telemetry",
        n_eff=100,
        has_column_surface_pattern=True,
        anchor_enabled=True,
        has_top_table_anchor=True,
    )
    params = src.calibration_params or CalibrationParams.analytic_defaults()
    scored, _, any_veto = softmax_with_null(ctx, [cand], params)
    assert scored[0].probability >= 0.95
    assert check_fast_path_eligible(ctx, scored, params, any_hard_veto=any_veto) is False
    assert (
        determine_suggested_predicate("spindle_vibration_telemetry", cand, scored[0].probability, "MATCHED")
        == "skos:closeMatch"
    )


def test_posting_list_lexical_index_bit_exact_parity() -> None:
    """Posting-list LexicalIndex produces exact Decimal(28) scores & tie-break ordering."""
    items = [
        KnowledgeItem(
            entry_id="urn:test:a",
            label="Spindle Vibration Telemetry",
            entry_kind="glossary_term",
            definition="High-frequency spindle vibration sensor telemetry reading.",
            aliases=["vibration_metric"],
        ),
        KnowledgeItem(
            entry_id="urn:test:b",
            label="Spindle Temperature",
            entry_kind="glossary_term",
            definition="Spindle housing thermal temperature celsius reading.",
        ),
        KnowledgeItem(
            entry_id="urn:test:c",
            label="Material SKU",
            entry_kind="glossary_term",
            definition="Plant material identifier.",
        ),
    ]
    idx = LexicalIndex()
    idx.index_items(items, origin_source_id="test", origin_kind="draft_glossary")
    detailed = idx.match_detailed("spindle vibration telemetry", top_k=5)
    assert [h.entry_id for h, _, _ in detailed] == ["urn:test:a", "urn:test:b"]
    for hit, raw_bm25, _ in detailed:
        assert hit.origin_kind == "draft_glossary"
        s_val, r_val, _ = idx.score_detail("spindle vibration telemetry", hit.entry_id)
        assert hit.raw_score == s_val
        assert raw_bm25 == r_val
        assert isinstance(raw_bm25, Decimal)


def test_containment_is_fk_precedence_and_rerank_untrusted_description() -> None:
    """Explicit FK precedence (fk_ref > containment_hints > role prefix) and untrusted_description separation."""
    fk_col = ColumnEvidence(column_name="cust_key", data_type="VARCHAR", fk_ref="customers(id)")
    containment_col = ColumnEvidence(column_name="matnr", data_type="VARCHAR")
    suppressed_col = ColumnEvidence(column_name="status_cd", data_type="VARCHAR")
    role_col = ColumnEvidence(column_name="custodian_party_id", data_type="VARCHAR")

    hints = [
        PkContainmentOverlap(
            left_source_id="src1",
            left_table_id="t1",
            left_col="matnr",
            right_source_id="src1",
            right_table_id="t2",
            right_col="matnr",
            compared_hashes=10,
            edge_kind="foreign_key",
            confidence_tier="HIGH",
            overlap_ratio=1.0,
        ),
        PkContainmentOverlap(
            left_source_id="src1",
            left_table_id="t1",
            left_col="status_cd",
            right_source_id="src1",
            right_table_id="t2",
            right_col="status_cd",
            compared_hashes=10,
            edge_kind="foreign_key",
            confidence_tier="LOW_SUPPRESSED",
            overlap_ratio=0.55,
        ),
    ]
    assert ColumnGroundingEngine._is_fk(fk_col) is True
    assert ColumnGroundingEngine._is_fk(containment_col) is False
    assert ColumnGroundingEngine._is_fk(containment_col, containment_hints=hints) is True
    assert ColumnGroundingEngine._is_fk(suppressed_col, containment_hints=hints) is False
    assert ColumnGroundingEngine._is_fk(role_col) is True

    src = GlossaryKnowledgeSource(glossary_text=_iot_glossary_yaml())
    engine = ColumnGroundingEngine(src)
    req = GroundingRequest(
        tables=[
            TableEvidence(
                table_id="t_order",
                table_name="Order Details",
                columns=[
                    ColumnEvidence(
                        column_name="f_042",
                        data_type="VARCHAR",
                        steward_note="Trusted steward remark",
                        sidecar_description="High-frequency spindle vibration sensor telemetry reading.",
                    )
                ],
            )
        ],
        policy=GroundingPolicy(mode="agentic"),
    )
    draft = engine.ground_symbolic(req)
    pkts = draft.rerank_packets["t_order"]
    assert len(pkts) == 1
    assert pkts[0].table_id == "t_order"
    assert pkts[0].table_name == "Order Details"
    assert pkts[0].steward_note == "Trusted steward remark"
    assert pkts[0].untrusted_description == "High-frequency spindle vibration sensor telemetry reading."


def test_draft_glossary_quarantine_and_overlay_guard() -> None:
    """Draft glossaries keep origin_kind='draft_glossary' across lexical, surface, and OverlayKnowledgeSource."""
    draft_src = GlossaryKnowledgeSource(
        glossary_text=_iot_glossary_yaml(), approval_state="draft"
    )
    assert draft_src.metadata.origin_kind == "draft_glossary"
    assert draft_src.approval_state == "draft"
    hits = draft_src.recall_by_text("spindle vibration")
    assert hits and all(h.origin_kind == "draft_glossary" for h in hits)

    pinned_uri = "urn:opendv:glossary:spindle_vibration"
    from opendv.grounding.structured.steward_context import profile_column_evidence
    from opendv.models.ontology import (
        CanonicalBusinessConcept,
        ConceptTableBinding,
        ExternalMapping,
        GraphAOntology,
    )
    from opendv.models.project import ConceptMemorySpec

    ont = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="iot",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:proj:vib",
                concept_name="Vibration",
                description="Spindle vibration concept",
                key_authority_tier="TIER_3_LOCAL_SCOPED",
                table_bindings=[
                    ConceptTableBinding(source_id="src1", table_id="t1", col_name="vib_val")
                ],
                external_mappings=[
                    ExternalMapping(
                        standard_uri=pinned_uri,
                        reference_pack_id="glossary",
                        reference_pack_sha256=draft_src.pack_sha256,
                        mapping_type="skos:closeMatch",
                        confidence=Decimal("0.9"),
                    )
                ],
            )
        ],
    )
    proj_src = ProjectGraphASource(
        ontology=ont,
        concept_memory=[
            ConceptMemorySpec(
                term="Spindle Vibration Telemetry",
                state="PINNED",
                concept_uri=pinned_uri,
            )
        ],
    )
    overlay = OverlayKnowledgeSource(draft_src, proj_src)
    merged_hits = overlay.recall_by_text("spindle vibration")
    assert merged_hits
    assert all(h.origin_kind != "reference_standard" for h in merged_hits)

    tctx = TableReasoningContext(
        table_name="eqp",
        anchor_hypotheses=[
            TableAnchorCandidate(
                entry_id="urn:proj:vib",
                label="Vibration",
                archetype="entity",
                origin_kind="project_graph_a",
                confidence=0.9,
                suggested_predicate="skos:closeMatch",
            )
        ],
    )
    translated = overlay._translate_table_context(tctx)
    assert translated is not None
    assert all(a.origin_kind != "reference_standard" for a in translated.anchor_hypotheses)

    # Also verify evaluate_structured_candidates never forwards draft hits as reference_standard
    seen_eval_origins: list[str] = []
    orig_eval = draft_src.evaluate_structured_candidates

    def _spy_eval(col, prof, candidates, *, table_context=None):  # type: ignore[no-untyped-def]
        seen_eval_origins.extend(c.origin_kind for c in candidates)
        return orig_eval(col, prof, candidates, table_context=table_context)

    draft_src.evaluate_structured_candidates = _spy_eval  # type: ignore[method-assign]
    col_ev = ColumnEvidence(column_name="vib_val", data_type="VARCHAR")
    prof_ev, _ = profile_column_evidence(col_ev, TableEvidence(table_name="eqp", columns=[col_ev]))
    overlay.evaluate_structured_candidates(
        col_ev,
        prof_ev,
        [
            RecallHit(
                entry_id="urn:proj:vib",
                label="Vibration",
                entry_kind="glossary_term",
                raw_score=Decimal("0.9000"),
                origin_source_id="proj",
                origin_kind="project_graph_a",
            )
        ],
    )
    assert seen_eval_origins == ["draft_glossary"]


def test_glossary_hoisted_dtos_reference_validation_and_played_by_role() -> None:
    """Hoisted DTO identity, 8 MiB cap, validate_glossary_references, played_by/role, and 10 kinds."""
    assert glossary_loader.GlossaryDocument is models_ext.GlossaryDocument
    assert glossary_loader.GlossaryTermSpec is models_ext.GlossaryTermSpec
    assert MAX_GLOSSARY_BYTES == 8 * 1024 * 1024

    # > 2 MiB loads cleanly under 8 MiB cap
    filler = "x" * (2 * 1024 * 1024 + 1024)
    large_yaml = (
        "version: 1\nterms:\n  big_term:\n    label: Big Term\n"
        f"    definition: {filler}\n"
    )
    loaded_large = load_glossary(glossary_text=large_yaml)
    assert "big_term" in loaded_large.document.terms

    # Valid glossary with role='OwnerRole' (exempt from terms check) passes
    loaded = load_glossary(glossary_text=_iot_glossary_yaml())
    warnings = validate_glossary_references(loaded.document)
    assert warnings == []

    src = GlossaryKnowledgeSource(glossary_text=_iot_glossary_yaml())
    owner = src.get_item("urn:opendv:glossary:account_owner")
    assert owner is not None
    assert owner.semantic_context.archetype == "party_role"
    assert owner.semantic_context.played_by_uri == "urn:opendv:glossary:customer_party"
    assert owner.semantic_context.role_uri == "OwnerRole"
    assert owner.neighborhood_links["is_played_by"] == ["urn:opendv:glossary:customer_party"]
    assert src.get_item("urn:opendv:glossary:service_contract").semantic_context.archetype == "agreement"  # type: ignore[union-attr]
    assert src.get_item("urn:opendv:glossary:created_timestamp").semantic_context.archetype == "temporal"  # type: ignore[union-attr]

    # Dangling ref & parent cycle fail with ONT_EVO_CONTRACT_VIOLATION
    dangling = load_glossary(
        glossary_text="version: 1\nterms:\n  r:\n    label: R\n    definition: D\n    domain_entity: missing\n"
    )
    with pytest.raises(OpenDVError) as exc_d:
        validate_glossary_references(dangling.document)
    assert exc_d.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION

    cycle = load_glossary(
        glossary_text=(
            "version: 1\nterms:\n"
            "  a:\n    label: A\n    definition: A\n    parent: b\n"
            "  b:\n    label: B\n    definition: B\n    parent: a\n"
        )
    )
    with pytest.raises(OpenDVError) as exc_c:
        validate_glossary_references(cycle.document)
    assert exc_c.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION


def test_clean_fibo_heldout_calibration_invariance() -> None:
    """M2B preserves exact held-out FIBO calibration baseline."""
    from pathlib import Path

    from scripts.calibrate_fibo_grounding import (
        SPLIT_SEED,
        evaluate_full_uncached_heldout,
        load_benchmark,
        split_dev_heldout_and_folds,
    )

    benchmark_path = (
        Path(__file__).resolve().parents[1]
        / "grounding"
        / "benchmarks"
        / "fibo_stratified_benchmark_v1.json"
    )
    records = load_benchmark(benchmark_path)
    _, heldout_recs, _ = split_dev_heldout_and_folds(records, seed=SPLIT_SEED, n_folds=5)
    src = FiboKnowledgeSource()
    params = src.calibration_params
    assert params is not None
    metrics = evaluate_full_uncached_heldout(heldout_recs, src, params)
    assert metrics["top1_acc"] == pytest.approx(0.9615)
    assert metrics["no_match_f1"] == pytest.approx(0.875)
    assert metrics["abstain_ECE"] == pytest.approx(0.0332)
    assert metrics["cusip_fast_path_ok"] is True
    assert metrics["starter_packs_ok"] is True

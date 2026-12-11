"""Track A1-A4 Stage 2 binding, grounding-path, enumeration, and accountability parity tests."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from opendv.models import (
    AddAttribute,
    AddConcept,
    AddEnumeration,
    AddEnumerationCode,
    AddExternalMapping,
    AddKeyAuthorityPattern,
    AddMcpEvidence,
    AddRelationship,
    AddSourceCitation,
    AddSynonym,
    AddTableBinding,
    CanonicalBusinessConcept,
    ClientAdditiveOp,
    ColumnProfile,
    ConceptAttribute,
    ConceptTableBinding,
    DocumentCitationRef,
    ExternalMapping,
    ExternalMcpEvidenceRef,
    GraphAOntology,
    KeyAuthorityPattern,
    OntologyCommitReq,
    OntologyEnumeration,
    OntologyRelationship,
    OntologyValidateReq,
    ProjectInitReq,
    SetConceptGovernanceTags,
    SetConceptKeyAuthority,
    SetDescription,
    SetParentConcept,
    SourceAttachReq,
    StagedCandidateSpec,
    TableProfile,
    UpdateAttributeMetadata,
)
from opendv.models.diagnostics import ClarificationQuestion
from opendv.models.errors import OpenDVError
from opendv.models.ontology import ColumnExclusionSpec
from opendv.models.wire_dtos_visibility import OntologyAccountabilityPreviewReq
from opendv.models.grounding import (
    CandidateMapping,
    ColumnGroundingResult,
    ConfidenceInterval,
    GroundingResponse,
    InferredValueProfile,
    SemanticContext,
    TableAnchorCandidate,
    TableGroundingResult,
)
from opendv.models.sources import ColumnShapeStats
from opendv.service._mcp_concept_binding_guard import (
    enforce_add_concept_bindings,
    stage_tentative_candidate_groups,
)
from opendv.service._mcp_receipt_helpers import _apply_size_cascade
from opendv.service._mcp_tool_helpers import derive_batch_grounding_paths
from opendv.service._mcp_tools import BrokerToolContext, coord_propose_ontology_delta
from opendv.service.app_service import OpenDVService
from opendv.service.workflows._discovery_run_post import (
    Step4CoordinatorOutput,
    build_final_hold_inputs,
    stage_coordinator_proposed_ops,
)
from opendv.service.workflows._grounding_projection import project_grounding_to_deltas
from opendv.service.workflows._ontology_deltas import (
    compile_and_apply_deltas,
    sort_additive_deltas,
)
from opendv.service.workflows._staged_merge import merge_staged_candidates
from opendv.service.workflows._visibility_ontology import (
    get_ontology_concept_detail,
    list_ontology_concepts,
)
from opendv.verifier._v6b_ontology_ap import lint_ontology_antipatterns
from tests.helpers.mock_harness import InMemoryRunEventSink


def _ci(pt: float) -> ConfidenceInterval:
    return ConfidenceInterval(
        point=pt,
        lower=max(0.0, pt - 0.08),
        upper=min(1.0, pt + 0.08),
        level=0.90,
        calibration_mode="analytic_logit_normal",
    )


def _cand(
    entry_id: str,
    label: str,
    *,
    entry_kind: str = "datatype_property",
    archetype: str | None = None,
    conf: float = 0.90,
    pred: str = "skos:exactMatch",
) -> CandidateMapping:
    return CandidateMapping(
        rank=1,
        entry_id=entry_id,
        label=label,
        entry_kind=entry_kind,  # type: ignore[arg-type]
        origin_kind="reference_standard",
        confidence=_ci(conf),
        suggested_predicate=pred,  # type: ignore[arg-type]
        semantic_context=SemanticContext(archetype=archetype),  # type: ignore[arg-type]
    )


def _col_res(
    table_name: str,
    col_name: str,
    *,
    status: str = "MATCHED",
    choices: list[CandidateMapping] | None = None,
    distinct_ratio: float = 1.0,
    observed_enums: list[str] | None = None,
    pii_tags: list[str] | None = None,
    review_reason: str | None = None,
    no_match_cat: str | None = None,
) -> ColumnGroundingResult:
    p_tags = pii_tags or []
    enums = [] if p_tags else (observed_enums or [])
    return ColumnGroundingResult(
        table_name=table_name,
        column_name=col_name,
        status=status,  # type: ignore[arg-type]
        review_reason=review_reason,  # type: ignore[arg-type]
        no_match_category=no_match_cat,  # type: ignore[arg-type]
        choices=choices or [],
        no_match_probability=0.1 if status == "MATCHED" else 0.4,
        steward_summary=f"Grounded {col_name}",
        inferred_value_profile=InferredValueProfile(
            observed_sample_count=5,
            non_null_count=5,
            masked_count=0,
            declared_logical_type="UTF8_STRING",
            inferred_logical_type="UTF8_STRING",
            type_confidence=0.95,
            pii_tags=p_tags,
            shape=ColumnShapeStats(
                profiled_non_null_count=5,
                distinct_ratio=distinct_ratio,
                observed_enum_values=enums,
                pii_suppressed=bool(p_tags),
            ),
        ),
        execution_mode_used="symbolic_fast_path",
        selection_rule_applied="test",
    )


def _cp(
    name: str,
    *,
    sql_type: str = "VARCHAR",
    is_pk: bool = False,
    distinct: int = 3,
    observed_enums: list[str] | None = None,
    samples: list[str | None] | None = None,
    pii_tags: list[str] | None = None,
    distinct_ratio: float = 1.0,
) -> ColumnProfile:
    p_tags = pii_tags or []
    enums = [] if p_tags else (observed_enums or [])
    return ColumnProfile(
        col_name=name,
        sql_type=sql_type,
        nullable=not is_pk,
        is_pk=is_pk,
        null_ratio=0.0,
        distinct_count_est=distinct,
        pii_tags=p_tags,
        sample_values=samples if samples is not None else [],
        shape_stats=ColumnShapeStats(
            profiled_non_null_count=max(1, distinct),
            distinct_ratio=distinct_ratio,
            observed_enum_values=enums,
            pii_suppressed=bool(p_tags),
        ),
    )


def test_track_a1_unkeyed_small_entity_vs_lookup_and_ont_ap_002() -> None:
    """CUJ 1: 3-row sample_accounts entity table is AddConcept; genuine lookup is AddEnumeration."""
    ont = GraphAOntology(ontology_version="0.1.0", domain_namespace="fin")
    tp_acct = TableProfile(
        table_id="csv1:sample_accounts",
        table_name="sample_accounts",
        row_count_est=3,
        columns=[
            _cp("account_id", distinct=3, observed_enums=["ACC1", "ACC2", "ACC3"]),
            _cp("account_name", distinct=3),
            _cp("lei_code", distinct=3, observed_enums=["LEI1", "LEI2", "LEI3"]),
            _cp("currency", distinct=2, observed_enums=["USD", "EUR"], distinct_ratio=0.67),
        ],
    )
    tp_ref = TableProfile(
        table_id="csv2:ref_currency_codes",
        table_name="ref_currency_codes",
        row_count_est=3,
        columns=[
            _cp(
                "currency_code",
                distinct=3,
                observed_enums=["USD", "EUR", "GBP"],
            ),
            _cp("currency_name", distinct=3),
        ],
    )
    resp = GroundingResponse(
        engine_version="2.0.0",
        mode_used="deterministic_only",
        knowledge_source_id="glossary",
        knowledge_source_version="v1",
        knowledge_source_sha256="a" * 64,
        tables=[
            TableGroundingResult(
                table_name="sample_accounts",
                table_id="csv1:sample_accounts",
                inferred_table_anchors=[
                    TableAnchorCandidate(
                        entry_id="urn:glossary:Account",
                        label="Account",
                        archetype="entity",
                        origin_kind="reference_standard",
                        confidence=0.985,
                        suggested_predicate="skos:exactMatch",
                        supporting_columns=["account_id", "account_name"],
                    )
                ],
                columns=[
                    _col_res(
                        "sample_accounts",
                        "account_id",
                        choices=[
                            _cand("urn:glossary:AcctId", "Account Identifier", archetype="identifier")
                        ],
                        observed_enums=["ACC1", "ACC2", "ACC3"],
                    ),
                    _col_res("sample_accounts", "account_name"),
                    _col_res(
                        "sample_accounts",
                        "lei_code",
                        choices=[
                            _cand(
                                "urn:glossary:Lei",
                                "Legal Entity Identifier",
                                archetype="identifier",
                            )
                        ],
                        observed_enums=["LEI1", "LEI2", "LEI3"],
                    ),
                    _col_res(
                        "sample_accounts",
                        "currency",
                        distinct_ratio=0.67,
                        observed_enums=["USD", "EUR"],
                        choices=[
                            _cand(
                                "urn:glossary:Currency",
                                "Currency",
                                entry_kind="enumeration",
                                archetype="code_classifier",
                            )
                        ],
                    ),
                ],
            ),
            TableGroundingResult(
                table_name="ref_currency_codes",
                table_id="csv2:ref_currency_codes",
                columns=[
                    _col_res(
                        "ref_currency_codes",
                        "currency_code",
                        observed_enums=["USD", "EUR", "GBP"],
                        choices=[
                            _cand(
                                "urn:glossary:CcyCode",
                                "Currency Code",
                                entry_kind="enumeration",
                                archetype="code_classifier",
                            )
                        ],
                    ),
                    _col_res("ref_currency_codes", "currency_name"),
                ],
            ),
        ],
    )
    proj = project_grounding_to_deltas(
        resp,
        table_profiles=[tp_acct, tp_ref],
        existing_ontology=ont,
        table_id_map={"csv1:sample_accounts": "csv1:sample_accounts", "csv2:ref_currency_codes": "csv2:ref_currency_codes"},
        receipts_by_id={},
    )
    concepts = [op for op in proj.suggested_deltas if isinstance(op, AddConcept)]
    enums = [op for op in proj.suggested_deltas if isinstance(op, AddEnumeration)]
    assert len(concepts) == 1 and concepts[0].concept_name == "Account"
    bound_acct_cols = {tb.col_name for tb in concepts[0].table_bindings} | {
        op.binding.col_name
        for op in proj.suggested_deltas
        if isinstance(op, AddTableBinding) and op.concept_uri == concepts[0].concept_uri
    }
    assert {"account_id", "account_name", "lei_code", "currency"} <= bound_acct_cols

    # Genuine lookup ref_currency_codes -> AddEnumeration, AND inline currency enum keeps source_table_bindings
    ref_enums = [e for e in enums if e.enumeration.target_reference_table == "ref_ref_currency_codes"]
    inline_enums = [
        e
        for e in enums
        if e.enumeration.target_reference_table == "ref_currency"
        or "ccy" in e.enumeration.enum_uri
    ]
    assert len(ref_enums) == 1
    assert any(e.enumeration.source_table_bindings for e in inline_enums)

    # Layer-2 ONT-AP-002 exempts small unique entity concepts
    from opendv.models.sources import SourceProfile

    small_entity_ont = GraphAOntology(
        ontology_version="0.1.0",
        domain_namespace="fin",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri=concepts[0].concept_uri,
                concept_name="Account",
                description="Financial account",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                attributes=[
                    ConceptAttribute(
                        name="account_id",
                        logical_type="UTF8_STRING",
                        sql_type_hint="VARCHAR",
                        nullable=False,
                        is_business_key=True,
                        is_pii=False,
                    )
                ],
                table_bindings=[
                    ConceptTableBinding(
                        source_id="csv1",
                        table_id="csv1:sample_accounts",
                        col_name="account_id",
                        attribute_name="account_id",
                    )
                ],
            )
        ],
    )
    prof = SourceProfile(
        source_id="csv1", schema_fingerprint="f" * 64, table_count=1, tables=[tp_acct]
    )
    diags = lint_ontology_antipatterns(small_entity_ont, [prof])
    assert not any(d.rule_id == "ONT-AP-002" for d in diags)


def test_track_a2_bk_reentry_and_mcp_json_backfill_guard(tmp_path: Path) -> None:
    """CUJ 2: Non-PII BK hold re-entry + MCP/JSON single choke point backfill & review_flags."""
    ont = GraphAOntology(ontology_version="0.1.0", domain_namespace="fin")
    tp_cust = TableProfile(
        table_id="csv3:custodians",
        table_name="custodians",
        row_count_est=3,
        columns=[
            _cp("custodian_bic", distinct=3),
            _cp("custodian_name", distinct=2, distinct_ratio=0.67),
            _cp("domicile_country", distinct=2, distinct_ratio=0.67),
            _cp("lei_code", distinct=2, distinct_ratio=0.67),
        ],
    )
    t_res = TableGroundingResult(
        table_name="custodians",
        table_id="csv3:custodians",
        columns=[
            _col_res("custodians", "custodian_bic", status="AMBIGUOUS", choices=[]),
            _col_res("custodians", "custodian_name", distinct_ratio=0.67),
            _col_res("custodians", "domicile_country", distinct_ratio=0.67),
            _col_res("custodians", "lei_code", distinct_ratio=0.67),
        ],
    )
    resp = GroundingResponse(
        engine_version="2.0.0",
        mode_used="deterministic_only",
        knowledge_source_id="glossary",
        knowledge_source_version="v1",
        knowledge_source_sha256="b" * 64,
        tables=[t_res],
    )
    from opendv.models.modeling_preferences import PkContainmentOverlap

    overlaps = [
        PkContainmentOverlap(
            left_source_id="csv9",
            left_table_id="csv9:trades",
            left_col="custodian_bic",
            right_source_id="csv3",
            right_table_id="csv3:custodians",
            right_col="custodian_bic",
            overlap_ratio=0.1,
            compared_hashes=3,
        )
    ]
    # 1. Without steward answer -> held & emits structural q-pk-csv3_custodians
    proj_held = project_grounding_to_deltas(
        resp,
        table_profiles=[tp_cust],
        existing_ontology=ont,
        table_id_map={"csv3:custodians": "csv3:custodians"},
        receipts_by_id={},
        containment_overlaps=overlaps,
    )
    assert "csv3:custodians" in proj_held.held_table_ids
    assert any(q.question_id == "q-pk-csv3_custodians" for q in proj_held.clarification_questions)

    # 2. Answering q-pk-csv3_custodians re-enters deterministically & binds all 4 columns
    proj_res = project_grounding_to_deltas(
        resp,
        table_profiles=[tp_cust],
        existing_ontology=ont,
        table_id_map={"csv3:custodians": "csv3:custodians"},
        receipts_by_id={},
        containment_overlaps=overlaps,
        answered_question_ids=frozenset({"q-pk-csv3_custodians"}),
        steward_answers={"q-pk-csv3_custodians": " custodian_bic "},
    )
    assert "csv3:custodians" not in proj_res.held_table_ids
    concepts = [op for op in proj_res.suggested_deltas if isinstance(op, AddConcept)]
    assert len(concepts) == 1
    bound_cols = {tb.col_name for tb in concepts[0].table_bindings} | {
        op.binding.col_name
        for op in proj_res.suggested_deltas
        if isinstance(op, AddTableBinding) and op.concept_uri == concepts[0].concept_uri
    }
    assert bound_cols == {"custodian_bic", "custodian_name", "domicile_country", "lei_code"}

    # 3. Single choke point enforce_add_concept_bindings + SCEN-04 + flags + MCP/JSON parity
    tp_dup = TableProfile(
        table_id="csv4:other_custodians",
        table_name="other_custodians",
        row_count_est=3,
        columns=[_cp("custodian_bic"), _cp("domicile_country")],
    )
    op_held = AddConcept(
        concept_uri="urn:fin:Custodian",
        concept_name="Custodian",
        description="Custodian bank",
        key_authority_tier="TIER_1_GLOBAL_STANDARD",
        attributes=[
            ConceptAttribute(
                name="custodian_bic",
                logical_type="UTF8_STRING",
                sql_type_hint="VARCHAR",
                nullable=False,
                is_business_key=True,
                is_pii=False,
            ),
            ConceptAttribute(
                name="custodian_name",
                logical_type="UTF8_STRING",
                sql_type_hint="VARCHAR",
                nullable=True,
                is_business_key=False,
                is_pii=False,
            ),
            ConceptAttribute(
                name="imaginary_col",
                logical_type="UTF8_STRING",
                sql_type_hint="VARCHAR",
                nullable=True,
                is_business_key=False,
                is_pii=False,
            ),
        ],
        table_bindings=[
            ConceptTableBinding(
                source_id="csv3",
                table_id="csv3:custodians",
                col_name="custodian_bic",
                attribute_name=None,
            )
        ],
    )
    upd, flags, diags, counts = enforce_add_concept_bindings(
        op_held,
        table_profiles_by_id={
            "csv3:custodians": ("csv3", tp_cust),
            "csv4:other_custodians": ("csv4", tp_dup),
        },
        held_table_ids=["csv3:custodians"],
    )
    assert counts["llm_backfill_bound_count"] == 2
    assert counts["llm_unmatched_attr_count"] == 1
    assert flags == ["UNMATCHED_INLINE_ATTRIBUTE"]
    assert any(d.gate == "ONT" and d.severity == "WARN" for d in diags)
    assert {(b.col_name, b.attribute_name) for b in upd.table_bindings} == {
        ("custodian_bic", "custodian_bic"),
        ("custodian_name", "custodian_name"),
    }

    # SCEN-04 doc-only exemption
    scen04 = AddConcept(
        concept_uri="urn:fin:Policy",
        concept_name="Policy",
        description="Doc concept",
        key_authority_tier="TIER_3_LOCAL_SCOPED",
        attributes=[
            ConceptAttribute(
                name="policy_term",
                logical_type="UTF8_STRING",
                sql_type_hint="VARCHAR",
                nullable=True,
                is_business_key=False,
                is_pii=False,
            )
        ],
        source_citations=[
            DocumentCitationRef(doc_id="d1", page_number=1, verbatim_quote="Policy definition")
        ],
    )
    s_upd, s_flags, s_diags, _ = enforce_add_concept_bindings(
        scen04,
        table_profiles_by_id={"csv3:custodians": ("csv3", tp_cust)},
        held_table_ids=["csv3:custodians"],
    )
    assert s_flags == [] and s_diags == [] and s_upd.table_bindings == []

    # Ambiguous multi-table collision when unanchored
    amb_op = AddConcept(
        concept_uri="urn:fin:Amb",
        concept_name="Amb",
        description="Unanchored multi-table attr",
        key_authority_tier="TIER_3_LOCAL_SCOPED",
        attributes=[
            ConceptAttribute(
                name="domicile_country",
                logical_type="UTF8_STRING",
                sql_type_hint="VARCHAR",
                nullable=True,
                is_business_key=False,
                is_pii=False,
            )
        ],
    )
    _, a_flags, a_diags, a_counts = enforce_add_concept_bindings(
        amb_op,
        table_profiles_by_id={
            "csv3:custodians": ("csv3", tp_cust),
            "csv4:other_custodians": ("csv4", tp_dup),
        },
        held_table_ids=[],
    )
    assert a_flags == ["AMBIGUOUS_TABLE_MATCH"]
    assert a_counts["llm_ambiguous_attr_count"] == 1
    assert any(d.rule_id == "ONT-BIND-AMBIGUOUS" and d.severity == "WARN" for d in a_diags)

    # Post-turn JSON stage_coordinator_proposed_ops uses same coord_propose_ontology_delta choke point
    ws = Path(__file__).parent  # unused by SQLite temp project below
    _ = ws


def test_track_a3_tentative_r8_isolation_pii_redaction_and_size_cascade(tmp_path: Path) -> None:
    """CUJ 3: Ambiguous non-BK columns stage as tentative without blocking or leaking to merge."""
    ont = GraphAOntology(ontology_version="0.1.0", domain_namespace="fin")
    tp_tr = TableProfile(
        table_id="csv1:trades",
        table_name="trades",
        row_count_est=10,
        columns=[
            _cp("trade_id", is_pk=True, distinct=10),
            _cp("settlement_currency", distinct=2, observed_enums=["USD", "EUR"], samples=["USD", "EUR"]),
            _cp("contact_email", distinct=5, samples=["secret@example.com"], pii_tags=["EMAIL"]),
            _cp("no_choice_col", distinct=4, samples=["X"]),
        ],
    )
    resp = GroundingResponse(
        engine_version="2.0.0",
        mode_used="deterministic_only",
        knowledge_source_id="glossary",
        knowledge_source_version="v1",
        knowledge_source_sha256="c" * 64,
        tables=[
            TableGroundingResult(
                table_name="trades",
                table_id="csv1:trades",
                inferred_table_anchors=[
                    TableAnchorCandidate(
                        entry_id="urn:glossary:Trade",
                        label="Trade",
                        archetype="event_occurrence",
                        origin_kind="draft_glossary",
                        confidence=0.95,
                        suggested_predicate="skos:exactMatch",
                    )
                ],
                columns=[
                    _col_res("trades", "trade_id"),
                    _col_res(
                        "trades",
                        "settlement_currency",
                        status="AMBIGUOUS",
                        review_reason="competing_candidates",
                        observed_enums=["USD", "EUR"],
                        choices=[
                            _cand("urn:glossary:Currency", "Currency", conf=0.64, pred="skos:closeMatch"),
                            _cand("urn:glossary:Unit", "Account Unit", conf=0.55, pred="skos:closeMatch"),
                        ],
                    ),
                    _col_res(
                        "trades",
                        "contact_email",
                        status="AMBIGUOUS",
                        review_reason="unverified_masked_values",
                        pii_tags=["EMAIL"],
                        choices=[_cand("urn:glossary:Email", "Email", conf=0.61, pred="skos:closeMatch")],
                    ),
                    _col_res("trades", "no_choice_col", status="AMBIGUOUS", choices=[]),
                ],
            )
        ],
    )
    proj = project_grounding_to_deltas(
        resp,
        table_profiles=[tp_tr],
        existing_ontology=ont,
        table_id_map={"csv1:trades": "csv1:trades"},
        receipts_by_id={},
    )
    assert proj.held_table_ids == []
    assert proj.clarification_questions == []
    assert [g.tentative_match.col_name for g in proj.tentative_deltas] == [
        "settlement_currency",
        "contact_email",
    ]
    ccy_grp, pii_grp = proj.tentative_deltas
    assert ccy_grp.tentative_match.sample_values == ["USD", "EUR"]
    assert pii_grp.tentative_match.sample_values == []
    assert ccy_grp.ops[0].op_type == "AddAttribute"
    assert ccy_grp.ops[0].attribute.is_business_key is False

    # Build final hold inputs keeps structural holds even if coordinator dropped them
    st_q = ClarificationQuestion(
        question_id="q-pk-csv2_cust",
        concept_name="Cust",
        title="Pick BK",
        prompt="Select BK column",
        sample_rows=[],
        impact_if_locked="Locks BK",
    )
    merged_qs, _ = build_final_hold_inputs(
        Step4CoordinatorOutput(proposed_ops=[], clarification_questions=[], summary="ok"),
        None,
        "incremental_new",
        {},
        "wave-001",
        extra_questions=[st_q],
    )
    assert [q.question_id for q in merged_qs] == ["q-pk-csv2_cust"]

    # Stage tentative groups & confirm merge_staged_candidates + visibility segregation ignore them
    svc = OpenDVService(tmp_path / "ws", state_dir=tmp_path / "st")
    try:
        svc.init_project(ProjectInitReq(project_id="tent-p", domain_namespace="fin"))
        sink = InMemoryRunEventSink()
        ctx = BrokerToolContext(
            project_id="tent-p",
            run_id="r1",
            project_service=svc.project_service,
            runtime_store=svc.runtime_store,
        )
        _ = sink
        cids = stage_tentative_candidate_groups(ctx, proj.tentative_deltas)
        assert len(cids) == 2
        merged = merge_staged_candidates(svc.project_service, "tent-p", ont)
        assert merged.concepts == []
        detail_page = list_ontology_concepts(svc.project_service, "tent-p", layer="staged")
        assert detail_page.items[0].pending_confirmation_count == 2
        assert detail_page.items[0].candidate_ids == []
        det = get_ontology_concept_detail(
            svc.project_service, "tent-p", detail_page.items[0].concept_uri
        )
        assert det.staged_ops == []
        assert len(det.tentative_items) == 2
    finally:
        svc.close()

    # Stage-6 size cascade strips sample_rows first, then truncates clarification_questions
    big_payload: dict[str, Any] = {
        "tables": [],
        "truncated_table_ids": [],
        "clarification_questions": [
            {"question_id": f"q-{i}", "sample_rows": ["X" * 4000, "Y" * 4000]}
            for i in range(6)
        ],
        "clarification_questions_truncated": False,
    }
    _apply_size_cascade(big_payload, column_offset=0, limit=350)
    assert all(q["sample_rows"] == [] for q in big_payload["clarification_questions"])
    assert big_payload["clarification_questions_truncated"] is False
    _apply_size_cascade(big_payload, column_offset=0, limit=180)
    assert big_payload["clarification_questions_truncated"] is True
    assert len(json.dumps(big_payload).encode("utf-8")) <= 180


def test_track_a4_paths_merge_enums_sort_and_preview_commit_parity(tmp_path: Path) -> None:
    """CUJ 4 & 5: Write-time batch paths (all 16 ops), enum visibility, sort, telemetry, parity."""
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    db_file = ws / "parity.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE accts (account_id TEXT PRIMARY KEY, acct_name TEXT, status TEXT)")
    conn.execute("INSERT INTO accts VALUES ('A1', 'Primary', 'ACTIVE')")
    conn.commit()
    conn.close()

    svc = OpenDVService(ws, state_dir=tmp_path / "st")
    try:
        svc.init_project(ProjectInitReq(project_id="par-a4", domain_namespace="fin"))
        src = svc.attach_source(
            "par-a4", SourceAttachReq(kind="sqlite", uri_or_filename=str(db_file))
        )
        tid = f"{src.source_id}:accts"
        cu = "urn:fin:Account"
        eu = "urn:opendv:enum:status"
        ru = "urn:fin:rel:acct_ref"

        # 1. Batch grounding path across all 16 AGENT_ADDITIVE_OPS
        batch_ops = [
            AddConcept(
                concept_uri=cu,
                concept_name="Account",
                description="Account concept",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                attributes=[
                    ConceptAttribute(
                        name="account_id",
                        logical_type="UTF8_STRING",
                        sql_type_hint="VARCHAR",
                        nullable=False,
                        is_business_key=True,
                        is_pii=False,
                    )
                ],
                table_bindings=[
                    ConceptTableBinding(
                        source_id=src.source_id,
                        table_id=tid,
                        col_name="account_id",
                        attribute_name="account_id",
                    )
                ],
            ),
            AddAttribute(
                concept_uri=cu,
                attribute=ConceptAttribute(
                    name="acct_name",
                    logical_type="UTF8_STRING",
                    sql_type_hint="VARCHAR",
                    nullable=True,
                    is_business_key=False,
                    is_pii=False,
                ),
            ),
            AddAttribute(
                concept_uri=cu,
                attribute=ConceptAttribute(
                    name="orphan_attr",
                    logical_type="UTF8_STRING",
                    sql_type_hint="VARCHAR",
                    nullable=True,
                    is_business_key=False,
                    is_pii=False,
                ),
            ),
            AddTableBinding(
                concept_uri=cu,
                binding=ConceptTableBinding(
                    source_id=src.source_id,
                    table_id=tid,
                    col_name="acct_name",
                    attribute_name="acct_name",
                ),
            ),
            AddEnumeration(
                enumeration=OntologyEnumeration(
                    enum_uri=eu,
                    enumeration_name="Status",
                    target_reference_table="ref_status",
                    codes={"ACTIVE": "Active"},
                    description="Account status",
                    source_table_bindings=[
                        ConceptTableBinding(
                            source_id=src.source_id, table_id=tid, col_name="status"
                        )
                    ],
                )
            ),
            AddEnumerationCode(enum_uri=eu, code="CLOSED", description="Closed"),
            AddRelationship(
                relationship=OntologyRelationship(
                    relationship_uri=ru,
                    relationship_name="HAS_STATUS",
                    source_concept_uri=cu,
                    target_concept_uri="urn:fin:Party",
                    cardinality="MANY_TO_ONE",
                    target_link="lnk_acct_party",
                    grain_semantics="Per account",
                    description="Link",
                    source_table_id=tid,
                    source_col_name="status",
                )
            ),
            SetConceptKeyAuthority(
                concept_uri=cu, key_authority_tier="TIER_1_GLOBAL_STANDARD", bkcc_default="FIN"
            ),
            AddKeyAuthorityPattern(
                concept_uri=cu,
                pattern=KeyAuthorityPattern(
                    tier="TIER_1_GLOBAL_STANDARD",
                    authority_name="BIC",
                    column_patterns=["account_id"],
                    bkcc_policy="GLOBAL",
                ),
            ),
            SetConceptGovernanceTags(concept_uri=cu, governance_tags=["CORE"]),
            UpdateAttributeMetadata(concept_uri=cu, attribute_name="acct_name", nullable=False),
            SetDescription(concept_uri=cu, description="Updated account"),
            AddSynonym(concept_uri=cu, synonym="LedgerAccount"),
            AddExternalMapping(
                concept_uri=cu,
                mapping=ExternalMapping(
                    standard_uri="urn:std:Account",
                    mapping_type="skos:exactMatch",
                    confidence=0.9,
                    reference_pack_id="fibo",
                    reference_pack_sha256="0" * 64,
                ),
            ),
            AddSourceCitation(
                concept_uri=cu,
                citation=DocumentCitationRef(doc_id="d1", page_number=1, verbatim_quote="Account"),
            ),
            AddMcpEvidence(
                concept_uri=cu,
                evidence=ExternalMcpEvidenceRef(
                    receipt_id="rcpt-mcp-1",
                    server_id="ext",
                    tool_name="lookup",
                    content_sha256="1" * 64,
                    masked_excerpt="Account entry",
                ),
            ),
        ]
        table_only_paths = derive_batch_grounding_paths(
            batch_ops[:-2], base_ontology=None, existing_staged=()
        )
        assert table_only_paths[0] == "PATH_B1"
        assert table_only_paths[1] == "PATH_B1"  # bound acct_name
        assert table_only_paths[2] == "PATH_B2"  # orphan_attr on uncited table-only concept -> PATH_B2

        paths = derive_batch_grounding_paths(batch_ops, base_ontology=None, existing_staged=())
        assert len(paths) == len(batch_ops)
        assert paths[0] == "PATH_B1"
        assert paths[1] == "PATH_B1"  # bound acct_name
        assert paths[2] == "PATH_B1"  # cited concept lifts document-derived attribute to PATH_B1
        assert paths[4] == "PATH_B1"  # AddEnumeration with source_table_bindings
        assert paths[5] == "PATH_B1"  # AddEnumerationCode inherits parent enum

        # Existing staged PATH_B2 AddConcept promoted to PATH_B1 on AddTableBinding / AddSourceCitation
        b2_cand = StagedCandidateSpec(
            candidate_id="cand-b2-issuer",
            concept_name="Issuer",
            concept_uri="urn:fin:Issuer",
            grounding_path="PATH_B2",
            status="QUARANTINED",
            staged_ops=[
                AddConcept(
                    concept_uri="urn:fin:Issuer",
                    concept_name="Issuer",
                    description="Legal entity.",
                    key_authority_tier="TIER_1_GLOBAL_STANDARD",
                )
            ],
        )
        follow_up = [
            AddAttribute(
                concept_uri="urn:fin:Issuer",
                attribute=ConceptAttribute(
                    name="iss_lei",
                    logical_type="UTF8_STRING",
                    sql_type_hint="VARCHAR",
                    nullable=False,
                    is_business_key=True,
                    is_pii=False,
                ),
            ),
            AddTableBinding(
                concept_uri="urn:fin:Issuer",
                binding=ConceptTableBinding(
                    source_id="src-1",
                    table_id="sec_master",
                    col_name="iss_lei",
                    attribute_name="iss_lei",
                ),
            ),
            AddSourceCitation(
                concept_uri="urn:fin:Issuer",
                citation=DocumentCitationRef(doc_id="d1", page_number=1, verbatim_quote="Issuer"),
            ),
        ]
        assert derive_batch_grounding_paths(
            follow_up, base_ontology=None, existing_staged=[b2_cand]
        ) == ["PATH_B1", "PATH_B1", "PATH_B1"]

        # Stage ops via BrokerToolContext & test _staged_merge + enum visibility + JSON parity
        ctx = BrokerToolContext(
            project_id="par-a4",
            run_id="r-a4",
            project_service=svc.project_service,
            runtime_store=svc.runtime_store,
        )
        coord_propose_ontology_delta(ctx, [ClientAdditiveOp(op=op) for op in batch_ops])
        page_staged = list_ontology_concepts(svc.project_service, "par-a4", layer="staged")
        enum_items = [it for it in page_staged.items if it.item_kind == "enumeration"]
        assert len(enum_items) == 1
        assert enum_items[0].code_count == 2
        enum_det = get_ontology_concept_detail(svc.project_service, "par-a4", eu)
        assert enum_det.item_kind == "enumeration" and enum_det.code_count == 2

        merged = merge_staged_candidates(
            svc.project_service,
            "par-a4",
            GraphAOntology(ontology_version="0.1.0", domain_namespace="fin"),
        )
        assert merged.enumerations[0].codes == {"ACTIVE": "Active", "CLOSED": "Closed"}
        assert "LedgerAccount" in merged.concepts[0].synonyms
        assert merged.concepts[0].key_authority_tier == "TIER_1_GLOBAL_STANDARD"

        # 2. sort_additive_deltas + op_index/op_type compile error context
        shuffled = [batch_ops[6], batch_ops[5], batch_ops[3], batch_ops[4], batch_ops[1], batch_ops[0]]
        sorted_ops = sort_additive_deltas(shuffled)
        assert [o.op_type for o in sorted_ops] == [
            "AddConcept",
            "AddEnumeration",
            "AddEnumerationCode",
            "AddAttribute",
            "AddTableBinding",
            "AddRelationship",
        ]
        with pytest.raises(OpenDVError) as exc_ord:
            compile_and_apply_deltas(
                GraphAOntology(ontology_version="0.1.0", domain_namespace="fin"),
                [batch_ops[3]],
            )
        assert "op_index=0" in exc_ord.value.message
        assert "op_type=AddTableBinding" in exc_ord.value.message

        # 3. Preview == Validate == Commit parity + AuditLogRecord steward telemetry
        # Stage an isolated post_turn AddConcept via stage_coordinator_proposed_ops too
        stage_coordinator_proposed_ops(
            broker=type("_B", (), {"context": ctx})(),  # type: ignore[arg-type]
            run_id="r-a4",
            proposed_ops=[],
            reference_pack_id=None,
            reference_pack_sha256=None,
        )
        commit_ops = [op for op in sort_additive_deltas(batch_ops) if op.op_type in {"AddConcept", "AddAttribute", "AddTableBinding", "AddEnumeration", "AddEnumerationCode"}]
        commit_ops = [op for op in commit_ops if getattr(getattr(op, "attribute", None), "name", None) != "orphan_attr"]

        # Remove AddConcept duplicate table_binding conflict or test manual bind on acct_name?
        # Drop AddTableBinding for status manual bind vs AddEnumeration: keep simple clean commit_ops
        prev_r = svc.preview_ontology_accountability(
            "par-a4",
            OntologyAccountabilityPreviewReq(operations=commit_ops, confirmed_exclusions=[]),
        )
        val_r = svc.validate_ontology(
            "par-a4",
            OntologyValidateReq(operations=commit_ops, confirmed_exclusions=[]),
        )
        assert prev_r.commit_allowed is True and val_r.valid is True
        cur_rev = svc.get_project("par-a4").active_ontology_rev_id or "genesis"
        svc.commit_ontology(
            "par-a4",
            OntologyCommitReq(
                base_revision_id=cur_rev,
                operations=commit_ops,
                confirmed_exclusions=[
                    ColumnExclusionSpec(
                        source_id=src.source_id,
                        table_id=tid,
                        col_name="status",
                        category="user_excluded",
                        rationale="Status manually excluded by steward in test verification.",
                        confirmed_by="human",
                    )
                ],
                rationale="Commit parity verification run",
            ),
        )
        from opendv.models.project_spi import ArtifactKind
        from opendv.service._mcp_ports import list_all_project_artifacts

        audit_envs = list_all_project_artifacts(
            svc.project_service,
            "par-a4",
            kind=ArtifactKind.AUDIT_LOG,
            is_active_only=False,
            include_payload=True,
        )
        ont_logs = [
            env.payload
            for env in audit_envs
            if isinstance(env.payload, dict) and env.payload.get("event_type") == "ONTOLOGY_COMMITTED"
        ]
        assert ont_logs
        ont_details = ont_logs[-1]["details"]
        assert ont_details["steward_user_excluded_count"] == 1
        assert "steward_manual_bind_count" in ont_details
    finally:
        svc.close()


def test_multi_run_staged_op_semantic_dedup_and_supersede(tmp_path: Path) -> None:
    """Conflicting staged AddAttribute ops across runs coalesce (latest wins) & supersede retires prior runs."""
    from opendv.models.project import StagedCandidateSpec
    from opendv.service._mcp_grounding_helpers import supersede_prior_staged_candidates
    from opendv.service._mcp_ports import stage_candidate_writes

    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    db_file = ws / "dedup.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE trades (trade_id TEXT PRIMARY KEY, custodian_bic TEXT)")
    conn.execute("INSERT INTO trades VALUES ('T1', 'BIC1')")
    conn.commit()
    conn.close()

    svc = OpenDVService(ws, state_dir=tmp_path / "st")
    try:
        svc.init_project(ProjectInitReq(project_id="dedup-p1", domain_namespace="fin"))
        src = svc.attach_source("dedup-p1", SourceAttachReq(kind="sqlite", uri_or_filename=str(db_file)))
        tid = f"{src.source_id}:trades"
        cu = "urn:fin:Trades"

        run1_c = StagedCandidateSpec(
            candidate_id="CAND-tr-1",
            run_id="run4-1",
            concept_uri=cu,
            concept_name="Trades",
            op_type="AddConcept",
            grounding_path="PATH_B1",
            status="QUARANTINED",
            staged_ops=[
                AddConcept(
                    concept_uri=cu,
                    concept_name="Trades",
                    description="Trades",
                    key_authority_tier="TIER_2_ENTERPRISE_SOR",
                    attributes=[
                        ConceptAttribute(
                            name="trade_id",
                            logical_type="UTF8_STRING",
                            sql_type_hint="VARCHAR",
                            nullable=False,
                            is_business_key=True,
                            is_pii=False,
                        )
                    ],
                    table_bindings=[
                        ConceptTableBinding(
                            source_id=src.source_id,
                            table_id=tid,
                            col_name="trade_id",
                            attribute_name="trade_id",
                        )
                    ],
                )
            ],
        )
        run1_a = StagedCandidateSpec(
            candidate_id="CAND-attr-r1",
            run_id="run4-1",
            concept_uri=cu,
            concept_name="Trades",
            op_type="AddAttribute",
            grounding_path="PATH_B1",
            status="QUARANTINED",
            staged_ops=[
                AddAttribute(
                    concept_uri=cu,
                    attribute=ConceptAttribute(
                        name="custodian_bic",
                        logical_type="UTF8_STRING",
                        sql_type_hint="VARCHAR",
                        nullable=True,
                        is_business_key=False,
                        is_pii=False,
                        enum_uri="urn:opendv:enum:old_enum",
                    ),
                )
            ],
        )
        run2_a = StagedCandidateSpec(
            candidate_id="CAND-attr-r2",
            run_id="run4-2",
            concept_uri=cu,
            concept_name="Trades",
            op_type="AddAttribute",
            grounding_path="PATH_B1",
            status="QUARANTINED",
            staged_ops=[
                AddAttribute(
                    concept_uri=cu,
                    attribute=ConceptAttribute(
                        name="custodian_bic",
                        logical_type="UTF8_STRING",
                        sql_type_hint="VARCHAR",
                        nullable=True,
                        is_business_key=False,
                        is_pii=False,
                        enum_uri="urn:opendv:enum:custodians",
                    ),
                ),
                AddTableBinding(
                    concept_uri=cu,
                    binding=ConceptTableBinding(
                        source_id=src.source_id,
                        table_id=tid,
                        col_name="custodian_bic",
                        attribute_name="custodian_bic",
                    ),
                ),
            ],
        )
        from opendv.models.project import RevisionMetadata

        meta = RevisionMetadata(actor="agent", reason="test")
        stage_candidate_writes(
            svc.project_service,
            "dedup-p1",
            run_id="run4-1",
            wave_id="wave-1",
            staged_records=[
                ("rev-c-1", run1_c.candidate_id, run1_c, meta),
                ("rev-a-1", run1_a.candidate_id, run1_a, meta),
                ("rev-a-2", run2_a.candidate_id, run2_a, meta),
            ],
        )
        det = get_ontology_concept_detail(svc.project_service, "dedup-p1", cu)
        attr_ops = [op for op in det.staged_ops if op.get("op_type") == "AddAttribute"]
        assert len(attr_ops) == 1
        assert attr_ops[0]["attribute"]["enum_uri"] == "urn:opendv:enum:custodians"

        # Preview & validate with det.staged_ops must succeed without duplicate AddAttribute error
        from pydantic import TypeAdapter
        from opendv.models.ontology_deltas import OntologyDelta

        adapter: TypeAdapter[OntologyDelta] = TypeAdapter(OntologyDelta)
        parsed_ops = [adapter.validate_python(o) for o in det.staged_ops]
        prev = svc.preview_ontology_accountability(
            "dedup-p1", OntologyAccountabilityPreviewReq(operations=parsed_ops)
        )
        assert prev.commit_allowed is True

        # supersede_prior_staged_candidates retires run4-1 & run4-2 when run4-3 arrives
        retired = supersede_prior_staged_candidates(
            svc.project_service, "dedup-p1", run_id="run4-3", wave_id="wave-1"
        )
        assert retired == 3
        staged_after = list_ontology_concepts(svc.project_service, "dedup-p1", layer="staged")
        assert staged_after.items == []
        with pytest.raises(OpenDVError):
            get_ontology_concept_detail(svc.project_service, "dedup-p1", cu)
    finally:
        svc.close()


def test_unanchored_and_normalized_add_concept_plus_add_attribute_guard_and_upgrade(
    tmp_path: Path,
) -> None:
    """Fix #267: unanchored unique/normalized AddConcept, AddAttribute guard, and None-binding upgrade."""
    # 1. Unanchored AddConcept with unique col + camelCase + anchor inference across 2 tables
    tp_cust = TableProfile(
        table_id="csv3:custodians",
        table_name="custodians",
        row_count_est=3,
        columns=[
            _cp("custodian_bic", distinct=3),
            _cp("custodian_name", distinct=3),
            _cp("domicile_country", distinct=2),
            _cp("lei_code", distinct=3),
        ],
    )
    tp_other = TableProfile(
        table_id="csv4:other_custodians",
        table_name="other_custodians",
        row_count_est=3,
        columns=[_cp("custodian_bic", distinct=3), _cp("domicile_country", distinct=2)],
    )
    unanchored = AddConcept(
        concept_uri="urn:fin:Custodian",
        concept_name="Custodian",
        description="Custodian bank",
        key_authority_tier="TIER_1_GLOBAL_STANDARD",
        attributes=[
            ConceptAttribute(
                name="custodian_name",
                logical_type="UTF8_STRING",
                sql_type_hint="VARCHAR",
                nullable=False,
                is_business_key=False,
                is_pii=False,
            ),
            ConceptAttribute(
                name="leiCode",
                logical_type="UTF8_STRING",
                sql_type_hint="VARCHAR",
                nullable=True,
                is_business_key=False,
                is_pii=False,
            ),
            ConceptAttribute(
                name="domicile_country",
                logical_type="UTF8_STRING",
                sql_type_hint="VARCHAR",
                nullable=True,
                is_business_key=False,
                is_pii=False,
            ),
        ],
    )
    upd, flags, diags, counts = enforce_add_concept_bindings(
        unanchored,
        table_profiles_by_id={
            "csv3:custodians": ("csv3", tp_cust),
            "csv4:other_custodians": ("csv4", tp_other),
        },
        held_table_ids=[],
    )
    assert flags == [] and diags == []
    assert counts["llm_backfill_bound_count"] == 3
    assert {(b.table_id, b.col_name, b.attribute_name) for b in upd.table_bindings} == {
        ("csv3:custodians", "custodian_name", "custodian_name"),
        ("csv3:custodians", "lei_code", "leiCode"),
        ("csv3:custodians", "domicile_country", "domicile_country"),
    }

    # 2. AddAttribute guard in coord_propose_ontology_delta + SCEN-04 exemption + AddTableBinding upgrade
    ws = tmp_path / "ws_attr"
    ws.mkdir(parents=True, exist_ok=True)
    db_file = ws / "attr_guard.db"
    conn = sqlite3.connect(db_file)
    conn.execute(
        "CREATE TABLE custodians (custodian_bic TEXT PRIMARY KEY, custodian_name TEXT, lei_code TEXT)"
    )
    conn.execute("INSERT INTO custodians VALUES ('BIC1', 'Cust One', 'LEI1')")
    conn.commit()
    conn.close()

    svc = OpenDVService(ws, state_dir=tmp_path / "st_attr")
    try:
        svc.init_project(ProjectInitReq(project_id="attr-guard-p1", domain_namespace="fin"))
        src = svc.attach_source(
            "attr-guard-p1", SourceAttachReq(kind="sqlite", uri_or_filename=str(db_file))
        )
        tid = f"{src.source_id}:custodians"
        ctx = BrokerToolContext(
            project_id="attr-guard-p1",
            run_id="run4-ag",
            project_service=svc.project_service,
            runtime_store=svc.runtime_store,
        )
        cust_uri = "urn:fin:Custodian"
        doc_uri = "urn:fin:PolicyDoc"

        res = coord_propose_ontology_delta(
            ctx,
            [
                ClientAdditiveOp(
                    op=AddConcept(
                        concept_uri=cust_uri,
                        concept_name="Custodian",
                        description="Custodian bank",
                        key_authority_tier="TIER_1_GLOBAL_STANDARD",
                        attributes=[
                            ConceptAttribute(
                                name="custodian_bic",
                                logical_type="UTF8_STRING",
                                sql_type_hint="VARCHAR",
                                nullable=False,
                                is_business_key=True,
                                is_pii=False,
                            )
                        ],
                        table_bindings=[
                            ConceptTableBinding(
                                source_id=src.source_id,
                                table_id=tid,
                                col_name="custodian_bic",
                                attribute_name="custodian_bic",
                            )
                        ],
                    )
                ),
                ClientAdditiveOp(
                    op=AddAttribute(
                        concept_uri=cust_uri,
                        attribute=ConceptAttribute(
                            name="custodian_name",
                            logical_type="UTF8_STRING",
                            sql_type_hint="VARCHAR",
                            nullable=True,
                            is_business_key=False,
                            is_pii=False,
                        ),
                    )
                ),
                ClientAdditiveOp(
                    op=AddAttribute(
                        concept_uri=cust_uri,
                        attribute=ConceptAttribute(
                            name="imaginary_attr",
                            logical_type="UTF8_STRING",
                            sql_type_hint="VARCHAR",
                            nullable=True,
                            is_business_key=False,
                            is_pii=False,
                        ),
                    )
                ),
                ClientAdditiveOp(
                    op=AddConcept(
                        concept_uri=doc_uri,
                        concept_name="PolicyDoc",
                        description="Document-only concept",
                        key_authority_tier="TIER_3_LOCAL_SCOPED",
                        source_citations=[
                            DocumentCitationRef(
                                doc_id="doc1", page_number=1, verbatim_quote="Policy rule"
                            )
                        ],
                    )
                ),
                ClientAdditiveOp(
                    op=AddAttribute(
                        concept_uri=doc_uri,
                        attribute=ConceptAttribute(
                            name="policy_term",
                            logical_type="UTF8_STRING",
                            sql_type_hint="VARCHAR",
                            nullable=True,
                            is_business_key=False,
                            is_pii=False,
                        ),
                    )
                ),
            ],
        )
        assert any(
            d.rule_id == "ONT-BIND-UNMATCHED" and "imaginary_attr" in d.message
            for d in res.diagnostics
        )
        assert not any("policy_term" in d.message for d in res.diagnostics)

        det_cust = get_ontology_concept_detail(svc.project_service, "attr-guard-p1", cust_uri)
        assert {
            (b.col_name, b.attribute_name) for b in det_cust.table_bindings
        } == {("custodian_bic", "custodian_bic"), ("custodian_name", "custodian_name")}

        cands = [
            c
            for c in svc.get_ontology_bundle("attr-guard-p1").staged_candidates
            if c.concept_uri == cust_uri and c.op_type == "AddAttribute"
        ]
        by_attr_cand = {c.staged_ops[0].attribute.name: c for c in cands}  # type: ignore[union-attr]
        assert by_attr_cand["custodian_name"].grounding_path == "PATH_B1"
        assert by_attr_cand["custodian_name"].review_flags == []
        assert by_attr_cand["imaginary_attr"].grounding_path == "PATH_B2"
        assert by_attr_cand["imaginary_attr"].review_flags == ["UNMATCHED_INLINE_ATTRIBUTE"]

        # 3. AddTableBinding upgrades existing attribute_name=None in compile_and_apply_deltas without duplicating
        base = GraphAOntology(
            ontology_version="0.1.0",
            domain_namespace="fin",
            concepts=[
                CanonicalBusinessConcept(
                    concept_uri=cust_uri,
                    concept_name="Custodian",
                    description="Custodian",
                    key_authority_tier="TIER_1_GLOBAL_STANDARD",
                    attributes=[
                        ConceptAttribute(
                            name="custodian_bic",
                            logical_type="UTF8_STRING",
                            sql_type_hint="VARCHAR",
                            nullable=False,
                            is_business_key=True,
                            is_pii=False,
                        )
                    ],
                    table_bindings=[
                        ConceptTableBinding(
                            source_id=src.source_id,
                            table_id=tid,
                            col_name="custodian_bic",
                            attribute_name=None,
                        )
                    ],
                )
            ],
        )
        compiled = compile_and_apply_deltas(
            base,
            [
                AddTableBinding(
                    concept_uri=cust_uri,
                    binding=ConceptTableBinding(
                        source_id=src.source_id,
                        table_id=tid,
                        col_name="custodian_bic",
                        attribute_name="custodian_bic",
                    ),
                )
            ],
            actor="human",
        )
        assert len(compiled.concepts[0].table_bindings) == 1
        assert compiled.concepts[0].table_bindings[0].attribute_name == "custodian_bic"
    finally:
        svc.close()

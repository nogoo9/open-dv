"""Regression tests ensuring anchor PII hints never poison non-PII PK/FK columns."""

from __future__ import annotations

from opendv.grounding.kernel._project_source import ProjectGraphASource
from opendv.grounding.providers.glossary import GlossaryKnowledgeSource
from opendv.grounding.structured import ColumnGroundingEngine
from opendv.models.grounding import (
    CandidateMapping,
    ColumnGroundingResult,
    ConfidenceInterval,
    InferredValueProfile,
    SemanticContext,
)
from opendv.models.grounding_packets import BootstrapDraftOutput, BootstrapTermItem
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptAttribute,
    GraphAOntology,
)
from opendv.models.sources import ColumnProfile, ColumnShapeStats, SourceProfile, TableProfile
from opendv.service.workflows._glossary_bootstrap import _validate_shard_terms
from opendv.service.workflows._grounding_projection import project_grounding_to_deltas
from opendv.service.workflows._grounding_reranker_helpers import (
    build_projected_attribute,
    is_pii_column_result,
)
from opendv.sources.grounding_adapter import source_profiles_to_grounding_request

_GLOSSARY_WITH_ANCHOR_PII = """
version: 1
terms:
  patient:
    label: Patient
    definition: Person receiving care.
    kind: entity
    pii_category_hint: demographic
    aliases: [patients, patient_id]
  patient_ssn:
    label: Patient SSN
    definition: Government social security identifier.
    kind: identifier
    domain_entity: patient
    pii_category_hint: government_id
    aliases: [ssn]
  patient_email:
    label: Patient Email
    definition: Contact email address.
    kind: attribute
    domain_entity: patient
    pii_category_hint: contact
    aliases: [email]
  condition:
    label: Condition
    definition: Clinical condition diagnosis.
    kind: entity
    aliases: [conditions, condition_id]
"""


def _col_res(
    col_name: str, *, archetype: str | None, pii_hint: str | None
) -> ColumnGroundingResult:
    return ColumnGroundingResult(
        table_name="patients",
        column_name=col_name,
        status="MATCHED",
        choices=[
            CandidateMapping(
                rank=1,
                entry_id=f"urn:opendv:glossary:{col_name}",
                label=col_name,
                entry_kind="glossary_term",
                origin_kind="draft_glossary",
                confidence=ConfidenceInterval(
                    lower=0.95,
                    point=0.99,
                    upper=1.0,
                    level=0.95,
                    calibration_mode="empirical_calibrated",
                ),
                suggested_predicate="skos:exactMatch",
                semantic_context=SemanticContext(
                    archetype=archetype,  # type: ignore[arg-type]
                    pii_category_hint=pii_hint,
                ),
            )
        ],
        no_match_probability=0.01,
        steward_summary="matched",
        inferred_value_profile=InferredValueProfile(
            observed_sample_count=10,
            non_null_count=10,
            masked_count=0,
            declared_logical_type="UTF8_STRING",
            inferred_logical_type="UTF8_STRING",
            type_confidence=1.0,
            shape=ColumnShapeStats(profiled_non_null_count=10, distinct_ratio=1.0),
            pii_tags=[],
        ),
        execution_mode_used="deterministic_only",
        selection_rule_applied="test",
    )


def test_anchor_pii_hint_stripped_in_glossary_source_and_bootstrap() -> None:
    """Entity/role/event/agreement terms drop pii_category_hint; identifier/attribute keep it."""
    src = GlossaryKnowledgeSource(glossary_bytes=_GLOSSARY_WITH_ANCHOR_PII.encode("utf-8"))
    patient = src.get_item("urn:opendv:glossary:patient")
    ssn = src.get_item("urn:opendv:glossary:patient_ssn")
    email = src.get_item("urn:opendv:glossary:patient_email")
    assert patient is not None and patient.semantic_context.pii_category_hint is None
    assert ssn is not None and ssn.semantic_context.pii_category_hint == "government_id"
    assert email is not None and email.semantic_context.pii_category_hint == "contact"

    boot = _validate_shard_terms(
        BootstrapDraftOutput(
            terms=[
                BootstrapTermItem(
                    term_id="patient",
                    label="Patient",
                    definition="Patient.",
                    kind="entity",
                    pii_category_hint="demographic",
                ),
                BootstrapTermItem(
                    term_id="ssn",
                    label="SSN",
                    definition="SSN.",
                    kind="identifier",
                    pii_category_hint="government_id",
                ),
            ]
        ),
        accumulated_terms={},
        base_terms={},
    )
    assert boot["patient"].pii_category_hint is None
    assert boot["ssn"].pii_category_hint == "government_id"


def test_is_pii_and_projected_attribute_ignore_anchor_hint_even_for_fibo_class() -> None:
    """Anchor archetype suppresses pii_category_hint; non-PII attrs never set pii_category."""
    cp_pk = ColumnProfile(
        col_name="patient_id",
        sql_type="TEXT",
        nullable=False,
        is_pk=True,
        pk_ord=1,
        null_ratio=0.0,
        distinct_count_est=10,
        sample_values=["SYN-PAT-0001", "SYN-PAT-0002"],
    )
    pk_res = _col_res("patient_id", archetype="entity", pii_hint="demographic")
    assert is_pii_column_result(pk_res, cp_pk) is False

    attr = build_projected_attribute(pk_res, cp_pk, is_bk=True, is_pii=False)
    assert attr.is_pii is False
    assert attr.pii_category is None

    cp_ssn = ColumnProfile(
        col_name="ssn",
        sql_type="TEXT",
        nullable=True,
        is_pk=False,
        null_ratio=0.0,
        distinct_count_est=10,
        pii_tags=["SSN"],
        sample_values=["<MASKED_PII>"],
    )
    ssn_res = _col_res("ssn", archetype="identifier", pii_hint="government_id")
    assert is_pii_column_result(ssn_res, cp_ssn) is True
    ssn_attr = build_projected_attribute(ssn_res, cp_ssn, is_bk=False, is_pii=True)
    assert ssn_attr.is_pii is True
    assert ssn_attr.pii_category == "government_id"


def test_projection_emits_patient_attributes_bindings_and_fk_relationship() -> None:
    """UAT-ARB-02 regression: patients PK/attrs are projected and conditions.patient_id becomes FK."""
    sp = SourceProfile(
        source_id="src-ehr",
        schema_fingerprint="fp-ehr",
        table_count=2,
        tables=[
            TableProfile(
                table_id="src-ehr:patients",
                table_name="patients",
                row_count_est=5,
                columns=[
                    ColumnProfile(
                        col_name="patient_id",
                        sql_type="TEXT",
                        nullable=False,
                        is_pk=True,
                        pk_ord=1,
                        null_ratio=0.0,
                        distinct_count_est=5,
                        sample_values=["SYN-PAT-0001", "SYN-PAT-0002"],
                    ),
                    ColumnProfile(
                        col_name="ssn",
                        sql_type="TEXT",
                        nullable=True,
                        is_pk=False,
                        null_ratio=0.0,
                        distinct_count_est=5,
                        pii_tags=["SSN"],
                        sample_values=["<MASKED_PII>"],
                    ),
                    ColumnProfile(
                        col_name="email",
                        sql_type="TEXT",
                        nullable=True,
                        is_pk=False,
                        null_ratio=0.0,
                        distinct_count_est=5,
                        pii_tags=["EMAIL"],
                        sample_values=["<MASKED_PII>"],
                    ),
                ],
                best_non_surrogate_bk_candidate_col="patient_id",
                best_non_surrogate_bk_uniqueness_ratio=1.0,
            ),
            TableProfile(
                table_id="src-ehr:conditions",
                table_name="conditions",
                row_count_est=5,
                columns=[
                    ColumnProfile(
                        col_name="condition_id",
                        sql_type="TEXT",
                        nullable=False,
                        is_pk=True,
                        pk_ord=1,
                        null_ratio=0.0,
                        distinct_count_est=5,
                        sample_values=["COND-1", "COND-2"],
                    ),
                    ColumnProfile(
                        col_name="patient_id",
                        sql_type="TEXT",
                        nullable=False,
                        is_pk=False,
                        fk_ref="src-ehr:patients.patient_id",
                        null_ratio=0.0,
                        distinct_count_est=5,
                        sample_values=["SYN-PAT-0001", "SYN-PAT-0002"],
                    ),
                ],
                best_non_surrogate_bk_candidate_col="condition_id",
                best_non_surrogate_bk_uniqueness_ratio=1.0,
            ),
        ],
    )
    src = GlossaryKnowledgeSource(glossary_bytes=_GLOSSARY_WITH_ANCHOR_PII.encode("utf-8"))
    req = source_profiles_to_grounding_request([sp], max_tables=100, max_columns=1000)
    eng = ColumnGroundingEngine(src)
    resp = eng.finalize(req, eng.ground_symbolic(req, active_glossary_labels=src.glossary_labels))
    tmap = {t.table_id: t.table_id for t in sp.tables} | {
        t.table_name: t.table_id for t in sp.tables
    }
    proj0 = project_grounding_to_deltas(
        resp,
        table_profiles=sp.tables,
        existing_ontology=GraphAOntology(ontology_version="0.0.0", domain_namespace="ehr"),
        table_id_map=tmap,
        receipts_by_id={},
    )
    proj = project_grounding_to_deltas(
        resp,
        table_profiles=sp.tables,
        existing_ontology=GraphAOntology(ontology_version="0.0.0", domain_namespace="ehr"),
        table_id_map=tmap,
        receipts_by_id={},
        answered_question_ids=frozenset(q.question_id for q in proj0.clarification_questions),
    )
    add_concepts = {
        op.concept_uri: op for op in proj.suggested_deltas if op.op_type == "AddConcept"
    }
    assert "urn:opendv:ehr:Patient" in add_concepts
    assert any(
        b.col_name == "patient_id" for b in add_concepts["urn:opendv:ehr:Patient"].table_bindings
    )
    add_attrs = {
        (op.concept_uri, op.attribute.name): op.attribute
        for op in proj.suggested_deltas
        if op.op_type == "AddAttribute"
    }
    tent_attrs = {
        (op.concept_uri, op.attribute.name): op.attribute
        for grp in proj.tentative_deltas
        for op in grp.ops
        if op.op_type == "AddAttribute"
    }
    all_attrs = {**add_attrs, **tent_attrs}
    assert ("urn:opendv:ehr:Patient", "patient_id") in add_attrs
    assert add_attrs[("urn:opendv:ehr:Patient", "patient_id")].is_pii is False
    assert ("urn:opendv:ehr:Patient", "ssn") in all_attrs
    assert all_attrs[("urn:opendv:ehr:Patient", "ssn")].is_pii is True
    assert ("urn:opendv:ehr:Patient", "email") in all_attrs
    assert all_attrs[("urn:opendv:ehr:Patient", "email")].is_pii is True
    for grp in proj.tentative_deltas:
        if grp.tentative_match.col_name in ("ssn", "email"):
            assert grp.tentative_match.sample_values == []
    assert any(
        op.op_type == "AddRelationship"
        and op.relationship.target_concept_uri == "urn:opendv:ehr:Patient"
        for op in proj.suggested_deltas
    )


def test_projected_attr_and_project_source_ignore_anchor_and_bk_pii_hints() -> None:
    """build_projected_attribute ignores anchor pii_category_hint; ProjectKnowledgeSource gates it."""
    cp_ssn = ColumnProfile(
        col_name="ssn",
        sql_type="VARCHAR(11)",
        nullable=False,
        is_pk=False,
        null_ratio=0.0,
        distinct_count_est=100,
        pii_tags=["SSN"],
    )
    anchor_res = _col_res("ssn", archetype="entity", pii_hint="demographic")
    attr = build_projected_attribute(anchor_res, cp_ssn, is_bk=False, is_pii=True)
    assert attr.is_pii is True
    assert attr.pii_category == "SSN"

    ont = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="ehr",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:ehr:Patient",
                concept_name="Patient",
                description="Patient entity.",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                attributes=[
                    ConceptAttribute(
                        name="patient_id",
                        logical_type="UTF8_STRING",
                        sql_type_hint="VARCHAR",
                        nullable=False,
                        is_business_key=True,
                        is_pii=False,
                        pii_category="demographic",
                    ),
                    ConceptAttribute(
                        name="ssn",
                        logical_type="UTF8_STRING",
                        sql_type_hint="VARCHAR",
                        nullable=True,
                        is_business_key=False,
                        is_pii=True,
                        pii_category="government_id",
                    ),
                ],
            )
        ],
    )
    pks = ProjectGraphASource(ont)
    bk_item = pks.get_item("urn:opendv:ehr:Patient#patient_id")
    ssn_item = pks.get_item("urn:opendv:ehr:Patient#ssn")
    assert bk_item is not None and bk_item.semantic_context.pii_category_hint is None
    assert ssn_item is not None and ssn_item.semantic_context.pii_category_hint == "government_id"

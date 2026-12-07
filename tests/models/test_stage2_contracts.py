"""Layer-1 Pydantic v2 contract tests for Stage 2 business concept enhancements."""

from __future__ import annotations

from typing import Literal

import pytest
from pydantic import ValidationError

from opendv.models.events import DiscoveryProgressPayload
from opendv.models.grounding_ext import GlossaryPatchOp, GlossaryTermSpec
from opendv.models.ontology import (
    ColumnExclusionSpec,
    ConceptAttribute,
    ConceptTableBinding,
    OntologyEnumeration,
)
from opendv.models.project import StagedCandidateSpec
from opendv.models.wire_dtos_visibility import (
    ColumnAccountabilityEntry,
    ColumnAccountabilityResp,
    FreshnessEnvelope,
    OntologyGlossaryResp,
)


def _freshness() -> FreshnessEnvelope:
    return FreshnessEnvelope(
        project_id="proj-stage2",
        wave_id="wave-1",
        wave_status="OPEN",
        sources_fingerprint="f" * 64,
        is_stale=False,
    )


def test_column_exclusion_spec_contract() -> None:
    for cat in ("technical_surrogate", "system_audit_metadata", "user_excluded"):
        spec = ColumnExclusionSpec(
            source_id="crm",
            table_id="crm:accounts",
            col_name="row_id",
            category=cat,
            rationale="Technical surrogate identifier excluded from business ontology.",
        )
        assert spec.confirmed_by == "human"

    with pytest.raises(ValidationError):
        ColumnExclusionSpec(
            source_id="crm",
            table_id="crm:accounts",
            col_name="row_id",
            category="technical_surrogate",
            rationale="too short",
        )
    with pytest.raises(ValidationError):
        ColumnExclusionSpec(
            source_id="crm",
            table_id="crm:accounts",
            col_name="row_id",
            category="invalid_cat",  # type: ignore[arg-type]
            rationale="Valid rationale length exceeding fifteen characters.",
        )
    with pytest.raises(ValidationError):
        ColumnExclusionSpec(
            source_id="crm",
            table_id="crm:accounts",
            col_name="row_id",
            category="user_excluded",
            rationale="Valid rationale length exceeding fifteen characters.",
            confirmed_by="agent",  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        ColumnExclusionSpec(
            source_id="crm",
            table_id="crm:accounts",
            col_name="row_id",
            category="user_excluded",
            rationale="Valid rationale length exceeding fifteen characters.",
            unexpected_extra="nope",  # type: ignore[call-arg]
        )


def test_attribute_description_table_binding_and_enumeration_contracts() -> None:
    attr_default = ConceptAttribute(
        name="account_code",
        logical_type="UTF8_STRING",
        sql_type_hint="VARCHAR",
        nullable=False,
        is_business_key=True,
        is_pii=False,
    )
    assert attr_default.description is None

    attr_max = ConceptAttribute(
        name="account_code",
        logical_type="UTF8_STRING",
        sql_type_hint="VARCHAR",
        nullable=False,
        is_business_key=True,
        is_pii=False,
        description="x" * 512,
    )
    assert attr_max.description == "x" * 512

    with pytest.raises(ValidationError):
        ConceptAttribute(
            name="account_code",
            logical_type="UTF8_STRING",
            sql_type_hint="VARCHAR",
            nullable=False,
            is_business_key=True,
            is_pii=False,
            description="x" * 513,
        )

    tb_unlinked = ConceptTableBinding(source_id="crm", table_id="crm:acct", col_name="acct_no")
    assert tb_unlinked.attribute_name is None
    tb_linked = ConceptTableBinding(
        source_id="crm", table_id="crm:acct", col_name="acct_no", attribute_name="acct_no"
    )
    assert tb_linked.attribute_name == "acct_no"
    with pytest.raises(ValidationError):
        ConceptTableBinding(
            source_id="crm",
            table_id="crm:acct",
            col_name="acct_no",
            extra_field=True,  # type: ignore[call-arg]
        )

    enum_default = OntologyEnumeration(
        enum_uri="urn:opendv:enum:status",
        enumeration_name="StatusCode",
        target_reference_table="ref_status",
        codes={"A": "Active"},
        description="Status codes.",
    )
    assert enum_default.source_table_bindings == []
    enum_bound = OntologyEnumeration(
        enum_uri="urn:opendv:enum:status",
        enumeration_name="StatusCode",
        target_reference_table="ref_status",
        codes={"A": "Active"},
        description="Status codes.",
        source_table_bindings=[tb_linked],
    )
    assert len(enum_bound.source_table_bindings) == 1
    with pytest.raises(ValidationError):
        OntologyEnumeration(
            enum_uri="urn:opendv:enum:status",
            enumeration_name="StatusCode",
            target_reference_table="ref_status",
            codes={"A": "Active"},
            description="Status codes.",
            extra_field="bad",  # type: ignore[call-arg]
        )


def test_staged_candidate_status_and_glossary_patch_resp_contracts() -> None:
    for status in ("QUARANTINED", "WAIVED", "PROMOTED", "DISMISSED"):
        cand = StagedCandidateSpec(
            candidate_id=f"cand-{status.lower()}",
            concept_name="Account",
            concept_uri="urn:opendv:test:Account",
            grounding_path="PATH_A2",
            status=status,
        )
        assert cand.status == status

    with pytest.raises(ValidationError):
        StagedCandidateSpec(
            candidate_id="cand-bad",
            concept_name="Account",
            concept_uri="urn:opendv:test:Account",
            grounding_path="PATH_A2",
            status="ARCHIVED",  # type: ignore[arg-type]
        )

    patch_op = GlossaryPatchOp(
        op="add_term",
        term_id="margin_call",
        term_spec=GlossaryTermSpec(
            label="Margin Call",
            definition="Demand for additional collateral.",
            kind="event",
        ),
    )
    glossary_resp = OntologyGlossaryResp(
        freshness=_freshness(),
        status="DRAFT_PENDING",
        provenance="local_steward_pinned",
        active_yaml="version: 1\nterms: {}\n",
        active_sha256="a" * 64,
        draft_yaml="patch_id: p1\n",
        draft_sha256="b" * 64,
        draft_kind="patch",
        draft_approval_status="PENDING_STEWARD_APPROVAL",
        patch_operations=[patch_op],
        draft_merged_preview_yaml="version: 1\nterms:\n  margin_call: {}\n",
    )
    assert glossary_resp.draft_kind == "patch"
    assert glossary_resp.draft_approval_status == "PENDING_STEWARD_APPROVAL"
    assert len(glossary_resp.patch_operations) == 1
    assert glossary_resp.draft_merged_preview_yaml is not None

    with pytest.raises(ValidationError):
        OntologyGlossaryResp(
            freshness=_freshness(),
            status="ACTIVE",
            provenance="none",
            draft_kind="unknown",  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        OntologyGlossaryResp(
            freshness=_freshness(),
            status="ACTIVE",
            provenance="none",
            extra_field="forbidden",  # type: ignore[call-arg]
        )


def test_column_accountability_resp_and_entry_contracts() -> None:
    excl = ColumnExclusionSpec(
        source_id="erp",
        table_id="erp:orders",
        col_name="updated_at",
        category="system_audit_metadata",
        rationale="Audit timestamp excluded from business concept model.",
    )
    entries = [
        ColumnAccountabilityEntry(
            source_id="erp",
            table_id="erp:orders",
            col_name="order_id",
            state="MAPPED",
            mapped_concept_uris=["urn:opendv:test:Order"],
        ),
        ColumnAccountabilityEntry(
            source_id="erp",
            table_id="erp:orders",
            col_name="updated_at",
            state="CONFIRMED_EXCLUSION",
            exclusion=excl,
        ),
        ColumnAccountabilityEntry(
            source_id="erp",
            table_id="erp:orders",
            col_name="surrogate_seq",
            state="SUGGESTED_EXCLUSION",
            suggested_category="technical_surrogate",
            suggested_rationale="Detected technical surrogate key column excluded from business ontology.",
        ),
        ColumnAccountabilityEntry(
            source_id="erp",
            table_id="erp:orders",
            col_name="notes",
            state="UNMAPPED",
        ),
    ]
    resp = ColumnAccountabilityResp(
        freshness=_freshness(),
        commit_allowed=False,
        total_columns=4,
        mapped_count=1,
        confirmed_exclusion_count=1,
        suggested_exclusion_count=1,
        unmapped_count=1,
        entries=entries,
    )
    assert resp.total_columns == 4
    assert not resp.commit_allowed

    with pytest.raises(ValidationError):
        ColumnAccountabilityEntry(
            source_id="erp",
            table_id="erp:orders",
            col_name="notes",
            state="UNMAPPED",
            extra="forbid",  # type: ignore[call-arg]
        )
    with pytest.raises(ValidationError):
        ColumnAccountabilityResp(
            freshness=_freshness(),
            commit_allowed=True,
            total_columns=-1,
            mapped_count=0,
            confirmed_exclusion_count=0,
            suggested_exclusion_count=0,
            unmapped_count=0,
            extra="forbid",  # type: ignore[call-arg]
        )


def test_discovery_progress_payload_bounds_and_defaults() -> None:
    phases: tuple[
        Literal[
            "phase_a_glossary",
            "steward_glossary_gate",
            "phase_b_grounding",
            "phase_b_reranking",
            "phase_b_discovery",
            "review_commit",
        ],
        ...,
    ] = (
        "phase_a_glossary",
        "steward_glossary_gate",
        "phase_b_grounding",
        "phase_b_reranking",
        "phase_b_discovery",
        "review_commit",
    )
    for ph in phases:
        p = DiscoveryProgressPayload(
            phase=ph,
            stage="Running phase",
            item_kind="batch",
            item_label="orders",
            completed=1,
            total=2,
        )
        assert p.extracted_terms_count == 0
        assert p.staged_concepts_count == 0
        assert p.recent_items == []
        assert p.turns_used == 0
        assert p.tokens_used == 0
        assert p.refresh_explorer is False

    p_50 = DiscoveryProgressPayload(
        phase="phase_b_discovery",
        stage="s" * 240,
        item_kind="concept",
        item_label="l" * 160,
        completed=5,
        total=5,
        recent_items=[f"item_{i}" for i in range(50)],
    )
    assert len(p_50.recent_items) == 50

    with pytest.raises(ValidationError):
        DiscoveryProgressPayload(
            phase="phase_b_discovery",
            stage="ok",
            item_kind="concept",
            item_label="ok",
            completed=0,
            total=1,
            recent_items=[f"item_{i}" for i in range(51)],
        )
    with pytest.raises(ValidationError):
        DiscoveryProgressPayload(
            phase="phase_c_unknown",  # type: ignore[arg-type]
            stage="ok",
            item_kind="concept",
            item_label="ok",
            completed=0,
            total=1,
        )
    with pytest.raises(ValidationError):
        DiscoveryProgressPayload(
            phase="phase_b_discovery",
            stage="ok",
            item_kind="concept",
            item_label="ok",
            completed=0,
            total=1,
            extra_field=123,  # type: ignore[call-arg]
        )

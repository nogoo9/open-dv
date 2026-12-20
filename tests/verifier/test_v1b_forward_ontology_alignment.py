"""Gate V1b: Deterministic Forward Ontology Alignment (Graph A -> Graph C, DV-STR-018..023)."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any, get_args

from opendv.modeling._skill_refs import PRIMARY_DV2_SKILL, _iter_table_rows, _row_matches_rule
from opendv.models.diagnostics import AntiPatternJustification
from opendv.models.json_hasher import sha256_jcs
from opendv.models.modeling_decisions import ProjectModelingDecision
from opendv.models.modeling_preferences import ModelingPreferences
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ColumnExclusionSpec,
    ConceptAttribute,
    ConceptTableBinding,
    GraphAOntology,
    OntologyEnumeration,
    OntologyRelationship,
)
from opendv.models.project import EvolutionLockSpec, OntologyWaiverSpec
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import (
    BusinessKeyPart,
    ColumnTriageEntry,
    DraftField,
    DraftHubSpec,
    DraftLinkSpec,
    DraftSatelliteSpec,
    DraftShardIR,
    DraftSourceBinding,
    DraftVaultIR,
    LinkParticipantSpec,
)
from opendv.models.vault_ir_certified import (
    CertifiedVaultIR,
    IRField,
    MartViewSpec,
    RefTableSpec,
    SourceBindingSpec,
)
from opendv.service.workflows._visibility_scorecard import _V1_V5_RULE_CATALOG
from opendv.verifier import VerifierContext, promote_draft_to_certified, run_v1_to_v6_gates
from opendv.verifier._l1_shard_triage import merge_draft_shards
from opendv.verifier.v1_structure import verify_v1_structure

REPO_ROOT = Path(__file__).resolve().parents[2]
GOLDEN_BUNDLE_PATH = REPO_ROOT / "tests" / "golden_v2" / "am_core_bundle.core.opendv.zip"
V1B_RULE_IDS: frozenset[str] = frozenset(f"DV-STR-{i:03d}" for i in range(18, 24))


def _col(
    name: str,
    sql_type: str = "VARCHAR",
    *,
    is_pk: bool = False,
    nullable: bool = False,
    distinct: int = 100,
    pii_tags: list[str] | None = None,
) -> ColumnProfile:
    return ColumnProfile(
        col_name=name,
        sql_type=sql_type,
        nullable=nullable,
        is_pk=is_pk,
        pk_ord=1 if is_pk else None,
        null_ratio=0.0,
        distinct_count_est=distinct,
        surrogate_score=0.0,
        pii_tags=list(pii_tags or []),
    )


def _attr(
    name: str,
    *,
    is_bk: bool = False,
    is_pii: bool = False,
    pii_category: str | None = None,
    enum_uri: str | None = None,
    logical_type: Any = "UTF8_STRING",
    sql_type_hint: str = "VARCHAR",
    temporal_role: Any = None,
) -> ConceptAttribute:
    kwargs: dict[str, Any] = {
        "name": name,
        "logical_type": logical_type,
        "sql_type_hint": sql_type_hint,
        "nullable": not is_bk,
        "is_business_key": is_bk,
        "is_pii": is_pii,
        "pii_category": pii_category,
        "enum_uri": enum_uri,
    }
    if temporal_role is not None:
        kwargs["temporal_role"] = temporal_role
    return ConceptAttribute(**kwargs)


def _decision(
    decision_id: str,
    *,
    status: str = "ACTIVE",
    title: str,
    custom_direction: str,
    rationale: str = "Steward approved modeling direction for Wave 1.",
    risk_category: str = "ontology_alignment",
    scope_entities: list[str] | None = None,
    scope_tables: list[str] | None = None,
    scope_concepts: list[str] | None = None,
) -> ProjectModelingDecision:
    return ProjectModelingDecision(
        decision_id=decision_id,
        status=status,  # type: ignore[arg-type]
        origin="manual_steward",
        risk_category=risk_category,
        dedup_key=f"{risk_category}:{decision_id}",
        title=title,
        custom_direction=custom_direction,
        rationale=rationale,
        scope_entities=list(scope_entities or []),
        scope_tables=list(scope_tables or []),
        scope_concepts=list(scope_concepts or []),
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
    )


def _build_bijective_alignment_fixture() -> tuple[
    GraphAOntology,
    list[SourceProfile],
    CertifiedVaultIR,
]:
    """Build a clean, 100% bijectively aligned (Graph A, Graph B, Graph C) baseline fixture."""
    party_tid = "crm:parties"
    cust_tid = "crm:customers"
    ord_tid = "erp:orders"
    emp_tid = "hr:employees"

    profiles = [
        SourceProfile(
            source_id="crm",
            schema_fingerprint="fp-crm",
            table_count=2,
            tables=[
                TableProfile(
                    table_id=party_tid,
                    table_name="parties",
                    row_count_est=200,
                    columns=[
                        _col("party_lei", is_pk=True),
                        _col("legal_name"),
                    ],
                ),
                TableProfile(
                    table_id=cust_tid,
                    table_name="customers",
                    row_count_est=200,
                    columns=[
                        _col("customer_code", is_pk=True),
                        _col("party_lei"),
                        _col("segment_code", distinct=4),
                        _col("col_17"),
                        _col("effective_at", sql_type="TIMESTAMP"),
                        _col("legacy_scratch_note", nullable=True),
                    ],
                ),
            ],
        ),
        SourceProfile(
            source_id="erp",
            schema_fingerprint="fp-erp",
            table_count=1,
            tables=[
                TableProfile(
                    table_id=ord_tid,
                    table_name="orders",
                    row_count_est=500,
                    columns=[
                        _col("order_number", is_pk=True),
                        _col("customer_code"),
                        _col("allocation_pct", sql_type="INT"),
                    ],
                )
            ],
        ),
        SourceProfile(
            source_id="hr",
            schema_fingerprint="fp-hr",
            table_count=1,
            tables=[
                TableProfile(
                    table_id=emp_tid,
                    table_name="employees",
                    row_count_est=120,
                    columns=[
                        _col("employee_code", is_pk=True),
                        _col("manager_code", nullable=True),
                        _col("department_name"),
                    ],
                )
            ],
        ),
    ]

    ontology = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="enterprise",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:enterprise:Party",
                concept_name="Party",
                description="Global legal entity party.",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                bkcc_default="GLOBAL",
                governance_tags=["PII_ISOLATION"],
                attributes=[
                    _attr("party_lei", is_bk=True),
                    _attr("legal_name"),
                ],
                table_bindings=[
                    ConceptTableBinding(
                        source_id="crm",
                        table_id=party_tid,
                        col_name="party_lei",
                        attribute_name="party_lei",
                    ),
                    ConceptTableBinding(
                        source_id="crm",
                        table_id=party_tid,
                        col_name="legal_name",
                        attribute_name="legal_name",
                    ),
                ],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:enterprise:Customer",
                concept_name="Customer",
                description="Commercial customer specializing Party.",
                parent_concept_uri="urn:enterprise:Party",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                bkcc_default="CRM_SOR",
                governance_tags=["PII_ISOLATION"],
                attributes=[
                    _attr("customer_code", is_bk=True),
                    _attr("segment_code", enum_uri="urn:enterprise:enum:SegmentCode"),
                    _attr("col_17", is_pii=True, pii_category="TAX_IDENTIFIER"),
                    _attr(
                        "effective_at",
                        logical_type="TIMESTAMP_UTC_US",
                        sql_type_hint="TIMESTAMP",
                        temporal_role="bitemporal_effective",
                    ),
                ],
                table_bindings=[
                    ConceptTableBinding(
                        source_id="crm",
                        table_id=cust_tid,
                        col_name="customer_code",
                        attribute_name="customer_code",
                    ),
                    ConceptTableBinding(
                        source_id="crm",
                        table_id=cust_tid,
                        col_name="segment_code",
                        attribute_name="segment_code",
                    ),
                    ConceptTableBinding(
                        source_id="crm",
                        table_id=cust_tid,
                        col_name="col_17",
                        attribute_name="col_17",
                    ),
                    ConceptTableBinding(
                        source_id="crm",
                        table_id=cust_tid,
                        col_name="effective_at",
                        attribute_name="effective_at",
                    ),
                ],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:enterprise:Order",
                concept_name="Order",
                description="Commercial sales order.",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                bkcc_default="ERP_SOR",
                attributes=[_attr("order_number", is_bk=True)],
                table_bindings=[
                    ConceptTableBinding(
                        source_id="erp",
                        table_id=ord_tid,
                        col_name="order_number",
                        attribute_name="order_number",
                    )
                ],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:enterprise:Employee",
                concept_name="Employee",
                description="Internal employee.",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                bkcc_default="HR_SOR",
                attributes=[
                    _attr("employee_code", is_bk=True),
                    _attr("department_name"),
                ],
                table_bindings=[
                    ConceptTableBinding(
                        source_id="hr",
                        table_id=emp_tid,
                        col_name="employee_code",
                        attribute_name="employee_code",
                    )
                ],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:enterprise:UnboundFutureConcept",
                concept_name="UnboundFutureConcept",
                description="Concept without active table bindings in Wave 1.",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                table_bindings=[],
            ),
        ],
        relationships=[
            OntologyRelationship(
                relationship_uri="urn:enterprise:rel:customer_party",
                relationship_name="customer_specializes_party",
                source_concept_uri="urn:enterprise:Customer",
                target_concept_uri="urn:enterprise:Party",
                cardinality="MANY_TO_ONE",
                target_link="lnk_customer_party",
                grain_semantics="Customer to legal Party specialization link.",
                description="Connects Customer Hub to parent Party Hub.",
                source_table_id=cust_tid,
                source_anchor_col_names=["customer_code"],
                source_col_names=["party_lei"],
                target_col_names=["party_lei"],
            ),
            OntologyRelationship(
                relationship_uri="urn:enterprise:rel:order_customer",
                relationship_name="placed_by_customer",
                source_concept_uri="urn:enterprise:Order",
                target_concept_uri="urn:enterprise:Customer",
                cardinality="MANY_TO_ONE",
                target_link="lnk_order_customer",
                grain_semantics="One order placed by customer with allocation payload.",
                description="Order to Customer relationship carrying link_attributes.",
                source_table_id=ord_tid,
                source_anchor_col_names=["order_number"],
                source_col_names=["customer_code"],
                target_col_names=["customer_code"],
                link_attributes=[
                    _attr("allocation_pct", logical_type="INT32", sql_type_hint="INT")
                ],
            ),
            OntologyRelationship(
                relationship_uri="urn:enterprise:rel:employee_reports_to",
                relationship_name="reports_to",
                source_concept_uri="urn:enterprise:Employee",
                target_concept_uri="urn:enterprise:Employee",
                cardinality="MANY_TO_ONE",
                target_link="lnk_employee_hierarchy",
                grain_semantics="Employee reporting line to supervising manager.",
                description="Self-referential reporting hierarchy.",
                source_table_id=emp_tid,
                source_anchor_col_names=["employee_code"],
                source_col_names=["manager_code"],
                target_col_names=["employee_code"],
            ),
        ],
        enumerations=[
            OntologyEnumeration(
                enum_uri="urn:enterprise:enum:SegmentCode",
                enumeration_name="SegmentCode",
                target_reference_table="ref_segment_code",
                codes={"INST": "Institutional", "CORP": "Corporate"},
                description="Customer segment reference codes.",
                source_table_bindings=[
                    ConceptTableBinding(
                        source_id="crm",
                        table_id=cust_tid,
                        col_name="segment_code",
                    )
                ],
            ),
            OntologyEnumeration(
                enum_uri="urn:enterprise:enum:UnboundCatalogCode",
                enumeration_name="UnboundCatalogCode",
                target_reference_table="ref_unbound_catalog_code",
                codes={"A": "Alpha"},
                description="Unbound enumeration not referenced in Wave 1.",
                source_table_bindings=[],
            ),
        ],
        column_exclusions=[
            ColumnExclusionSpec(
                source_id="crm",
                table_id=cust_tid,
                col_name="legacy_scratch_note",
                category="user_excluded",
                rationale="Steward confirmed scratch column excluded from Vault modeling.",
                confirmed_by="human",
            )
        ],
    )

    draft = DraftVaultIR(
        project_id="proj-v1b",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[
            DraftHubSpec(
                hub_name="hub_party",
                concept_uri="urn:enterprise:Party",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        source_id="crm",
                        table_id=party_tid,
                        col_name="party_lei",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="crm",
                        table_id=party_tid,
                        col_mappings={"party_lei": "party_lei"},
                    )
                ],
            ),
            DraftHubSpec(
                hub_name="hub_customer",
                concept_uri="urn:enterprise:Customer",
                key_tier="TIER_2_ENTERPRISE_SOR",
                business_keys=[
                    BusinessKeyPart(
                        source_id="crm",
                        table_id=cust_tid,
                        col_name="customer_code",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="CRM_SOR",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="crm",
                        table_id=cust_tid,
                        col_mappings={"customer_code": "customer_code"},
                    )
                ],
            ),
            DraftHubSpec(
                hub_name="hub_order",
                concept_uri="urn:enterprise:Order",
                key_tier="TIER_2_ENTERPRISE_SOR",
                business_keys=[
                    BusinessKeyPart(
                        source_id="erp",
                        table_id=ord_tid,
                        col_name="order_number",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="ERP_SOR",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="erp",
                        table_id=ord_tid,
                        col_mappings={"order_number": "order_number"},
                    )
                ],
            ),
            DraftHubSpec(
                hub_name="hub_employee",
                concept_uri="urn:enterprise:Employee",
                key_tier="TIER_2_ENTERPRISE_SOR",
                business_keys=[
                    BusinessKeyPart(
                        source_id="hr",
                        table_id=emp_tid,
                        col_name="employee_code",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="HR_SOR",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="hr",
                        table_id=emp_tid,
                        col_mappings={"employee_code": "employee_code"},
                    )
                ],
            ),
        ],
        links=[
            DraftLinkSpec(
                link_name="lnk_customer_party",
                relationship_uri="urn:enterprise:rel:customer_party",
                link_kind="STANDARD",
                participants=[
                    LinkParticipantSpec(
                        hub_name="hub_customer",
                        role_name="customer",
                        fk_col_name="hk_customer",
                        source_col_names=["customer_code"],
                    ),
                    LinkParticipantSpec(
                        hub_name="hub_party",
                        role_name="party",
                        fk_col_name="hk_party",
                        source_col_names=["party_lei"],
                    ),
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="crm",
                        table_id=cust_tid,
                        col_mappings={
                            "customer_code": "customer_code",
                            "party_lei": "party_lei",
                        },
                    )
                ],
            ),
            DraftLinkSpec(
                link_name="lnk_order_customer",
                relationship_uri="urn:enterprise:rel:order_customer",
                link_kind="STANDARD",
                participants=[
                    LinkParticipantSpec(
                        hub_name="hub_order",
                        role_name="order",
                        fk_col_name="hk_order",
                        source_col_names=["order_number"],
                    ),
                    LinkParticipantSpec(
                        hub_name="hub_customer",
                        role_name="customer",
                        fk_col_name="hk_customer",
                        source_col_names=["customer_code"],
                    ),
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="erp",
                        table_id=ord_tid,
                        col_mappings={
                            "order_number": "order_number",
                            "customer_code": "customer_code",
                        },
                    )
                ],
            ),
            DraftLinkSpec(
                link_name="lnk_employee_hierarchy",
                relationship_uri="urn:enterprise:rel:employee_reports_to",
                link_kind="HIERARCHICAL",
                participants=[
                    LinkParticipantSpec(
                        hub_name="hub_employee",
                        role_name="subordinate",
                        fk_col_name="hk_employee_subordinate",
                        source_col_names=["employee_code"],
                    ),
                    LinkParticipantSpec(
                        hub_name="hub_employee",
                        role_name="manager",
                        fk_col_name="hk_employee_manager",
                        source_col_names=["manager_code"],
                        is_nullable=True,
                    ),
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="hr",
                        table_id=emp_tid,
                        col_mappings={
                            "employee_code": "employee_code",
                            "manager_code": "manager_code",
                        },
                    )
                ],
            ),
        ],
        satellites=[
            DraftSatelliteSpec(
                sat_name="sat_party_crm",
                sat_kind="STANDARD",
                parent_name="hub_party",
                source_bindings=[
                    DraftSourceBinding(
                        source_id="crm",
                        table_id=party_tid,
                        col_mappings={"legal_name": "legal_name"},
                    )
                ],
                attributes=[
                    DraftField(
                        name="legal_name",
                        logical_type="UTF8_STRING",
                        nullable=False,
                        is_pii=False,
                    )
                ],
            ),
            DraftSatelliteSpec(
                sat_name="sat_customer_crm",
                sat_kind="STANDARD",
                parent_name="hub_customer",
                is_bitemporal=True,
                applied_dts_col="effective_at",
                source_bindings=[
                    DraftSourceBinding(
                        source_id="crm",
                        table_id=cust_tid,
                        col_mappings={
                            "segment_code": "segment_code",
                            "effective_at": "effective_at",
                        },
                    )
                ],
                attributes=[
                    DraftField(
                        name="segment_code",
                        logical_type="UTF8_STRING",
                        nullable=False,
                        is_pii=False,
                    )
                ],
            ),
            DraftSatelliteSpec(
                sat_name="sat_customer_crm_pii",
                sat_kind="PII",
                parent_name="hub_customer",
                source_bindings=[
                    DraftSourceBinding(
                        source_id="crm",
                        table_id=cust_tid,
                        col_mappings={"col_17": "col_17"},
                    )
                ],
                attributes=[
                    DraftField(
                        name="col_17",
                        logical_type="UTF8_STRING",
                        nullable=False,
                        is_pii=True,
                        classification_tag="TAX_IDENTIFIER",
                    )
                ],
            ),
            DraftSatelliteSpec(
                sat_name="sat_order_customer_erp",
                sat_kind="STANDARD",
                parent_name="lnk_order_customer",
                source_bindings=[
                    DraftSourceBinding(
                        source_id="erp",
                        table_id=ord_tid,
                        col_mappings={"allocation_pct": "allocation_pct"},
                    )
                ],
                attributes=[
                    DraftField(
                        name="allocation_pct",
                        logical_type="INT32",
                        nullable=False,
                        is_pii=False,
                    )
                ],
            ),
            DraftSatelliteSpec(
                sat_name="sat_employee_hr",
                sat_kind="STANDARD",
                parent_name="hub_employee",
                source_bindings=[
                    DraftSourceBinding(
                        source_id="hr",
                        table_id=emp_tid,
                        col_mappings={"department_name": "department_name"},
                    )
                ],
                attributes=[
                    DraftField(
                        name="department_name",
                        logical_type="UTF8_STRING",
                        nullable=False,
                        is_pii=False,
                    )
                ],
            ),
        ],
        column_triage=[
            ColumnTriageEntry(
                table_id=party_tid,
                col_name="party_lei",
                disposition="MODELED",
                target_ref="hub_party",
            ),
            ColumnTriageEntry(
                table_id=party_tid,
                col_name="legal_name",
                disposition="MODELED",
                target_ref="sat_party_crm",
            ),
            ColumnTriageEntry(
                table_id=cust_tid,
                col_name="customer_code",
                disposition="MODELED",
                target_ref="hub_customer",
            ),
            ColumnTriageEntry(
                table_id=cust_tid,
                col_name="party_lei",
                disposition="MODELED",
                target_ref="lnk_customer_party",
            ),
            ColumnTriageEntry(
                table_id=cust_tid,
                col_name="segment_code",
                disposition="MODELED",
                target_ref="sat_customer_crm",
            ),
            ColumnTriageEntry(
                table_id=cust_tid,
                col_name="col_17",
                disposition="MODELED",
                target_ref="sat_customer_crm_pii",
            ),
            ColumnTriageEntry(
                table_id=cust_tid,
                col_name="effective_at",
                disposition="MODELED",
                target_ref="sat_customer_crm",
            ),
            ColumnTriageEntry(
                table_id=cust_tid,
                col_name="legacy_scratch_note",
                disposition="OMITTED_INTENTIONALLY",
                rationale="Steward confirmed scratch column excluded from Vault modeling.",
            ),
            ColumnTriageEntry(
                table_id=ord_tid,
                col_name="order_number",
                disposition="MODELED",
                target_ref="hub_order",
            ),
            ColumnTriageEntry(
                table_id=ord_tid,
                col_name="customer_code",
                disposition="MODELED",
                target_ref="lnk_order_customer",
            ),
            ColumnTriageEntry(
                table_id=ord_tid,
                col_name="allocation_pct",
                disposition="MODELED",
                target_ref="sat_order_customer_erp",
            ),
            ColumnTriageEntry(
                table_id=emp_tid,
                col_name="employee_code",
                disposition="MODELED",
                target_ref="hub_employee",
            ),
            ColumnTriageEntry(
                table_id=emp_tid,
                col_name="manager_code",
                disposition="MODELED",
                target_ref="lnk_employee_hierarchy",
            ),
            ColumnTriageEntry(
                table_id=emp_tid,
                col_name="department_name",
                disposition="MODELED",
                target_ref="sat_employee_hr",
            ),
        ],
    )

    certified = promote_draft_to_certified(
        draft,
        profiles=profiles,
        ref_tables=[
            RefTableSpec(
                ref_name="ref_segment_code",
                enum_uri="urn:enterprise:enum:SegmentCode",
                code_col="code",
                label_col="label",
                codes={"INST": "Institutional", "CORP": "Corporate"},
            )
        ],
    )
    return ontology, profiles, certified


def test_v1b_dto_defaults_backward_compat_and_golden_bundle_jcs_invariance() -> None:
    """DTO defaults preserve StrictModel backward compatibility, token guard, and golden JCS."""
    import opendv.models as public_models
    from opendv.models import ontology as ont_mod

    assert hasattr(ont_mod, "TemporalRole")
    assert set(get_args(ont_mod.TemporalRole)) >= {
        "bitemporal_effective",
        "valid_at",
        "valid_from",
        "valid_to",
        "event_timestamp",
        "technical_audit",
    }
    assert "TemporalRole" not in public_models.__all__

    ca = ConceptAttribute(
        name="opened_at",
        logical_type="TIMESTAMP_UTC_US",
        sql_type_hint="TIMESTAMP",
        nullable=True,
        is_business_key=False,
        is_pii=False,
    )
    assert ca.temporal_role is None

    cbc = CanonicalBusinessConcept(
        concept_uri="urn:test:Acct",
        concept_name="Acct",
        description="Account",
        key_authority_tier="TIER_2_ENTERPRISE_SOR",
    )
    assert cbc.is_planned_deferral is False

    rel = OntologyRelationship(
        relationship_uri="urn:test:rel:acct_cust",
        relationship_name="owned_by",
        source_concept_uri="urn:test:Acct",
        target_concept_uri="urn:test:Cust",
        cardinality="MANY_TO_ONE",
        target_link="lnk_acct_cust",
        grain_semantics="Account to Customer",
        description="Ownership",
    )
    assert rel.is_planned_deferral is False

    dh = DraftHubSpec(hub_name="hub_acct", key_tier="TIER_2_ENTERPRISE_SOR")
    dl = DraftLinkSpec(
        link_name="lnk_acct_cust",
        link_kind="STANDARD",
        participants=[
            LinkParticipantSpec(
                hub_name="hub_acct",
                role_name="acct",
                fk_col_name="hk_acct",
                source_col_names=["acct_id"],
            ),
            LinkParticipantSpec(
                hub_name="hub_cust",
                role_name="cust",
                fk_col_name="hk_cust",
                source_col_names=["cust_id"],
            ),
        ],
    )
    assert dh.concept_uri is None
    assert dl.relationship_uri is None

    ctx_default = VerifierContext()
    assert ctx_default.active_modeling_decisions == ()
    ctx_none_prefs = VerifierContext(modeling_preferences=None)
    assert ctx_none_prefs.active_modeling_decisions == ()

    # Shard merge + L1 promote preserve concept_uri and relationship_uri
    shard_a = DraftShardIR(
        cluster_id="c0",
        hubs=[dh.model_copy(update={"concept_uri": "urn:test:Acct", "is_planned_concept": True})],
        links=[dl.model_copy(update={"relationship_uri": "urn:test:rel:acct_cust"})],
    )
    shard_b = DraftShardIR(
        cluster_id="c1",
        hubs=[dh.model_copy(update={"is_planned_concept": True})],
        links=[dl],
    )
    merged = merge_draft_shards(
        [shard_a, shard_b],
        project_id="proj-merge",
        ontology_version="1.0.0",
        wave_number=1,
    )
    assert merged.hubs[0].concept_uri == "urn:test:Acct"
    assert merged.links[0].relationship_uri == "urn:test:rel:acct_cust"

    cert_merged = promote_draft_to_certified(merged)
    assert cert_merged.hubs[0].concept_uri == "urn:test:Acct"
    assert cert_merged.links[0].relationship_uri == "urn:test:rel:acct_cust"

    # Golden bundle JCS digest & zero V1b false-positive check
    from tests.helpers.archive_builder import hydrate_bundle_artifact_payloads

    assert GOLDEN_BUNDLE_PATH.is_file()
    active_ont: GraphAOntology | None = None
    active_ir: CertifiedVaultIR | None = None
    with zipfile.ZipFile(GOLDEN_BUNDLE_PATH) as zf:
        for entry_name, model_cls in (
            ("artifacts/ontology.json", GraphAOntology),
            ("artifacts/vault_ir.json", CertifiedVaultIR),
        ):
            envelopes = hydrate_bundle_artifact_payloads(zf, entry_name)
            for env in envelopes:
                raw_payload = env["payload"]
                assert sha256_jcs(raw_payload) == env["content_sha256"]
                parsed = model_cls.model_validate(raw_payload)
                if env.get("is_active"):
                    if isinstance(parsed, GraphAOntology):
                        active_ont = parsed
                    elif isinstance(parsed, CertifiedVaultIR):
                        active_ir = parsed
        profs = [
            SourceProfile.model_validate(e["payload"])
            for e in hydrate_bundle_artifact_payloads(zf, "artifacts/source_profiles.json")
            if e.get("is_active")
        ]

    assert active_ont is not None and active_ir is not None
    golden_v1 = verify_v1_structure(active_ir, profiles=profs, ontology=active_ont)
    assert not [d for d in golden_v1 if d.rule_id in V1B_RULE_IDS]


def test_v1b_positive_bijective_alignment_passes_all_v1b_rules() -> None:
    """Clean bijectively aligned Graph A -> Graph C passes verify_v1_structure and V1..V6b."""
    ontology, profiles, certified = _build_bijective_alignment_fixture()
    assert certified.hubs[0].concept_uri == "urn:enterprise:Party"
    assert certified.links[0].relationship_uri == "urn:enterprise:rel:customer_party"

    v1_diags = verify_v1_structure(certified, profiles=profiles, ontology=ontology)
    assert v1_diags == []

    report = run_v1_to_v6_gates(
        certified,
        VerifierContext(profiles=profiles, ontology=ontology, policy="balanced"),
        include_v6b=True,
    )
    assert report.v1_v6_fail_count == 0
    assert report.passed is True


def test_dv_str_018_missing_concept_hub_exemptions_and_parent_hierarchy() -> None:
    """DV-STR-018 checks table-bound Concept Hubs, explicit concept_uri, deferrals, and parents."""
    ontology, profiles, certified = _build_bijective_alignment_fixture()

    # 1. Missing Hub for table-bound Order concept -> DV-STR-018 ERROR (waivable=True)
    ir_no_order = certified.model_copy(
        update={
            "hubs": [h for h in certified.hubs if h.hub_name != "hub_order"],
            "links": [k for k in certified.links if k.link_name != "lnk_order_customer"],
            "satellites": [
                s for s in certified.satellites if s.sat_name != "sat_order_customer_erp"
            ],
        }
    )
    d_missing = [
        d
        for d in verify_v1_structure(ir_no_order, profiles=profiles, ontology=ontology)
        if d.rule_id == "DV-STR-018"
    ]
    assert len(d_missing) == 1
    assert d_missing[0].gate == "V1"
    assert d_missing[0].severity == "ERROR"
    assert d_missing[0].waivable is True
    assert d_missing[0].concept_uri == "urn:enterprise:Order"

    # 2. Marking Order is_planned_deferral=True exempts missing Hub
    ont_deferred = ontology.model_copy(
        update={
            "concepts": [
                c.model_copy(update={"is_planned_deferral": True})
                if c.concept_uri == "urn:enterprise:Order"
                else c
                for c in ontology.concepts
            ]
        }
    )
    assert not [
        d
        for d in verify_v1_structure(ir_no_order, profiles=profiles, ontology=ont_deferred)
        if d.rule_id == "DV-STR-018"
    ]

    # 3. Differently named Hub with explicit concept_uri satisfies DV-STR-018
    renamed_order_hub = next(h for h in certified.hubs if h.hub_name == "hub_order").model_copy(
        update={"hub_name": "hub_sales_agreement", "concept_uri": "urn:enterprise:Order"}
    )
    renamed_lnk = next(
        k for k in certified.links if k.link_name == "lnk_order_customer"
    ).model_copy(
        update={
            "participants": [
                p.model_copy(update={"hub_name": "hub_sales_agreement"})
                if p.hub_name == "hub_order"
                else p
                for p in next(
                    k for k in certified.links if k.link_name == "lnk_order_customer"
                ).participants
            ]
        }
    )
    ir_explicit_uri = certified.model_copy(
        update={
            "hubs": [
                renamed_order_hub if h.hub_name == "hub_order" else h for h in certified.hubs
            ],
            "links": [
                renamed_lnk if k.link_name == "lnk_order_customer" else k
                for k in certified.links
            ],
        }
    )
    assert not [
        d
        for d in verify_v1_structure(ir_explicit_uri, profiles=profiles, ontology=ontology)
        if d.rule_id == "DV-STR-018"
    ]

    # 4. Disconnected parent_concept_uri hierarchy (Customer -> Party without lnk_customer_party)
    ont_no_party_rel = ontology.model_copy(
        update={
            "relationships": [
                r
                for r in ontology.relationships
                if r.relationship_uri != "urn:enterprise:rel:customer_party"
            ]
        }
    )
    ir_disconnected_parent = certified.model_copy(
        update={
            "links": [k for k in certified.links if k.link_name != "lnk_customer_party"]
        }
    )
    d_hier = [
        d
        for d in verify_v1_structure(
            ir_disconnected_parent, profiles=profiles, ontology=ont_no_party_rel
        )
        if d.rule_id == "DV-STR-018"
    ]
    assert len(d_hier) == 1
    assert d_hier[0].concept_uri == "urn:enterprise:Customer"


def test_dv_str_018_waiver_and_scoped_active_decision_exemptions() -> None:
    """DV-STR-018 honors human/V7 waivers and scoped ACTIVE decisions, rejecting revoked/unscoped."""
    ontology, profiles, certified = _build_bijective_alignment_fixture()
    ir_no_emp = certified.model_copy(
        update={
            "hubs": [h for h in certified.hubs if h.hub_name != "hub_employee"],
            "links": [k for k in certified.links if k.link_name != "lnk_employee_hierarchy"],
            "satellites": [s for s in certified.satellites if s.sat_name != "sat_employee_hr"],
            "column_triage": [
                e for e in certified.column_triage if e.table_id != "hr:employees"
            ],
        }
    )
    non_hr_profiles = [p for p in profiles if p.source_id != "hr"]
    # Bind Employee to crm:customers so it remains active in non_hr_profiles
    ont_emp_bound = ontology.model_copy(
        update={
            "concepts": [
                c.model_copy(
                    update={
                        "table_bindings": [
                            ConceptTableBinding(
                                source_id="crm",
                                table_id="crm:customers",
                                col_name="customer_code",
                            )
                        ]
                    }
                )
                if c.concept_uri == "urn:enterprise:Employee"
                else c
                for c in ontology.concepts
            ]
        }
    )
    # Remove self-ref employee relationship so only DV-STR-018 is under test, or test distinct concept
    ont_extra = ontology.model_copy(
        update={
            "concepts": [
                *ontology.concepts,
                CanonicalBusinessConcept(
                    concept_uri="urn:enterprise:Advisor",
                    concept_name="Advisor",
                    description="Account advisor concept.",
                    key_authority_tier="TIER_2_ENTERPRISE_SOR",
                    table_bindings=[
                        ConceptTableBinding(
                            source_id="crm",
                            table_id="crm:customers",
                            col_name="segment_code",
                        )
                    ],
                ),
            ]
        }
    )
    _ = ir_no_emp, non_hr_profiles, ont_emp_bound

    base_diags = [
        d
        for d in verify_v1_structure(certified, profiles=profiles, ontology=ont_extra)
        if d.rule_id == "DV-STR-018"
    ]
    assert len(base_diags) == 1
    diag0 = base_diags[0]

    # Unreviewed agent justification MUST NOT waive DV-STR-018
    unreviewed_agent_just = AntiPatternJustification(
        waiver_id=diag0.suggested_waiver_id or "WAIV-unrev",
        rule_id="DV-STR-018",
        entity_name=diag0.entity_name,
        rationale="Agent attempted unilateral waiver without V7 review.",
        actor="agent",
        reviewed_by_v7=False,
    )
    rep_unrev = run_v1_to_v6_gates(
        certified.model_copy(update={"justifications": [unreviewed_agent_just]}),
        VerifierContext(profiles=profiles, ontology=ont_extra),
    )
    assert any(d.rule_id == "DV-STR-018" for d in rep_unrev.v1_v6_diagnostics)
    assert rep_unrev.passed is False

    # Human justification waives DV-STR-018
    human_just = unreviewed_agent_just.model_copy(update={"actor": "human"})
    rep_waived = run_v1_to_v6_gates(
        certified,
        VerifierContext(
            profiles=profiles,
            ontology=ont_extra,
            persisted_waivers=[human_just],
        ),
    )
    assert not any(d.rule_id == "DV-STR-018" for d in rep_waived.v1_v6_diagnostics)
    assert rep_waived.passed is True

    # OntologyWaiverSpec also waives DV-STR-018
    ont_waiver = OntologyWaiverSpec(
        waiver_id=diag0.suggested_waiver_id or "ONTW-adv",
        rule_id="DV-STR-018",
        concept_uri="urn:enterprise:Advisor",
        rationale="Steward waived Advisor Hub realization in Wave 1.",
    )
    rep_ont_w = run_v1_to_v6_gates(
        certified,
        VerifierContext(
            profiles=profiles,
            ontology=ont_extra,
            ontology_waivers=[ont_waiver],
        ),
    )
    assert not any(d.rule_id == "DV-STR-018" for d in rep_ont_w.v1_v6_diagnostics)
    assert rep_ont_w.passed is True

    # Global (unscoped), REVOKED, and unrelated scoped decisions MUST NOT exempt DV-STR-018
    non_exempt_decisions = (
        _decision(
            "dec-global",
            title="Defer unmodeled concepts",
            custom_direction="Defer optional concepts to Wave 2.",
        ),
        _decision(
            "dec-revoked",
            status="REVOKED",
            title="Defer Advisor concept",
            custom_direction="Defer Advisor Hub to Wave 2.",
            scope_concepts=["Advisor"],
        ),
        _decision(
            "dec-unrelated",
            title="Advisor formatting casing",
            custom_direction="Preserve mixed-case text strings.",
            risk_category="formatting",
            scope_concepts=["Advisor"],
        ),
    )
    rep_non_exempt = run_v1_to_v6_gates(
        certified,
        VerifierContext(
            profiles=profiles,
            ontology=ont_extra,
            active_modeling_decisions=non_exempt_decisions,
        ),
    )
    assert any(d.rule_id == "DV-STR-018" for d in rep_non_exempt.v1_v6_diagnostics)

    # Scoped ACTIVE decision deferring Advisor exempts DV-STR-018
    active_defer_dec = _decision(
        "dec-advisor-defer",
        title="Defer Advisor concept to Wave 2",
        custom_direction="Omit Advisor Hub in Wave 1 and keep code in Customer satellite.",
        scope_concepts=["Advisor"],
    )
    rep_dec = run_v1_to_v6_gates(
        certified,
        VerifierContext(
            profiles=profiles,
            ontology=ont_extra,
            active_modeling_decisions=(active_defer_dec,),
        ),
    )
    assert not any(d.rule_id == "DV-STR-018" for d in rep_dec.v1_v6_diagnostics)
    assert rep_dec.passed is True


def test_dv_str_019_forward_relationship_roles_self_ref_and_link_attributes() -> None:
    """DV-STR-019 checks Link realization, self-ref roles >=2, link_attributes, and exemptions."""
    ontology, profiles, certified = _build_bijective_alignment_fixture()

    # 1. Missing Link for Order -> Customer fires DV-STR-019
    ir_no_ord_lnk = certified.model_copy(
        update={
            "links": [k for k in certified.links if k.link_name != "lnk_order_customer"],
            "satellites": [
                s for s in certified.satellites if s.sat_name != "sat_order_customer_erp"
            ],
        }
    )
    d_no_lnk = [
        d
        for d in verify_v1_structure(ir_no_ord_lnk, profiles=profiles, ontology=ontology)
        if d.rule_id == "DV-STR-019"
    ]
    assert len(d_no_lnk) == 1
    assert d_no_lnk[0].severity == "ERROR"
    assert d_no_lnk[0].waivable is True
    assert d_no_lnk[0].concept_uri == "urn:enterprise:rel:order_customer"

    # 1b. is_planned_deferral=True on relationship suppresses DV-STR-019
    ont_rel_def = ontology.model_copy(
        update={
            "relationships": [
                r.model_copy(update={"is_planned_deferral": True})
                if r.relationship_uri == "urn:enterprise:rel:order_customer"
                else r
                for r in ontology.relationships
            ]
        }
    )
    assert not [
        d
        for d in verify_v1_structure(ir_no_ord_lnk, profiles=profiles, ontology=ont_rel_def)
        if d.rule_id == "DV-STR-019"
    ]

    # 1c. Scoped ACTIVE decision suppresses DV-STR-019
    dec_rel = _decision(
        "dec-skip-ord-lnk",
        title="Defer Order-Customer link",
        custom_direction="Omit lnk_order_customer relationship in Wave 1.",
        scope_entities=["lnk_order_customer"],
    )
    assert not [
        d
        for d in verify_v1_structure(
            ir_no_ord_lnk,
            profiles=profiles,
            ontology=ontology,
            active_modeling_decisions=(dec_rel,),
        )
        if d.rule_id == "DV-STR-019"
    ]

    # 2. Self-referential Employee -> Employee with < 2 hub_employee participants fires DV-STR-019
    bad_self_lnk = next(
        k for k in certified.links if k.link_name == "lnk_employee_hierarchy"
    ).model_copy(
        update={
            "link_kind": "STANDARD",
            "participants": [
                LinkParticipantSpec(
                    hub_name="hub_employee",
                    role_name="subordinate",
                    fk_col_name="hk_employee",
                    source_col_names=["employee_code"],
                ),
                LinkParticipantSpec(
                    hub_name="hub_party",
                    role_name="wrong_target",
                    fk_col_name="hk_party",
                    source_col_names=["manager_code"],
                ),
            ],
        }
    )
    ir_bad_self = certified.model_copy(
        update={
            "links": [
                bad_self_lnk if k.link_name == "lnk_employee_hierarchy" else k
                for k in certified.links
            ]
        }
    )
    d_self = [
        d
        for d in verify_v1_structure(ir_bad_self, profiles=profiles, ontology=ontology)
        if d.rule_id == "DV-STR-019"
    ]
    assert len(d_self) == 1
    assert d_self[0].concept_uri == "urn:enterprise:rel:employee_reports_to"

    # 3. Missing link_attributes ('allocation_pct') when Link-Sat is dropped fires DV-STR-019
    ir_no_lsat = certified.model_copy(
        update={
            "satellites": [
                s for s in certified.satellites if s.sat_name != "sat_order_customer_erp"
            ]
        }
    )
    d_no_payload = [
        d
        for d in verify_v1_structure(ir_no_lsat, profiles=profiles, ontology=ontology)
        if d.rule_id == "DV-STR-019"
    ]
    assert len(d_no_payload) == 1
    assert "allocation_pct" in d_no_payload[0].message

    # 3b. Realizing link_attributes directly on a TRANSACTIONAL Link satisfies DV-STR-019
    tx_lnk = next(
        k for k in certified.links if k.link_name == "lnk_order_customer"
    ).model_copy(
        update={
            "link_kind": "TRANSACTIONAL",
            "attributes": [
                DraftField(
                    name="allocation_pct",
                    logical_type="INT32",
                    nullable=False,
                    is_pii=False,
                )
            ],
        }
    )
    ir_tx_payload = ir_no_lsat.model_copy(
        update={
            "links": [
                tx_lnk if k.link_name == "lnk_order_customer" else k
                for k in ir_no_lsat.links
            ]
        }
    )
    assert not [
        d
        for d in verify_v1_structure(ir_tx_payload, profiles=profiles, ontology=ontology)
        if d.rule_id == "DV-STR-019"
    ]


def test_dv_str_020_forward_enumeration_ref_table_and_keep_in_satellite_exemption() -> None:
    """DV-STR-020 warns on missing bound RefTableSpec and skips keep_in_satellite / unbound."""
    ontology, profiles, certified = _build_bijective_alignment_fixture()
    ir_no_ref = certified.model_copy(update={"reference_tables": []})

    # 1. Missing RefTableSpec for bound SegmentCode -> DV-STR-020 WARN (UnboundCatalogCode skipped!)
    d_enum = [
        d
        for d in verify_v1_structure(ir_no_ref, profiles=profiles, ontology=ontology)
        if d.rule_id == "DV-STR-020"
    ]
    assert len(d_enum) == 1
    assert d_enum[0].gate == "V1"
    assert d_enum[0].severity == "WARN"
    assert d_enum[0].waivable is True
    assert d_enum[0].concept_uri == "urn:enterprise:enum:SegmentCode"

    # 2. low_cardinality_strategy == 'keep_in_satellite' exempts DV-STR-020
    keep_prefs = ModelingPreferences(low_cardinality_strategy="keep_in_satellite")
    assert not [
        d
        for d in verify_v1_structure(
            ir_no_ref,
            profiles=profiles,
            ontology=ontology,
            modeling_preferences=keep_prefs,
        )
        if d.rule_id == "DV-STR-020"
    ]
    rep_keep = run_v1_to_v6_gates(
        ir_no_ref,
        VerifierContext(
            profiles=profiles,
            ontology=ontology,
            modeling_preferences=keep_prefs,
        ),
    )
    assert not any(d.rule_id == "DV-STR-020" for d in rep_keep.v1_v6_diagnostics)

    # 3. Justification waiver suppresses DV-STR-020
    just_enum = AntiPatternJustification(
        waiver_id=d_enum[0].suggested_waiver_id or "WAIV-enum",
        rule_id="DV-STR-020",
        entity_name=d_enum[0].entity_name,
        rationale="Keep segment_code inline in sat_customer_crm for Wave 1.",
        actor="human",
    )
    assert not [
        d
        for d in verify_v1_structure(
            ir_no_ref,
            profiles=profiles,
            ontology=ontology,
            justifications=[just_enum],
        )
        if d.rule_id == "DV-STR-020"
    ]


def test_dv_str_021_cryptic_pii_inherited_pii_isolation_z4_leak_and_non_waivable() -> None:
    """DV-STR-021 blocks unisolated cryptic PII, inherited PII_ISOLATION, and Z4 leaks."""
    ontology, profiles, certified = _build_bijective_alignment_fixture()

    # 1. Cryptic doc-discovered PII 'col_17' placed in STANDARD sat_customer_crm -> BLOCKER
    bad_std_sat = next(
        s for s in certified.satellites if s.sat_name == "sat_customer_crm"
    ).model_copy(
        update={
            "attributes": [
                *next(
                    s for s in certified.satellites if s.sat_name == "sat_customer_crm"
                ).attributes,
                DraftField(
                    name="col_17",
                    logical_type="UTF8_STRING",
                    nullable=False,
                    is_pii=True,
                ),
            ]
        }
    )
    ir_std_leak = certified.model_copy(
        update={
            "satellites": [
                bad_std_sat
                for s in certified.satellites
                if s.sat_name == "sat_customer_crm"
            ]
            + [
                s
                for s in certified.satellites
                if s.sat_name not in ("sat_customer_crm", "sat_customer_crm_pii")
            ]
        }
    )
    d_std = [
        d
        for d in verify_v1_structure(ir_std_leak, profiles=profiles, ontology=ontology)
        if d.rule_id == "DV-STR-021"
    ]
    assert d_std
    assert all(d.gate == "V1" and d.severity == "BLOCKER" and d.waivable is False for d in d_std)

    # 2. Cryptic 'col_17' in sat_kind='PII' with is_pii=False -> BLOCKER
    unflagged_pii_sat = next(
        s for s in certified.satellites if s.sat_name == "sat_customer_crm_pii"
    ).model_copy(
        update={
            "attributes": [
                DraftField(
                    name="col_17",
                    logical_type="UTF8_STRING",
                    nullable=False,
                    is_pii=False,
                )
            ]
        }
    )
    ir_unflagged_pii = certified.model_copy(
        update={
            "satellites": [
                unflagged_pii_sat if s.sat_name == "sat_customer_crm_pii" else s
                for s in certified.satellites
            ]
        }
    )
    assert any(
        d.rule_id == "DV-STR-021" and d.severity == "BLOCKER"
        for d in verify_v1_structure(ir_unflagged_pii, profiles=profiles, ontology=ontology)
    )

    # 3. Cryptic 'col_17' isolated in PII Sat BUT leaked unmasked into Zone-4 CURRENT Mart -> BLOCKER
    leaky_mart = MartViewSpec(
        view_name="information_mart.vw_customer_current",
        zone_id="Z4",
        view_kind="CURRENT",
        root_entity="hub_customer",
        joined_entities=["sat_customer_crm", "sat_customer_crm_pii"],
        columns=[
            IRField(
                field_id=1,
                name="hk_customer",
                logical_type="FIXED_BINARY_32",
                nullable=False,
                is_pii=False,
            ),
            IRField(
                field_id=2,
                name="customer_code",
                logical_type="UTF8_STRING",
                nullable=False,
                is_pii=False,
            ),
            IRField(
                field_id=3,
                name="col_17",
                logical_type="UTF8_STRING",
                nullable=False,
                is_pii=True,
            ),
        ],
        select_exprs={
            "hk_customer": "hub_customer.hk_customer",
            "customer_code": "hub_customer.customer_code",
            "col_17": "sat_customer_crm_pii.col_17",
        },
    )
    ir_z4_leak = certified.model_copy(
        update={
            "information_marts": [
                leaky_mart
                if m.view_name == "information_mart.vw_customer_current"
                else m
                for m in certified.information_marts
            ]
        }
    )
    d_z4 = [
        d
        for d in verify_v1_structure(ir_z4_leak, profiles=profiles, ontology=ontology)
        if d.rule_id == "DV-STR-021"
    ]
    assert d_z4 and any(d.entity_name == "information_mart.vw_customer_current" for d in d_z4)

    # 4. Inherited 'PII_ISOLATION' & ancestor PII attribute from parent_concept_uri ('Party')
    # Customer itself has governance_tags=[] and omits is_pii on inherited attribute/profile tag!
    profiles_child_sens = [
        p.model_copy(
            update={
                "tables": [
                    t.model_copy(
                        update={
                            "columns": [
                                c.model_copy(update={"pii_tags": ["SSN"]})
                                if c.col_name == "col_17"
                                else c
                                for c in t.columns
                            ]
                        }
                    )
                    if t.table_id == "crm:customers"
                    else t
                    for t in p.tables
                ]
            }
        )
        if p.source_id == "crm"
        else p
        for p in profiles
    ]
    ont_inherited_pii = ontology.model_copy(
        update={
            "concepts": [
                c.model_copy(
                    update={
                        "governance_tags": [],
                        "attributes": [
                            a.model_copy(update={"is_pii": False, "pii_category": None})
                            if a.name == "col_17"
                            else a
                            for a in c.attributes
                        ],
                    }
                )
                if c.concept_uri == "urn:enterprise:Customer"
                else c
                for c in ontology.concepts
            ]
        }
    )
    d_inherited = [
        d
        for d in verify_v1_structure(
            ir_std_leak, profiles=profiles_child_sens, ontology=ont_inherited_pii
        )
        if d.rule_id == "DV-STR-021"
    ]
    assert d_inherited and d_inherited[0].severity == "BLOCKER"

    # 5. DV-STR-021 is strictly NON-WAIVABLE even with human waiver + ACTIVE decision
    attempted_waiver = AntiPatternJustification(
        waiver_id="WAIV-pii-attempt",
        rule_id="DV-STR-021",
        entity_name="sat_customer_crm",
        rationale="Attempt to waive PII isolation in Gate V1.",
        actor="human",
        reviewed_by_v7=True,
    )
    attempted_dec = _decision(
        "dec-pii-bypass",
        title="Allow DV-STR-021 PII in standard satellite",
        custom_direction="Keep col_17 in sat_customer_crm without PII isolation.",
        scope_entities=["sat_customer_crm"],
        scope_concepts=["Customer"],
    )
    rep_non_waivable = run_v1_to_v6_gates(
        ir_std_leak.model_copy(update={"justifications": [attempted_waiver]}),
        VerifierContext(
            profiles=profiles,
            ontology=ontology,
            persisted_waivers=[attempted_waiver],
            active_modeling_decisions=(attempted_dec,),
        ),
    )
    assert any(
        d.rule_id == "DV-STR-021" and d.severity == "BLOCKER" and d.waivable is False
        for d in rep_non_waivable.v1_v6_diagnostics
    )
    assert rep_non_waivable.passed is False


def test_dv_str_022_key_authority_tier_downgrade_sal_crosswalk_and_bkcc_default() -> None:
    """DV-STR-022 detects silent Tier-1 -> Tier-3 downgrades without SAL and bkcc_default drift."""
    ontology, profiles, certified = _build_bijective_alignment_fixture()

    # 1. Silent downgrade of TIER_1_GLOBAL_STANDARD Party to TIER_3_LOCAL_SCOPED without sal_*
    downgraded_party = next(h for h in certified.hubs if h.hub_name == "hub_party").model_copy(
        update={
            "key_tier": "TIER_3_LOCAL_SCOPED",
            "business_keys": [
                BusinessKeyPart(
                    source_id="crm",
                    table_id="crm:parties",
                    col_name="party_lei",
                    key_tier="TIER_3_LOCAL_SCOPED",
                    bkcc_value="CRM_LOCAL",
                )
            ],
        }
    )
    ir_downgraded = certified.model_copy(
        update={
            "hubs": [
                downgraded_party if h.hub_name == "hub_party" else h for h in certified.hubs
            ]
        }
    )
    d_tier = [
        d
        for d in verify_v1_structure(ir_downgraded, profiles=profiles, ontology=ontology)
        if d.rule_id == "DV-STR-022"
    ]
    assert len(d_tier) == 1
    assert d_tier[0].severity == "ERROR"
    assert d_tier[0].waivable is True
    assert d_tier[0].entity_name == "hub_party"

    # 2. Bridging the Tier-3 Hub to a Tier-1 master Hub via SAME_AS sal_* passes DV-STR-022
    master_party = next(h for h in certified.hubs if h.hub_name == "hub_party").model_copy(
        update={"hub_name": "hub_party_global"}
    )
    local_party = downgraded_party.model_copy(update={"hub_name": "hub_party_local"})
    sal_party = next(k for k in certified.links if k.link_name == "lnk_customer_party").model_copy(
        update={
            "link_name": "sal_party",
            "zone_id": "Z3",
            "link_kind": "SAME_AS",
            "relationship_uri": None,
            "participants": [
                LinkParticipantSpec(
                    hub_name="hub_party_global",
                    role_name="MASTER",
                    fk_col_name="hk_party_global",
                    source_col_names=["party_lei"],
                ),
                LinkParticipantSpec(
                    hub_name="hub_party_local",
                    role_name="DUPLICATE",
                    fk_col_name="hk_party_local",
                    source_col_names=["party_lei"],
                ),
            ],
        }
    )
    cust_party_lnk = next(
        k for k in certified.links if k.link_name == "lnk_customer_party"
    ).model_copy(
        update={
            "participants": [
                p.model_copy(update={"hub_name": "hub_party_global"})
                if p.hub_name == "hub_party"
                else p
                for p in next(
                    k for k in certified.links if k.link_name == "lnk_customer_party"
                ).participants
            ]
        }
    )
    sat_party = next(
        s for s in certified.satellites if s.sat_name == "sat_party_crm"
    ).model_copy(update={"parent_name": "hub_party_global"})
    ir_with_sal = certified.model_copy(
        update={
            "hubs": [
                master_party,
                local_party,
                *(h for h in certified.hubs if h.hub_name != "hub_party"),
            ],
            "links": [
                cust_party_lnk if k.link_name == "lnk_customer_party" else k
                for k in certified.links
            ]
            + [sal_party],
            "satellites": [
                sat_party if s.sat_name == "sat_party_crm" else s
                for s in certified.satellites
            ],
        }
    )
    locks = EvolutionLockSpec(wave_number=1, locked_hub_bks={"hub_party_local": ["party_lei"]})
    assert not [
        d
        for d in verify_v1_structure(
            ir_with_sal,
            profiles=profiles,
            ontology=ontology,
            evolution_locks=locks,
        )
        if d.rule_id == "DV-STR-022"
    ]

    # 3. Explicit bkcc_default mismatch ('CRM_SOR' vs 'WRONG_SCOPE') on TIER_2 Hub fires DV-STR-022
    wrong_bkcc_cust = next(
        h for h in certified.hubs if h.hub_name == "hub_customer"
    ).model_copy(
        update={
            "business_keys": [
                BusinessKeyPart(
                    source_id="crm",
                    table_id="crm:customers",
                    col_name="customer_code",
                    key_tier="TIER_2_ENTERPRISE_SOR",
                    bkcc_value="WRONG_SCOPE",
                )
            ]
        }
    )
    ir_wrong_bkcc = certified.model_copy(
        update={
            "hubs": [
                wrong_bkcc_cust if h.hub_name == "hub_customer" else h
                for h in certified.hubs
            ]
        }
    )
    d_bkcc = [
        d
        for d in verify_v1_structure(ir_wrong_bkcc, profiles=profiles, ontology=ontology)
        if d.rule_id == "DV-STR-022"
    ]
    assert len(d_bkcc) == 1
    assert d_bkcc[0].entity_name == "hub_customer"

    # 4. Scoped ACTIVE decision overriding BKCC exempts DV-STR-022
    dec_bkcc = _decision(
        "dec-cust-bkcc",
        title="Override Customer BKCC scope",
        custom_direction="Use WRONG_SCOPE BKCC override on hub_customer for legacy migration.",
        scope_entities=["hub_customer"],
    )
    assert not [
        d
        for d in verify_v1_structure(
            ir_wrong_bkcc,
            profiles=profiles,
            ontology=ontology,
            active_modeling_decisions=(dec_bkcc,),
        )
        if d.rule_id == "DV-STR-022"
    ]


def test_dv_str_023_temporal_role_bitemporal_esat_and_human_user_excluded_columns() -> None:
    """DV-STR-023 enforces temporal_role bitemporal/ESAT realization and user_excluded columns."""
    ontology, profiles, certified = _build_bijective_alignment_fixture()

    # 1. Dropping bitemporal realization on temporal_role='bitemporal_effective' -> DV-STR-023 ERROR
    non_bitemp_sat = next(
        s for s in certified.satellites if s.sat_name == "sat_customer_crm"
    ).model_copy(
        update={
            "is_bitemporal": False,
            "applied_dts_col": None,
            "attributes": [
                *next(
                    s for s in certified.satellites if s.sat_name == "sat_customer_crm"
                ).attributes,
                DraftField(
                    name="effective_at",
                    logical_type="TIMESTAMP_UTC_US",
                    nullable=False,
                    is_pii=False,
                ),
            ],
        }
    )
    ir_no_bitemp = certified.model_copy(
        update={
            "satellites": [
                non_bitemp_sat if s.sat_name == "sat_customer_crm" else s
                for s in certified.satellites
            ]
        }
    )
    d_temp = [
        d
        for d in verify_v1_structure(ir_no_bitemp, profiles=profiles, ontology=ontology)
        if d.rule_id == "DV-STR-023"
    ]
    assert len(d_temp) == 1
    assert d_temp[0].gate == "V1"
    assert d_temp[0].severity == "ERROR"
    assert d_temp[0].waivable is False

    # 1b. Also check temporal_role='valid_at' satisfied when ESAT is attached to concept's Link
    ont_valid_at = ontology.model_copy(
        update={
            "concepts": [
                c.model_copy(
                    update={
                        "attributes": [
                            a.model_copy(update={"temporal_role": "valid_at"})
                            if a.name == "effective_at"
                            else a
                            for a in c.attributes
                        ]
                    }
                )
                if c.concept_uri == "urn:enterprise:Customer"
                else c
                for c in ontology.concepts
            ]
        }
    )
    d_valid_at_fail = [
        d
        for d in verify_v1_structure(ir_no_bitemp, profiles=profiles, ontology=ont_valid_at)
        if d.rule_id == "DV-STR-023"
    ]
    assert len(d_valid_at_fail) == 1

    esat_spec = DraftSatelliteSpec(
        sat_name="esat_customer_party",
        sat_kind="ESAT",
        parent_name="lnk_customer_party",
        driving_keys=["hk_customer"],
        source_bindings=[
            DraftSourceBinding(
                source_id="crm",
                table_id="crm:customers",
                col_mappings={},
            )
        ],
    )
    esat_cert = promote_draft_to_certified(
        DraftVaultIR(
            project_id="proj-esat",
            ontology_version="1.0.0",
            wave_number=1,
            hubs=[
                DraftHubSpec(
                    hub_name="hub_customer",
                    key_tier="TIER_2_ENTERPRISE_SOR",
                    is_planned_concept=True,
                ),
                DraftHubSpec(
                    hub_name="hub_party",
                    key_tier="TIER_1_GLOBAL_STANDARD",
                    is_planned_concept=True,
                ),
            ],
            links=[
                DraftLinkSpec(
                    link_name="lnk_customer_party",
                    link_kind="STANDARD",
                    participants=[
                        LinkParticipantSpec(
                            hub_name="hub_customer",
                            role_name="customer",
                            fk_col_name="hk_customer",
                            source_col_names=["customer_code"],
                        ),
                        LinkParticipantSpec(
                            hub_name="hub_party",
                            role_name="party",
                            fk_col_name="hk_party",
                            source_col_names=["party_lei"],
                        ),
                    ],
                )
            ],
            satellites=[esat_spec],
        )
    ).satellites[0]
    ir_with_esat = ir_no_bitemp.model_copy(
        update={"satellites": [*ir_no_bitemp.satellites, esat_cert]}
    )
    assert not [
        d
        for d in verify_v1_structure(ir_with_esat, profiles=profiles, ontology=ont_valid_at)
        if d.rule_id == "DV-STR-023"
    ]

    # 2a. Modeling human-confirmed user_excluded column as Satellite payload -> DV-STR-023 ERROR
    excl_sat = next(
        s for s in certified.satellites if s.sat_name == "sat_customer_crm"
    ).model_copy(
        update={
            "attributes": [
                *next(
                    s for s in certified.satellites if s.sat_name == "sat_customer_crm"
                ).attributes,
                DraftField(
                    name="legacy_scratch_note",
                    logical_type="UTF8_STRING",
                    nullable=True,
                    is_pii=False,
                ),
            ]
        }
    )
    ir_excl_sat = certified.model_copy(
        update={
            "satellites": [
                excl_sat if s.sat_name == "sat_customer_crm" else s
                for s in certified.satellites
            ]
        }
    )
    d_excl_sat = [
        d
        for d in verify_v1_structure(ir_excl_sat, profiles=profiles, ontology=ontology)
        if d.rule_id == "DV-STR-023"
    ]
    assert len(d_excl_sat) == 1
    assert d_excl_sat[0].entity_name == "sat_customer_crm"

    # 2b. Modeling human-confirmed user_excluded column as Hub BK -> DV-STR-023 ERROR
    excl_hub = next(h for h in certified.hubs if h.hub_name == "hub_customer").model_copy(
        update={
            "business_keys": [
                *next(h for h in certified.hubs if h.hub_name == "hub_customer").business_keys,
                BusinessKeyPart(
                    source_id="crm",
                    table_id="crm:customers",
                    col_name="legacy_scratch_note",
                    key_tier="TIER_2_ENTERPRISE_SOR",
                    bkcc_value="CRM_SOR",
                ),
            ]
        }
    )
    ir_excl_hub = certified.model_copy(
        update={
            "hubs": [
                excl_hub if h.hub_name == "hub_customer" else h for h in certified.hubs
            ]
        }
    )
    d_excl_hub = [
        d
        for d in verify_v1_structure(ir_excl_hub, profiles=profiles, ontology=ontology)
        if d.rule_id == "DV-STR-023"
    ]
    assert len(d_excl_hub) == 1
    assert d_excl_hub[0].entity_name == "hub_customer"


def test_steward_excluded_key_only_hub_resolves_dv_str_013_vs_023() -> None:
    """Key-only Hub whose remaining column is Steward-excluded clears DV-STR-013 and DV-STR-023."""
    tid = "am_db:institutional_filers"
    profiles = [
        SourceProfile(
            source_id="am_db",
            schema_fingerprint="fp-am",
            table_count=1,
            tables=[
                TableProfile(
                    table_id=tid,
                    table_name="institutional_filers",
                    row_count_est=50,
                    columns=[
                        _col("filer_cik", is_pk=True),
                        _col("filer_name"),
                    ],
                )
            ],
        )
    ]
    ontology = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="asset_management",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:am:InstitutionalFiler",
                concept_name="InstitutionalFiler",
                description="SEC 13F institutional investment manager.",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                bkcc_default="SEC_CIK",
                attributes=[_attr("filer_cik", is_bk=True)],
                table_bindings=[
                    ConceptTableBinding(
                        source_id="am_db",
                        table_id=tid,
                        col_name="filer_cik",
                        attribute_name="filer_cik",
                    )
                ],
            )
        ],
        column_exclusions=[
            ColumnExclusionSpec(
                source_id="am_db",
                table_id=tid,
                col_name="filer_name",
                category="user_excluded",
                rationale="Steward excluded filer_name from the initial Vault release.",
                confirmed_by="human",
            )
        ],
    )
    cert = promote_draft_to_certified(
        DraftVaultIR(
            project_id="proj-key-only",
            ontology_version="1.0.0",
            wave_number=1,
            hubs=[
                DraftHubSpec(
                    hub_name="hub_institutionalfiler",
                    concept_uri="urn:am:InstitutionalFiler",
                    key_tier="TIER_2_ENTERPRISE_SOR",
                    business_keys=[
                        BusinessKeyPart(
                            source_id="am_db",
                            table_id=tid,
                            col_name="filer_cik",
                            key_tier="TIER_2_ENTERPRISE_SOR",
                            bkcc_value="SEC_CIK",
                        )
                    ],
                    source_bindings=[
                        DraftSourceBinding(
                            source_id="am_db",
                            table_id=tid,
                            col_mappings={"filer_cik": "filer_cik"},
                        )
                    ],
                )
            ],
            column_triage=[
                ColumnTriageEntry(
                    table_id=tid,
                    col_name="filer_cik",
                    disposition="MODELED",
                    target_ref="hub_institutionalfiler",
                ),
                ColumnTriageEntry(
                    table_id=tid,
                    col_name="filer_name",
                    disposition="OMITTED_INTENTIONALLY",
                    rationale="Excluded by Steward in GraphAOntology column_exclusions.",
                ),
            ],
        )
    )

    diags_clean = verify_v1_structure(cert, profiles=profiles, ontology=ontology)
    assert not [d for d in diags_clean if d.rule_id in ("DV-STR-013", "DV-STR-023")]
    assert diags_clean == []

    # Preserves DV-STR-013 when ontology is None
    diags_no_ont = verify_v1_structure(cert, profiles=profiles, ontology=None)
    assert [d.rule_id for d in diags_no_ont if d.rule_id == "DV-STR-013"] == ["DV-STR-013"]

    # Preserves DV-STR-013 when a non-excluded descriptive column is left unattached
    profiles_with_extra = [
        profiles[0].model_copy(
            update={
                "tables": [
                    profiles[0].tables[0].model_copy(
                        update={
                            "columns": [
                                *profiles[0].tables[0].columns,
                                _col("filer_city"),
                            ]
                        }
                    )
                ]
            }
        )
    ]
    cert_with_extra = cert.model_copy(
        update={
            "column_triage": [
                *cert.column_triage,
                ColumnTriageEntry(
                    table_id=tid,
                    col_name="filer_city",
                    disposition="OMITTED_INTENTIONALLY",
                    rationale="Omitted without Steward exclusion in GraphAOntology.",
                ),
            ]
        }
    )
    diags_unexcluded = verify_v1_structure(
        cert_with_extra, profiles=profiles_with_extra, ontology=ontology
    )
    assert any(
        d.rule_id == "DV-STR-013" and d.entity_name == "hub_institutionalfiler"
        for d in diags_unexcluded
    )

    # Preserves DV-STR-013 when a non-deferred OntologyRelationship touches the Hub's concept
    ont_with_rel = ontology.model_copy(
        update={
            "relationships": [
                OntologyRelationship(
                    relationship_uri="urn:am:rel:filer_parent",
                    relationship_name="filer_parent",
                    source_concept_uri="urn:am:InstitutionalFiler",
                    target_concept_uri="urn:am:InstitutionalFiler",
                    cardinality="MANY_TO_ONE",
                    target_link="lnk_filer_parent",
                    grain_semantics="Parent filer hierarchy.",
                    description="Parent filer relationship.",
                )
            ]
        }
    )
    diags_with_rel = verify_v1_structure(cert, profiles=profiles, ontology=ont_with_rel)
    assert any(
        d.rule_id == "DV-STR-013" and d.entity_name == "hub_institutionalfiler"
        for d in diags_with_rel
    )


def test_v1b_rules_registered_in_scorecard_and_antipattern_catalog() -> None:
    """DV-STR-018..023 are registered under Gate V1 in _V1_V5_RULE_CATALOG and skill catalog."""
    v1_catalog_ids = {rid for gate, rid, _ in _V1_V5_RULE_CATALOG if gate == "V1"}
    assert v1_catalog_ids >= V1B_RULE_IDS

    catalog_path = (
        REPO_ROOT
        / ".agents"
        / "skills"
        / PRIMARY_DV2_SKILL
        / "references"
        / "antipattern-catalog.md"
    )
    cat_md = catalog_path.read_text(encoding="utf-8")
    col0_cells = [
        cells[0]
        for cells, _ in _iter_table_rows(cat_md)
        if not cells[0].upper().startswith(("ID", "ISSUE #265"))
    ]
    for rid in sorted(V1B_RULE_IDS):
        assert any(_row_matches_rule(cell0, rid) for cell0 in col0_cells), (
            f"{rid} missing from antipattern-catalog.md"
        )


def test_v1b_rel_cands_sibling_shared_target_link_and_enum_realized_by_hub() -> None:
    """Regression: v1b_rel_cands handles sibling/multi-FK links; _check_020 skips Hub enums."""
    ontology, profiles, certified = _build_bijective_alignment_fixture()

    # 1a-1. Sibling grounded-projection + coordinator relationships sharing one canonical Link
    rel_proj_ord = OntologyRelationship(
        relationship_uri="urn:enterprise:rel:src_orders_customer_code",
        relationship_name="orders_customer_code",
        source_concept_uri="urn:enterprise:Order",
        target_concept_uri="urn:enterprise:Customer",
        cardinality="MANY_TO_ONE",
        target_link="lnk_orders",
        grain_semantics="Grounded projection FK on orders.",
        description="Grounded projection relationship.",
        source_table_id="erp:orders",
        source_anchor_col_names=["order_number"],
        source_col_names=["customer_code"],
        target_col_names=["customer_code"],
    )
    # 1a-2. Multi-FK Orders: both Customer & Employee FKs got target_link='lnk_orders'
    rel_emp_proj = OntologyRelationship(
        relationship_uri="urn:enterprise:rel:src_orders_employee_code",
        relationship_name="orders_employee_code",
        source_concept_uri="urn:enterprise:Order",
        target_concept_uri="urn:enterprise:Employee",
        cardinality="MANY_TO_ONE",
        target_link="lnk_orders",
        grain_semantics="Order handled by employee.",
        description="Orders employee FK sharing target_link.",
        source_table_id="erp:orders",
        source_anchor_col_names=["order_number"],
        source_col_names=["employee_code"],
        target_col_names=["employee_code"],
    )
    lnk_ord_emp = next(k for k in certified.links if k.link_name == "lnk_order_customer").model_copy(
        update={
            "link_name": "lnk_order_employee",
            "relationship_uri": "urn:enterprise:rel:order_employee_coord",
            "participants": [
                LinkParticipantSpec(
                    hub_name="hub_order",
                    role_name="order",
                    fk_col_name="hk_order",
                    source_col_names=["order_number"],
                ),
                LinkParticipantSpec(
                    hub_name="hub_employee",
                    role_name="employee",
                    fk_col_name="hk_employee",
                    source_col_names=["employee_code"],
                ),
            ],
        }
    )
    ont_multi = ontology.model_copy(
        update={"relationships": [*ontology.relationships, rel_proj_ord, rel_emp_proj]}
    )
    ir_multi = certified.model_copy(update={"links": [*certified.links, lnk_ord_emp]})
    diags_ok = verify_v1_structure(ir_multi, profiles=profiles, ontology=ont_multi)
    assert not [d for d in diags_ok if d.rule_id == "DV-STR-019"], diags_ok

    # Genuinely dropped Order -> Employee still fires DV-STR-019 even with target_link='lnk_orders'
    ir_dropped_emp = certified.model_copy(
        update={
            "links": [
                k.model_copy(update={"link_name": "lnk_orders"})
                if k.link_name == "lnk_order_customer"
                else k
                for k in certified.links
            ],
            "satellites": [
                s.model_copy(update={"parent_name": "lnk_orders"})
                if s.parent_name == "lnk_order_customer"
                else s
                for s in certified.satellites
            ],
        }
    )
    diags_drop = [
        d
        for d in verify_v1_structure(ir_dropped_emp, profiles=profiles, ontology=ont_multi)
        if d.rule_id == "DV-STR-019"
    ]
    assert len(diags_drop) == 1
    assert diags_drop[0].concept_uri == "urn:enterprise:rel:src_orders_employee_code"

    # 1b. Enumeration realized by a first-class non-planned Hub (no ref_employee) skips DV-STR-020
    enum_emp = OntologyEnumeration(
        enum_uri="urn:enterprise:enum:Employee",
        enumeration_name="Employee",
        target_reference_table="ref_employee",
        codes={"E1": "Alice"},
        description="Employee lookup retained as Hub.",
        source_table_bindings=[
            ConceptTableBinding(source_id="hr", table_id="hr:employees", col_name="employee_code")
        ],
    )
    ont_hub_enum = ontology.model_copy(update={"enumerations": [*ontology.enumerations, enum_emp]})
    diags_enum = [
        d
        for d in verify_v1_structure(certified, profiles=profiles, ontology=ont_hub_enum)
        if d.rule_id == "DV-STR-020"
    ]
    assert not diags_enum, diags_enum

    # Unrelated SegmentCode without ref_segment_code STILL triggers DV-STR-020
    ir_no_ref = certified.model_copy(update={"reference_tables": []})
    diags_seg = [
        d
        for d in verify_v1_structure(ir_no_ref, profiles=profiles, ontology=ont_hub_enum)
        if d.rule_id == "DV-STR-020"
    ]
    assert [d.concept_uri for d in diags_seg] == ["urn:enterprise:enum:SegmentCode"]


def test_v1b_associative_link_concept_bridge_exclusion_and_nary_same_table_link() -> None:
    """Associative composite-BK Link concepts, excluded 2-col bridges, and same-table N-ary Links pass V1b."""
    ontology, profiles, certified = _build_bijective_alignment_fixture()

    # 1. Associative composite-BK concept (OrderDetail) realized as an N>=2 Hub Link passes DV-STR-018
    od_tid = "erp:order_details"
    od_prof = SourceProfile(
        source_id="erp2",
        schema_fingerprint="fp-erp2",
        table_count=2,
        tables=[
            TableProfile(
                table_id=od_tid,
                table_name="order_details",
                row_count_est=100,
                columns=[
                    _col("order_number", is_pk=True),
                    _col("employee_code", is_pk=True),
                ],
            ),
            TableProfile(
                table_id="erp2:emp_cust_bridge",
                table_name="emp_cust_bridge",
                row_count_est=0,
                columns=[_col("employee_code", is_pk=True), _col("customer_code", is_pk=True)],
            ),
        ],
    )
    od_concept = CanonicalBusinessConcept(
        concept_uri="urn:enterprise:OrderDetail",
        concept_name="OrderDetail",
        description="Associative line item realized by Link.",
        key_authority_tier="TIER_2_ENTERPRISE_SOR",
        attributes=[_attr("order_number", is_bk=True), _attr("employee_code", is_bk=True)],
        table_bindings=[
            ConceptTableBinding(
                source_id="erp2", table_id=od_tid, col_name="order_number", attribute_name="order_number"
            ),
            ConceptTableBinding(
                source_id="erp2", table_id=od_tid, col_name="employee_code", attribute_name="employee_code"
            ),
        ],
    )
    bridge_rel = OntologyRelationship(
        relationship_uri="urn:enterprise:rel:emp_cust_bridge",
        relationship_name="emp_cust_bridge",
        source_concept_uri="urn:enterprise:Employee",
        target_concept_uri="urn:enterprise:Customer",
        cardinality="MANY_TO_MANY",
        target_link="lnk_emp_has_cust",
        source_table_id=None,
        grain_semantics="Excluded empty bridge with source_table_id=None.",
        description="Coordinator M:N relationship backed only by excluded 2-col bridge.",
    )
    same_tbl_rel = OntologyRelationship(
        relationship_uri="urn:enterprise:rel:order_handled_by_emp",
        relationship_name="order_handled_by_emp",
        source_concept_uri="urn:enterprise:Order",
        target_concept_uri="urn:enterprise:Employee",
        cardinality="MANY_TO_ONE",
        target_link="lnk_order_emp",
        source_table_id="erp:orders",
        grain_semantics="Consolidated on Orders header N-ary link.",
        description="Consolidated with order_customer on erp:orders.",
    )
    ont_ext = ontology.model_copy(
        update={
            "concepts": [*ontology.concepts, od_concept],
            "relationships": [*ontology.relationships, bridge_rel, same_tbl_rel],
            "column_exclusions": [
                *ontology.column_exclusions,
                ColumnExclusionSpec(
                    source_id="erp2",
                    table_id="erp2:emp_cust_bridge",
                    col_name="customer_code",
                    category="user_excluded",
                    rationale="Steward excluded empty bridge FK column.",
                    confirmed_by="human",
                ),
            ],
        }
    )
    lnk_od = next(k for k in certified.links if k.link_name == "lnk_order_customer").model_copy(
        update={
            "link_name": "lnk_order_details",
            "relationship_uri": None,
            "participants": [
                LinkParticipantSpec(
                    hub_name="hub_order",
                    role_name="order",
                    fk_col_name="hk_order",
                    source_col_names=["order_number"],
                ),
                LinkParticipantSpec(
                    hub_name="hub_employee",
                    role_name="employee",
                    fk_col_name="hk_employee",
                    source_col_names=["employee_code"],
                ),
            ],
            "source_bindings": [
                SourceBindingSpec(
                    source_id="erp2",
                    table_id=od_tid,
                    col_mappings={"hk_order": "order_number", "hk_employee": "employee_code"},
                )
            ],
        }
    )
    nary_ord = next(k for k in certified.links if k.link_name == "lnk_order_customer").model_copy(
        update={
            "participants": [
                *next(k for k in certified.links if k.link_name == "lnk_order_customer").participants,
                LinkParticipantSpec(
                    hub_name="hub_employee",
                    role_name="employee",
                    fk_col_name="hk_employee",
                    source_col_names=["customer_code"],
                ),
            ]
        }
    )
    ir_ext = certified.model_copy(
        update={
            "links": [
                nary_ord if k.link_name == "lnk_order_customer" else k for k in [*certified.links, lnk_od]
            ]
        }
    )
    diags = verify_v1_structure(ir_ext, profiles=[*profiles, od_prof], ontology=ont_ext)
    assert not [d for d in diags if d.rule_id in ("DV-STR-018", "DV-STR-019")], diags


def test_dv_str_018_exempts_concept_severed_by_steward_column_exclusions() -> None:
    """DV-STR-018 exempts a concept whose sole bridge was severed by human user_excluded columns."""
    ontology, profiles, certified = _build_bijective_alignment_fixture()
    demo_tid = "erp2:customer_demographics"
    bridge_tid = "erp2:customer_demo_bridge"
    demo_prof = SourceProfile(
        source_id="erp2",
        schema_fingerprint="fp-erp2-demo",
        table_count=2,
        tables=[
            TableProfile(
                table_id=demo_tid,
                table_name="customer_demographics",
                row_count_est=0,
                columns=[_col("demo_type_id", is_pk=True), _col("demo_desc", nullable=True)],
            ),
            TableProfile(
                table_id=bridge_tid,
                table_name="customer_demo_bridge",
                row_count_est=0,
                columns=[_col("customer_code"), _col("demo_type_id")],
            ),
        ],
    )
    demo_concept = CanonicalBusinessConcept(
        concept_uri="urn:enterprise:CustomerDemographic",
        concept_name="CustomerDemographic",
        description="Demographic classification severed by bridge exclusion.",
        key_authority_tier="TIER_3_LOCAL_SCOPED",
        attributes=[_attr("demo_type_id", is_bk=True), _attr("demo_desc")],
        table_bindings=[
            ConceptTableBinding(
                source_id="erp2",
                table_id=demo_tid,
                col_name="demo_type_id",
                attribute_name="demo_type_id",
            ),
            ConceptTableBinding(
                source_id="erp2",
                table_id=demo_tid,
                col_name="demo_desc",
                attribute_name="demo_desc",
            ),
        ],
    )
    demo_rel = OntologyRelationship(
        relationship_uri="urn:enterprise:rel:customer_has_demo",
        relationship_name="has_demographic",
        source_concept_uri="urn:enterprise:Customer",
        target_concept_uri="urn:enterprise:CustomerDemographic",
        cardinality="MANY_TO_MANY",
        target_link="lnk_customer_demo",
        source_table_id=bridge_tid,
        source_col_names=["customer_code"],
        target_col_names=["demo_type_id"],
        grain_semantics="Customer to demographic bridge.",
        description="Customer demographic bridge.",
    )
    ont_severed = ontology.model_copy(
        update={
            "concepts": [*ontology.concepts, demo_concept],
            "relationships": [*ontology.relationships, demo_rel],
            "column_exclusions": [
                *ontology.column_exclusions,
                ColumnExclusionSpec(
                    source_id="erp2",
                    table_id=bridge_tid,
                    col_name="demo_type_id",
                    category="user_excluded",
                    rationale="Steward excluded empty bridge FK column.",
                    confirmed_by="human",
                ),
            ],
        }
    )

    # Without OMITTED_INTENTIONALLY triage on demo_tid columns, DV-STR-018 still fires
    d_untriaged = [
        d
        for d in verify_v1_structure(
            certified, profiles=[*profiles, demo_prof], ontology=ont_severed
        )
        if d.rule_id == "DV-STR-018"
    ]
    assert len(d_untriaged) == 1 and d_untriaged[0].entity_name == "CustomerDemographic"

    # With explicit OMITTED_INTENTIONALLY triage, DV-STR-018 and DV-STR-019 both pass cleanly
    ir_triaged = certified.model_copy(
        update={
            "column_triage": [
                *certified.column_triage,
                ColumnTriageEntry(
                    table_id=demo_tid,
                    col_name="demo_type_id",
                    disposition="OMITTED_INTENTIONALLY",
                    rationale="Severed 0-row table after bridge FK exclusion prevents Hub silo.",
                ),
                ColumnTriageEntry(
                    table_id=demo_tid,
                    col_name="demo_desc",
                    disposition="OMITTED_INTENTIONALLY",
                    rationale="Severed 0-row table after bridge FK exclusion prevents Hub silo.",
                ),
            ]
        }
    )
    diags_ok = verify_v1_structure(
        ir_triaged, profiles=[*profiles, demo_prof], ontology=ont_severed
    )
    assert not [d for d in diags_ok if d.rule_id in ("DV-STR-018", "DV-STR-019")], diags_ok

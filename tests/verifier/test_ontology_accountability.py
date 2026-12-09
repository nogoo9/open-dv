"""Verifier tests for Stage 2 column accountability, ONT-AP-002 scoping, and Stage 3 triage."""

from __future__ import annotations

from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ColumnExclusionSpec,
    ConceptAttribute,
    ConceptTableBinding,
    GraphAOntology,
    KeyAuthorityPattern,
    OntologyEnumeration,
    OntologyRelationship,
)
from opendv.models.sources import ColumnProfile, ColumnShapeStats, SourceProfile, TableProfile
from opendv.models.vault_ir import (
    BusinessKeyPart,
    ColumnTriageEntry,
    DraftHubSpec,
    DraftSourceBinding,
    DraftVaultIR,
)
from opendv.verifier import (
    inject_unresolved_triage,
    lint_ontology_antipatterns,
    run_l1_codemods,
    verify_v1_structure,
)
from opendv.verifier._ontology_accountability import (
    detect_suggested_system_exclusions,
    evaluate_column_accountability,
)


def _col(
    name: str,
    *,
    sql_type: str = "VARCHAR",
    is_pk: bool = False,
    fk_ref: str | None = None,
    distinct: int = 100,
    surrogate_score: float = 0.0,
    surrogate_kind: str = "none",
) -> ColumnProfile:
    return ColumnProfile(
        col_name=name,
        sql_type=sql_type,
        nullable=not is_pk,
        is_pk=is_pk,
        fk_ref=fk_ref,
        null_ratio=0.0,
        distinct_count_est=distinct,
        surrogate_score=surrogate_score,
        shape_stats=ColumnShapeStats(
            profiled_non_null_count=max(1, distinct),
            distinct_ratio=1.0,
            observed_enum_values=[],
            pii_suppressed=False,
            surrogate_kind=surrogate_kind,  # type: ignore[arg-type]
        ),
    )


def _attr(name: str, *, is_bk: bool = False, logical_type: str = "UTF8_STRING") -> ConceptAttribute:
    return ConceptAttribute(
        name=name,
        logical_type=logical_type,  # type: ignore[arg-type]
        sql_type_hint="VARCHAR",
        nullable=not is_bk,
        is_business_key=is_bk,
        is_pii=False,
    )


def test_accountability_four_states_and_commit_gate() -> None:
    tbl = TableProfile(
        table_id="crm:accounts",
        table_name="accounts",
        row_count_est=500,
        columns=[
            _col("acct_code", is_pk=True),
            _col("updated_at", sql_type="TIMESTAMP"),
            _col("surrogate_id", sql_type="BIGINT", surrogate_score=0.95, surrogate_kind="monotonic_int"),
            _col("free_notes"),
        ],
    )
    ont = GraphAOntology(
        ontology_version="0.1.0",
        domain_namespace="test",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:test:Account",
                concept_name="Account",
                description="Customer account.",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                attributes=[_attr("acct_code", is_bk=True)],
                table_bindings=[
                    ConceptTableBinding(
                        source_id="crm",
                        table_id="crm:accounts",
                        col_name="acct_code",
                        attribute_name="acct_code",
                    )
                ],
            )
        ],
        column_exclusions=[
            ColumnExclusionSpec(
                source_id="crm",
                table_id="crm:accounts",
                col_name="updated_at",
                category="system_audit_metadata",
                rationale="Audit timestamp excluded from business ontology.",
            )
        ],
    )

    suggested = detect_suggested_system_exclusions([tbl], ont)
    assert [(s.col_name, s.category) for s in suggested] == [
        ("updated_at", "system_audit_metadata"),
        ("surrogate_id", "technical_surrogate"),
    ]

    res = evaluate_column_accountability(ont, [tbl], suggested)
    assert res.total_columns == 4
    assert res.mapped_count == 1
    assert res.confirmed_exclusion_count == 1
    assert res.suggested_exclusion_count == 1
    assert res.unmapped_count == 1
    assert not res.commit_allowed
    states = {e.col_name: e.state for e in res.entries}
    assert states == {
        "acct_code": "MAPPED",
        "updated_at": "CONFIRMED_EXCLUSION",
        "surrogate_id": "SUGGESTED_EXCLUSION",
        "free_notes": "UNMAPPED",
    }

    # Confirm remaining exclusions & map notes -> commit_allowed=True
    ont_ready = ont.model_copy(
        update={
            "concepts": [
                ont.concepts[0].model_copy(
                    update={
                        "attributes": [_attr("acct_code", is_bk=True), _attr("free_notes")],
                        "table_bindings": [
                            *ont.concepts[0].table_bindings,
                            ConceptTableBinding(
                                source_id="crm",
                                table_id="crm:accounts",
                                col_name="free_notes",
                                attribute_name="free_notes",
                            ),
                        ],
                    }
                )
            ],
            "column_exclusions": [*ont.column_exclusions, *suggested],
        }
    )
    res_ok = evaluate_column_accountability(
        ont_ready, [tbl], detect_suggested_system_exclusions([tbl], ont_ready)
    )
    assert res_ok.commit_allowed
    assert res_ok.mapped_count == 2
    assert res_ok.confirmed_exclusion_count == 2
    assert res_ok.suggested_exclusion_count == 0
    assert res_ok.unmapped_count == 0


def test_accountability_ap12_enums_relationships_and_vacuous_doc_only() -> None:
    # Zero-table / doc-only vacuous pass
    empty_ont = GraphAOntology(ontology_version="0.1.0", domain_namespace="test")
    vacuous = evaluate_column_accountability(empty_ont, [])
    assert vacuous.commit_allowed is True
    assert vacuous.total_columns == 0

    vacuous_empty_cols = evaluate_column_accountability(
        empty_ont,
        [TableProfile(table_id="doc:empty", table_name="empty", row_count_est=0, columns=[])],
    )
    assert vacuous_empty_cols.commit_allowed is True

    # AP-12 enumeration source_table_bindings + Relationship source_col_names & link_attributes
    lookup_tbl = TableProfile(
        table_id="erp:status_lkp",
        table_name="status_lkp",
        row_count_est=3,
        columns=[
            _col("status_id", is_pk=True, distinct=3, surrogate_score=0.8),
            _col("status_label", distinct=3),
        ],
    )
    junc_tbl = TableProfile(
        table_id="erp:acct_party",
        table_name="acct_party",
        row_count_est=50,
        columns=[
            _col("tenant_code", is_pk=True),
            _col("acct_no", is_pk=True, fk_ref="accounts.acct_no"),
            _col("party_id", is_pk=True, fk_ref="parties.party_id"),
            _col("allocation_pct", sql_type="DECIMAL(5,2)"),
        ],
    )
    ont = GraphAOntology(
        ontology_version="0.1.0",
        domain_namespace="test",
        enumerations=[
            OntologyEnumeration(
                enum_uri="urn:opendv:enum:status",
                enumeration_name="Status",
                target_reference_table="ref_status",
                codes={"A": "Active"},
                description="Status lookup.",
                source_table_bindings=[
                    ConceptTableBinding(source_id="erp", table_id="erp:status_lkp", col_name="status_id"),
                    ConceptTableBinding(source_id="erp", table_id="erp:status_lkp", col_name="status_label"),
                ],
            )
        ],
        relationships=[
            OntologyRelationship(
                relationship_uri="urn:opendv:test:rel:acct_party",
                relationship_name="AccountParty",
                source_concept_uri="urn:opendv:test:Account",
                target_concept_uri="urn:opendv:test:Party",
                cardinality="MANY_TO_MANY",
                target_link="lnk_acct_party",
                grain_semantics="Per account-party allocation",
                description="Account to party role link.",
                source_table_id="erp:acct_party",
                source_anchor_col_names=["tenant_code"],
                source_col_names=["acct_no", "party_id"],
                link_attributes=[_attr("allocation_pct")],
            )
        ],
    )
    suggestions = detect_suggested_system_exclusions([lookup_tbl, junc_tbl], ont)
    assert suggestions == []
    acc = evaluate_column_accountability(ont, [lookup_tbl, junc_tbl], suggestions)
    assert acc.commit_allowed is True
    assert acc.mapped_count == 6
    by_col = {(e.table_id, e.col_name): e for e in acc.entries}
    assert by_col[("erp:status_lkp", "status_id")].mapped_enum_uris == ["urn:opendv:enum:status"]
    assert by_col[("erp:acct_party", "allocation_pct")].mapped_relationship_uris == [
        "urn:opendv:test:rel:acct_party"
    ]
    assert by_col[("erp:acct_party", "acct_no")].mapped_relationship_uris == [
        "urn:opendv:test:rel:acct_party"
    ]


def test_ont_ap_002_key_only_scoping() -> None:
    tbl = TableProfile(
        table_id="crm:orders",
        table_name="orders",
        row_count_est=1000,
        columns=[
            _col("order_ref", is_pk=True, distinct=1000),
            _col("total_amount", sql_type="DECIMAL(18,2)", distinct=400),
            _col("tier_code", distinct=4),
        ],
    )
    prof = SourceProfile(
        source_id="crm",
        schema_fingerprint="a" * 64,
        table_count=1,
        tables=[tbl],
    )
    common_rel = OntologyRelationship(
        relationship_uri="urn:opendv:test:rel:order_cust",
        relationship_name="OrderCustomer",
        source_concept_uri="urn:opendv:test:Order",
        target_concept_uri="urn:opendv:test:Order",
        cardinality="MANY_TO_ONE",
        target_link="hal_order_parent",
        grain_semantics="Per order",
        description="Order self link.",
    )
    ka = KeyAuthorityPattern(
        tier="TIER_2_ENTERPRISE_SOR",
        authority_name="ORDER_REF",
        column_patterns=["order_ref"],
        bkcc_policy="CRM",
    )

    # Descriptive/metric attributes bound via attribute_name must NOT trigger ONT-AP-002
    ont_desc = GraphAOntology(
        ontology_version="0.1.0",
        domain_namespace="test",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:test:Order",
                concept_name="Order",
                description="Customer order.",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                key_authority_patterns=[ka],
                attributes=[
                    _attr("order_ref", is_bk=True),
                    _attr("total_amount"),
                    _attr("tier_code"),
                ],
                table_bindings=[
                    ConceptTableBinding(
                        source_id="crm",
                        table_id="crm:orders",
                        col_name="order_ref",
                        attribute_name="order_ref",
                    ),
                    ConceptTableBinding(
                        source_id="crm",
                        table_id="crm:orders",
                        col_name="total_amount",
                        attribute_name="total_amount",
                    ),
                    ConceptTableBinding(
                        source_id="crm",
                        table_id="crm:orders",
                        col_name="tier_code",
                        attribute_name="tier_code",
                    ),
                ],
            )
        ],
        relationships=[common_rel],
    )
    diags_desc = lint_ontology_antipatterns(ont_desc, [prof])
    assert not any(d.rule_id == "ONT-AP-002" for d in diags_desc)

    # Binding metric column as a BK (is_business_key=True) DOES trigger ONT-AP-002
    ont_bk_metric = ont_desc.model_copy(
        update={
            "concepts": [
                ont_desc.concepts[0].model_copy(
                    update={
                        "attributes": [
                            _attr("order_ref", is_bk=True),
                            _attr("total_amount", is_bk=True),
                        ],
                        "table_bindings": [
                            ConceptTableBinding(
                                source_id="crm",
                                table_id="crm:orders",
                                col_name="total_amount",
                                attribute_name="total_amount",
                            )
                        ],
                    }
                )
            ]
        }
    )
    diags_bk = lint_ontology_antipatterns(ont_bk_metric, [prof])
    assert any(d.rule_id == "ONT-AP-002" for d in diags_bk)


def test_stage3_column_triage_exclusion_handoff_and_dv_col_001() -> None:
    tbl = TableProfile(
        table_id="crm:accounts",
        table_name="accounts",
        row_count_est=100,
        columns=[
            _col("acct_code", is_pk=True),
            _col("row_seq_id", sql_type="BIGINT"),
            _col("updated_at", sql_type="TIMESTAMP"),
        ],
    )
    prof = SourceProfile(
        source_id="crm",
        schema_fingerprint="a" * 64,
        table_count=1,
        tables=[tbl],
    )
    ont = GraphAOntology(
        ontology_version="0.1.0",
        domain_namespace="test",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:test:Account",
                concept_name="Account",
                description="Account.",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                attributes=[_attr("acct_code", is_bk=True)],
                table_bindings=[
                    ConceptTableBinding(
                        source_id="crm",
                        table_id="crm:accounts",
                        col_name="acct_code",
                        attribute_name="acct_code",
                    )
                ],
            )
        ],
        column_exclusions=[
            ColumnExclusionSpec(
                source_id="crm",
                table_id="crm:accounts",
                col_name="row_seq_id",
                category="technical_surrogate",
                rationale="Surrogate sequence excluded by steward.",
            ),
            ColumnExclusionSpec(
                source_id="crm",
                table_id="crm:accounts",
                col_name="updated_at",
                category="system_audit_metadata",
                rationale="Audit timestamp excluded by steward.",
            ),
        ],
    )
    draft = DraftVaultIR(
        project_id="p1",
        ontology_version="0.1.0",
        wave_number=1,
        hubs=[
            DraftHubSpec(
                hub_name="hub_account",
                key_tier="TIER_2_ENTERPRISE_SOR",
                business_keys=[
                    BusinessKeyPart(
                        source_id="crm",
                        table_id="crm:accounts",
                        col_name="acct_code",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="CRM",
                        canonical_col_name="acct_code",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="crm",
                        table_id="crm:accounts",
                        col_mappings={"acct_code": "acct_code"},
                    )
                ],
            )
        ],
        column_triage=[
            ColumnTriageEntry(
                table_id="crm:accounts",
                col_name="acct_code",
                disposition="MODELED",
                target_ref="hub_account",
                rationale="",
            )
        ],
    )

    seeded = inject_unresolved_triage(draft, [prof], ontology=ont)
    by_col = {e.col_name: e for e in seeded.column_triage}
    assert by_col["row_seq_id"].disposition == "SYSTEM_SURROGATE_DROPPED"
    assert len(by_col["row_seq_id"].rationale.strip()) >= 15
    assert by_col["updated_at"].disposition == "OMITTED_INTENTIONALLY"
    assert len(by_col["updated_at"].rationale.strip()) >= 15

    _working, certified, _ = run_l1_codemods(draft, profiles=[prof], ontology=ont)
    cert_by_col = {e.col_name: e for e in certified.column_triage}
    assert cert_by_col["row_seq_id"].disposition == "SYSTEM_SURROGATE_DROPPED"
    assert cert_by_col["updated_at"].disposition == "OMITTED_INTENTIONALLY"

    v1_diags = verify_v1_structure(certified, profiles=[prof], ontology=ont)
    assert not any(d.rule_id == "DV-COL-001" for d in v1_diags)


def test_accountability_populates_column_metadata_and_non_bk_attribute_binding() -> None:
    from opendv.verifier._ontology_accountability import _index_ontology_mappings

    tbl = TableProfile(
        table_id="crm:trades",
        table_name="trades",
        row_count_est=10,
        columns=[
            _col("trade_id", sql_type="INT", is_pk=True),
            ColumnProfile(
                col_name="trader_email",
                sql_type="VARCHAR",
                nullable=False,
                is_pk=False,
                null_ratio=0.0,
                distinct_count_est=10,
                pii_tags=["EMAIL"],
            ),
            _col("notional", sql_type="DECIMAL(18,2)"),
        ],
    )
    ont = GraphAOntology(
        ontology_version="0.1.0",
        domain_namespace="test",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:test:Trade",
                concept_name="Trade",
                description="Trade execution.",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                attributes=[
                    _attr("trade_id", is_bk=True, logical_type="INT32"),
                    _attr("notional", is_bk=False, logical_type="UTF8_STRING"),
                ],
                table_bindings=[
                    ConceptTableBinding(
                        source_id="crm",
                        table_id="crm:trades",
                        col_name="trade_id",
                        attribute_name="trade_id",
                    ),
                    ConceptTableBinding(
                        source_id="crm",
                        table_id="crm:trades",
                        col_name="notional",
                        attribute_name="notional",
                    ),
                ],
            )
        ],
    )
    _, _, _, _, _, declared_bks = _index_ontology_mappings(ont)
    assert ("crm:trades", "trade_id") in declared_bks
    assert ("crm:trades", "notional") not in declared_bks

    res = evaluate_column_accountability(ont, [tbl], [])
    by_col = {e.col_name: e for e in res.entries}
    assert by_col["trade_id"].sql_type == "INT"
    assert by_col["trade_id"].logical_type == "INT32"
    assert by_col["trade_id"].nullable is False
    assert by_col["trade_id"].is_pii is False

    assert by_col["trader_email"].is_pii is True
    assert by_col["trader_email"].nullable is False
    assert by_col["trader_email"].state == "UNMAPPED"

    assert by_col["notional"].sql_type == "DECIMAL(18,2)"
    assert str(by_col["notional"].logical_type) != "UTF8_STRING"


def test_unbound_concept_attribute_diagnostics_flags_missing_and_exempts_doc_only() -> None:
    from opendv.models.diagnostics import DocumentCitationRef
    from opendv.verifier._ontology_accountability import (
        evaluate_unbound_concept_attribute_diagnostics,
    )

    tbl = TableProfile(
        table_id="crm:custodians",
        table_name="custodians",
        row_count_est=3,
        columns=[_col("custodian_bic", is_pk=True), _col("custodian_name")],
    )
    ont = GraphAOntology(
        ontology_version="0.1.0",
        domain_namespace="test",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:test:Custodian",
                concept_name="Custodian",
                description="Custodian.",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                attributes=[_attr("custodian_bic", is_bk=True), _attr("custodian_name")],
                table_bindings=[
                    ConceptTableBinding(
                        source_id="crm",
                        table_id="crm:custodians",
                        col_name="custodian_bic",
                        attribute_name=None,
                    )
                ],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:test:DocPolicy",
                concept_name="DocPolicy",
                description="Doc-only concept.",
                key_authority_tier="TIER_3_LOCAL_SCOPED",
                attributes=[_attr("policy_term")],
                source_citations=[
                    DocumentCitationRef(doc_id="d1", page_number=1, verbatim_quote="Policy")
                ],
            ),
        ],
    )
    diags = evaluate_unbound_concept_attribute_diagnostics(ont, [tbl])
    assert len(diags) == 1
    assert diags[0].rule_id == "ONT-BIND-UNBOUND-ATTR"
    assert diags[0].severity == "WARN"
    assert diags[0].entity_name == "Custodian.custodian_name"

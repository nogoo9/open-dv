"""Tests for full-column table bindings, composite PKs, PII/junction holds, triage, and normalizer."""

from __future__ import annotations

from opendv.models import grounding as gm
from opendv.models import ontology as om
from opendv.models import ontology_deltas as od
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.sources import ColumnProfile, ColumnShapeStats, TableProfile
from opendv.service.workflows._grounding_orchestrator import ProjectionState
from opendv.service.workflows._grounding_projection import project_grounding_to_deltas
from opendv.service.workflows._grounding_reranker_helpers import (
    coalesce_key_authority_deltas,
    sorted_declared_pks,
    triage_phase_a_tables,
)
from opendv.service.workflows._step4_op_normalizer import normalize_step4_raw_ops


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

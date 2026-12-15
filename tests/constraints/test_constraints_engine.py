"""Unit tests for Layer-2 constraints engine (`src/opendv/constraints/`)."""

from __future__ import annotations

from opendv.constraints import (
    analyze_constraints,
    evaluate_horizon_v8,
    get_constraints_spec,
    scan_fragility_surface,
)
from opendv.models._project_staging import HorizonAssumptionSpec
from opendv.models._vault_ir_z1_z3 import PhysicalLayoutHints
from opendv.models.business_vault import BusinessComputedFieldSpec, BusinessRuleSatSpec, BusinessSatInputSpec, ColRefExpr
from opendv.models.diagnostics import (
    AntiPatternJustification,
    HorizonCriticVerdict,
)
from opendv.models.evolution_lock import EvolutionLockSpec
from opendv.models.json_hasher import sha256_jcs
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptAttribute,
    ConceptTableBinding,
    GraphAOntology,
    OntologyRelationship,
)
from opendv.models.sources import ColumnProfile, ColumnShapeStats, SourceProfile, TableProfile
from opendv.models.vault_ir import (
    BusinessKeyPart,
    DecimalType,
    DraftField,
    LinkParticipantSpec,
)
from opendv.models.vault_ir_certified import (
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    MartViewSpec,
    PitBridgeSpec,
    RefTableSpec,
    SourceBindingSpec,
)

_HINTS = PhysicalLayoutHints()


def _hub(
    name: str,
    bk_cols: list[str],
    *,
    key_tier: str = "TIER_1_GLOBAL_STANDARD",
    table_id: str = "tbl_main",
    concept_uri: str | None = None,
    is_planned: bool = False,
) -> CertifiedHubSpec:
    return CertifiedHubSpec(
        hub_name=name,
        concept_uri=concept_uri,
        key_tier=key_tier,  # type: ignore[arg-type]
        business_keys=[
            BusinessKeyPart(
                table_id=table_id,
                col_name=col,
                source_id="src_1",
                key_tier=key_tier,  # type: ignore[arg-type]
                bkcc_value="GLOBAL" if key_tier == "TIER_1_GLOBAL_STANDARD" else "SRC1",
            )
            for col in bk_cols
        ],
        is_planned_concept=is_planned,
        physical_hints=None if is_planned else _HINTS,
    )


def _link(
    name: str,
    hub_names: list[str],
    *,
    link_kind: str = "STANDARD",
    is_nullable: bool | None = False,
    table_id: str = "tbl_lnk",
    relationship_uri: str | None = None,
    attrs: list[DraftField] | None = None,
) -> CertifiedLinkSpec:
    parts = [
        LinkParticipantSpec(
            hub_name=hn,
            role_name=f"role_{idx}",
            fk_col_name=f"hk_{hn.removeprefix('hub_')}_{idx}",
            source_col_names=[f"col_{idx}"],
            is_nullable=is_nullable,
        )
        for idx, hn in enumerate(hub_names)
    ]
    return CertifiedLinkSpec(
        link_name=name,
        relationship_uri=relationship_uri,
        link_kind=link_kind,  # type: ignore[arg-type]
        participants=parts,
        source_bindings=[
            SourceBindingSpec(
                source_id="src_1",
                table_id=table_id,
                col_mappings={f"col_{i}": f"col_{i}" for i in range(len(hub_names))},
            )
        ],
        attributes=attrs or [],
        physical_hints=_HINTS,
    )


def _sat(
    name: str,
    parent_name: str,
    attrs: list[DraftField],
    *,
    sat_kind: str = "STANDARD",
    table_id: str = "tbl_main",
    cdks: list[str] | None = None,
    is_bitemporal: bool = True,
    applied_dts_col: str | None = "eff_dts",
    source_ids: list[str] | None = None,
) -> CertifiedSatelliteSpec:
    sids = source_ids or ["src_1"]
    return CertifiedSatelliteSpec(
        sat_name=name,
        sat_kind=sat_kind,  # type: ignore[arg-type]
        parent_name=parent_name,
        source_id=sids[0],
        source_table_id=table_id,
        source_bindings=[
            SourceBindingSpec(source_id=sid, table_id=table_id, col_mappings={}) for sid in sids
        ],
        is_bitemporal=is_bitemporal,
        applied_dts_col=applied_dts_col,
        child_dependent_keys=cdks or [],
        attributes=attrs,
        physical_hints=_HINTS,
    )


def _field(name: str, ltype: object = "UTF8_STRING") -> DraftField:
    return DraftField(name=name, logical_type=ltype, nullable=True, is_pii=False)  # type: ignore[arg-type]


def _col_prof(
    name: str,
    *,
    sql_type: str = "VARCHAR",
    is_pk: bool = False,
    null_ratio: float = 0.0,
    distinct_count_est: int = 100,
    surrogate_score: float = 0.0,
    format_shape: str = "MIXED",
    shape_stats: ColumnShapeStats | None = None,
) -> ColumnProfile:
    return ColumnProfile(
        col_name=name,
        sql_type=sql_type,
        nullable=null_ratio > 0,
        is_pk=is_pk,
        null_ratio=null_ratio,
        distinct_count_est=distinct_count_est,
        surrogate_score=surrogate_score,
        format_shape=format_shape,  # type: ignore[arg-type]
        shape_stats=shape_stats,
    )


def _base_ir(**kwargs: object) -> CertifiedVaultIR:
    defaults: dict[str, object] = {
        "project_id": "proj-test",
        "ontology_version": "1.0.0",
        "wave_number": 1,
    }
    defaults.update(kwargs)
    return CertifiedVaultIR(**defaults)  # type: ignore[arg-type]


def test_empty_ir_and_none_ontology_degrade_gracefully() -> None:
    ir = _base_ir()
    report = analyze_constraints(ir, profiles=(), ontology=None)
    assert report.risk_count == 0
    assert report.commitment_count == 0
    assert report.findings == []
    assert report.input_coverage.ratio == 0.0
    assert len(report.evo_guarantees) == 8
    assert report.horizon_summary.status == "EXPIRED_RUNTIME"
    assert set(report.by_blast_radius) == {
        "IRREVERSIBLE_REKEY",
        "NEW_STRUCTURE_REQUIRED",
        "DOWNSTREAM_QUERY_DEBT",
        "ADDITIVE_MITIGABLE",
    }
    assert all(v == 0 for v in report.by_blast_radius.values())


def test_constraints_spec_catalog() -> None:
    spec = get_constraints_spec()
    assert len(spec.domains) == 4
    assert len(spec.rules) == 13
    assert {r["rule_id"] for r in spec.rules} == {
        "CON-HUB-001",
        "CON-HUB-002",
        "CON-HUB-003",
        "CON-LNK-001",
        "CON-LNK-002",
        "CON-LNK-003",
        "CON-LNK-004",
        "CON-SAT-001",
        "CON-SAT-002",
        "CON-SAT-003",
        "CON-SAT-004",
        "CON-TYP-001",
        "CON-TYP-002",
    }
    assert len(spec.evo_catalog) == 8


def test_hub_rules_risk_and_commitment_and_precedence() -> None:
    ir = _base_ir(
        hubs=[
            _hub("hub_global", ["global_code"], key_tier="TIER_1_GLOBAL_STANDARD", table_id="t_g"),
            _hub("hub_local", ["local_id"], key_tier="TIER_3_LOCAL_SCOPED", table_id="t_l"),
            _hub("hub_seq", ["line_no"], key_tier="TIER_1_GLOBAL_STANDARD", table_id="t_seq"),
            _hub("hub_low_card", ["region_cd"], key_tier="TIER_1_GLOBAL_STANDARD", table_id="t_lc"),
            _hub("hub_comp", ["order_id", "line_no"], key_tier="TIER_1_GLOBAL_STANDARD", table_id="t_c"),
            _hub("hub_planned", ["planned_id"], key_tier="TIER_3_LOCAL_SCOPED", is_planned=True),
        ],
        satellites=[
            _sat(
                "sat_holding",
                "hub_global",
                [_field("isin"), _field("ont_bk_col"), _field("global_code"), _field("label")],
                table_id="t_sat",
            )
        ],
    )
    profiles = [
        SourceProfile(
            source_id="src_1",
            schema_fingerprint="fp1",
            table_count=2,
            tables=[
                TableProfile(
                    table_id="t_g",
                    table_name="t_g",
                    row_count_est=500,
                    columns=[_col_prof("global_code", is_pk=True, surrogate_score=0.2)],
                ),
                TableProfile(
                    table_id="t_lc",
                    table_name="t_lc",
                    row_count_est=1000,
                    columns=[_col_prof("region_cd", distinct_count_est=10, shape_stats=None)],
                ),
            ],
        )
    ]
    ont = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="test",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:test:holding",
                concept_name="Holding",
                description="Holding concept",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                attributes=[
                    ConceptAttribute(
                        name="ont_bk_col",
                        logical_type="UTF8_STRING",
                        sql_type_hint="VARCHAR",
                        nullable=False,
                        is_business_key=True,
                        is_pii=False,
                    )
                ],
                table_bindings=[
                    ConceptTableBinding(
                        source_id="src_1",
                        table_id="t_sat",
                        col_name="ont_bk_col",
                        attribute_name="ont_bk_col",
                    )
                ],
            )
        ],
    )

    rep1 = analyze_constraints(ir, profiles, ontology=ont)
    rep2 = analyze_constraints(ir, profiles, ontology=ont)
    assert [f.finding_id for f in rep1.findings] == [f.finding_id for f in rep2.findings]

    hub001_global = [f for f in rep1.findings if f.rule_id == "CON-HUB-001" and f.entity_name == "hub_global"]
    assert len(hub001_global) == 1
    assert hub001_global[0].kind == "COMMITMENT"
    assert hub001_global[0].severity == "INFO"

    hub001_local = [f for f in rep1.findings if f.rule_id == "CON-HUB-001" and f.entity_name == "hub_local"]
    assert hub001_local[0].kind == "RISK"
    assert hub001_local[0].related_verifier_rule_ids == ["DV-AP-003"]
    assert not any(f.entity_name == "hub_planned" for f in rep1.findings)

    hub002 = {f.attribute_name: f for f in rep1.findings if f.rule_id == "CON-HUB-002"}
    assert set(hub002) == {"isin", "ont_bk_col"}
    assert hub002["ont_bk_col"].signal_source == "ontology"
    assert hub002["isin"].signal_source == "lexical"

    hub003_entities = {f.entity_name: f for f in rep1.findings if f.rule_id == "CON-HUB-003"}
    assert set(hub003_entities) == {"hub_seq", "hub_low_card"}
    assert hub003_entities["hub_seq"].signal_source == "lexical"
    assert hub003_entities["hub_low_card"].signal_source == "profile"
    assert "hub_comp" not in hub003_entities


def test_link_rules_all_four_risk_and_commitment() -> None:
    ir = _base_ir(
        links=[
            _link("lnk_std", ["hub_a", "hub_b"], link_kind="STANDARD", is_nullable=False, table_id="t_std"),
            _link("lnk_mega", ["h1", "h2", "h3", "h4", "h5"], link_kind="STANDARD", is_nullable=False, table_id="t_mega"),
            _link("t_lnk_clean", ["hub_a", "hub_b"], link_kind="TRANSACTIONAL", is_nullable=False, table_id="t_tc"),
            _link("t_lnk_mut", ["hub_a", "hub_b"], link_kind="TRANSACTIONAL", is_nullable=False, table_id="t_tm"),
            _link("lnk_event", ["hub_a", "hub_b"], link_kind="STANDARD", is_nullable=None, table_id="t_ev"),
            _link("sal_orphan", ["hub_a", "hub_b"], link_kind="SAME_AS", is_nullable=False, table_id="t_sal1"),
            _link("sal_covered", ["hub_a", "hub_b"], link_kind="SAME_AS", is_nullable=False, table_id="t_sal2"),
        ],
        satellites=[
            _sat("sat_sal_cov", "sal_covered", [_field("confidence")], table_id="t_sal2")
        ],
    )
    profiles = [
        SourceProfile(
            source_id="src_1",
            schema_fingerprint="fp",
            table_count=2,
            tables=[
                TableProfile(
                    table_id="t_tm",
                    table_name="t_tm",
                    row_count_est=10,
                    columns=[_col_prof("order_status")],
                ),
                TableProfile(
                    table_id="t_ev",
                    table_name="t_ev",
                    row_count_est=10,
                    columns=[_col_prof("event_dts"), _col_prof("col_0", null_ratio=0.25)],
                ),
            ],
        )
    ]

    rep = analyze_constraints(ir, profiles)
    by_rule_ent = {(f.rule_id, f.entity_name): f for f in rep.findings}

    assert by_rule_ent[("CON-LNK-001", "lnk_std")].kind == "COMMITMENT"
    assert by_rule_ent[("CON-LNK-001", "lnk_mega")].kind == "RISK"
    assert by_rule_ent[("CON-LNK-002", "t_lnk_clean")].kind == "COMMITMENT"
    assert by_rule_ent[("CON-LNK-002", "t_lnk_mut")].kind == "RISK"
    assert by_rule_ent[("CON-LNK-002", "lnk_event")].kind == "RISK"
    assert by_rule_ent[("CON-LNK-003", "lnk_event")].kind == "RISK"
    assert by_rule_ent[("CON-LNK-003", "lnk_event")].signal_source == "profile"
    assert by_rule_ent[("CON-LNK-004", "sal_orphan")].kind == "RISK"
    assert ("CON-LNK-004", "sal_covered") not in by_rule_ent


def test_sat_rules_precedence_and_con_sat_004_filters() -> None:
    many_fields = [_field(f"col_{i}") for i in range(25)]
    ir = _base_ir(
        hubs=[
            _hub("hub_fanout", ["id1"]),
            _hub("hub_planned_fanout", ["id2"], is_planned=True),
            _hub("hub_mas_only", ["id3"]),
            _hub("hub_pitted", ["id4"]),
        ],
        links=[
            _link("lnk_timeline", ["hub_fanout", "hub_pitted"], link_kind="STANDARD", table_id="t_tl")
        ],
        satellites=[
            _sat("sat_clean", "hub_fanout", [_field("label")], is_bitemporal=False, applied_dts_col=None, table_id="t_clean"),
            _sat("sat_sas_prof", "hub_fanout", [_field("item_line_no")], table_id="t_sas"),
            _sat("sat_fat", "hub_fanout", many_fields, table_id="t_fat"),
            _sat("sat_mas1", "hub_mas_only", [_field("note")], sat_kind="MAS", cdks=["seq_no"], table_id="t_m1"),
            _sat("sat_mas2", "hub_mas_only", [_field("note2")], sat_kind="STANDARD", cdks=["seq_no"], table_id="t_m2"),
            _sat("sat_mas3", "hub_mas_only", [_field("note3")], table_id="t_m3"),
            _sat("sat_plan1", "hub_planned_fanout", [_field("a")], table_id="t_p1"),
            _sat("sat_plan2", "hub_planned_fanout", [_field("b")], table_id="t_p2"),
            _sat("sat_plan3", "hub_planned_fanout", [_field("c")], table_id="t_p3"),
            _sat("sat_pit1", "hub_pitted", [_field("a")], table_id="t_x1"),
            _sat("sat_pit2", "hub_pitted", [_field("b")], table_id="t_x2"),
            _sat("sat_pit3", "hub_pitted", [_field("c")], table_id="t_x3"),
        ],
        pit_bridges=[
            PitBridgeSpec(
                object_name="pit_pitted",
                object_kind="PIT",
                root_hub="hub_pitted",
                target_satellites_or_links=["sat_pit1", "sat_pit2", "sat_pit3"],
                grain_cols=["hk_pitted", "snapshot_dts"],
            )
        ],
        information_marts=[
            MartViewSpec(
                view_name="mart_fanout",
                root_entity="hub_fanout",
                joined_entities=["hub_fanout", "sat_clean", "sat_sas_prof", "sat_fat"],
                select_exprs={"id1": "hub_fanout.id1"},
            )
        ],
    )
    profiles = [
        SourceProfile(
            source_id="src_1",
            schema_fingerprint="fp",
            table_count=2,
            tables=[
                TableProfile(
                    table_id="t_sas",
                    table_name="t_sas",
                    row_count_est=100,
                    columns=[
                        _col_prof(
                            "item_line_no",
                            shape_stats=ColumnShapeStats(profiled_non_null_count=100, distinct_ratio=0.05),
                        )
                    ],
                ),
                TableProfile(
                    table_id="t_tl",
                    table_name="t_tl",
                    row_count_est=50,
                    columns=[_col_prof("effective_from")],
                ),
            ],
        )
    ]
    ont = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="test",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:test:clean",
                concept_name="Clean",
                description="Temporal override via ontology",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                attributes=[
                    ConceptAttribute(
                        name="label",
                        logical_type="UTF8_STRING",
                        sql_type_hint="VARCHAR",
                        nullable=True,
                        is_business_key=False,
                        is_pii=False,
                        temporal_role="valid_from",
                    )
                ],
                table_bindings=[
                    ConceptTableBinding(
                        source_id="src_1", table_id="t_clean", col_name="label", attribute_name="label"
                    )
                ],
            )
        ],
    )

    rep = analyze_constraints(ir, profiles, ontology=ont)
    sat001_prof = [f for f in rep.findings if f.rule_id == "CON-SAT-001" and f.entity_name == "sat_sas_prof"]
    assert sat001_prof[0].kind == "RISK"
    assert sat001_prof[0].signal_source == "profile"

    sat002_fat = [f for f in rep.findings if f.rule_id == "CON-SAT-002" and f.entity_name == "sat_fat"]
    assert sat002_fat[0].kind == "RISK"

    sat003_ont = [f for f in rep.findings if f.rule_id == "CON-SAT-003" and f.entity_name == "sat_clean"]
    assert sat003_ont[0].kind == "RISK"
    assert sat003_ont[0].signal_source == "ontology"

    sat003_lnk = [f for f in rep.findings if f.rule_id == "CON-SAT-003" and f.entity_name == "lnk_timeline"]
    assert sat003_lnk[0].kind == "RISK"

    sat004_entities = {f.entity_name for f in rep.findings if f.rule_id == "CON-SAT-004"}
    assert sat004_entities == {"hub_fanout", "mart_fanout"}


def test_type_rules_and_evo_guarantees_and_governance() -> None:
    ir = _base_ir(
        hubs=[_hub("hub_acct", ["acct_id"], key_tier="TIER_3_LOCAL_SCOPED")],
        satellites=[
            _sat(
                "sat_acct",
                "hub_acct",
                [
                    _field("qty_i32", "INT32"),
                    _field("amt_narrow", DecimalType(precision=12, scale=2)),
                    _field("amt_ok18", DecimalType(precision=18, scale=2)),
                    _field("amt_ok19", DecimalType(precision=19, scale=4)),
                    _field("count_i64", "INT64"),
                ],
            ),
            _sat("sat_pii", "hub_acct", [_field("ssn")], sat_kind="PII"),
        ],
        business_rule_sats=[
            BusinessRuleSatSpec(
                rule_id="bv-acct-1",
                sat_name="bv_sat_acct",
                parent_name="hub_acct",
                parent_hk_col="hk_acct",
                inputs=[
                    BusinessSatInputSpec(alias="h", entity_name="hub_acct", join_kind="ANCHOR"),
                    BusinessSatInputSpec(alias="s", entity_name="sat_acct", join_kind="LEFT"),
                ],
                computed_fields=[
                    BusinessComputedFieldSpec(
                        name="net_qty",
                        logical_type="INT64",
                        expr=ColRefExpr(source_alias="s", column_name="qty_i32"),
                    )
                ],
            )
        ],
        reference_tables=[
            RefTableSpec(
                ref_name="ref_status",
                enum_uri="urn:test:status",
                code_col="status_cd",
                label_col="status_lbl",
                codes={"A": "Active", "C": "Closed"},
            )
        ],
    )
    justs = [
        AntiPatternJustification(
            waiver_id="waiv-1",
            rule_id="DV-AP-003",
            entity_name="hub_acct",
            rationale="Legacy key accepted",
            actor="human",
        )
    ]
    assumptions = [
        HorizonAssumptionSpec(
            assumption_id="ha-1",
            brk_code="BRK-06",
            title="Precision accepted",
            notes="Max 10^9",
            steward_decision="ACCEPT",
        ),
        HorizonAssumptionSpec(
            assumption_id="ha-hq-v8-low-score",
            brk_code="BRK-01",
            title="Ignored low score ack",
            notes="Should not waive",
            steward_decision="ACCEPT",
        ),
    ]

    rep = analyze_constraints(ir, justifications=justs, horizon_assumptions=assumptions)
    typ001_cols = {f.attribute_name for f in rep.findings if f.rule_id == "CON-TYP-001"}
    assert typ001_cols == {"qty_i32", "amt_narrow"}
    assert all(f.governance_status == "ACCEPTED" and f.assumption_scope_tag == "legacy_brk_scope" for f in rep.findings if f.rule_id == "CON-TYP-001")
    assert not any(f.rule_id == "CON-HUB-002" and f.entity_name == "sat_pii" for f in rep.findings)

    typ002 = [f for f in rep.findings if f.rule_id == "CON-TYP-002"]
    assert len(typ002) == 1
    assert typ002[0].kind == "COMMITMENT"

    hub001 = [f for f in rep.findings if f.rule_id == "CON-HUB-001" and f.entity_name == "hub_acct"][0]
    assert hub001.governance_status == "WAIVED"
    assert hub001.waiver_id == "waiv-1"

    evo = {e.evo_id: e.applies_to_entities for e in rep.evo_guarantees}
    assert evo["EVO-01"] == ["sat_acct", "bv_sat_acct"]
    assert evo["EVO-05"] == ["sat_pii"]
    assert evo["EVO-02"] == ["hub_acct"]


def test_horizon_v8_digest_states_and_surface_priority() -> None:
    ir = _base_ir(
        hubs=[_hub("hub_a", ["a_id"])],
        satellites=[
            _sat(
                "sat_gap_lex",
                "hub_a",
                [_field("created_at"), _field("amt_19", DecimalType(precision=19, scale=2)), _field("amt_12", DecimalType(precision=12, scale=2))],
                is_bitemporal=False,
                applied_dts_col=None,
                table_id="t_lex",
            ),
            _sat(
                "sat_gap_ont",
                "hub_a",
                [_field("biz_period")],
                is_bitemporal=False,
                applied_dts_col=None,
                table_id="t_ont",
            ),
        ],
    )
    ir_sha = sha256_jcs(ir.model_dump(mode="json"))
    verdict = HorizonCriticVerdict(score=88, classification="REASONABLY_STABLE")

    assert evaluate_horizon_v8(ir, v8_run_id="r1", v8_verdict=verdict, v8_ir_sha256=ir_sha).status == "AVAILABLE"
    stale = evaluate_horizon_v8(ir, v8_run_id="r1", v8_verdict=verdict, v8_ir_sha256="0" * 64)
    assert stale.status == "STALE"
    assert stale.verdict is None
    assert evaluate_horizon_v8(ir, v8_run_id="r1", v8_verdict=verdict, v8_ir_sha256=ir_sha, wave_status="SEALED").status == "LOCKED_SEALED"
    assert evaluate_horizon_v8(ir, v8_run_id="r1").status == "NOT_RUN"
    assert evaluate_horizon_v8(ir).status == "EXPIRED_RUNTIME"

    rep_stale = analyze_constraints(ir, v8_run_id="r1", v8_verdict=verdict, v8_ir_sha256="bad")
    assert rep_stale.horizon_summary.status == "STALE"
    assert rep_stale.input_coverage.has_matched_v8_horizon is False

    ont = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="test",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:test:c1",
                concept_name="C1",
                description="Test",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                attributes=[
                    ConceptAttribute(
                        name="biz_period",
                        logical_type="DATE32",
                        sql_type_hint="DATE",
                        nullable=True,
                        is_business_key=False,
                        is_pii=False,
                        temporal_role="valid_at",
                    ),
                    ConceptAttribute(
                        name="alt_natural_code",
                        logical_type="UTF8_STRING",
                        sql_type_hint="VARCHAR",
                        nullable=False,
                        is_business_key=True,
                        is_pii=False,
                    ),
                ],
                table_bindings=[
                    ConceptTableBinding(source_id="src_1", table_id="t_ont", col_name="biz_period", attribute_name="biz_period"),
                    ConceptTableBinding(source_id="src_1", table_id="t_ont", col_name="alt_natural_code", attribute_name="alt_natural_code"),
                ],
            )
        ],
    )
    profiles = [
        SourceProfile(
            source_id="src_1",
            schema_fingerprint="fp",
            table_count=1,
            tables=[
                TableProfile(
                    table_id="t_ont",
                    table_name="t_ont",
                    row_count_est=10,
                    columns=[_col_prof("alt_natural_code"), _col_prof("other_isin", is_pk=True)],
                )
            ],
        )
    ]
    surf = scan_fragility_surface(ir, profiles, EvolutionLockSpec(wave_number=1), ont)
    assert surf.narrow_numeric_cols == ["sat_gap_lex.amt_12"]
    assert surf.bitemporal_gaps[0] == "sat_gap_ont"
    assert surf.candidate_alt_bks[0] == "t_ont.alt_natural_code"


def test_sat002_mixed_velocity_and_multisource_and_precedence_and_edge_cases() -> None:
    mixed_attrs = [_field("daily_price")] + [_field(f"attr_{i}_code") for i in range(10)]
    ir = _base_ir(
        hubs=[
            _hub("hub_surr", ["surr_id"], key_tier="TIER_1_GLOBAL_STANDARD", table_id="t_surr"),
        ],
        links=[
            _link("lnk_null_true", ["hub_surr", "hub_surr"], is_nullable=True, table_id="t_lt"),
            _link("lnk_null_zero", ["hub_surr", "hub_surr"], is_nullable=None, table_id="t_lz"),
        ],
        satellites=[
            _sat("sat_mixed_vel", "hub_surr", mixed_attrs, table_id="t_mv"),
            _sat(
                "sat_multisrc",
                "hub_surr",
                [_field("note")],
                table_id="t_ms",
                source_ids=["src_1", "src_2"],
            ),
            _sat(
                "sat_both",
                "hub_surr",
                [_field("item_line_no"), _field("effective_at")],
                is_bitemporal=False,
                applied_dts_col=None,
                table_id="t_both",
            ),
            _sat(
                "sat_neutral_bitemp",
                "hub_surr",
                [_field("plain_name")],
                is_bitemporal=False,
                applied_dts_col=None,
                table_id="t_plain",
            ),
        ],
    )
    profiles = [
        SourceProfile(
            source_id="src_1",
            schema_fingerprint="fp",
            table_count=4,
            tables=[
                TableProfile(
                    table_id="t_surr",
                    table_name="t_surr",
                    row_count_est=100,
                    columns=[_col_prof("surr_id", is_pk=True, surrogate_score=0.80)],
                ),
                TableProfile(
                    table_id="t_mv",
                    table_name="t_mv",
                    row_count_est=500_000,
                    columns=[_col_prof("daily_price")],
                ),
                TableProfile(
                    table_id="t_lz",
                    table_name="t_lz",
                    row_count_est=100,
                    columns=[_col_prof("col_0", null_ratio=0.0), _col_prof("col_1", null_ratio=0.0)],
                ),
                TableProfile(
                    table_id="t_both",
                    table_name="t_both",
                    row_count_est=100,
                    columns=[
                        _col_prof(
                            "item_line_no",
                            shape_stats=ColumnShapeStats(profiled_non_null_count=100, distinct_ratio=0.05),
                        ),
                        _col_prof(
                            "effective_at",
                            sql_type="TIMESTAMP",
                            format_shape="ISO_TIMESTAMP",
                        ),
                    ],
                ),
            ],
        )
    ]
    ont = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="test",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:test:both",
                concept_name="Both",
                description="Ontology overrides profile signals",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                governance_tags=["multi_active"],
                attributes=[
                    ConceptAttribute(
                        name="item_line_no",
                        logical_type="INT64",
                        sql_type_hint="BIGINT",
                        nullable=False,
                        is_business_key=False,
                        is_pii=False,
                    ),
                    ConceptAttribute(
                        name="effective_at",
                        logical_type="TIMESTAMP_UTC_US",
                        sql_type_hint="TIMESTAMP",
                        nullable=False,
                        is_business_key=False,
                        is_pii=False,
                        temporal_role="valid_from",
                    ),
                ],
                table_bindings=[
                    ConceptTableBinding(
                        source_id="src_1",
                        table_id="t_both",
                        col_name="item_line_no",
                        attribute_name="item_line_no",
                    ),
                    ConceptTableBinding(
                        source_id="src_1",
                        table_id="t_both",
                        col_name="effective_at",
                        attribute_name="effective_at",
                    ),
                ],
            )
        ],
    )

    rep_prof_only = analyze_constraints(ir, profiles, ontology=None)
    by_re_prof = {(f.rule_id, f.entity_name): f for f in rep_prof_only.findings}
    assert by_re_prof[("CON-HUB-001", "hub_surr")].kind == "RISK"
    assert by_re_prof[("CON-HUB-001", "hub_surr")].signal_source == "profile"
    assert by_re_prof[("CON-SAT-002", "sat_mixed_vel")].kind == "RISK"
    assert by_re_prof[("CON-SAT-002", "sat_mixed_vel")].signal_source == "profile"
    assert by_re_prof[("CON-SAT-002", "sat_multisrc")].kind == "RISK"
    assert by_re_prof[("CON-SAT-001", "sat_both")].signal_source == "profile"
    assert by_re_prof[("CON-SAT-003", "sat_both")].signal_source == "profile"
    assert by_re_prof[("CON-SAT-003", "sat_neutral_bitemp")].kind == "COMMITMENT"
    assert by_re_prof[("CON-LNK-003", "lnk_null_true")].kind == "RISK"
    assert by_re_prof[("CON-LNK-003", "lnk_null_true")].signal_source == "structural"
    assert ("CON-LNK-003", "lnk_null_zero") not in by_re_prof

    rep_ont = analyze_constraints(ir, profiles, ontology=ont)
    by_re_ont = {(f.rule_id, f.entity_name): f for f in rep_ont.findings}
    assert by_re_ont[("CON-SAT-001", "sat_both")].signal_source == "ontology"
    assert by_re_ont[("CON-SAT-003", "sat_both")].signal_source == "ontology"

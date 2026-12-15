"""Unit tests for Layer-2 6-pillar scoring engine (`src/opendv/scoring/`)."""

from __future__ import annotations

import pytest

from opendv.constraints import analyze_constraints
from opendv.models._project_staging import HorizonAssumptionSpec
from opendv.models._vault_ir_z1_z3 import PhysicalLayoutHints
from opendv.models.diagnostics import (
    AntiPatternJustification,
    HorizonCriticVerdict,
    IRProverReport,
    RealDataRuleResult,
    VerifierDiagnostic,
)
from opendv.models.json_hasher import sha256_jcs
from opendv.models.ontology import GraphAOntology
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import BusinessKeyPart, DraftField
from opendv.models.vault_ir_certified import (
    CertifiedHubSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
)
from opendv.models.vault_signals import build_vault_signal_index
from opendv.scoring import evaluate_model_score, get_score_spec

_HINTS = PhysicalLayoutHints()


def _hub(name: str, bk: str, *, key_tier: str = "TIER_1_GLOBAL_STANDARD") -> CertifiedHubSpec:
    return CertifiedHubSpec(
        hub_name=name,
        key_tier=key_tier,  # type: ignore[arg-type]
        business_keys=[
            BusinessKeyPart(
                table_id="t1",
                col_name=bk,
                source_id="s1",
                key_tier=key_tier,  # type: ignore[arg-type]
                bkcc_value="GLOBAL" if key_tier == "TIER_1_GLOBAL_STANDARD" else "S1",
            )
        ],
        physical_hints=_HINTS,
    )


def _sat(name: str, parent: str, attrs: list[str]) -> CertifiedSatelliteSpec:
    return CertifiedSatelliteSpec(
        sat_name=name,
        sat_kind="STANDARD",
        parent_name=parent,
        source_id="s1",
        source_table_id="t1",
        is_bitemporal=True,
        applied_dts_col="eff_dts",
        attributes=[
            DraftField(name=a, logical_type="UTF8_STRING", nullable=True, is_pii=False)
            for a in attrs
        ],
        physical_hints=_HINTS,
    )


def _ir(**kwargs: object) -> CertifiedVaultIR:
    defaults: dict[str, object] = {
        "project_id": "proj-score",
        "ontology_version": "1.0.0",
        "wave_number": 1,
    }
    defaults.update(kwargs)
    return CertifiedVaultIR(**defaults)  # type: ignore[arg-type]


def _profiles() -> list[SourceProfile]:
    return [
        SourceProfile(
            source_id="s1",
            schema_fingerprint="fp",
            table_count=1,
            tables=[
                TableProfile(
                    table_id="t1",
                    table_name="t1",
                    row_count_est=100,
                    columns=[
                        ColumnProfile(
                            col_name="acct_id",
                            sql_type="VARCHAR",
                            nullable=False,
                            is_pk=True,
                            null_ratio=0.0,
                            distinct_count_est=100,
                        )
                    ],
                )
            ],
        )
    ]


def test_empty_ir_returns_zero_incomplete() -> None:
    ir = _ir()
    idx = build_vault_signal_index(ir)
    con = analyze_constraints(ir)
    rep = evaluate_model_score(ir, idx, con)
    assert rep.overall_score == 0.0
    assert rep.grade == "INCOMPLETE"
    assert all(p.status in ("NOT_APPLICABLE", "NOT_EVALUATED") for p in rep.pillars)


def test_score_spec_shape() -> None:
    spec = get_score_spec()
    assert len(spec.pillars) == 6
    assert sum(p["weight"] for p in spec.pillars) == pytest.approx(1.0)
    assert sum(spec.coverage_weights.values()) == pytest.approx(1.0)
    assert spec.blocker_cap == 74.0


def test_deduplication_max_penalty_and_non_overlapping_retention() -> None:
    ir = _ir(
        hubs=[_hub("hub_a", "acct_id", key_tier="TIER_3_LOCAL_SCOPED")],
        satellites=[_sat("sat_a", "hub_a", ["label"])],
    )
    con = analyze_constraints(ir)
    # DV-AP-003 (WARN=8.0) overlaps CON-HUB-001 (HIGH=15.0) -> max(15.0, 8.0) = 15.0
    # DV-AP-001 (WARN=8.0) & DV-STR-001 (ERROR=15.0) are distinct non-overlapping VERIFIER:* keys
    diags = [
        VerifierDiagnostic(
            gate="V6b",
            rule_id="DV-AP-003",
            severity="WARN",
            entity_name="hub_a",
            waivable=True,
            message="Weak tier",
        ),
        VerifierDiagnostic(
            gate="V6b",
            rule_id="DV-AP-001",
            severity="WARN",
            entity_name="hub_a",
            waivable=True,
            message="Prefix",
        ),
        VerifierDiagnostic(
            gate="V1",
            rule_id="DV-STR-001",
            severity="ERROR",
            entity_name="hub_a",
            waivable=False,
            message="Structural error",
        ),
    ]
    idx = build_vault_signal_index(ir)
    rep = evaluate_model_score(ir, idx, con, diags, has_symbolic_verifier=True)

    hub_key_deds = [
        d for d in rep.deductions if d.entity_name == "hub_a" and d.defect_family == "HUB_KEY_TIER"
    ]
    assert len(hub_key_deds) == 1
    assert hub_key_deds[0].points_deducted == 15.0
    assert set(hub_key_deds[0].related_rule_ids) == {"CON-HUB-001", "DV-AP-003"}

    verifier_keys = {d.defect_family for d in rep.deductions if d.entity_name == "hub_a"}
    assert {"HUB_KEY_TIER", "VERIFIER:DV-AP-001", "VERIFIER:DV-STR-001"} <= verifier_keys

    # EntityScore weighted mean across owning active pillars for hub (structural_purity 0.25, evolution 0.25, temporal_query 0.10):
    # structural_purity on hub_a: 100 - (8 + 15) = 77.0
    # evolution on hub_a: 100 - 15 = 85.0
    # temporal_query on hub_a: 100.0
    # Weighted mean = (0.25*77 + 0.25*85 + 0.10*100) / 0.60 = 50.5 / 0.60 = 84.17
    hub_es = [es for es in rep.entity_scores if es.entity_name == "hub_a"][0]
    assert hub_es.score == 84.17
    assert hub_es.highest_severity == "HIGH"


def test_virtual_slots_do_not_inflate_applicable_entities() -> None:
    ir = _ir(hubs=[_hub("hub_a", "acct_id")])
    diags = [
        VerifierDiagnostic(
            gate="V6b",
            rule_id="ONT-AP-001",
            severity="WARN",
            entity_name="CustomerConcept",
            concept_uri="urn:test:cust",
            waivable=True,
            message="Prefix on concept",
        ),
        VerifierDiagnostic(
            gate="V4",
            rule_id="REDACTED_PLACEHOLDER_LEAK",
            severity="BLOCKER",
            entity_name="VaultSchemaIR",
            waivable=False,
            message="Placeholder leak",
        ),
    ]
    con = analyze_constraints(ir, verifier_diagnostics=diags, has_symbolic_verifier=True)
    idx = build_vault_signal_index(ir)
    rep = evaluate_model_score(ir, idx, con, diags, has_symbolic_verifier=True)

    sp = [p for p in rep.pillars if p.pillar == "structural_purity"][0]
    au = [p for p in rep.pillars if p.pillar == "auditability"][0]
    assert sp.applicable_entities == 1
    assert sp.score == 92.0  # 100 - 8 on _concept:urn:test:cust
    assert au.applicable_entities == 0
    assert au.status == "SCORED"
    assert au.score == 75.0  # 100 - 25 on _vault_global without inflating applicable_entities
    assert [es.entity_name for es in rep.entity_scores] == ["hub_a"]
    assert "_concept:urn:test:cust" in {d.entity_name for d in rep.deductions}
    assert "_vault_global" in {d.entity_name for d in rep.deductions}


def test_coverage_tiers_stateless_a_provisional_and_incomplete() -> None:
    ir = _ir(
        hubs=[_hub("hub_a", "acct_id")],
        satellites=[_sat("sat_a", "hub_a", ["label"])],
    )
    profs = _profiles()
    ont = GraphAOntology(ontology_version="1.0.0", domain_namespace="test")
    idx = build_vault_signal_index(ir, profs, ont)

    # Stateless complete: profiles (0.30) + ontology (0.30) + symbolic (0.25) = 0.85 -> Grade A
    con_stateless = analyze_constraints(ir, profs, ontology=ont, has_symbolic_verifier=True)
    rep_a = evaluate_model_score(ir, idx, con_stateless, has_symbolic_verifier=True)
    assert rep_a.input_coverage.ratio == 0.85
    assert rep_a.input_coverage.missing_inputs == ["v6_prover", "v8_horizon"]
    assert rep_a.grade == "A"
    assert rep_a.overall_score == 100.0

    # Provisional tier: profiles (0.30) + symbolic (0.25) = 0.55 -> score 100 caps to PROVISIONAL_B
    con_prov = analyze_constraints(ir, profs, ontology=None, has_symbolic_verifier=True)
    rep_prov = evaluate_model_score(
        ir, build_vault_signal_index(ir, profs), con_prov, has_symbolic_verifier=True
    )
    assert rep_prov.input_coverage.ratio == 0.55
    assert rep_prov.grade == "PROVISIONAL_B"

    # Incomplete tier: profiles only (0.30 < 0.50) -> INCOMPLETE
    con_inc = analyze_constraints(ir, profs, ontology=None, has_symbolic_verifier=False)
    rep_inc = evaluate_model_score(
        ir, build_vault_signal_index(ir, profs), con_inc, has_symbolic_verifier=False
    )
    assert rep_inc.input_coverage.ratio == 0.30
    assert rep_inc.grade == "INCOMPLETE"


def test_blocker_cap_and_waiver_raw_score_and_remediation_clusters() -> None:
    ir = _ir(
        hubs=[_hub("hub_a", "acct_id", key_tier="TIER_3_LOCAL_SCOPED")],
        satellites=[
            _sat("sat_a", "hub_a", ["label"]),
            CertifiedSatelliteSpec(
                sat_name="sat_bitemp",
                sat_kind="STANDARD",
                parent_name="hub_a",
                source_id="s1",
                source_table_id="t1",
                is_bitemporal=False,
                applied_dts_col=None,
                attributes=[
                    DraftField(
                        name="effective_at",
                        logical_type="TIMESTAMP_UTC_US",
                        nullable=True,
                        is_pii=False,
                    )
                ],
                physical_hints=_HINTS,
            ),
        ],
    )
    profs = _profiles()
    ont = GraphAOntology(ontology_version="1.0.0", domain_namespace="test")
    idx = build_vault_signal_index(ir, profs, ont)

    blocker_diag = VerifierDiagnostic(
        gate="V2",
        rule_id="DV-COL-003",
        severity="BLOCKER",
        entity_name="hub_a",
        waivable=False,
        message="Hash key broken",
    )
    con = analyze_constraints(ir, profs, ontology=ont, has_symbolic_verifier=True)
    rep_blocked = evaluate_model_score(
        ir, idx, con, [blocker_diag], has_symbolic_verifier=True
    )
    assert rep_blocked.overall_score <= 74.0
    assert rep_blocked.grade == "C"
    assert rep_blocked.caps_applied == ["BLOCKER_CAP:DV-COL-003"]
    assert rep_blocked.remediation_clusters[0].recoverable_points == 25.0

    # Governed score with waiver + HorizonAssumptionSpec
    justs = [
        AntiPatternJustification(
            waiver_id="w1",
            rule_id="DV-AP-003",
            entity_name="hub_a",
            rationale="Approved",
            actor="human",
        )
    ]
    assumptions = [
        HorizonAssumptionSpec(
            assumption_id="ha1",
            brk_code="BRK-07",
            title="Accepted bitemporal",
            notes="Legacy",
            steward_decision="ACCEPT",
        )
    ]
    con_gov = analyze_constraints(
        ir, profs, ontology=ont, justifications=justs, horizon_assumptions=assumptions, has_symbolic_verifier=True
    )
    rep_gov = evaluate_model_score(
        ir,
        idx,
        con_gov,
        justifications=justs,
        horizon_assumptions=assumptions,
        has_symbolic_verifier=True,
    )
    assert rep_gov.waived_count == 1
    assert rep_gov.accepted_count == 1
    assert rep_gov.legacy_brk_scope_count == 1
    assert rep_gov.overall_score == 100.0
    assert rep_gov.raw_score_before_waivers is not None
    assert rep_gov.raw_score_before_waivers < 100.0

    rep_raw = evaluate_model_score(
        ir,
        idx,
        con_gov,
        justifications=justs,
        horizon_assumptions=assumptions,
        has_symbolic_verifier=True,
        ignore_waivers=True,
    )
    assert rep_raw.overall_score == rep_gov.raw_score_before_waivers
    assert rep_raw.raw_score_before_waivers is None


def test_verification_pillar_partial_and_scored_and_jcs_determinism() -> None:
    ir = _ir(
        hubs=[_hub("hub_a", "acct_id")],
        satellites=[_sat("sat_a", "hub_a", ["label"])],
    )
    ir_sha = sha256_jcs(ir.model_dump(mode="json"))
    profs = _profiles()
    ont = GraphAOntology(ontology_version="1.0.0", domain_namespace="test")
    idx = build_vault_signal_index(ir, profs, ont)

    prover = IRProverReport(
        dyn_results={"DV-DYN-001": True, "DV-DYN-002": False},
        ast_violations=[],
        empirical_smells=[],
        counterexamples=[],
        real_data_proof_results={
            "DV-DYN-001": RealDataRuleResult(status="PASS_FULL", detail="ok"),
            "DV-DYN-002": RealDataRuleResult(status="FAIL", detail="fail"),
            "DV-DYN-003": RealDataRuleResult(status="SKIPPED_PARTIAL_SAMPLE", detail="skip"),
            "DV-DYN-004": RealDataRuleResult(status="DISABLED_BY_USER", detail="off"),
        },
    )
    verdict = HorizonCriticVerdict(score=80, classification="NEEDS_STEER")

    con = analyze_constraints(
        ir,
        profs,
        ontology=ont,
        v8_run_id="r1",
        v8_verdict=verdict,
        v8_ir_sha256=ir_sha,
        has_symbolic_verifier=True,
        prover_matched_sha=True,
    )
    rep = evaluate_model_score(
        ir, idx, con, prover_report=prover, has_symbolic_verifier=True
    )
    p6 = [p for p in rep.pillars if p.pillar == "verification"][0]
    assert p6.status == "SCORED"
    # 70 * 1.0 + 20 * 0.5 + 10 * 0.8 = 88.0
    assert p6.score == 88.0
    assert rep.input_coverage.ratio == 1.0
    assert sha256_jcs(rep.model_dump(mode="json")) == sha256_jcs(
        evaluate_model_score(ir, idx, con, prover_report=prover, has_symbolic_verifier=True).model_dump(
            mode="json"
        )
    )


def test_cross_role_deductions_non_waivable_blocker_and_partial_p6() -> None:
    ir = _ir(
        hubs=[_hub("hub_a", "acct_id")],
        satellites=[
            CertifiedSatelliteSpec(
                sat_name="mas_items",
                sat_kind="MAS",
                parent_name="hub_a",
                source_id="s1",
                source_table_id="t1",
                is_bitemporal=True,
                applied_dts_col="eff_dts",
                child_dependent_keys=["line_no"],
                attributes=[
                    DraftField(name="isin", logical_type="UTF8_STRING", nullable=False, is_pii=False)
                ],
                physical_hints=_HINTS,
            )
        ],
    )
    profs = _profiles()
    ont = GraphAOntology(ontology_version="1.0.0", domain_namespace="test")
    idx = build_vault_signal_index(ir, profs, ont)

    # Cross-role diagnostics:
    # - CON-HUB-002 (MEDIUM=8.0) lands on mas_items (role="mas", not in evolution owned roles)
    # - DV-COL-002 (ERROR=15.0) lands on hub_a (role="hub", not in auditability owned roles)
    # - DV-AP-009 (WARN=8.0) lands on hub_a (role="hub", not in volatility_privacy; ACCEPTED via BRK-08)
    # Non-waivable DV-STR-021 BLOCKER must stay ACTIVE despite HorizonAssumptionSpec(BRK-08, ACCEPT)
    diags = [
        VerifierDiagnostic(
            gate="V1",
            rule_id="DV-COL-002",
            severity="ERROR",
            entity_name="hub_a",
            waivable=False,
            message="System metadata leak",
        ),
        VerifierDiagnostic(
            gate="V6b",
            rule_id="DV-AP-009",
            severity="WARN",
            entity_name="hub_a",
            waivable=True,
            message="Sensitive BK",
        ),
        VerifierDiagnostic(
            gate="V1",
            rule_id="DV-STR-021",
            severity="BLOCKER",
            entity_name="mas_items",
            waivable=False,
            message="Unisolated PII",
        ),
    ]
    assumptions = [
        HorizonAssumptionSpec(
            assumption_id="ha-brk08",
            brk_code="BRK-08",
            title="Attempted PII accept",
            notes="Must not waive non-waivable DV-STR-021",
            steward_decision="ACCEPT",
        )
    ]
    prover_partial = IRProverReport(
        dyn_results={"DV-DYN-001": True, "DV-DYN-002": True, "DV-DYN-003": False},
        ast_violations=[],
        empirical_smells=[],
        counterexamples=[],
        real_data_proof_results={
            "DV-DYN-001": RealDataRuleResult(status="PASS_FULL", detail="ok"),
            "DV-DYN-002": RealDataRuleResult(status="PASS_SAMPLE_BOUNDED", detail="ok"),
            "DV-DYN-003": RealDataRuleResult(status="FAIL", detail="fail"),
            "DV-DYN-004": RealDataRuleResult(status="SKIPPED_PARTIAL_SAMPLE", detail="skip"),
        },
    )
    con = analyze_constraints(
        ir,
        profs,
        ontology=ont,
        horizon_assumptions=assumptions,
        verifier_diagnostics=diags,
        has_symbolic_verifier=True,
        prover_matched_sha=True,
    )
    rep = evaluate_model_score(
        ir,
        idx,
        con,
        diags,
        prover_report=prover_partial,
        horizon_assumptions=assumptions,
        has_symbolic_verifier=True,
    )

    by_ent = {es.entity_name: es for es in rep.entity_scores}
    assert "auditability" in by_ent["hub_a"].pillar_scores
    assert by_ent["hub_a"].pillar_scores["auditability"] == 85.0
    assert "volatility_privacy" in by_ent["hub_a"].pillar_scores
    assert by_ent["hub_a"].pillar_scores["volatility_privacy"] == 100.0
    assert by_ent["hub_a"].score < 100.0
    assert by_ent["hub_a"].raw_score_before_waivers is not None
    assert by_ent["hub_a"].raw_score_before_waivers < by_ent["hub_a"].score
    assert "evolution" in by_ent["mas_items"].pillar_scores
    assert by_ent["mas_items"].pillar_scores["evolution"] == 92.0
    au_p = [p for p in rep.pillars if p.pillar == "auditability"][0]
    assert au_p.applicable_entities == 1
    assert au_p.status == "SCORED"
    assert au_p.score == 85.0

    # DV-STR-021 stays ACTIVE and triggers Blocker cap; DV-AP-009 was ACCEPTED by BRK-08
    deds_by_rule = {d.rule_id: d for d in rep.deductions}
    assert deds_by_rule["DV-STR-021"].governance_status == "ACTIVE"
    assert deds_by_rule["DV-STR-021"].points_deducted == 25.0
    assert deds_by_rule["DV-AP-009"].governance_status == "ACCEPTED"
    assert rep.caps_applied == ["BLOCKER_CAP:DV-STR-021"]
    assert rep.overall_score <= 74.0

    p6 = [p for p in rep.pillars if p.pillar == "verification"][0]
    assert p6.status == "PARTIAL"
    assert p6.score is not None
    # 70 * (58/60) + 20 * (2/3) re-normalized over 90 -> 90.0
    assert p6.score == pytest.approx(90.0, abs=0.05)

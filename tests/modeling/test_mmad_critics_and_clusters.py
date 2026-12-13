"""Slice 1.4 TDD tests: Anti-sycophancy M-MAD V7/V8 critics, waiver firewall, >80-entity clusters, and cross-provider pairing."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from opendv.modeling import (
    DVModelingRequest,
    ModelingPreferences,
    ModelingTurnRequest,
    ModelingTurnResult,
    audit_v6b_justifications,
    model_vault,
    run_v7_semantic_critic,
    run_v8_horizon_critic,
)
from opendv.modeling._prompt_helpers import _compact_ir
from opendv.modeling.critics import evaluate_v7_and_v6b
from opendv.modeling.ports import ModelingEventSink, ModelingScoutDispatcher
from opendv.modeling.prompts import build_v7_prompt
from opendv.models.diagnostics import (
    AntiPatternJustification,
    VerifierDiagnostic,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.modeling_decisions import ProjectModelingDecision
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptTableBinding,
    GraphAOntology,
)
from opendv.models.policy import CEGAR_POLICY_SPECS, HarnessBudget
from opendv.models.project import HarnessProvider, WorkspaceSettings
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import (
    BusinessKeyPart,
    ColumnTriageEntry,
    DraftField,
    DraftHubSpec,
    DraftSatelliteSpec,
    DraftSourceBinding,
    DraftVaultIR,
    LinkParticipantSpec,
)
from opendv.models.vault_ir_certified import (
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    PhysicalLayoutHints,
    SourceBindingSpec,
)
from opendv.models.wire_dtos_vault import HorizonCriticVerdict, SemanticCriticVerdict
from opendv.service.secrets import KeyringSecretStore
from opendv.storage import DuckDbProverAdapter
from opendv.verifier import run_l1_codemods
from opendv.verifier.ports import VerifierContext, VerifierReport
from tests.helpers import InMemoryKeyringBackend


class _RecordingModelingPort:
    """Mock-free protocol implementation of Layer-3 ModelingHarnessPort for critic routing tests."""

    def __init__(
        self,
        *,
        provider: HarnessProvider,
        model_id: str,
        responder: Callable[[ModelingTurnRequest], Any],
    ) -> None:
        self._provider = provider
        self._model_id = model_id
        self._responder = responder
        self.requests: list[ModelingTurnRequest] = []

    @property
    def provider_name(self) -> HarnessProvider:
        return self._provider

    async def run_turn(
        self,
        request: Any,
        *,
        event_sink: ModelingEventSink | None = None,
        scout_dispatcher: ModelingScoutDispatcher | None = None,
    ) -> ModelingTurnResult:
        _ = (event_sink, scout_dispatcher)
        req = (
            request
            if isinstance(request, ModelingTurnRequest)
            else ModelingTurnRequest.model_validate(request)
        )
        self.requests.append(req)
        payload = self._responder(req)
        if isinstance(payload, ModelingTurnResult):
            return payload
        text_out = (
            payload.model_dump_json()
            if hasattr(payload, "model_dump_json")
            else json.dumps(payload)
        )
        return ModelingTurnResult(
            agent_id=req.agent_id,
            provider=self._provider,
            model_id=self._model_id,
            text_output=text_out,
            structured_output=payload,
            turns_used=1,
            input_tokens=150,
            output_tokens=75,
            total_tokens=225,
            token_count_source="reported",
        )


def _make_col(
    name: str,
    sql_type: str = "VARCHAR",
    *,
    is_pk: bool = False,
    pii_tags: list[str] | None = None,
) -> ColumnProfile:
    return ColumnProfile(
        col_name=name,
        sql_type=sql_type,
        nullable=not is_pk,
        is_pk=is_pk,
        pk_ord=1 if is_pk else None,
        null_ratio=0.0,
        distinct_count_est=50,
        pii_tags=list(pii_tags or ()),
    )


def _build_small_modeling_fixture() -> tuple[list[SourceProfile], GraphAOntology, DraftVaultIR]:
    tid = "src_am:public.accounts"
    profile = SourceProfile(
        source_id="src_am",
        schema_fingerprint="fp_am_slice14",
        table_count=1,
        tables=[
            TableProfile(
                table_id=tid,
                table_name="accounts",
                row_count_est=50,
                columns=[
                    _make_col("account_code", is_pk=True),
                    _make_col("legal_title"),
                ],
                best_non_surrogate_bk_candidate_col="account_code",
                best_non_surrogate_bk_uniqueness_ratio=1.0,
            )
        ],
    )
    ontology = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="asset_management",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:am:Account",
                concept_name="Account",
                description="Managed institutional account.",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                bkcc_default="IBOR",
                table_bindings=[
                    ConceptTableBinding(
                        source_id="src_am",
                        table_id=tid,
                        col_name="account_code",
                    )
                ],
            )
        ],
    )
    draft = DraftVaultIR(
        project_id="proj-slice14",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[
            DraftHubSpec(
                hub_name="hub_account",
                key_tier="TIER_2_ENTERPRISE_SOR",
                business_keys=[
                    BusinessKeyPart(
                        table_id=tid,
                        col_name="account_code",
                        source_id="src_am",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="IBOR",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="src_am",
                        table_id=tid,
                        col_mappings={"account_code": "account_code"},
                    )
                ],
            )
        ],
        satellites=[
            DraftSatelliteSpec(
                sat_name="sat_account_core",
                sat_kind="STANDARD",
                parent_name="hub_account",
                source_bindings=[
                    DraftSourceBinding(
                        source_id="src_am",
                        table_id=tid,
                        col_mappings={"legal_title": "legal_title"},
                    )
                ],
                attributes=[
                    DraftField(
                        name="legal_title",
                        logical_type="UTF8_STRING",
                        nullable=False,
                        is_pii=False,
                    )
                ],
            )
        ],
        column_triage=[
            ColumnTriageEntry(
                table_id=tid,
                col_name="account_code",
                disposition="MODELED",
                target_ref="hub_account",
                rationale="",
            ),
            ColumnTriageEntry(
                table_id=tid,
                col_name="legal_title",
                disposition="MODELED",
                target_ref="sat_account_core",
                rationale="",
            ),
        ],
    )
    return [profile], ontology, draft


def _build_large_114_entity_vault() -> tuple[
    CertifiedVaultIR,
    list[SourceProfile],
    GraphAOntology,
    VerifierReport,
]:
    """Construct a 114-entity CertifiedVaultIR (30 Hubs + 24 Links + 60 Satellites) with a defect at entity #105."""
    tables: list[TableProfile] = []
    concepts: list[CanonicalBusinessConcept] = []
    hubs: list[CertifiedHubSpec] = []
    links: list[CertifiedLinkSpec] = []
    sats: list[CertifiedSatelliteSpec] = []

    for idx in range(30):
        tid = f"src_scale:public.entity_{idx:02d}"
        bk_col = f"entity_{idx:02d}_code"
        tables.append(
            TableProfile(
                table_id=tid,
                table_name=f"entity_{idx:02d}",
                row_count_est=200,
                columns=[
                    _make_col(bk_col, is_pk=True),
                    _make_col("attr_alpha"),
                    _make_col(
                        "tax_ssn" if idx == 25 else "attr_beta",
                        pii_tags=["DIRECT_ID_SSN"] if idx == 25 else [],
                    ),
                ],
                best_non_surrogate_bk_candidate_col=bk_col,
                best_non_surrogate_bk_uniqueness_ratio=1.0,
            )
        )
        concepts.append(
            CanonicalBusinessConcept(
                concept_uri=f"urn:opendv:scale:Entity{idx:02d}",
                concept_name=f"Entity{idx:02d}",
                description=f"Domain entity {idx:02d}",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                bkcc_default="ERP",
                table_bindings=[
                    ConceptTableBinding(source_id="src_scale", table_id=tid, col_name=bk_col)
                ],
            )
        )
        hname = f"hub_entity_{idx:02d}"
        hubs.append(
            CertifiedHubSpec(
                hub_name=hname,
                key_tier="TIER_2_ENTERPRISE_SOR",
                business_keys=[
                    BusinessKeyPart(
                        table_id=tid,
                        col_name=bk_col,
                        source_id="src_scale",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="ERP",
                    )
                ],
                source_bindings=[
                    SourceBindingSpec(
                        source_id="src_scale",
                        table_id=tid,
                        col_mappings={bk_col: bk_col},
                    )
                ],
                physical_hints=PhysicalLayoutHints(),
            )
        )

        # Two satellites per hub -> 60 satellites total.
        # Core entity ordering: 30 hubs (0..29) + 24 links (30..53) + 60 sats (54..113).
        # idx == 25 second satellite lands at global entity index 30 + 24 + (25 * 2 + 1) = 105!
        sats.append(
            CertifiedSatelliteSpec(
                sat_name=f"sat_entity_{idx:02d}_core",
                sat_kind="STANDARD",
                parent_name=hname,
                source_id="src_scale",
                source_table_id=tid,
                source_bindings=[
                    SourceBindingSpec(
                        source_id="src_scale",
                        table_id=tid,
                        col_mappings={"attr_alpha": "attr_alpha"},
                    )
                ],
                attributes=[
                    DraftField(
                        name="attr_alpha",
                        logical_type="UTF8_STRING",
                        nullable=False,
                        is_pii=False,
                    )
                ],
                physical_hints=PhysicalLayoutHints(),
            )
        )
        is_tail_defect = idx == 25
        sec_sat_name = "sat_entity_25_pii_tail_105" if is_tail_defect else f"sat_entity_{idx:02d}_aux"
        sec_col = "tax_ssn" if is_tail_defect else "attr_beta"
        sats.append(
            CertifiedSatelliteSpec(
                sat_name=sec_sat_name,
                sat_kind="STANDARD",
                parent_name=hname,
                source_id="src_scale",
                source_table_id=tid,
                source_bindings=[
                    SourceBindingSpec(
                        source_id="src_scale",
                        table_id=tid,
                        col_mappings={sec_col: sec_col},
                    )
                ],
                attributes=[
                    DraftField(
                        name=sec_col,
                        logical_type="UTF8_STRING",
                        nullable=False,
                        is_pii=is_tail_defect,
                    )
                ],
                physical_hints=PhysicalLayoutHints(),
            )
        )

    for l_idx in range(24):
        left_hub = f"hub_entity_{l_idx:02d}"
        # Connect across distant hubs on link 23 (hub_entity_01 <-> hub_entity_25) to force 1-hop boundary stubs
        right_hub = "hub_entity_25" if l_idx == 23 else f"hub_entity_{(l_idx + 1):02d}"
        tid = f"src_scale:public.entity_{l_idx:02d}"
        links.append(
            CertifiedLinkSpec(
                link_name=f"lnk_rel_{l_idx:02d}",
                link_kind="STANDARD",
                participants=[
                    LinkParticipantSpec(
                        hub_name=left_hub,
                        role_name="primary_ref",
                        fk_col_name=f"hk_{left_hub.removeprefix('hub_')}",
                        source_col_names=[f"entity_{l_idx:02d}_code"],
                    ),
                    LinkParticipantSpec(
                        hub_name=right_hub,
                        role_name="target_ref",
                        fk_col_name=f"hk_{right_hub.removeprefix('hub_')}",
                        source_col_names=[f"entity_{l_idx:02d}_code"],
                    ),
                ],
                source_bindings=[
                    SourceBindingSpec(
                        source_id="src_scale",
                        table_id=tid,
                        col_mappings={f"entity_{l_idx:02d}_code": f"entity_{l_idx:02d}_code"},
                    )
                ],
                physical_hints=PhysicalLayoutHints(),
            )
        )

    assert len(hubs) + len(links) + len(sats) == 114
    all_names = [
        *(h.hub_name for h in hubs),
        *(k.link_name for k in links),
        *(s.sat_name for s in sats),
    ]
    assert all_names[105] == "sat_entity_25_pii_tail_105"

    tail_diag = VerifierDiagnostic(
        gate="V6b",
        rule_id="DV-AP-009",
        severity="ERROR",
        entity_name="sat_entity_25_pii_tail_105",
        waivable=True,
        suggested_waiver_id="W-TAIL-105",
        message="Unisolated PII 'tax_ssn' in STANDARD sat_entity_25_pii_tail_105.",
    )
    ir = CertifiedVaultIR(
        project_id="proj-scale-114",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=hubs,
        links=links,
        satellites=sats,
        justifications=[
            AntiPatternJustification(
                waiver_id="W-TAIL-105",
                rule_id="DV-AP-009",
                entity_name="sat_entity_25_pii_tail_105",
                rationale="ok",
                actor="agent",
                reviewed_by_v7=False,
            )
        ],
    )
    report = VerifierReport(
        passed=False,
        v1_v6_diagnostics=[],
        v6b_diagnostics=[tail_diag],
        all_diagnostics=[tail_diag],
        v1_v6_fail_count=0,
        v6b_fail_count=1,
        waived_v6b_count=0,
        advisory_count=0,
        energy_e=10,
        deterministic_energy=10,
    )
    profiles = [
        SourceProfile(
            source_id="src_scale",
            schema_fingerprint="fp_scale_114",
            table_count=len(tables),
            tables=tables,
        )
    ]
    ontology = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="scale_domain",
        concepts=concepts,
    )
    return ir, profiles, ontology, report


def test_dto_backward_compatibility_and_subscore_bounds() -> None:
    """Legacy SemanticCriticVerdict & golden-bundle ModelingPreferences validate without new keys."""
    from opendv.models.wire_dtos_vault import SemanticCriticSubscores

    legacy_verdict = SemanticCriticVerdict(
        score=94,
        findings=["Clean DV2.0 structure."],
        accepted_waiver_ids=["W-1"],
    )
    assert legacy_verdict.subscores is None
    assert legacy_verdict.rejected_waivers == {}
    assert legacy_verdict.audited_cluster_count == 1
    assert legacy_verdict.entity_coverage_ratio == 1.0
    assert legacy_verdict.cross_provider_paired is False

    # Exact 8-key payload stored inside tests/golden_v2/am_core_bundle.core.opendv.zip
    golden_bundle_prefs = {
        "clarify_mode": "auto",
        "disabled_v6b_blocks": [],
        "esat_on_mutable_links": "auto_when_turnover_known",
        "link_cardinality_strategy": "prefer_standard_or_mas",
        "low_cardinality_strategy": "auto_ref_table",
        "max_survey_questions": 5,
        "multi_source_hub_strategy": "unified_canonical_when_same_arity",
        "surrogate_key_strategy": "reject_when_natural_exists",
    }
    parsed_prefs = ModelingPreferences.model_validate(golden_bundle_prefs)
    assert parsed_prefs.cross_provider_critics == "auto"

    subscores = SemanticCriticSubscores(
        entity_grain_fidelity=95,
        relationship_role_semantics=92,
        temporal_bitemporal_rigor=90,
        privacy_governance_isolation=96,
        analytical_survivorship_readiness=91,
    )
    assert subscores.privacy_governance_isolation == 96

    with pytest.raises(ValidationError):
        SemanticCriticSubscores(
            entity_grain_fidelity=105,
            relationship_role_semantics=90,
            temporal_bitemporal_rigor=90,
            privacy_governance_isolation=90,
            analytical_survivorship_readiness=90,
        )


@pytest.mark.asyncio
async def test_mmad_floor_gating_overrides_inflated_headline_on_privacy_and_axis_breaches() -> None:
    """Deterministic M-MAD floor gating pulls inflated score=96 below certification floor on axis/privacy breaches."""
    from opendv.modeling._mmad_critics import apply_mmad_rubric_gate
    from opendv.models.wire_dtos_vault import SemanticCriticSubscores

    # Case 1: Sycophantic headline score=96 despite privacy_governance_isolation=60 (< 85 and < 70)
    sycophantic = SemanticCriticVerdict(
        score=96,
        findings=[],
        subscores=SemanticCriticSubscores(
            entity_grain_fidelity=96,
            relationship_role_semantics=95,
            temporal_bitemporal_rigor=94,
            privacy_governance_isolation=60,
            analytical_survivorship_readiness=95,
        ),
    )
    gated_priv60 = apply_mmad_rubric_gate(sycophantic, policy="balanced")
    assert gated_priv60.score <= 75
    assert gated_priv60.score < (CEGAR_POLICY_SPECS["balanced"].v7_floor or 90)
    assert any("privacy_governance_isolation" in f for f in gated_priv60.findings)

    # Case 2: privacy_governance_isolation=80 (>= 70, < 85) where min(96, mean=94, 80+15=95)=94 would otherwise pass 90!
    subtle_privacy_breach = SemanticCriticVerdict(
        score=96,
        findings=[],
        subscores=SemanticCriticSubscores(
            entity_grain_fidelity=98,
            relationship_role_semantics=98,
            temporal_bitemporal_rigor=98,
            privacy_governance_isolation=80,
            analytical_survivorship_readiness=98,
        ),
    )
    gated_priv80 = apply_mmad_rubric_gate(subtle_privacy_breach, policy="balanced")
    assert gated_priv80.score < 90
    assert any("privacy_governance_isolation" in f for f in gated_priv80.findings)

    # Case 3: Non-privacy axis < 70 (temporal_bitemporal_rigor=68) with headline score=96
    axis_breach = SemanticCriticVerdict(
        score=96,
        findings=[],
        subscores=SemanticCriticSubscores(
            entity_grain_fidelity=96,
            relationship_role_semantics=96,
            temporal_bitemporal_rigor=68,
            privacy_governance_isolation=96,
            analytical_survivorship_readiness=96,
        ),
    )
    gated_axis68 = apply_mmad_rubric_gate(axis_breach, policy="strict")
    assert gated_axis68.score == 83
    assert gated_axis68.score < (CEGAR_POLICY_SPECS["strict"].v7_floor or 95)
    assert any("temporal_bitemporal_rigor" in f for f in gated_axis68.findings)

    # Case 4: Healthy axes (all >= 70, privacy >= 85) still bound inflated headline=99 to min(score, round(mean), min_axis+15)
    inflated_healthy = SemanticCriticVerdict(
        score=99,
        findings=[],
        subscores=SemanticCriticSubscores(
            entity_grain_fidelity=90,
            relationship_role_semantics=90,
            temporal_bitemporal_rigor=88,
            privacy_governance_isolation=90,
            analytical_survivorship_readiness=92,
        ),
    )
    gated_healthy = apply_mmad_rubric_gate(inflated_healthy, policy="balanced")
    assert gated_healthy.score == 90

    # End-to-end CEGAR run: sycophantic V7 score=96 with privacy_governance_isolation=60 MUST NOT certify under strict!
    profiles, ontology, draft = _build_small_modeling_fixture()
    sycophantic_port = _RecordingModelingPort(
        provider="agy",
        model_id="Gemini 4 Neon (High)",
        responder=lambda req: (
            draft
            if req.agent_id == "ship-vault"
            else sycophantic
            if req.agent_id == "dv-semantic-critic"
            else HorizonCriticVerdict(score=92, classification="REASONABLY_STABLE")
        ),
    )
    res = await model_vault(
        DVModelingRequest(
            run_id="run-mmad-strict-block",
            project_id="proj-slice14",
            ontology=ontology,
            profiles=profiles,
            policy="strict",
            budget=HarnessBudget(max_turns=6, max_tokens=80_000, timeout_seconds=60),
            harness=sycophantic_port,
            prover=DuckDbProverAdapter(),
        )
    )
    assert res.status == "UNCERTIFIED_DRAFT"
    assert res.v7_verdict is not None
    assert res.v7_verdict.score <= 75


def test_v6b_waiver_firewall_blocks_short_pii_nonwaivable_and_decision_conflicts() -> None:
    """Deterministic V6b waiver firewall rejects short/spam rationales, DV-AP-009 PII, non-waivable rules, and decision conflicts."""
    profiles, ontology, draft = _build_small_modeling_fixture()
    _, base_cert, _ = run_l1_codemods(draft, profiles=profiles, ontology=ontology)

    justifications = [
        AntiPatternJustification(
            waiver_id="W-SHORT",
            rule_id="DV-AP-004",
            entity_name="hub_account",
            rationale="ok",
            actor="agent",
            reviewed_by_v7=False,
        ),
        AntiPatternJustification(
            waiver_id="W-SPAM",
            rule_id="DV-AP-004",
            entity_name="hub_account",
            rationale=" ".join(["validword"] * 10),
            actor="agent",
            reviewed_by_v7=False,
        ),
        AntiPatternJustification(
            waiver_id="W-PII-AGENT",
            rule_id="DV-AP-009",
            entity_name="sat_account_core",
            rationale="Agent attempts to keep raw customer tax identifier inside standard satellite.",
            actor="agent",
            reviewed_by_v7=False,
        ),
        AntiPatternJustification(
            waiver_id="W-NONWAIV",
            rule_id="DV-STR-001",
            entity_name="hub_account",
            rationale="Agent attempts to waive a hard structural V1-V6 invariant via V6b.",
            actor="agent",
            reviewed_by_v7=False,
        ),
        AntiPatternJustification(
            waiver_id="W-DEC-CONFLICT",
            rule_id="DV-AP-003",
            entity_name="hub_account",
            rationale="Agent retains surrogate sequence identifier despite Steward natural key mandate.",
            actor="agent",
            reviewed_by_v7=False,
        ),
        AntiPatternJustification(
            waiver_id="W-VALID-AGENT",
            rule_id="DV-AP-004",
            entity_name="sat_account_core",
            rationale="Authoritative institutional counterparty tier code table contains 18 prime codes in Wave 1.",
            actor="agent",
            reviewed_by_v7=False,
        ),
        AntiPatternJustification(
            waiver_id="W-HUMAN-STEWARD",
            rule_id="DV-AP-009",
            entity_name="hub_account",
            rationale="Tokenized regulatory handle explicitly signed off by Steward.",
            actor="human",
            reviewed_by_v7=True,
        ),
    ]
    cert_with_waivers = base_cert.model_copy(update={"justifications": justifications})

    active_decision = ProjectModelingDecision(
        decision_id="dec-acct-natural-bk",
        status="ACTIVE",
        origin="manual_steward",
        risk_category="business_key",
        dedup_key="business_key:hub_account:mandate_natural_account_code",
        title="Mandate natural account_code BK on hub_account",
        custom_direction="Never use surrogate sequence BKs on hub_account.",
        scope_entities=["hub_account"],
        created_at="2026-12-12T00:00:00Z",
        updated_at="2026-12-12T00:00:00Z",
    )
    conflict_diag = VerifierDiagnostic(
        gate="V6b",
        rule_id="DV-AP-003",
        severity="ERROR",
        entity_name="hub_account",
        waivable=True,
        suggested_waiver_id="W-DEC-CONFLICT",
        message="Hub hub_account uses surrogate BK.",
        conflicting_decision_ids=["dec-acct-natural-bk"],
    )
    report = VerifierReport(
        passed=False,
        v6b_diagnostics=[conflict_diag],
        all_diagnostics=[conflict_diag],
        v6b_fail_count=1,
        energy_e=10,
        deterministic_energy=10,
    )

    # Sycophantic V7 critic rubber-stamps every single agent waiver ID!
    verdict = SemanticCriticVerdict(
        score=95,
        findings=[],
        accepted_waiver_ids=[
            "W-SHORT",
            "W-SPAM",
            "W-PII-AGENT",
            "W-NONWAIV",
            "W-DEC-CONFLICT",
            "W-VALID-AGENT",
        ],
    )
    audited_ir, marked_ids = audit_v6b_justifications(
        cert_with_waivers,
        verdict,
        report=report,
        ontology=ontology,
        active_decisions=[active_decision],
    )

    assert marked_ids == ["W-VALID-AGENT"]
    assert verdict.accepted_waiver_ids == ["W-VALID-AGENT"]

    for blocked_id in ("W-SHORT", "W-SPAM", "W-PII-AGENT", "W-NONWAIV", "W-DEC-CONFLICT"):
        assert blocked_id in verdict.rejected_waivers
        assert len(verdict.rejected_waivers[blocked_id].strip()) >= 10

    assert "dec-acct-natural-bk" in verdict.rejected_waivers["W-DEC-CONFLICT"]
    assert "W-VALID-AGENT" not in verdict.rejected_waivers
    assert "W-HUMAN-STEWARD" not in verdict.rejected_waivers

    by_id = {j.waiver_id: j for j in audited_ir.justifications}
    assert by_id["W-VALID-AGENT"].reviewed_by_v7 is True
    assert by_id["W-HUMAN-STEWARD"].reviewed_by_v7 is True
    for blocked_id in ("W-SHORT", "W-SPAM", "W-PII-AGENT", "W-NONWAIV", "W-DEC-CONFLICT"):
        assert by_id[blocked_id].reviewed_by_v7 is False


def test_compact_ir_prioritizes_flagged_and_waived_entities_ahead_of_cap() -> None:
    """_compact_ir sorts flagged + waiver-targeted tail entities ahead of [:cap] and emits omitted_counts."""
    tid = "src_wide:public.items"
    hub = CertifiedHubSpec(
        hub_name="hub_item",
        key_tier="TIER_2_ENTERPRISE_SOR",
        business_keys=[
            BusinessKeyPart(
                table_id=tid,
                col_name="item_code",
                source_id="src_wide",
                key_tier="TIER_2_ENTERPRISE_SOR",
                bkcc_value="ERP",
            )
        ],
        source_bindings=[
            SourceBindingSpec(
                source_id="src_wide",
                table_id=tid,
                col_mappings={"item_code": "item_code"},
            )
        ],
        physical_hints=PhysicalLayoutHints(),
    )
    sats = [
        CertifiedSatelliteSpec(
            sat_name=f"sat_item_{idx:03d}",
            sat_kind="STANDARD",
            parent_name="hub_item",
            source_id="src_wide",
            source_table_id=tid,
            source_bindings=[
                SourceBindingSpec(
                    source_id="src_wide",
                    table_id=tid,
                    col_mappings={"val_col": "val_col"},
                )
            ],
            attributes=[
                DraftField(
                    name="ssn_leak" if idx == 105 else "val_col",
                    logical_type="UTF8_STRING",
                    nullable=False,
                    is_pii=(idx == 105),
                )
            ],
            physical_hints=PhysicalLayoutHints(),
        )
        for idx in range(115)
    ]
    ir = CertifiedVaultIR(
        project_id="proj-compact-cap",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[hub],
        satellites=sats,
        justifications=[
            AntiPatternJustification(
                waiver_id="W-TAIL-112",
                rule_id="DV-AP-005",
                entity_name="sat_item_112",
                rationale="Wide regulatory attributes grouped in atomic disclosure satellite.",
                actor="agent",
                reviewed_by_v7=False,
            )
        ],
    )

    compacted = _compact_ir(ir, comp=True, fl={"sat_item_105"}, cap=80)
    assert len(compacted["satellites"]) == 80
    sat_by_name = {s["sat_name"]: s for s in compacted["satellites"]}
    assert "sat_item_105" in sat_by_name
    assert "sat_item_112" in sat_by_name
    # Both flagged tail satellites MUST expose full `attrs` rather than collapsed `type_hist`!
    assert "attrs" in sat_by_name["sat_item_105"]
    assert "attrs" in sat_by_name["sat_item_112"]
    assert compacted["omitted_counts"]["satellites"] == 35

    # Verify wide-catalog V7 prompt fallback never truncates v6b_diagnostics tied to pending ir.justifications
    many_diags = [
        VerifierDiagnostic(
            gate="V6b",
            rule_id="DV-AP-006",
            severity="WARN",
            entity_name=f"sat_item_{i:03d}",
            waivable=True,
            suggested_waiver_id=f"W-NOISE-{i:03d}",
            message=f"Micro-satellite warning {i:03d}.",
        )
        for i in range(46)
    ]
    waived_tail_diag = VerifierDiagnostic(
        gate="V6b",
        rule_id="DV-AP-005",
        severity="ERROR",
        entity_name="sat_item_112",
        waivable=True,
        suggested_waiver_id="W-TAIL-112",
        message="God Satellite sat_item_112 requires V7 waiver review.",
    )
    all_diags = [*many_diags, waived_tail_diag]
    wide_profiles = [
        SourceProfile(
            source_id="src_wide",
            schema_fingerprint="fp_wide",
            table_count=120,
            tables=[
                TableProfile(
                    table_id=f"src_wide:public.wide_tbl_{t_i:03d}",
                    table_name=f"wide_tbl_{t_i:03d}",
                    row_count_est=100,
                    columns=[
                        _make_col(f"col_{c_i:02d}_descriptive_identifier_field")
                        for c_i in range(25)
                    ],
                )
                for t_i in range(120)
            ],
        )
    ]
    wide_report = VerifierReport(
        passed=False,
        v6b_diagnostics=all_diags,
        all_diagnostics=all_diags,
        v6b_fail_count=len(all_diags),
    )
    prompt_str = build_v7_prompt(ir, wide_report, wide_profiles, None)
    prompt_json = json.loads(prompt_str)
    diag_entities = {d["entity_name"] for d in prompt_json["v6b_diagnostics"]}
    assert "sat_item_112" in diag_entities


@pytest.mark.asyncio
async def test_over_80_entity_cluster_partitioning_full_coverage_and_tail_defect_catch() -> None:
    """114-entity Vault splits into <=75-entity 1-hop clusters with boundary stubs, achieves coverage=1.0, and catches index-105 defect."""
    from opendv.modeling._critic_partitioner import partition_vault_for_critic
    from opendv.models.wire_dtos_vault import SemanticCriticSubscores

    ir, profiles, ontology, report = _build_large_114_entity_vault()
    partitions = partition_vault_for_critic(ir, report=report)

    assert len(partitions) >= 2
    all_core = {
        *(h.hub_name for h in ir.hubs),
        *(k.link_name for k in ir.links),
        *(s.sat_name for s in ir.satellites),
    }
    seen_owned: set[str] = set()
    has_boundary_stubs = False
    for part in partitions:
        assert 1 <= len(part.owned_entity_names) <= 75
        assert not (seen_owned & set(part.owned_entity_names))
        seen_owned.update(part.owned_entity_names)
        if part.boundary_hub_names:
            has_boundary_stubs = True
            scoped_hub_names = {h.hub_name for h in part.scoped_ir.hubs}
            assert set(part.boundary_hub_names).issubset(scoped_hub_names)
            assert not (set(part.boundary_hub_names) & set(part.owned_entity_names))
    assert seen_owned == all_core
    assert has_boundary_stubs is True

    def _cluster_critic_responder(req: ModelingTurnRequest) -> SemanticCriticVerdict:
        assert req.agent_id == "dv-semantic-critic"
        if "sat_entity_25_pii_tail_105" in req.prompt:
            return SemanticCriticVerdict(
                score=95,
                findings=["Unisolated tax_ssn PII detected in sat_entity_25_pii_tail_105."],
                accepted_waiver_ids=["W-TAIL-105"],  # Sycophantic acceptance; firewall MUST reject!
                subscores=SemanticCriticSubscores(
                    entity_grain_fidelity=94,
                    relationship_role_semantics=93,
                    temporal_bitemporal_rigor=92,
                    privacy_governance_isolation=62,
                    analytical_survivorship_readiness=91,
                ),
            )
        return SemanticCriticVerdict(
            score=95,
            findings=["Cluster structure clean."],
            accepted_waiver_ids=[],
            subscores=SemanticCriticSubscores(
                entity_grain_fidelity=95,
                relationship_role_semantics=95,
                temporal_bitemporal_rigor=94,
                privacy_governance_isolation=96,
                analytical_survivorship_readiness=94,
            ),
        )

    critic_port = _RecordingModelingPort(
        provider="claude",
        model_id="claude-opus-4-6",
        responder=_cluster_critic_responder,
    )
    primary_port = _RecordingModelingPort(
        provider="agy",
        model_id="Gemini 4 Neon (High)",
        responder=lambda _req: None,
    )
    draft_stub = DraftVaultIR(
        project_id=ir.project_id,
        ontology_version=ir.ontology_version,
        wave_number=1,
        justifications=list(ir.justifications),
    )

    _, audited_cert, upd_report, v7_verdict, energy_e, turns, _tokens, _src = (
        await evaluate_v7_and_v6b(
            run_id="run-cluster-114",
            draft_l1=draft_stub,
            cert_ir=ir,
            report=report,
            base_ctx=VerifierContext(profiles=profiles, ontology=ontology, policy="balanced"),
            profiles=profiles,
            ontology=ontology,
            policy="balanced",
            budget=HarnessBudget(max_turns=20, max_tokens=300_000, timeout_seconds=300),
            harness=primary_port,
            secondary_critic_harness=critic_port,
            v7_critic_tier="FRONTIER_CRITIC",
            model_overrides=None,
            modeling_preferences=ModelingPreferences(cross_provider_critics="auto"),
            business_context_hints=None,
            guide_markdown=None,
            pack_loader=None,
            horizon_assumptions=(),
            prior_v8_verdict=None,
            event_sink=None,
        )
    )

    assert v7_verdict is not None
    assert v7_verdict.audited_cluster_count == len(partitions)
    assert turns == len(partitions)
    assert len(critic_port.requests) == len(partitions)
    assert len(primary_port.requests) == 0
    assert v7_verdict.entity_coverage_ratio == 1.0
    assert v7_verdict.cross_provider_paired is True
    assert v7_verdict.subscores is not None
    assert v7_verdict.subscores.privacy_governance_isolation == 62
    assert v7_verdict.score <= 77
    assert any("sat_entity_25_pii_tail_105" in f for f in v7_verdict.findings)
    assert "W-TAIL-105" in v7_verdict.rejected_waivers
    assert "W-TAIL-105" not in v7_verdict.accepted_waiver_ids
    assert audited_cert.justifications[0].reviewed_by_v7 is False
    assert upd_report.v6b_fail_count == 1
    assert energy_e > 10


@pytest.mark.asyncio
async def test_cross_provider_critic_pairing_modes_factory_and_anonymization(
    tmp_path: Path,
) -> None:
    """Cross-provider pairing routes V7/V8 to orthogonal critic family, enforces 'required'/'disabled', and strips model identity."""
    from opendv.modeling._mmad_critics import anonymize_critic_payload
    from opendv.models.wire_dtos_vault import SemanticCriticSubscores
    from opendv.service.workflows._harness_factory import resolve_secondary_critic_harness

    raw_text = (
        "Synthesized by Gemini (Gemini 4 Neon (High) / gemini-2.5-pro) via Google DeepMind agy; "
        "audited by Claude claude-opus-4-6 on Anthropic claude-cli for hub_account, "
        "sat_account_pii, and rule DV-AP-009."
    )
    scrubbed = anonymize_critic_payload(raw_text)
    for forbidden in (
        "Gemini",
        "Gemini 4 Neon (High)",
        "Neon",
        "gemini-2.5-pro",
        "Google DeepMind",
        "Claude",
        "claude-opus-4-6",
        "Anthropic",
        "claude-cli",
    ):
        assert forbidden.lower() not in scrubbed.lower()
    for active_model in (
        "Gemini 4 Neon (High)",
        "Gemini 4 Carbon (Medium)",
        "Gemini 4 Hydrogen (High)",
        "Gemini 4 Hydrogen (Low)",
    ):
        assert anonymize_critic_payload(f"Model {active_model} review") == "Model [REDACTED_MODEL] review"
    # Schema and rule identifiers MUST survive unscathed
    assert "hub_account" in scrubbed
    assert "sat_account_pii" in scrubbed
    assert "DV-AP-009" in scrubbed

    profiles, ontology, draft = _build_small_modeling_fixture()
    _, cert_ir, _ = run_l1_codemods(draft, profiles=profiles, ontology=ontology)
    clean_report = VerifierReport(passed=True)

    primary_gemini = _RecordingModelingPort(
        provider="agy",
        model_id="Gemini 4 Neon (High)",
        responder=lambda req: (
            draft
            if req.agent_id == "ship-vault"
            else SemanticCriticVerdict(score=95, findings=["Primary Gemini critic fallback."])
            if req.agent_id == "dv-semantic-critic"
            else HorizonCriticVerdict(
                score=91,
                classification="REASONABLY_STABLE",
                bucket_c_watchlist=["Monitor growth reviewed by Gemini gemini-2.5-pro."],
            )
        ),
    )
    secondary_claude = _RecordingModelingPort(
        provider="claude",
        model_id="claude-opus-4-6",
        responder=lambda req: (
            SemanticCriticVerdict(
                score=96,
                findings=["Audited by Anthropic Claude claude-opus-4-6: hub_account grain verified."],
                subscores=SemanticCriticSubscores(
                    entity_grain_fidelity=96,
                    relationship_role_semantics=95,
                    temporal_bitemporal_rigor=95,
                    privacy_governance_isolation=96,
                    analytical_survivorship_readiness=95,
                ),
            )
            if req.agent_id == "dv-semantic-critic"
            else HorizonCriticVerdict(
                score=93,
                classification="REASONABLY_STABLE",
                bucket_c_watchlist=["Audited by Claude claude-opus-4-6: watch wave-2 BK splits."],
            )
        ),
    )

    # 1. Mode 'auto' with orthogonal secondary_critic_harness: ship-vault -> agy, V7 & V8 -> claude!
    paired_res = await model_vault(
        DVModelingRequest(
            run_id="run-cross-paired",
            project_id="proj-slice14",
            ontology=ontology,
            profiles=profiles,
            policy="balanced",
            harness=primary_gemini,
            secondary_critic_harness=secondary_claude,
            prover=DuckDbProverAdapter(),
            modeling_preferences=ModelingPreferences(cross_provider_critics="auto"),
        )
    )
    assert paired_res.status == "CERTIFIED"
    assert [r.agent_id for r in primary_gemini.requests] == ["ship-vault"]
    assert [r.agent_id for r in secondary_claude.requests] == [
        "dv-semantic-critic",
        "dv-horizon-critic",
    ]
    assert paired_res.v7_verdict is not None
    assert paired_res.v7_verdict.cross_provider_paired is True
    assert "claude" not in paired_res.v7_verdict.findings[0].lower()
    assert "anthropic" not in paired_res.v7_verdict.findings[0].lower()
    assert "hub_account" in paired_res.v7_verdict.findings[0]
    assert paired_res.v8_verdict is not None
    assert all("claude" not in item.lower() for item in paired_res.v8_verdict.bucket_c_watchlist)

    # 2. Mode 'disabled': ignores secondary_critic_harness and keeps cross_provider_paired=False
    secondary_claude.requests.clear()
    v7_disabled, _ = await run_v7_semantic_critic(
        run_id="run-cross-disabled",
        ir=cert_ir,
        verifier_report=clean_report,
        profiles=profiles,
        ontology=ontology,
        policy="balanced",
        budget=CEGAR_POLICY_SPECS["balanced"].budget,
        harness=primary_gemini,
        secondary_critic_harness=secondary_claude,
        modeling_preferences=ModelingPreferences(cross_provider_critics="disabled"),
    )
    assert v7_disabled.cross_provider_paired is False
    assert len(secondary_claude.requests) == 0

    # 3. Mode 'required' without orthogonal critic (None or same-family 'gemini' with 'agy') fails closed!
    with pytest.raises(OpenDVError) as exc_missing:
        await run_v7_semantic_critic(
            run_id="run-cross-req-missing",
            ir=cert_ir,
            verifier_report=clean_report,
            profiles=profiles,
            ontology=ontology,
            policy="balanced",
            budget=CEGAR_POLICY_SPECS["balanced"].budget,
            harness=primary_gemini,
            secondary_critic_harness=None,
            modeling_preferences=ModelingPreferences(cross_provider_critics="required"),
        )
    assert exc_missing.value.error_code == ErrorCode.AGENT_NOT_CONFIGURED

    same_family_gemini = _RecordingModelingPort(
        provider="gemini",
        model_id="gemini-2.5-pro",
        responder=lambda _req: HorizonCriticVerdict(score=90, classification="REASONABLY_STABLE"),
    )
    with pytest.raises(OpenDVError) as exc_same_fam:
        await run_v8_horizon_critic(
            run_id="run-cross-req-same-family",
            ir=cert_ir,
            profiles=profiles,
            locks=None,
            horizon_assumptions=(),
            policy="balanced",
            budget=CEGAR_POLICY_SPECS["balanced"].budget,
            harness=primary_gemini,
            secondary_critic_harness=same_family_gemini,
            modeling_preferences=ModelingPreferences(cross_provider_critics="required"),
        )
    assert exc_same_fam.value.error_code == ErrorCode.AGENT_NOT_CONFIGURED

    # 4. Layer-4 resolve_secondary_critic_harness pairs Gemini-family 'agy' -> Claude-family 'claude'
    keyring_backend = InMemoryKeyringBackend()
    secret_store = KeyringSecretStore(
        tmp_path / "ws",
        state_dir=tmp_path / "state",
        keyring_backend=keyring_backend,
        environ={},
    )
    secret_store.set_secret("ANTHROPIC_API_KEY", "sk-ant-test-key-123456")
    ws_settings = WorkspaceSettings(
        harness_provider="agy",
        modeling_preferences=ModelingPreferences(cross_provider_critics="auto"),
    )
    resolved_orth = resolve_secondary_critic_harness(
        ws_settings,
        secret_store,
        which_fn=lambda _cmd: None,
        find_spec_fn=lambda mod: object() if mod == "anthropic" else None,
    )
    assert resolved_orth is not None
    assert resolved_orth.provider_name == "claude"

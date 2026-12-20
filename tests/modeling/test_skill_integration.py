"""Unit and integration tests for Layer-2b skill loader, skill_ref, and repair prompts."""

from __future__ import annotations

import json

import pytest

from opendv.modeling._skill_refs import (
    REPAIR_SKILL_MAX_TOKENS,
    build_repair_skill_snippets,
    extract_skill_topic,
    resolve_skill_ref_for_rule,
)
from opendv.modeling.models import VerifyDraftRequest
from opendv.modeling.prompts import build_ship_vault_prompt
from opendv.modeling.token_utils import count_tokens
from opendv.modeling.verify_mode import verify_draft_vault
from opendv.models.diagnostics import VerifierDiagnostic
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.ontology import CanonicalBusinessConcept, ConceptTableBinding, GraphAOntology
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import (
    BusinessKeyPart,
    ColumnTriageEntry,
    DraftField,
    DraftHubSpec,
    DraftSourceBinding,
    DraftVaultIR,
)
from opendv.verifier.ports import VerifierReport
from tests.helpers import extract_prompt_json


def _minimal_modeling_inputs() -> tuple[GraphAOntology, list[SourceProfile], DraftVaultIR]:
    tid = "crm:crm_customers"
    profile = SourceProfile(
        source_id="crm",
        schema_fingerprint="fp-skill-test",
        table_count=1,
        tables=[
            TableProfile(
                table_id=tid,
                table_name="crm_customers",
                row_count_est=10,
                pk_uniqueness_ratio=1.0,
                columns=[
                    ColumnProfile(
                        col_name="customer_code",
                        sql_type="VARCHAR",
                        nullable=False,
                        is_pk=True,
                        pk_ord=1,
                        null_ratio=0.0,
                        distinct_count_est=10,
                        sample_values=["CUST-1"],
                    ),
                    ColumnProfile(
                        col_name="tier",
                        sql_type="VARCHAR",
                        nullable=False,
                        is_pk=False,
                        null_ratio=0.0,
                        distinct_count_est=2,
                        sample_values=["GOLD"],
                    ),
                ],
            )
        ],
    )
    ontology = GraphAOntology(
        ontology_version="0.1.0",
        domain_namespace="retail",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:retail:Customer",
                concept_name="Customer",
                description="Retail customer entity",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                table_bindings=[
                    ConceptTableBinding(
                        table_id=tid,
                        col_name="customer_code",
                        source_id="crm",
                    )
                ],
            )
        ],
    )
    draft = DraftVaultIR(
        project_id="proj-skill",
        ontology_version="0.1.0",
        wave_number=1,
        hubs=[
            DraftHubSpec(
                hub_name="hub_customer",
                key_tier="TIER_2_ENTERPRISE_SOR",
                business_keys=[
                    BusinessKeyPart(
                        table_id=tid,
                        col_name="customer_code",
                        source_id="crm",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="crm",
                        table_id=tid,
                        col_mappings={"customer_code": "customer_code"},
                    )
                ],
                attributes=[],
            )
        ],
        links=[],
        satellites=[],
        column_triage=[
            ColumnTriageEntry(
                table_id=tid,
                col_name="customer_code",
                disposition="MODELED",
                target_ref="hub_customer",
            ),
            ColumnTriageEntry(
                table_id=tid,
                col_name="tier",
                disposition="OMITTED_INTENTIONALLY",
                rationale="Excluded intentionally for minimal unit test coverage.",
            ),
        ],
    )
    return ontology, [profile], draft


def test_resolve_skill_ref_and_extract_topics() -> None:
    """Resolve exact rules, range rules, scenarios, reference names, and reject missing ones."""
    assert (
        resolve_skill_ref_for_rule("dv-dyn-004")
        == "data-vault-2-modeling/references/antipattern-catalog.md#DV-DYN-004"
    )
    assert resolve_skill_ref_for_rule("INV-05") == (
        "data-vault-2-modeling/references/antipattern-catalog.md#INV-05"
    )
    assert resolve_skill_ref_for_rule("UNKNOWN-RULE-999") is None

    top_id, top_md = extract_skill_topic("DV-DYN-004")
    assert top_id == "DV-DYN-004"
    assert "MAS" in top_md

    rng_id, rng_md = extract_skill_topic("DV-STR-006")
    assert rng_id == "DV-STR-006"
    assert "DV-STR-001..008" in rng_md

    sc_id, sc_md = extract_skill_topic("scenario:b")
    assert sc_id == "scenario:b"
    assert "applied_dts_col" in sc_md

    ref_id, ref_md = extract_skill_topic("worked-examples")
    assert ref_id == "worked-examples.md"
    assert "CUST-1001" in ref_md

    with pytest.raises(OpenDVError) as exc_info:
        extract_skill_topic("NOT_A_REAL_RULE_XYZ")
    assert exc_info.value.error_code == ErrorCode.RESOURCE_NOT_FOUND


def test_repair_skill_snippets_bounded_400_tokens() -> None:
    """Repair snippet builder enforces <= 400 cl100k_base tokens."""
    snippets = build_repair_skill_snippets(
        ["DV-DYN-004", "DV-AP-003", "DV-AP-011", "DV-EVO-006", "INV-05", "DV-STR-009"]
    )
    assert snippets
    assert all(s["rule_id"] for s in snippets)
    total_tokens = sum(count_tokens(json.dumps(s, separators=(",", ":"))) for s in snippets)
    assert total_tokens <= REPAIR_SKILL_MAX_TOKENS


def test_verify_draft_vault_populates_remediation_hint_skill_ref() -> None:
    """Mode-1 verify_draft_vault populates RemediationHint.skill_ref cleanly."""
    ont, profiles, valid_draft = _minimal_modeling_inputs()
    bad_hub = valid_draft.hubs[0].model_copy(
        update={
            "attributes": [
                DraftField(
                    name="tier",
                    logical_type="UTF8_STRING",
                    nullable=False,
                    is_pii=False,
                )
            ]
        }
    )
    bad_draft = valid_draft.model_copy(update={"hubs": [bad_hub]})
    res = verify_draft_vault(
        VerifyDraftRequest(
            policy="symbolic_only",
            ontology=ont,
            profiles=profiles,
            draft_ir=bad_draft,
        )
    )
    assert res.remediation_hints
    inv05 = next((h for h in res.remediation_hints if h.rule_id == "INV-05"), None)
    assert inv05 is not None
    assert (
        inv05.skill_ref
        == "data-vault-2-modeling/references/antipattern-catalog.md#INV-05"
    )


def test_build_ship_vault_prompt_turn1_zero_bloat_vs_repair_turn_injection() -> None:
    """Turn 1 omits repair_skill_guidance; Repair turns inject bounded <= 400-token slices."""
    ont, profiles, _ = _minimal_modeling_inputs()

    prompt_t1 = build_ship_vault_prompt(
        project_id="proj-skill",
        wave_number=1,
        ontology=ont,
        profiles=profiles,
        locks=None,
        prior_report=None,
        hints=(),
        hold_answers=None,
    )
    payload_t1 = extract_prompt_json(prompt_t1)
    assert "repair_skill_guidance" not in payload_t1

    diag = VerifierDiagnostic(
        gate="V6",
        rule_id="DV-DYN-004",
        severity="BLOCKER",
        entity_name="sat_shipment_wms",
        waivable=False,
        message="Duplicate (hk, load_dts) grain",
    )
    prior = VerifierReport(
        passed=False,
        v1_v6_diagnostics=[diag],
        all_diagnostics=[diag],
        v1_v6_fail_count=1,
        energy_e=100,
        deterministic_energy=100,
    )
    prompt_t2 = build_ship_vault_prompt(
        project_id="proj-skill",
        wave_number=1,
        ontology=ont,
        profiles=profiles,
        locks=None,
        prior_report=prior,
        hints=(),
        hold_answers=None,
    )
    payload_t2 = extract_prompt_json(prompt_t2)
    assert "repair_skill_guidance" in payload_t2
    guidance = payload_t2["repair_skill_guidance"]
    assert len(guidance) >= 1
    assert guidance[0]["rule_id"] == "DV-DYN-004"
    toks = count_tokens(json.dumps(guidance, separators=(",", ":")))
    assert toks <= REPAIR_SKILL_MAX_TOKENS

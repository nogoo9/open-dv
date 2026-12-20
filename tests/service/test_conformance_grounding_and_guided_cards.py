"""Zero-mock tests for WP-1C.3 (Item 40): conformance recall, bulk holds, and Guided cards."""

from __future__ import annotations

import pytest

from opendv.grounding.providers.glossary.knowledge_source import GlossaryKnowledgeSource
from opendv.grounding.structured._stage1_recall import (
    build_conformance_knowledge_items,
    collect_active_conformance_contracts,
    rank_conformance_hub_candidates,
    recall_conformance_hits,
)
from opendv.grounding.structured.steward_context import profile_column_evidence
from opendv.models import (
    ClarificationQuestion,
    ErrorCode,
    RunStateResp,
    VerifierDiagnostic,
    create_problem_details,
)
from opendv.models._vault_ir_z1_z3 import HashRecipeSpec, IRField
from opendv.models.conformance import (
    EnterpriseConformancePack,
    EnterpriseHubContractSpec,
    LogicalPortContractSpec,
    MountedEntityContractSpec,
)
from opendv.models.errors import CONFORMANCE_CONTRACT_VIOLATION, MOUNTED_EPOCH_SUPERSEDED
from opendv.models.evolution_lock import LockedHubGrainSpec
from opendv.models.grounding import (
    ColumnEvidence,
    GroundingPolicy,
    GroundingRequest,
    TableEvidence,
)
from opendv.models.grounding_ext import GlossaryTermSpec
from opendv.models.grounding_spi import TableRerankAssignment, TableRerankResult
from opendv.models.sources import ColumnShapeStats
from opendv.service.guided_translator import (
    CONFORMANCE_FALLBACK_TEMPLATES,
    CONFORMANCE_HOLD_OPTIONS,
    FALLBACK_TEMPLATES,
    FORBIDDEN_GUIDED_JARGON,
    GuidedRunView,
    GuidedUxTranslator,
    contains_forbidden_jargon,
    sanitize_with_inline_glosses,
)
from opendv.service.workflows._grounding_orchestrator import ground_columns_orchestrated

_BANNED_PLAIN_TERMS = ("dv2", "bkcc", "salted", "satellite", "tier_3_local_scoped", "vw_port_")


def _hub_contract(
    hub_name: str,
    *,
    concept_uri: str,
    label: str,
    bk_col: str,
    bk_type: str = "UTF8_STRING",
    aliases: list[str] | None = None,
    epoch: int = 1,
    status: str = "ACTIVE",
    validator_id: str | None = None,
    ports: list[LogicalPortContractSpec] | None = None,
) -> EnterpriseHubContractSpec:
    return EnterpriseHubContractSpec(
        hub_name=hub_name,
        concept_uri=concept_uri,
        glossary_term=GlossaryTermSpec(
            label=label,
            definition=f"Enterprise canonical entity for {label}.",
            aliases=aliases or [],
            kind="entity",
            validator_id=validator_id,
        ),
        contract_epoch=epoch,
        grain_lock=LockedHubGrainSpec(
            canonical_bk_tuple=(bk_col,),
            key_tier="TIER_2_ENTERPRISE_SOR",
            bk_types={bk_col: bk_type},  # type: ignore[dict-item]
        ),
        hash_recipe=HashRecipeSpec(
            target_col=f"hk_{hub_name.removeprefix('hub_')}",
            recipe_kind="HUB_HK",
            bkcc_literal="ENT",
            source_columns=[bk_col],
            sort_alphabetically=False,
            key_columns=[bk_col],
        ),
        exported_ports=ports or [],
        owner_project_id="core-enterprise",
        target_schema_hint="vault_core",
        status=status,  # type: ignore[arg-type]
    )


def _assert_plain_text_clean(text: str) -> None:
    assert text.strip()
    assert not contains_forbidden_jargon(text), f"FORBIDDEN_GUIDED_JARGON leaked: {text!r}"
    low = text.lower()
    for term in _BANNED_PLAIN_TERMS:
        assert term not in low, f"Banned DV2 technical term {term!r} leaked: {text!r}"
    assert " hk " not in f" {low} " and " pit " not in f" {low} "


def _assert_guided_view_clean(view: GuidedRunView) -> None:
    texts = [
        view.headline,
        *view.steps_summary,
        view.readiness_brief.confidence_summary,
        *view.readiness_brief.plain_highlights,
        *view.readiness_brief.watchlist,
        *view.readiness_brief.blocked_reasons,
    ]
    for card in view.decision_cards:
        texts.extend(
            [
                card.title,
                card.plain_summary,
                card.why_it_matters,
                card.lock_in_option_label,
                card.flexible_option_label,
                *card.sample_evidence,
            ]
        )
        for opt in card.options:
            texts.extend([opt.label, opt.description, opt.implications])
            if opt.operator_hint:
                texts.append(opt.operator_hint)
    for t in texts:
        _assert_plain_text_clean(t)


def test_stage1_conformance_top5_scoring_and_pii_containment() -> None:
    glossary_src = GlossaryKnowledgeSource(
        glossary_text=(
            "version: 1\n"
            "terms:\n"
            "  financial_instrument:\n"
            "    label: Financial Instrument\n"
            "    definition: Tradable financial security identified by ISIN.\n"
            "    kind: entity\n"
            "    aliases: [Security, Instrument]\n"
        )
    )
    inst_uri = next(
        k
        for k, v in glossary_src._items.items()
        if v.label == "Financial Instrument"
    )
    port_spec = LogicalPortContractSpec(
        port_view_name="vw_port_core_instrument",
        upstream_project_id="core-enterprise",
        upstream_wave_number=1,
        entity_name="hub_instrument",
        parent_hk_col="hk_instrument",
        exposed_fields=[
            IRField(
                field_id=1,
                name="ticker",
                logical_type="UTF8_STRING",
                nullable=True,
                is_pii=False,
            )
        ],
        contract_sha256="a" * 64,
    )
    hubs = [
        _hub_contract(
            "hub_instrument",
            concept_uri=inst_uri,
            label="Financial Instrument",
            bk_col="isin",
            aliases=["Instrument", "Security", "ISIN"],
            validator_id="isin",
            ports=[port_spec],
        ),
        _hub_contract(
            "hub_instrument",
            concept_uri=inst_uri,
            label="Legacy Instrument",
            bk_col="isin",
            epoch=0,
            status="SUPERSEDED",
        ),
        _hub_contract("hub_account", concept_uri="urn:ent:account", label="Account", bk_col="account_id"),
        _hub_contract("hub_counterparty", concept_uri="urn:ent:cpty", label="Counterparty", bk_col="lei"),
        _hub_contract("hub_portfolio", concept_uri="urn:ent:port", label="Portfolio", bk_col="portfolio_code"),
        _hub_contract("hub_trade", concept_uri="urn:ent:trade", label="Trade", bk_col="trade_id", bk_type="INT64"),
        _hub_contract("hub_custodian", concept_uri="urn:ent:cust", label="Custodian", bk_col="bic"),
    ]
    pack = EnterpriseConformancePack(hubs=hubs)
    mounts = [
        MountedEntityContractSpec(
            upstream_project_id="core-enterprise",
            upstream_wave_number=1,
            entity_name="hub_instrument",
            mount_role="HUB_FEEDER",
            contract_epoch=1,
            contract_sha256="b" * 64,
            hub_contract=hubs[0],
            logical_ports=[port_spec],
        )
    ]
    active = collect_active_conformance_contracts(pack, mounts, [port_spec])
    assert len(active) == 6
    inst_entry = next(x for x in active if x[0].hub_name == "hub_instrument")
    assert inst_entry[0].contract_epoch == 1
    assert inst_entry[1] is True
    assert inst_entry[2] == ("vw_port_core_instrument",)

    col = ColumnEvidence(
        column_name="isin",
        data_type="VARCHAR(12)",
        is_pk=True,
        precomputed_shape=ColumnShapeStats(
            profiled_non_null_count=50,
            distinct_ratio=1.0,
            length_min=12,
            length_max=12,
            structural_patterns={"isin": 1.0},
        ),
    )
    tbl = TableEvidence(table_name="eq_instruments", table_id="src:eq_instruments", columns=[col])
    prof, _ = profile_column_evidence(col, tbl)
    ranked = rank_conformance_hub_candidates(
        tbl,
        [col],
        {"isin": prof},
        conformance_pack=pack,
        mounted_contracts=mounts,
        logical_ports=[port_spec],
        source=glossary_src,
        anchor_uris={inst_uri},
        candidate_uris={inst_uri},
        top_k=5,
    )
    assert len(ranked) == 5
    assert ranked[0].hub_name == "hub_instrument"
    assert ranked[0].score >= 0.85
    assert ranked[0].needs_steward_hold is False
    for c in ranked:
        expected = round(
            min(1.0, max(0.0, 0.45 * c.bm25_score + 0.35 * c.fibo_score + 0.20 * c.shape_score)),
            6,
        )
        assert c.score == pytest.approx(expected, abs=1e-6)

    # PII-suppressed ColumnShapeStats must still rank deterministically via safe type/arity only.
    pii_col = ColumnEvidence(
        column_name="cust_tax_id",
        data_type="VARCHAR(32)",
        is_pk=True,
        pii_tags=["TAX_ID"],
        precomputed_shape=ColumnShapeStats(
            profiled_non_null_count=10,
            distinct_ratio=1.0,
            pii_suppressed=True,
        ),
    )
    pii_tbl = TableEvidence(table_name="tax_party", columns=[pii_col])
    pii_prof, _ = profile_column_evidence(pii_col, pii_tbl)
    pii_ranked = rank_conformance_hub_candidates(
        pii_tbl, [pii_col], {"cust_tax_id": pii_prof}, conformance_pack=pack, top_k=5
    )
    assert len(pii_ranked) == 5
    assert all(c.needs_steward_hold for c in pii_ranked)

    items = build_conformance_knowledge_items(pack, mounts, [port_spec])
    port_hits = recall_conformance_hits("vw_port_core_instrument ticker", items)
    assert any(h.label == "vw_port_core_instrument" for h in port_hits)


@pytest.mark.asyncio
async def test_orchestrator_conformance_recall_bulk_holds_and_cold_start_compat() -> None:
    src = GlossaryKnowledgeSource(
        glossary_text=(
            "version: 1\n"
            "terms:\n"
            "  financial_instrument:\n"
            "    label: Financial Instrument\n"
            "    definition: Tradable financial security identified by ISIN.\n"
            "    kind: entity\n"
            "    aliases: [Security, Instrument]\n"
        )
    )
    inst_uri = next(
        k for k, v in src._items.items() if v.label == "Financial Instrument"
    )
    cold_req = GroundingRequest(
        tables=[
            TableEvidence(
                table_name="eq_instruments",
                table_id="s:eq_instruments",
                columns=[
                    ColumnEvidence(
                        column_name="isin",
                        data_type="VARCHAR(12)",
                        is_pk=True,
                        sample_values=["US0378331005", "US5949181045"],
                    )
                ],
            )
        ],
        policy=GroundingPolicy(mode="deterministic_only", skip_reason="cold start baseline"),
    )
    cold_holds: list[ClarificationQuestion] = []
    cold_resp = await ground_columns_orchestrated(
        cold_req, source=src, hold_questions_out=cold_holds
    )
    assert len(cold_resp.tables) == 1
    assert cold_holds == []

    # 1. Weak conformance matches (< 0.85) across two tables sharing (UTF8_STRING,) + hub_account
    #    must fail closed and collapse into ONE Pattern-Family bulk Steward Hold card.
    # 2. Cross-domain homonym (same UTF8_STRING shape across hub_security vs hub_customer) must fail closed.
    hc_account = _hub_contract(
        "hub_account",
        concept_uri="urn:ent:account",
        label="Custody Account",
        bk_col="acct_no",
        aliases=["Account"],
    )
    hc_sec = _hub_contract(
        "hub_security",
        concept_uri=inst_uri,
        label="Security Master",
        bk_col="code",
        aliases=["Code"],
    )
    hc_cust = _hub_contract(
        "hub_customer",
        concept_uri="urn:ent:customer",
        label="Customer Master",
        bk_col="code",
        aliases=["Code"],
    )
    req_holds = GroundingRequest(
        tables=[
            TableEvidence(
                table_name="ledger_a",
                table_id="s:ledger_a",
                columns=[ColumnEvidence(column_name="ref_val", data_type="VARCHAR", is_pk=True)],
            ),
            TableEvidence(
                table_name="ledger_b",
                table_id="s:ledger_b",
                columns=[ColumnEvidence(column_name="ref_num", data_type="VARCHAR", is_pk=True)],
            ),
        ],
        policy=GroundingPolicy(mode="deterministic_only", skip_reason="conformance hold test"),
    )
    pack_weak = EnterpriseConformancePack(hubs=[hc_account])
    weak_holds: list[ClarificationQuestion] = []
    weak_resp = await ground_columns_orchestrated(
        req_holds,
        source=src,
        conformance_pack=pack_weak,
        hold_questions_out=weak_holds,
    )
    assert len(weak_holds) == 1
    bulk_q = weak_holds[0]
    assert bulk_q.risk_category == "conformance_pattern_family"
    assert bulk_q.scope_entities == ["hub_account"]
    assert bulk_q.scope_tables == ["s:ledger_a", "s:ledger_b"]
    assert [o.label for o in bulk_q.options] == [
        "Conform Staging Key",
        "Bridge via ID Crosswalk",
        "Distinct Domain Concept",
    ]
    _assert_plain_text_clean(bulk_q.title)
    _assert_plain_text_clean(bulk_q.prompt)
    _assert_plain_text_clean(bulk_q.impact_if_locked)
    for t_res in weak_resp.tables:
        assert not any(
            a.entry_id == "urn:ent:account" and a.suggested_predicate == "skos:exactMatch"
            for a in t_res.inferred_table_anchors
        )

    # Cross-domain homonym fail-closed check (agentic mode via deterministic rerank_fn boundary double)
    hom_req = GroundingRequest(
        tables=[
            TableEvidence(
                table_name="domain_codes",
                table_id="s:domain_codes",
                columns=[
                    ColumnEvidence(
                        column_name="code",
                        data_type="VARCHAR(16)",
                        is_pk=True,
                        sample_values=["ABC123", "XYZ789"],
                    )
                ],
            )
        ],
        policy=GroundingPolicy(mode="agentic"),
    )

    def _abstain_rerank(
        table_name: str,
        packets: list[object],
        **_kw: object,
    ) -> TableRerankResult:
        return TableRerankResult(
            assignments=[
                TableRerankAssignment(
                    column_name="code",
                    table_id="s:domain_codes",
                    abstain=True,
                    confidence=0.25,
                )
            ]
        )

    hom_holds: list[ClarificationQuestion] = []
    await ground_columns_orchestrated(
        hom_req,
        source=src,
        rerank_fn=_abstain_rerank,  # type: ignore[arg-type]
        conformance_pack=EnterpriseConformancePack(hubs=[hc_sec, hc_cust]),
        hold_questions_out=hom_holds,
    )
    assert len(hom_holds) == 1
    assert hom_holds[0].recommended_answer == "bridge_id_crosswalk"


def test_guided_translator_conformance_cards_errors_and_forbidden_jargon() -> None:
    translator = GuidedUxTranslator()
    assert len(FALLBACK_TEMPLATES) == 5
    assert set(CONFORMANCE_FALLBACK_TEMPLATES) >= {
        "conformance_hold",
        "DV-CONF-001",
        "DV-CONF-002",
        "DV-CONF-003",
        "DV-CONF-004",
    }
    assert [o.label for o in CONFORMANCE_HOLD_OPTIONS] == [
        "Conform Staging Key",
        "Bridge via ID Crosswalk",
        "Distinct Domain Concept",
    ]
    for tpl_fields in CONFORMANCE_FALLBACK_TEMPLATES.values():
        for raw_txt in tpl_fields.values():
            _assert_plain_text_clean(raw_txt.format(entity_label="Financial Instrument"))

    # DV-CONF-001..004 must be caught by FORBIDDEN_GUIDED_JARGON and glossed cleanly.
    for code_str in ("DV-CONF-001", "DV-CONF-002", "DV-CONF-003", "DV-CONF-004"):
        assert FORBIDDEN_GUIDED_JARGON.search(code_str) is not None
        glossed = sanitize_with_inline_glosses(f"Blocked by {code_str}")
        assert code_str not in glossed
        assert not contains_forbidden_jargon(glossed)

    # ProblemDetails translation for mounted_epoch_superseded & conformance_contract_violation
    prob_sup = create_problem_details(
        ErrorCode.REVISION_CONFLICT,
        detail="DV-CONF-004: Mounted eq_inst epoch 1 superseded by 2 (EVO-05 type shift).",
        context={
            "reason": MOUNTED_EPOCH_SUPERSEDED,
            "rule_id": "DV-CONF-004",
            "entity_name": "vw_port_eq_instrument",
        },
    )
    tr_sup = translator.translate_problem_details(prob_sup)
    assert tr_sup.error_code == ErrorCode.REVISION_CONFLICT
    assert tr_sup.http_status == 409
    assert tr_sup.exit_code == 4
    _assert_plain_text_clean(tr_sup.plain_title)
    _assert_plain_text_clean(tr_sup.plain_summary)
    _assert_plain_text_clean(tr_sup.next_step)

    for conf_rule in ("DV-CONF-001", "DV-CONF-002", "DV-CONF-003"):
        prob_conf = create_problem_details(
            ErrorCode.VERIFICATION_GATE_FAILED,
            detail=f"{conf_rule} violation on hub_instrument BKCC / TIER_3_LOCAL_SCOPED.",
            context={
                "reason": CONFORMANCE_CONTRACT_VIOLATION,
                "rule_id": conf_rule,
                "entity_name": "hub_instrument",
            },
        )
        tr_conf = translator.translate_problem_details(prob_conf)
        assert tr_conf.error_code == ErrorCode.VERIFICATION_GATE_FAILED
        assert tr_conf.http_status == 422
        assert tr_conf.exit_code == 2
        _assert_plain_text_clean(tr_conf.plain_title)
        _assert_plain_text_clean(tr_conf.plain_summary)
        _assert_plain_text_clean(tr_conf.next_step)

    # GuidedRunView decision cards for Pattern-Family hold + DV-CONF-001..004 diagnostics
    conf_hold_q = ClarificationQuestion(
        question_id="q-conf-abc123",
        concept_name="hub_instrument",
        title="Resolve DV-CONF-001 BKCC mismatch",
        prompt="CEGAR found TIER_U3 vs shared grain.",
        sample_rows=["Instrument ISIN-1", "BKCC=EQ DV-CONF-001"],
        impact_if_locked="Locks EVO-01 grain.",
        risk_category="conformance_pattern_family",
        options=list(CONFORMANCE_HOLD_OPTIONS),
        scope_entities=["hub_instrument"],
        scope_tables=["s:eq_instruments", "s:fi_bonds"],
    )
    diags = [
        VerifierDiagnostic(
            gate="V5",
            rule_id="DV-CONF-001",
            severity="ERROR",
            entity_name="hub_instrument",
            message="DV-CONF-001 Hub grain/BKCC mismatch for alice@example.com.",
            conflicting_decision_ids=["dec-1"],
        ),
        VerifierDiagnostic(
            gate="V1",
            rule_id="DV-CONF-002",
            severity="ERROR",
            entity_name="hub_bond",
            message="DV-CONF-002 unmerged Hub must use TIER_3_LOCAL_SCOPED.",
        ),
        VerifierDiagnostic(
            gate="V1",
            rule_id="DV-CONF-003",
            severity="ERROR",
            entity_name="sat_eq_instrument",
            message="DV-CONF-003 direct raw Satellite mount forbidden; require vw_port_*.",
        ),
        VerifierDiagnostic(
            gate="V5",
            rule_id="DV-CONF-004",
            severity="ERROR",
            entity_name="vw_port_eq_instrument",
            message="DV-CONF-004 mounted epoch superseded by EVO-05.",
        ),
    ]
    view = translator.translate_run_view(
        RunStateResp(
            run_id="run-conf-1",
            step="step6",
            status="UNCERTIFIED_DRAFT",
            policy="balanced",
            phase="S6-04",
            attempt=1,
            budget_turns_used=1,
            budget_tokens_used=100,
        ),
        diagnostics=diags,
        step4_pending_questions=[conf_hold_q],
    )
    assert len(view.decision_cards) == 5
    hold_card = view.decision_cards[0]
    assert hold_card.sample_evidence == ["Instrument ISIN-1"]
    assert [o.label for o in hold_card.options] == [
        "Conform Staging Key",
        "Bridge via ID Crosswalk",
        "Distinct Domain Concept",
    ]
    assert view.decision_cards[1].is_non_waivable_conflict is True
    assert view.decision_cards[1].conflicting_decision_ids == ["dec-1"]
    assert "alice@example.com" not in str(view.decision_cards[1].technical_details)
    assert view.technical_drawer["diagnostic_codes"] == [
        "V5:DV-CONF-001:hub_instrument",
        "V1:DV-CONF-002:hub_bond",
        "V1:DV-CONF-003:sat_eq_instrument",
        "V5:DV-CONF-004:vw_port_eq_instrument",
    ]
    _assert_guided_view_clean(view)

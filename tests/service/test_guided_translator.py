"""UAT-V25-SVC-06 tests for GuidedUxTranslator, FORBIDDEN_GUIDED_JARGON, and 36 ErrorCodes."""

from __future__ import annotations

from opendv.models import (
    BusinessKeyPart,
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    ClarificationQuestion,
    ErrorCode,
    HorizonCriticVerdict,
    HorizonOptionSpec,
    HorizonQuestion,
    LinkParticipantSpec,
    PhysicalLayoutHints,
    RunStateResp,
    SemanticCriticVerdict,
    VerifierDiagnostic,
    create_problem_details,
)
from opendv.service._guided_cards import build_v1_v6_conflict_card
from opendv.service.guided_translator import (
    ERROR_UX_TRANSLATIONS,
    FALLBACK_TEMPLATES,
    FORBIDDEN_GUIDED_JARGON,
    GUIDED_MILESTONES,
    GuidedRunView,
    GuidedUxTranslator,
    contains_forbidden_jargon,
    sanitize_with_inline_glosses,
)


def _sample_certified_ir() -> CertifiedVaultIR:
    hints = PhysicalLayoutHints(cluster_by_cols=[], partition_grain=None, iceberg_tags={})
    return CertifiedVaultIR(
        project_id="am-ibor-2026",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[
            CertifiedHubSpec(
                hub_name="hub_account",
                key_tier="TIER_2_ENTERPRISE_SOR",
                business_keys=[
                    BusinessKeyPart(
                        table_id="src:acct",
                        col_name="account_id",
                        source_id="src",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="IBOR",
                    )
                ],
                physical_hints=hints,
            ),
            CertifiedHubSpec(
                hub_name="hub_planned_benchmark",
                key_tier="TIER_1_GLOBAL_STANDARD",
                is_planned_concept=True,
                physical_hints=None,
            ),
        ],
        links=[
            CertifiedLinkSpec(
                link_name="lnk_account_trade",
                link_kind="TRANSACTIONAL",
                participants=[
                    LinkParticipantSpec(
                        hub_name="hub_account",
                        role_name="account",
                        fk_col_name="hk_account",
                        source_col_names=["account_id"],
                    )
                ],
                physical_hints=hints,
            )
        ],
        satellites=[
            CertifiedSatelliteSpec(
                sat_name="sat_account_pii",
                sat_kind="PII",
                parent_name="hub_account",
                source_id="src",
                source_table_id="src:acct",
                physical_hints=hints,
            ),
            CertifiedSatelliteSpec(
                sat_name="sat_account_ext_v2",
                sat_kind="EXT",
                parent_name="hub_account",
                source_id="src",
                source_table_id="src:acct",
                extends_sat_name="sat_account",
                companion_epoch=2,
                physical_hints=hints,
            ),
        ],
    )


def _assert_guided_view_jargon_free(view: GuidedRunView) -> None:
    texts: list[str] = [
        view.headline,
        *view.steps_summary,
        view.readiness_brief.confidence_summary,
        *view.readiness_brief.plain_highlights,
        *view.readiness_brief.watchlist,
        *view.readiness_brief.blocked_reasons,
    ]
    for ent in view.entities:
        texts.extend([ent.title, ent.badge_label, ent.summary])
    for exp in view.explainers.values():
        texts.extend(
            [
                exp.business_purpose,
                exp.history_protection,
                exp.flexible_here,
                exp.lock_in_contrast,
            ]
        )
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

    for txt in texts:
        assert not contains_forbidden_jargon(txt), f"Forbidden jargon leaked into Guided UI: {txt!r}"


def test_clean_certified_run_populates_entities_explainers_and_metadata() -> None:
    translator = GuidedUxTranslator()
    run_state = RunStateResp(
        run_id="run-step6-01",
        project_id="am-ibor-2026",
        step="step6",
        status="COMPLETED",
        policy="balanced",
        phase="S6-07",
        attempt=2,
        budget_turns_used=4,
        budget_tokens_used=12000,
    )
    view = translator.translate_run_view(
        run_state,
        certified_ir=_sample_certified_ir(),
        v7_verdict=SemanticCriticVerdict(score=96, findings=["Clean 5-zone vault structure."]),
        v8_verdict=HorizonCriticVerdict(
            score=91,
            classification="REASONABLY_STABLE",
            bucket_c_watchlist=["Monitor equity ticker feeds in future waves."],
        ),
        ontology_rev_id="rev-v1.0.0",
        step4_run_id="run-step4-01",
        energy_e=0,
    )

    assert len(GUIDED_MILESTONES) == 4
    assert view.milestone_index == 3
    assert view.ontology_rev_id == "rev-v1.0.0"
    assert view.policy == "balanced"
    assert view.step4_run_id == "run-step4-01"
    assert view.readiness_brief.certification_label == "CERTIFIED"
    assert len(view.entities) == 5
    assert set(view.explainers) == {
        "hub_account",
        "hub_planned_benchmark",
        "lnk_account_trade",
        "sat_account_pii",
        "sat_account_ext_v2",
    }
    by_id = {e.entity_id: e for e in view.entities}
    assert by_id["hub_account"].change_impact == "LOCK_IN"
    assert by_id["hub_planned_benchmark"].change_impact == "BUSINESS_READY"
    assert by_id["sat_account_pii"].change_impact == "PRIVACY_ISOLATED"
    assert by_id["sat_account_ext_v2"].change_impact == "COMPANION_TABLE"
    assert view.technical_drawer["v7_score"] == 96
    assert view.technical_drawer["v8_score"] == 91
    _assert_guided_view_jargon_free(view)


def test_jargon_injection_falls_back_to_plain_templates_without_dropping_verdicts() -> None:
    translator = GuidedUxTranslator()
    q_step4 = ClarificationQuestion(
        question_id="q-s4-1",
        concept_name="Account",
        title="Resolve TIER_U3 BKCC key for DV-DYN-004",
        prompt="CEGAR hit TRAP-02 on Hash_Diff and SQLGlot Alg A.5.",
        sample_rows=["Account 1001 (IBOR)"],
        impact_if_locked="Locks BKCC across EVO-01.",
        recommended_answer="BKCC=IBOR",
    )
    sanitized_q4 = translator.translate_clarification_question(q_step4)
    assert sanitized_q4.question_id == "q-s4-1"
    assert not contains_forbidden_jargon(sanitized_q4.title)
    assert not contains_forbidden_jargon(sanitized_q4.prompt)
    assert not contains_forbidden_jargon(sanitized_q4.impact_if_locked)
    assert sanitized_q4.recommended_answer is not None
    assert not contains_forbidden_jargon(sanitized_q4.recommended_answer)

    q_step6_hold = ClarificationQuestion(
        question_id="q-s6-1",
        concept_name="Collateral",
        title="DV-STR-005 ambiguity",
        prompt="Select CDK or BKCC per INV-03.",
        sample_rows=["COLL-99"],
        impact_if_locked="Breaks EVAL-RUN-01 if changed.",
    )
    q_horizon = HorizonQuestion(
        question_id="hq-brk-02",
        brk_code="BRK-02",
        title="BRK-02 CDK widening risk",
        prompt="Check TRAP-08 and DV-AP-005 with Alg A.4.",
        options=[
            HorizonOptionSpec(
                option_id="opt_keep",
                label="Keep current BKCC",
                description="Avoids CEGAR re-run for EVAL-AST-01.",
                implications="May hit BRK-02 later.",
                operator_hint="SET_BKCC",
            ),
            HorizonOptionSpec(
                option_id="opt_harden",
                label="Harden grain",
                description="Protects against future wave drift safely.",
                implications="Adds a companion extension table.",
            ),
        ],
        impact_summary="Impacts TMP-01 and KEY-02.",
    )
    v6b_diag = VerifierDiagnostic(
        gate="V6b",
        rule_id="DV-AP-005",
        severity="WARN",
        entity_name="sat_account_pii",
        waivable=True,
        suggested_waiver_id="WAIV-deadbeef",
        message="DV-AP-005 triggered by Hash_Diff and ONT-AP-002.",
    )
    run_state = RunStateResp(
        run_id="run-step6-hold",
        step="step6",
        status="HOLD_CHECKPOINTED",
        policy="strict",
        phase="S6-06",
        attempt=1,
        budget_turns_used=5,
        budget_tokens_used=20000,
        pending_questions=[q_step6_hold, q_horizon],
    )
    view = translator.translate_run_view(
        run_state,
        certified_ir=_sample_certified_ir(),
        diagnostics=[v6b_diag],
        v7_verdict=SemanticCriticVerdict(
            score=88,
            findings=["Check DV-DYN-004 and BKCC alignment."],
        ),
        v8_verdict=HorizonCriticVerdict(
            score=78,
            classification="NEEDS_STEER",
            bucket_b_questions=[q_horizon],
            bucket_c_watchlist=["Watch BRK-02 CDK."],
        ),
        step4_run_id="run-s4-backlink",
        step4_pending_questions=[q_step4],
        ontology_rev_id="rev-v1.0.0",
    )

    assert len(FALLBACK_TEMPLATES) == 5
    assert view.readiness_brief.certification_label == "UNCERTIFIED"
    assert view.milestone_index == 2
    assert [c.source_step for c in view.decision_cards] == [
        "step4",
        "step6_hold",
        "step6_horizon",
        "step6_v6b",
    ]
    assert "v6b-WAIV-deadbeef" in view.v6b_waiver_targets
    target = view.v6b_waiver_targets["v6b-WAIV-deadbeef"]
    assert (target.waiver_id, target.rule_id, target.entity_name) == (
        "WAIV-deadbeef",
        "DV-AP-005",
        "sat_account_pii",
    )
    # Option IDs & verdicts preserved despite jargon fallback
    horizon_card = view.decision_cards[2]
    assert horizon_card.card_id == "hq-brk-02"
    assert [o.option_id for o in horizon_card.options] == ["opt_keep", "opt_harden"]
    # Raw technical strings preserved in technical_drawer
    assert view.technical_drawer["v7_score"] == 88
    assert view.technical_drawer["v7_findings"] == ["Check DV-DYN-004 and BKCC alignment."]
    assert view.technical_drawer["v8_watchlist_raw"] == ["Watch BRK-02 CDK."]
    assert view.technical_drawer["diagnostic_codes"] == ["V6b:DV-AP-005:sat_account_pii"]
    _assert_guided_view_jargon_free(view)


def test_fast_and_uncertified_draft_readiness_templates() -> None:
    translator = GuidedUxTranslator()
    fast_state = RunStateResp(
        run_id="run-fast",
        step="step6",
        status="COMPLETED",
        policy="fast",
        phase="S6-07",
        attempt=1,
        budget_turns_used=1,
        budget_tokens_used=1000,
    )
    fast_view = translator.translate_run_view(fast_state, certified_ir=_sample_certified_ir())
    assert fast_view.readiness_brief.certification_label == "CERTIFIED_FAST"
    assert fast_view.milestone_index == 3
    _assert_guided_view_jargon_free(fast_view)

    draft_state = RunStateResp(
        run_id="run-draft",
        step="step6",
        status="UNCERTIFIED_DRAFT",
        policy="balanced",
        phase="S6-04",
        attempt=4,
        budget_turns_used=40,
        budget_tokens_used=500000,
    )
    draft_view = translator.translate_run_view(draft_state, certified_ir=_sample_certified_ir())
    assert draft_view.readiness_brief.certification_label == "UNCERTIFIED"
    assert draft_view.milestone_index == 2
    assert draft_view.readiness_brief.blocked_reasons
    _assert_guided_view_jargon_free(draft_view)


def test_all_36_error_codes_have_jargon_free_ux_translations() -> None:
    translator = GuidedUxTranslator()
    catalog = translator.all_error_translations()
    assert set(catalog) == set(ErrorCode)
    assert len(catalog) == 36
    assert set(ERROR_UX_TRANSLATIONS) == set(ErrorCode)

    for code, entry in catalog.items():
        assert entry.plain_title.strip()
        assert entry.plain_summary.strip()
        assert entry.next_step.strip()
        for field_val in (entry.plain_title, entry.plain_summary, entry.next_step):
            assert not FORBIDDEN_GUIDED_JARGON.search(field_val), (
                f"ErrorCode {code} UX text contains forbidden jargon: {field_val!r}"
            )

    problem = create_problem_details(
        ErrorCode.PROJECT_ID_CONFLICT,
        detail="Project 'am-ibor-2026' already exists",
        instance="/api/v1/projects/import",
    )
    translated = translator.translate_problem_details(problem)
    assert translated.error_code == ErrorCode.PROJECT_ID_CONFLICT
    assert translated.http_status == 409
    assert translated.exit_code == 4


def test_sample_rows_and_error_detail_filter_forbidden_jargon() -> None:
    translator = GuidedUxTranslator()
    q = ClarificationQuestion(
        question_id="q-sample-jargon",
        concept_name="Account",
        title="Confirm account identifier",
        prompt="Select which identifier identifies each customer account.",
        sample_rows=[
            "Account 1001",
            "BKCC=IBOR; CEGAR DV-STR-001; Hash_Diff",
            "TRAP-02 fallback row",
        ],
        impact_if_locked="Keeps account records aligned across future updates.",
    )
    sanitized_q = translator.translate_clarification_question(q)
    assert sanitized_q.sample_rows == ["Account 1001"]
    assert all(not contains_forbidden_jargon(r) for r in sanitized_q.sample_rows)

    view = translator.translate_run_view(
        RunStateResp(
            run_id="run-s4-sample",
            step="step4",
            status="HOLD_CHECKPOINTED",
            policy="balanced",
            phase="S4-HOLD",
            attempt=1,
            budget_turns_used=1,
            budget_tokens_used=100,
        ),
        step4_pending_questions=[q],
    )
    assert view.decision_cards[0].sample_evidence == ["Account 1001"]
    _assert_guided_view_jargon_free(view)

    jargon_err = translator.translate_error_code(
        ErrorCode.VERIFICATION_GATE_FAILED,
        detail="CEGAR failed DV-STR-001 on BKCC",
    )
    assert not contains_forbidden_jargon(jargon_err.plain_summary)
    assert "DV-STR-001" not in jargon_err.plain_summary
    assert "BKCC" not in jargon_err.plain_summary

    clean_err = translator.translate_error_code(
        ErrorCode.VERIFICATION_GATE_FAILED,
        detail="Missing column account_id",
    )
    assert "Missing column account_id" in clean_err.plain_summary
    assert not contains_forbidden_jargon(clean_err.plain_summary)

    # Issue #265 Gap 9 rules DV-COL-007 (V2) & DV-AST-005 (V6) are masked in Guided UI
    assert contains_forbidden_jargon("DV-COL-007")
    assert contains_forbidden_jargon("DV-AST-005")
    for rule_code in ("DV-COL-007", "DV-AST-005"):
        err_tr = translator.translate_error_code(
            ErrorCode.VERIFICATION_GATE_FAILED,
            detail=f"Blocked by {rule_code}",
        )
        assert rule_code not in err_tr.plain_summary
        assert not contains_forbidden_jargon(err_tr.plain_summary)

    q_gap9 = translator.translate_clarification_question(
        ClarificationQuestion(
            question_id="q-gap9",
            concept_name="Account",
            title="Fix DV-COL-007 case folding",
            prompt="View failed DV-AST-005 window partitioning.",
            sample_rows=["Account 1001", "DV-COL-007: UPPER(email)", "DV-AST-005: LEAD()"],
            impact_if_locked="Fails DV-AST-005 in Gate V6.",
            recommended_answer="Use DV-COL-007 safe expression",
        )
    )
    assert q_gap9.sample_rows == ["Account 1001"]
    assert not contains_forbidden_jargon(q_gap9.title)
    assert not contains_forbidden_jargon(q_gap9.prompt)
    assert not contains_forbidden_jargon(q_gap9.impact_if_locked)
    assert q_gap9.recommended_answer is not None and not contains_forbidden_jargon(
        q_gap9.recommended_answer
    )

    gap9_view = translator.translate_run_view(
        RunStateResp(
            run_id="run-gap9",
            step="step6",
            status="UNCERTIFIED_DRAFT",
            policy="strict",
            phase="S6-04",
            attempt=1,
            budget_turns_used=2,
            budget_tokens_used=1500,
        ),
        certified_ir=_sample_certified_ir(),
        diagnostics=[
            VerifierDiagnostic(
                gate="V2",
                rule_id="DV-COL-007",
                severity="ERROR",
                entity_name="sat_account_pii",
                waivable=False,
                message="DV-COL-007 case-folding in SAT_HASH_DIFF.",
            ),
            VerifierDiagnostic(
                gate="V6",
                rule_id="DV-AST-005",
                severity="BLOCKER",
                entity_name="esat_account",
                waivable=False,
                message="DV-AST-005 ESAT PARTITION BY mismatch.",
            ),
        ],
        v7_verdict=SemanticCriticVerdict(
            score=72,
            findings=["Resolve DV-COL-007 and DV-AST-005 violations before sealing."],
        ),
    )
    assert gap9_view.v6b_waiver_targets == {}
    assert gap9_view.technical_drawer["diagnostic_codes"] == [
        "V2:DV-COL-007:sat_account_pii",
        "V6:DV-AST-005:esat_account",
    ]
    assert "2 core verification check(s) need attention." in gap9_view.readiness_brief.blocked_reasons
    _assert_guided_view_jargon_free(gap9_view)


def test_inline_glosses_all_11_families_options_tech_details_and_conflict_card() -> None:
    """Verify inline-gloss substitution across all 11 families, option preservation, PII-only technical_details, and conflict card."""
    translator = GuidedUxTranslator()

    # 1. All 11 FORBIDDEN_GUIDED_JARGON families are inline-glossed cleanly without fallback erasure
    family_samples = [
        ("DV-STR/DYN/COL/AST/EVO/AP/G", "Check DV-STR-001, DV-DYN-004, DV-COL-007, DV-AST-005, DV-EVO-002, DV-AP-005, DV-G-001."),
        ("ONT-AP/EVO", "Align ONT-AP-002 and ONT-EVO-001 before commit."),
        ("ALG A.x", "Run Alg A.4 and Alg. A.1a heuristics."),
        ("EVAL-AST/RUN/FMT", "Passed EVAL-AST-01, EVAL-RUN-02, EVAL-FMT-03."),
        ("TRAP/BRK/KEY/TMP/INV/EVO", "Avoid TRAP-02, BRK-02, KEY-01, TMP-01, INV-03, EVO-01."),
        ("BKCC", "Assign BKCC namespace per source."),
        ("CDK", "Include CDK for multi-row child keys."),
        ("CEGAR", "CEGAR loop verified structural safety."),
        ("SQLGlot", "SQLGlot AST check confirmed alias preservation."),
        ("Hash_Diff", "Use Hash_Diff and Hash Diff for change tracking."),
        ("TIER_U3", "Escalate TIER_U3 local key authority."),
    ]
    for family_label, raw_text in family_samples:
        assert contains_forbidden_jargon(raw_text), family_label
        glossed = sanitize_with_inline_glosses(raw_text)
        assert glossed.strip(), family_label
        assert not contains_forbidden_jargon(glossed), f"{family_label} leaked into {glossed!r}"

    # 2. translate_clarification_question preserves options and metadata while glossing jargon + PII
    q_with_opts = ClarificationQuestion(
        question_id="q-opts-1",
        concept_name="Account",
        title="Confirm BKCC & DV-STR-005 for alice@example.com",
        prompt="CEGAR hit TRAP-02 on Hash_Diff and SQLGlot Alg A.5 for SSN 123-45-6789.",
        sample_rows=["Account 1001", "BKCC=CRM; DV-COL-007"],
        impact_if_locked="Locks EVO-01 and TIER_U3.",
        recommended_answer="opt_shared",
        source_agent="dv-semantic-critic",
        risk_category="business_key",
        reversibility="HIGH_LOCK_IN",
        rationale="Keep hub_account stable across BRK-01 waves.",
        scope_entities=["hub_account"],
        scope_tables=["src_crm:crm_accounts"],
        scope_concepts=["Account"],
        options=[
            HorizonOptionSpec(
                option_id="opt_shared",
                label="Unify via BKCC shared key",
                description="Applies DV-DYN-004 containment check.",
                implications="Locks INV-03 across future waves.",
                operator_hint="SET_BKCC",
            ),
            HorizonOptionSpec(
                option_id="opt_sal",
                label="Keep CDK companion table",
                description="Uses ONT-AP-001 isolation.",
                implications="Preserves local keys safely.",
            ),
        ],
    )
    translated_q = translator.translate_clarification_question(q_with_opts)
    assert [o.option_id for o in translated_q.options] == ["opt_shared", "opt_sal"]
    assert translated_q.recommended_answer == "opt_shared"
    assert translated_q.source_agent == "dv-semantic-critic"
    assert translated_q.scope_entities == ["hub_account"]
    assert translated_q.scope_tables == ["src_crm:crm_accounts"]
    assert translated_q.scope_concepts == ["Account"]
    assert translated_q.rationale is not None and not contains_forbidden_jargon(translated_q.rationale)
    for opt in translated_q.options:
        assert not contains_forbidden_jargon(opt.label)
        assert not contains_forbidden_jargon(opt.description)
        assert not contains_forbidden_jargon(opt.implications)
        # Note "SET_BKCC" contains "BKCC" (non-alnum '_' triggers jargon boundary) -> operator_hint cleared cleanly
        assert opt.operator_hint is None

    # 3. technical_details enforces PII-only redaction (strips PII/placeholders, keeps rule codes/BKCC/etc.)
    raw_pii_q = q_with_opts.model_copy(
        update={
            "title": "Confirm BKCC for alice@example.com <MASKED_PII>",
            "prompt": "DV-COL-007 check for SSN 123-45-6789 [REDACTED_EMAIL]",
        }
    )
    view = translator.translate_run_view(
        RunStateResp(
            run_id="run-tech-pii",
            step="step6",
            status="HOLD_CHECKPOINTED",
            policy="balanced",
            phase="S6-05",
            attempt=1,
            budget_turns_used=1,
            budget_tokens_used=500,
            pending_questions=[raw_pii_q],
        )
    )
    hold_card = view.decision_cards[0]
    assert hold_card.source_agent == "dv-semantic-critic"
    assert hold_card.technical_details["raw_title"] == "Confirm BKCC for"
    assert "DV-COL-007" in str(hold_card.technical_details["raw_prompt"])
    assert "alice@example.com" not in str(hold_card.technical_details)
    assert "123-45-6789" not in str(hold_card.technical_details)
    assert "<MASKED_PII>" not in str(hold_card.technical_details)
    assert "[REDACTED_EMAIL]" not in str(hold_card.technical_details)

    # 4. build_v1_v6_conflict_card builds non-waivable conflict card with conflicting_decision_ids
    v2_diag = VerifierDiagnostic(
        gate="V2",
        rule_id="DV-COL-007",
        severity="ERROR",
        entity_name="sat_account_pii",
        concept_uri="urn:opendv:Account",
        waivable=False,
        message="DV-COL-007 Hash_Diff violation for alice@example.com [REDACTED_SSN].",
        conflicting_decision_ids=["dec-1111aaaa", "dec-2222bbbb"],
    )
    conflict_card = build_v1_v6_conflict_card(v2_diag)
    assert conflict_card.card_id == "conflict-DV-COL-007-sat_account_pii"
    assert conflict_card.is_non_waivable_conflict is True
    assert conflict_card.source_step == "step6_v6b"
    assert conflict_card.source_agent == "verifier"
    assert conflict_card.conflicting_decision_ids == ["dec-1111aaaa", "dec-2222bbbb"]
    assert conflict_card.options == []
    assert conflict_card.recommended_option_id == "revise_or_revoke"
    assert not contains_forbidden_jargon(conflict_card.title)
    assert not contains_forbidden_jargon(conflict_card.plain_summary)
    assert not contains_forbidden_jargon(conflict_card.why_it_matters)
    assert conflict_card.technical_details["gate"] == "V2"
    assert conflict_card.technical_details["rule_id"] == "DV-COL-007"
    assert conflict_card.technical_details["conflicting_decision_ids"] == [
        "dec-1111aaaa",
        "dec-2222bbbb",
    ]
    assert "DV-COL-007" in str(conflict_card.technical_details["raw_message"])
    assert "alice@example.com" not in str(conflict_card.technical_details["raw_message"])
    assert "[REDACTED_SSN]" not in str(conflict_card.technical_details["raw_message"])

    # Also verify translate_run_view emits conflict cards ahead of V6b without creating waiver target
    view_conflict = translator.translate_run_view(
        RunStateResp(
            run_id="run-v2-conflict",
            step="step6",
            status="UNCERTIFIED_DRAFT",
            policy="balanced",
            phase="S6-04",
            attempt=1,
            budget_turns_used=1,
            budget_tokens_used=500,
        ),
        certified_ir=_sample_certified_ir(),
        diagnostics=[v2_diag],
    )
    assert [c.card_id for c in view_conflict.decision_cards] == [
        "conflict-DV-COL-007-sat_account_pii"
    ]
    assert view_conflict.decision_cards[0].is_non_waivable_conflict is True
    assert view_conflict.v6b_waiver_targets == {}
    _assert_guided_view_jargon_free(view_conflict)

"""Focused regression tests for Batch B: critic fallback circuit breaker, V8 verdict preservation, short-circuit/budget passthrough, and CLI remediation ordering."""

from __future__ import annotations

from typing import Any

import pytest

from opendv.cli._output_holds import build_hold_remediation
from opendv.modeling import (
    DVModelingRequest,
    ModelingPreferences,
    ModelingResumeInput,
    model_vault,
)
from opendv.modeling._horizon_helpers import make_post_steer_exhausted_question
from opendv.modeling.critics import run_v8_horizon_critic
from opendv.modeling.horizon import run_v8_outer_loop
from opendv.models.diagnostics import (
    AntiPatternJustification,
    ClarificationQuestion,
    HorizonOptionSpec,
    HorizonQuestion,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import ControlSignalRecord, RunCheckpointRecord
from opendv.models.json_hasher import sha256_jcs
from opendv.models.policy import HarnessBudget
from opendv.models.project import HorizonAssumptionSpec
from opendv.models.wire_dtos_discovery import HoldAnswersReq, RunStateResp
from opendv.models.wire_dtos_vault import (
    BucketAOperatorCall,
    HorizonCriticVerdict,
    SemanticCriticVerdict,
)
from opendv.storage import DuckDbProverAdapter
from opendv.verifier import run_l1_codemods
from opendv.verifier.ports import VerifierContext, VerifierReport
from tests.agents.test_cegar_modeling_and_horizon import (
    PUBLIC_AM,
    _build_12trap_draft,
    _build_12trap_ontology,
)
from tests.helpers import (
    DeterministicMockHarness,
    InMemoryControlSignalReader,
    InMemoryRunCheckpointStore,
    InMemoryRunEventSink,
    ModelingMockHarness,
)
from tests.modeling.test_mmad_critics_and_clusters import (
    _RecordingModelingPort,
    _build_small_modeling_fixture,
)
from opendv.sources.profiler import profile_source


def _hq(
    qid: str,
    *,
    brk_code: str = "BRK-01",
    opt_ids: tuple[str, ...] = ("steer",),
) -> HorizonQuestion:
    return HorizonQuestion(
        question_id=qid,
        brk_code=brk_code,
        title=f"Title {qid}",
        prompt=f"Prompt {qid}",
        options=[
            HorizonOptionSpec(
                option_id=oid,
                label=oid.title(),
                description=f"Choice {oid}",
                implications="Updates horizon state.",
            )
            for oid in opt_ids
        ],
        impact_summary="Impact.",
    )


@pytest.mark.asyncio
async def test_secondary_critic_circuit_breaker_and_fallback_event() -> None:
    """V7 auto-fallback disables failed secondary provider for remainder of run only."""
    profiles, ontology, draft = _build_small_modeling_fixture()
    sink = InMemoryRunEventSink()

    def _primary_resp(req: Any) -> Any:
        if req.agent_id == "ship-vault":
            return draft
        if req.agent_id == "dv-semantic-critic":
            return SemanticCriticVerdict(score=94)
        return HorizonCriticVerdict(score=92, classification="REASONABLY_STABLE")

    def _secondary_fail(_req: Any) -> Any:
        raise OpenDVError(
            "secondary timed out",
            error_code=ErrorCode.AGENT_EXECUTION_FAILED,
            context={"reason": "cli_timeout"},
        )

    primary = _RecordingModelingPort(
        provider="agy", model_id="Gemini 4 Neon (High)", responder=_primary_resp
    )
    secondary = _RecordingModelingPort(
        provider="claude-cli", model_id="claude-opus-4-6", responder=_secondary_fail
    )
    res1 = await model_vault(
        DVModelingRequest(
            run_id="run-cb-1",
            project_id="proj-cb",
            ontology=ontology,
            profiles=profiles,
            policy="balanced",
            harness=primary,
            secondary_critic_harness=secondary,
            prover=DuckDbProverAdapter(),
            event_sink=sink,
            modeling_preferences=ModelingPreferences(cross_provider_critics="auto"),
        )
    )
    assert res1.status == "CERTIFIED"
    assert res1.v7_verdict is not None and res1.v7_verdict.cross_provider_paired is False
    assert [r.agent_id for r in secondary.requests] == ["dv-semantic-critic"]
    assert [r.agent_id for r in primary.requests] == [
        "ship-vault",
        "dv-semantic-critic",
        "dv-horizon-critic",
    ]
    fbs = res1.telemetry["critic_fallbacks"]
    assert len(fbs) == 1
    assert fbs[0]["gate"] == "V7"
    assert fbs[0]["failed_provider"] == "claude-cli"
    assert fbs[0]["fallback_provider"] == "agy"
    assert fbs[0]["reason"] == "cli_timeout"
    fb_events = [
        ev
        for ev in sink.events
        if ev.event_type == "STAGE_UPDATE" and ev.payload.get("status") == "FALLBACK"
    ]
    assert len(fb_events) == 1
    assert "V7" in fb_events[0].payload["stage"]
    assert "cli_timeout" in fb_events[0].payload["stage"]

    # Fresh run starts with an empty circuit breaker set (per-run scope).
    secondary.requests.clear()
    await model_vault(
        DVModelingRequest(
            run_id="run-cb-2",
            project_id="proj-cb",
            ontology=ontology,
            profiles=profiles,
            policy="balanced",
            harness=primary,
            secondary_critic_harness=secondary,
            prover=DuckDbProverAdapter(),
            modeling_preferences=ModelingPreferences(cross_provider_critics="auto"),
        )
    )
    assert [r.agent_id for r in secondary.requests] == ["dv-semantic-critic"]

    # Direct run_v8_horizon_critic records AGENT_NOT_CONFIGURED fallback and skips when disabled.
    _, cert_ir, _ = run_l1_codemods(draft, profiles=profiles, ontology=ontology)
    disabled: set[str] = set()
    telem: dict[str, Any] = {}
    sink_v8 = InMemoryRunEventSink()
    sec_missing = _RecordingModelingPort(
        provider="claude-cli",
        model_id="claude-opus-4-6",
        responder=lambda _r: (_ for _ in ()).throw(
            OpenDVError("missing bin", error_code=ErrorCode.AGENT_NOT_CONFIGURED)
        ),
    )
    await run_v8_horizon_critic(
        run_id="run-v8-cb",
        ir=cert_ir,
        profiles=profiles,
        locks=None,
        horizon_assumptions=(),
        policy="balanced",
        budget=HarnessBudget(max_turns=4, max_tokens=20_000, timeout_seconds=30),
        harness=primary,
        secondary_critic_harness=sec_missing,
        modeling_preferences=ModelingPreferences(cross_provider_critics="auto"),
        event_sink=sink_v8,
        disabled_secondary_providers=disabled,
        telemetry=telem,
    )
    assert "claude-cli" in disabled
    assert telem["critic_fallbacks"][0]["gate"] == "V8"
    assert telem["critic_fallbacks"][0]["reason"] == "AGENT_NOT_CONFIGURED"
    assert len(sec_missing.requests) == 1
    await run_v8_horizon_critic(
        run_id="run-v8-cb",
        ir=cert_ir,
        profiles=profiles,
        locks=None,
        horizon_assumptions=(),
        policy="balanced",
        budget=HarnessBudget(max_turns=4, max_tokens=20_000, timeout_seconds=30),
        harness=primary,
        secondary_critic_harness=sec_missing,
        modeling_preferences=ModelingPreferences(cross_provider_critics="auto"),
        disabled_secondary_providers=disabled,
        telemetry=telem,
    )
    assert len(sec_missing.requests) == 1


@pytest.mark.asyncio
async def test_revert_preserves_waivers_checks_gates_and_matches_v8_verdict() -> None:
    """Revert merges persisted_waivers, refuses failing IR, and attaches only SHA-matched v8_verdict."""
    profiles, ontology, draft = _build_small_modeling_fixture()
    _, clean_cert, _ = run_l1_codemods(draft, profiles=profiles, ontology=ontology)
    prover = DuckDbProverAdapter()
    clean_sha = sha256_jcs(clean_cert.model_dump(mode="json"))

    def _cp(run_id: str, v8: HorizonCriticVerdict) -> RunCheckpointRecord:
        return RunCheckpointRecord(
            run_id=run_id,
            step="step6",
            phase="S6-06",
            status="HOLD_CHECKPOINTED",
            last_seq=1,
            ontology_rev_id=ontology.ontology_version,
            sources_fingerprint="fp",
            budget_turns_used=1,
            budget_tokens_used=100,
            token_count_source="reported",
            prior_v8_verdict_json=v8.model_dump_json(),
        )

    matched_v8 = HorizonCriticVerdict(
        score=88, classification="REASONABLY_STABLE", evaluated_ir_sha256=clean_sha
    )
    res_match = await model_vault(
        DVModelingRequest(
            run_id="run-rev-match",
            project_id="proj-slice14",
            ontology=ontology,
            profiles=profiles,
            policy="balanced",
            prover=prover,
            harness=ModelingMockHarness(DeterministicMockHarness()),
            resume=ModelingResumeInput(
                checkpoint=_cp("run-rev-match", matched_v8),
                revert_to_pre_steer=True,
                pre_steer_fallback_draft_ir=draft,
                pre_steer_fallback_certified_ir=clean_cert,
            ),
        )
    )
    assert res_match.status == "CERTIFIED"
    assert res_match.v8_verdict is not None and res_match.v8_verdict.score == 88

    stale_v8 = matched_v8.model_copy(update={"evaluated_ir_sha256": "0" * 64})
    res_stale = await model_vault(
        DVModelingRequest(
            run_id="run-rev-stale",
            project_id="proj-slice14",
            ontology=ontology,
            profiles=profiles,
            policy="balanced",
            prover=prover,
            harness=ModelingMockHarness(DeterministicMockHarness()),
            resume=ModelingResumeInput(
                checkpoint=_cp("run-rev-stale", stale_v8),
                revert_to_pre_steer=True,
                pre_steer_fallback_draft_ir=draft,
                pre_steer_fallback_certified_ir=clean_cert,
            ),
        )
    )
    assert res_stale.status == "CERTIFIED"
    assert res_stale.v8_verdict is None

    # Persisted waiver is merged on revert and stale v8_verdict is dropped because cert SHA changed.
    waiver = AntiPatternJustification(
        waiver_id="W-PERSIST-1",
        rule_id="DV-AP-004",
        entity_name="sat_account_core",
        rationale="Approved persisted steward waiver retained across revert.",
        actor="human",
        reviewed_by_v7=True,
    )
    res_waiv = await model_vault(
        DVModelingRequest(
            run_id="run-rev-waiver",
            project_id="proj-slice14",
            ontology=ontology,
            profiles=profiles,
            policy="balanced",
            persisted_waivers=[waiver],
            prover=prover,
            harness=ModelingMockHarness(DeterministicMockHarness()),
            resume=ModelingResumeInput(
                checkpoint=_cp("run-rev-waiver", matched_v8),
                revert_to_pre_steer=True,
                pre_steer_fallback_draft_ir=draft,
                pre_steer_fallback_certified_ir=clean_cert,
            ),
        )
    )
    assert res_waiv.status == "CERTIFIED"
    assert res_waiv.certified_ir is not None
    assert "W-PERSIST-1" in [j.waiver_id for j in res_waiv.certified_ir.justifications]
    assert res_waiv.v8_verdict is None

    # Revert on a broken IR failing V1-V6 / deterministic_energy checkpoints UNCERTIFIED_DRAFT.
    prof12 = profile_source("trap_db", "duckdb", str(PUBLIC_AM / "ds_cegar_12trap.duckdb"))
    ont12 = _build_12trap_ontology()
    bad_draft = _build_12trap_draft([prof12], defective=True)
    _, bad_cert, _ = run_l1_codemods(bad_draft, profiles=[prof12], ontology=ont12)
    res_bad = await model_vault(
        DVModelingRequest(
            run_id="run-rev-bad",
            project_id="proj_12trap",
            ontology=ont12,
            profiles=[prof12],
            policy="balanced",
            prover=prover,
            harness=ModelingMockHarness(DeterministicMockHarness()),
            resume=ModelingResumeInput(
                revert_to_pre_steer=True,
                pre_steer_fallback_draft_ir=bad_draft,
                pre_steer_fallback_certified_ir=bad_cert,
            ),
        )
    )
    assert res_bad.status == "UNCERTIFIED_DRAFT"
    assert res_bad.telemetry["reverted"] is True

    # accept-best preserves only SHA-matched v8_verdict.
    for tag, v8_in, expect_kept in (
        ("match", matched_v8, True),
        ("stale", stale_v8, False),
    ):
        rid = f"run-acc-v8-{tag}"
        ctrl = InMemoryControlSignalReader(
            [
                ControlSignalRecord(
                    signal_id=f"sig-{tag}",
                    run_id=rid,
                    action="accept-best",
                    created_at="2026-12-20T00:00:00Z",
                )
            ]
        )
        res_acc = await model_vault(
            DVModelingRequest(
                run_id=rid,
                project_id="proj-slice14",
                ontology=ontology,
                profiles=profiles,
                policy="balanced",
                prover=prover,
                control_reader=ctrl,
                harness=ModelingMockHarness(
                    DeterministicMockHarness(scripts_by_agent={"ship-vault": [draft]})
                ),
                resume=ModelingResumeInput(checkpoint=_cp(rid, v8_in)),
            )
        )
        assert res_acc.status == "CERTIFIED"
        assert (res_acc.v8_verdict is not None) is expect_kept


@pytest.mark.asyncio
async def test_horizon_short_circuit_and_budget_passthrough() -> None:
    """Short-circuit requires SHA match + empty bucket_b (and empty bucket_a on accept); V8 runs past max_turns/max_tokens with unclamped per-turn timeout."""
    profiles, ontology, draft = _build_small_modeling_fixture()
    _, cert_ir, _ = run_l1_codemods(draft, profiles=profiles, ontology=ontology)
    ir_sha = sha256_jcs(cert_ir.model_dump(mode="json"))
    vctx = VerifierContext(profiles=profiles, ontology=ontology, policy="balanced")
    clean_rep = VerifierReport(passed=True)
    acc_cap = [
        HorizonAssumptionSpec(
            assumption_id="ha-hq-v8-steer-cap",
            brk_code="BRK-01",
            title="Cap",
            notes="accept",
            steward_decision="ACCEPT",
        )
    ]
    acc_low = [
        HorizonAssumptionSpec(
            assumption_id="ha-hq-v8-low-score",
            brk_code="BRK-01",
            title="Accept low score",
            notes="accept",
            steward_decision="ACCEPT",
        )
    ]
    widen_op = BucketAOperatorCall(
        operator="WIDEN_TYPE_TO_DECIMAL",
        sat_name="sat_account_core",
        source_column="balance",
        params={"target_column": "balance", "precision": "28", "scale": "6"},
    )
    seen_timeouts: list[int] = []

    def _v8_ok(req: Any) -> HorizonCriticVerdict:
        seen_timeouts.append(req.budget.timeout_seconds)
        return HorizonCriticVerdict(score=91, classification="REASONABLY_STABLE")

    port = _RecordingModelingPort(provider="agy", model_id="m", responder=_v8_ok)
    base_bgt = HarnessBudget(max_turns=10, max_tokens=10_000, timeout_seconds=100)

    # 1. Exact SHA + empty bucket_b + post_steer + acc_cap -> short-circuit (0 V8 calls).
    sc_ok = await run_v8_outer_loop(
        run_id="r-sc-ok",
        draft_ir=draft,
        certified_ir=cert_ir,
        verifier_report=clean_rep,
        verifier_ctx=vctx,
        profiles=profiles,
        locks=None,
        prior_ir=None,
        prover=None,
        policy="balanced",
        budget=base_bgt,
        harness=port,
        horizon_assumptions=acc_cap,
        src_fingerprint="fp",
        turns_used=0,
        tokens_used=0,
        token_count_source="reported",
        seq_ref=[0],
        event_sink=None,
        checkpoint_store=None,
        post_steer=True,
        prior_v8_verdict=HorizonCriticVerdict(
            score=72, classification="NEEDS_STEER", evaluated_ir_sha256=ir_sha
        ),
    )
    assert sc_ok.status == "PROCEED" and sc_ok.v8_calls_used == 0

    # 2. Exact SHA + empty bucket_b + empty bucket_a + acc_low + not post_steer -> short-circuit.
    sc_acc = await run_v8_outer_loop(
        run_id="r-sc-acc",
        draft_ir=draft,
        certified_ir=cert_ir,
        verifier_report=clean_rep,
        verifier_ctx=vctx,
        profiles=profiles,
        locks=None,
        prior_ir=None,
        prover=None,
        policy="balanced",
        budget=base_bgt,
        harness=port,
        horizon_assumptions=acc_low,
        src_fingerprint="fp",
        turns_used=0,
        tokens_used=0,
        token_count_source="reported",
        seq_ref=[0],
        event_sink=None,
        checkpoint_store=None,
        post_steer=False,
        prior_v8_verdict=HorizonCriticVerdict(
            score=74, classification="HUMAN_REVIEW_REQUIRED", evaluated_ir_sha256=ir_sha
        ),
    )
    assert sc_acc.status == "PROCEED" and sc_acc.v8_calls_used == 0

    # 3. Stale SHA, non-empty bucket_b, or non-empty bucket_a (on accept) -> MUST NOT short-circuit;
    #    per-turn timeout_seconds passes through unclamped.
    for tag, is_post, assump, bad_v8 in (
        (
            "stale",
            True,
            acc_cap,
            HorizonCriticVerdict(score=72, classification="NEEDS_STEER", evaluated_ir_sha256="f" * 64),
        ),
        (
            "bktb",
            True,
            acc_cap,
            HorizonCriticVerdict(
                score=72,
                classification="HUMAN_REVIEW_REQUIRED",
                evaluated_ir_sha256=ir_sha,
                bucket_b_questions=[_hq("hq-b")],
            ),
        ),
        (
            "bkta-acc",
            False,
            acc_low,
            HorizonCriticVerdict(
                score=72,
                classification="NEEDS_STEER",
                evaluated_ir_sha256=ir_sha,
                bucket_a_ops=[widen_op],
            ),
        ),
    ):
        port.requests.clear()
        seen_timeouts.clear()
        out = await run_v8_outer_loop(
            run_id=f"r-sc-{tag}",
            draft_ir=draft,
            certified_ir=cert_ir,
            verifier_report=clean_rep,
            verifier_ctx=vctx,
            profiles=profiles,
            locks=None,
            prior_ir=None,
            prover=None,
            policy="balanced",
            budget=base_bgt,
            harness=port,
            horizon_assumptions=assump,
            src_fingerprint="fp",
            turns_used=0,
            tokens_used=0,
            token_count_source="reported",
            seq_ref=[0],
            event_sink=None,
            checkpoint_store=None,
            post_steer=is_post,
            prior_v8_verdict=bad_v8,
        )
        assert out.v8_calls_used == 1
        assert seen_timeouts == [100]
        assert base_bgt.timeout_seconds == 100

    # 4. Exhausted synthesis turn/token budget still runs single V8 audit pass (no hold loop or score=0).
    port.requests.clear()
    seen_timeouts.clear()
    v8_over_bgt = await run_v8_outer_loop(
        run_id="r-v8-over-bgt",
        draft_ir=draft,
        certified_ir=cert_ir,
        verifier_report=clean_rep,
        verifier_ctx=vctx,
        profiles=profiles,
        locks=None,
        prior_ir=None,
        prover=None,
        policy="balanced",
        budget=HarnessBudget(max_turns=1, max_tokens=500, timeout_seconds=60),
        harness=port,
        horizon_assumptions=(),
        src_fingerprint="fp",
        turns_used=1,
        tokens_used=500,
        token_count_source="reported",
        seq_ref=[0],
        event_sink=None,
        checkpoint_store=None,
        prior_v8_verdict=None,
    )
    assert v8_over_bgt.status == "PROCEED"
    assert v8_over_bgt.v8_calls_used == 1
    assert v8_over_bgt.v8_verdict.score == 91
    assert seen_timeouts == [60]


@pytest.mark.asyncio
async def test_honest_post_steer_exhausted_and_scoped_cli_remediation() -> None:
    """Budget-exhausted post-steer steer resume reports honest prompt/flags; CLI reorders only targeted holds."""
    profiles, ontology, draft = _build_small_modeling_fixture()
    _, cert_ir, _ = run_l1_codemods(draft, profiles=profiles, ontology=ontology)
    cp = RunCheckpointRecord(
        run_id="run-ps-bgt",
        step="step6",
        phase="S6-06",
        status="HOLD_CHECKPOINTED",
        last_seq=1,
        ontology_rev_id=ontology.ontology_version,
        sources_fingerprint="fp",
        pending_questions=[_hq("hq-v8-low-score", opt_ids=("steer",))],
        budget_turns_used=5,
        budget_tokens_used=50_000,
        token_count_source="reported",
    )
    res = await model_vault(
        DVModelingRequest(
            run_id="run-ps-bgt",
            project_id="proj-slice14",
            ontology=ontology,
            profiles=profiles,
            policy="balanced",
            budget=HarnessBudget(max_turns=5, max_tokens=50_000, timeout_seconds=60),
            prover=DuckDbProverAdapter(),
            harness=ModelingMockHarness(DeterministicMockHarness()),
            checkpoint_store=InMemoryRunCheckpointStore(),
            resume=ModelingResumeInput(
                checkpoint=cp,
                hold_answers=HoldAnswersReq(answers={"hq-v8-low-score": "steer"}),
                resumed_draft_ir=draft,
                resumed_certified_ir=cert_ir,
            ),
        )
    )
    assert res.status == "HOLD_CHECKPOINTED"
    assert res.checkpoint is not None
    assert res.checkpoint.phase == "S6-06"
    q = res.pending_questions[0]
    assert q.question_id == "hq-v8-post-steer-exhausted"
    assert q.prompt == (
        "Post-steer synthesis skipped: token/turn budget exhausted. "
        "Accept/revert pre-steer schema or raise budget."
    )
    assert [o.option_id for o in q.options] == ["accept", "revert"]
    assert res.checkpoint.resume_payload.get("v8_post_steer_exhausted") is True
    assert res.checkpoint.resume_payload.get("v8_post_steer_budget_exhausted") is True

    # Default (K_max exhausted) wording stays distinct.
    q_kmax = make_post_steer_exhausted_question()
    assert "K_max" in q_kmax.prompt
    assert [o.option_id for o in q_kmax.options] == ["steer", "revert"]

    def _state(qs: list[ClarificationQuestion | HorizonQuestion]) -> RunStateResp:
        return RunStateResp(
            run_id="run-cli",
            project_id="p1",
            step="step6",
            status="HOLD_CHECKPOINTED",
            phase="S6-06",
            attempt=1,
            budget_turns_used=1,
            budget_tokens_used=100,
            pending_questions=qs,
        )

    # 1. hq-v8-post-steer-exhausted with revert -> accept, revert, steer
    rem_ps = build_hold_remediation("p1", _state([q]))
    cmds_ps = [a.command or "" for a in rem_ps.actions]
    assert [
        next(f for f in ("--action accept", "--action revert", "--action steer") if f in c)
        for c in cmds_ps
    ] == ["--action accept", "--action revert", "--action steer"]

    # 2. hq-v8-regression without revert -> accept, steer
    rem_reg = build_hold_remediation("p1", _state([_hq("hq-v8-regression", opt_ids=("accept_best",))]))
    cmds_reg = [a.command or "" for a in rem_reg.actions]
    assert len(cmds_reg) == 2
    assert "--action accept" in cmds_reg[0]
    assert "--action steer" in cmds_reg[1]

    # 3. Normal Bucket-B BRK-01 hold stays untouched -> steer, accept
    rem_brk = build_hold_remediation("p1", _state([_hq("hq-brk-01", brk_code="BRK-01", opt_ids=("steer",))]))
    cmds_brk = [a.command or "" for a in rem_brk.actions]
    assert len(cmds_brk) == 2
    assert "--action steer" in cmds_brk[0]
    assert "--action accept" in cmds_brk[1]

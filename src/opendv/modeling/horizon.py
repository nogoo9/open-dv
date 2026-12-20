"""Gate V8 Horizon outer loop, S6-06 STEER/REVERT resolution, and question deduplication."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from opendv.modeling._engine_helpers import emit_run_event, save_checkpoint
from opendv.modeling._horizon_helpers import (
    _q,
    deduplicate_horizon_questions,
    format_horizon_key,
    horizon_question_dedup_key,
    make_post_steer_exhausted_question,
    matching_v8_verdict,
    record_horizon_assumptions_from_answers,
    resolve_s606_resume_action,
    with_revert_option,
)
from opendv.modeling._modeling_progress import OnLiveStateFn, stage_payload
from opendv.modeling._progress_preview import emit_horizon_progress, notify_live_state
from opendv.modeling._v8_anchor import compute_steering_model_score
from opendv.modeling.critics import evaluate_v7_and_v6b, run_v8_horizon_critic
from opendv.modeling.models import make_v8_low_score_question
from opendv.modeling.patch_simulator import verify_bucket_a_codemods
from opendv.modeling.ports import (
    ModelingCheckpointStore,
    ModelingEventSink,
    ModelingHarnessPort,
    ModelingPackLoader,
)
from opendv.models.diagnostics import HorizonQuestion
from opendv.models.events import RunCheckpointRecord
from opendv.models.json_hasher import sha256_jcs
from opendv.models.modeling_decisions import ProjectModelingDecision
from opendv.models.modeling_preferences import ModelingPreferences, ProvingRowStorePort
from opendv.models.ontology import GraphAOntology
from opendv.models.policy import CEGAR_POLICY_SPECS, CegarPolicy, HarnessBudget, ModelTier
from opendv.models.project import EvolutionLockSpec, HorizonAssumptionSpec
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir import DraftVaultIR
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.wire_dtos_vault import (
    DraftPreviewRecord,
    HorizonCriticVerdict,
    SemanticCriticVerdict,
)
from opendv.verifier.ports import IRRuntimeProver, VerifierContext, VerifierReport


@dataclass
class HorizonOutcome:
    """Result of executing the bounded S6-06 V8 Horizon outer loop."""

    status: Literal["PROCEED", "HOLD_CHECKPOINTED"]
    draft_ir: DraftVaultIR
    certified_ir: CertifiedVaultIR
    verifier_report: VerifierReport
    v8_verdict: HorizonCriticVerdict
    horizon_assumptions: list[HorizonAssumptionSpec]
    horizon_auto_steers_used: int
    v8_calls_used: int
    turns_added: int
    tokens_added: int
    token_count_source: Literal["reported", "estimated"] = "estimated"
    checkpoint: RunCheckpointRecord | None = None
    pre_steer_fallback_ref: str | None = None
    pre_steer_fallback_draft_ir: DraftVaultIR | None = None
    pre_steer_fallback_certified_ir: CertifiedVaultIR | None = None
    answered_horizon_keys: list[str] = field(default_factory=list)
    v7_verdict: SemanticCriticVerdict | None = None
    steering_score_before: float | None = None
    steering_score_after: float | None = None


async def run_v8_outer_loop(
    *,
    run_id: str, draft_ir: DraftVaultIR, certified_ir: CertifiedVaultIR,
    verifier_report: VerifierReport, verifier_ctx: VerifierContext,
    profiles: Sequence[SourceProfile], locks: EvolutionLockSpec | None,
    prior_ir: CertifiedVaultIR | None, prover: IRRuntimeProver | None, policy: CegarPolicy,
    budget: HarnessBudget, harness: ModelingHarnessPort,
    secondary_critic_harness: ModelingHarnessPort | None = None,
    horizon_assumptions: Sequence[HorizonAssumptionSpec], src_fingerprint: str,
    turns_used: int, tokens_used: int, token_count_source: str, seq_ref: list[int],
    event_sink: ModelingEventSink | None, checkpoint_store: ModelingCheckpointStore | None,
    model_overrides: Mapping[str, str] | None = None,
    modeling_preferences: ModelingPreferences | None = None,
    business_context_hints: str | None = None, guide_markdown: str | None = None,
    pack_loader: ModelingPackLoader | None = None, v7_verdict: SemanticCriticVerdict | None = None,
    v7_critic_tier: ModelTier = "FRONTIER_CRITIC",
    horizon_review_requested: bool = False, last_sig_seq: int = 0, hints: Sequence[str] = (),
    accept_best_requested: bool = False, post_steer: bool = False,
    pre_steer_fallback_ref: str | None = None,
    pre_steer_fallback_draft_ir: DraftVaultIR | None = None,
    pre_steer_fallback_certified_ir: CertifiedVaultIR | None = None,
    answered_horizon_keys: Sequence[str] = (), on_live_state: OnLiveStateFn | None = None,
    attempt: int = 1, max_attempts: int = 1, sanitize_text: Callable[[str], str] | None = None,
    on_draft_preview: Callable[[DraftPreviewRecord], None] | None = None, wave_number: int = 1,
    active_modeling_decisions: Sequence[ProjectModelingDecision] = (),
    prior_v8_verdict: HorizonCriticVerdict | None = None,
    ontology: GraphAOntology | None = None,
    proving_row_store: ProvingRowStorePort | None = None,
    disabled_secondary_providers: set[str] | None = None,
    telemetry: dict[str, Any] | None = None,
) -> HorizonOutcome:
    """Execute bounded V8 Horizon outer loop (<= 1 steer, <= 1 post-steer V8 pass)."""
    assumptions = list(horizon_assumptions)
    ak = list(dict.fromkeys(answered_horizon_keys))
    ta = ka = steers = vc = 0
    tok_src: Literal["reported", "estimated"] = (
        "reported" if token_count_source == "reported" else "estimated"
    )
    bd, bc, br = draft_ir, certified_ir, verifier_report
    fb_ref, fb_draft, fb_cert = (
        pre_steer_fallback_ref, pre_steer_fallback_draft_ir, pre_steer_fallback_certified_ir
    )
    acc_low = any(a.steward_decision == "ACCEPT" for a in assumptions)
    acc_reg = any(
        a.assumption_id == "ha-hq-v8-regression" and a.steward_decision == "ACCEPT"
        for a in assumptions
    )
    acc_cap = acc_reg or any(
        a.assumption_id == "ha-hq-v8-steer-cap" and a.steward_decision == "ACCEPT"
        for a in assumptions
    )
    cur_v7 = v7_verdict
    v7s = v7_verdict.score if v7_verdict else None
    eff_ontology = ontology if ontology is not None else verifier_ctx.ontology
    steer_before: float | None = None
    steer_after: float | None = None

    def _out(
        status: Literal["PROCEED", "HOLD_CHECKPOINTED"], v: HorizonCriticVerdict,
        cp: RunCheckpointRecord | None = None,
    ) -> HorizonOutcome:
        return HorizonOutcome(
            status=status, draft_ir=bd, certified_ir=bc, verifier_report=br, v8_verdict=v,
            horizon_assumptions=assumptions, horizon_auto_steers_used=steers, v8_calls_used=vc,
            turns_added=ta, tokens_added=ka, token_count_source=tok_src, checkpoint=cp,
            pre_steer_fallback_ref=fb_ref, pre_steer_fallback_draft_ir=fb_draft,
            pre_steer_fallback_certified_ir=fb_cert, answered_horizon_keys=ak,
            v7_verdict=cur_v7, steering_score_before=steer_before,
            steering_score_after=steer_after,
        )

    def _hold(
        v: HorizonCriticVerdict, qs: Sequence[HorizonQuestion],
        extra: dict[str, str | int | bool | list[str]],
    ) -> HorizonOutcome:
        pq = [with_revert_option(q) for q in qs] if (fb_cert or fb_ref) else list(qs)
        cp = save_checkpoint(
            run_id=run_id, phase="S6-06", status="HOLD_CHECKPOINTED",
            ontology_version=bc.ontology_version, src_fingerprint=src_fingerprint,
            pending_questions=pq, turns_used=turns_used + ta, tokens_used=tokens_used + ka,
            token_count_source=tok_src, seq_ref=seq_ref, event_sink=event_sink,
            checkpoint_store=checkpoint_store, extra=extra, last_sig_seq=last_sig_seq,
            hints=hints, accept_best_requested=accept_best_requested,
            horizon_review_requested=horizon_review_requested, effective_budget=budget,
            policy=policy, v7_score=v7s, post_steer=post_steer or steers > 0,
            answered_horizon_keys=ak, pre_steer_fallback_ref=fb_ref,
            prior_v8_verdict_json=v.model_dump_json(),
        )
        return _out("HOLD_CHECKPOINTED", v, cp)

    async def _call_v8(*, refresh_preview: bool = False) -> HorizonCriticVerdict:
        nonlocal vc, ta, ka, tok_src
        v, vr = await run_v8_horizon_critic(
            run_id=run_id, ir=bc, profiles=profiles, locks=locks,
            horizon_assumptions=assumptions, policy=policy,
            budget=budget, harness=harness,
            secondary_critic_harness=secondary_critic_harness, ontology=eff_ontology,
            model_overrides=model_overrides, modeling_preferences=modeling_preferences,
            business_context_hints=business_context_hints, guide_markdown=guide_markdown,
            pack_loader=pack_loader, event_sink=event_sink,
            disabled_secondary_providers=disabled_secondary_providers, telemetry=telemetry,
            seq_ref=seq_ref,
        )
        vc += 1
        ta += vr.turns_used
        ka += vr.total_tokens
        if vr.token_count_source == "reported":
            tok_src = "reported"
        nv = v.model_copy(
            update={"bucket_b_questions": deduplicate_horizon_questions(v.bucket_b_questions, ak)}
        )
        emit_horizon_progress(
            event_sink, run_id, seq_ref=seq_ref, sanitize_text=sanitize_text, attempt=attempt,
            max_attempts=max_attempts, verdict=nv, cert_ir=bc, report=br, v7_score=v7s,
            turns_used=turns_used + ta, tokens_used=tokens_used + ka,
            refresh_preview=refresh_preview, on_draft_preview=on_draft_preview,
            wave_number=wave_number,
        )
        return nv

    def _hold_if_needed(v: HorizonCriticVerdict, *, is_post: bool) -> HorizonOutcome | None:
        if v.bucket_b_questions:
            return _hold(v, v.bucket_b_questions, {"v8_classification": v.classification})
        if v.score >= 85 and not v.bucket_a_ops:
            return _out("PROCEED", v)
        if not is_post and v.bucket_a_ops and not acc_reg:
            return None
        if (
            (is_post and (acc_cap or accept_best_requested))
            or acc_reg
            or (not v.bucket_a_ops and acc_low)
        ):
            return _out("PROCEED", v)
        if is_post and v.bucket_a_ops:
            return _hold(v, [_q(
                "hq-v8-steer-cap", "Post-steer horizon review required",
                "Additional steering requires confirmation.", "accept",
                "Accept steered schema", "Limits post-steer V8 check to 1 pass.",
            )], {"v8_steer_cap_reached": True})
        return _hold(
            v, [make_v8_low_score_question(v.score)],
            {"v8_low_score_pause": True, "v8_score": v.score},
        )

    emit_run_event(
        event_sink, seq_ref, run_id=run_id, event_type="STAGE_UPDATE",
        payload=stage_payload("S6-06", 1, energy_e=br.energy_e, status="RUNNING"),
    )
    notify_live_state(
        on_live_state, phase="v8_horizon", attempt=attempt,
        turns_used=turns_used, tokens_used=tokens_used, seq_ref=seq_ref,
    )
    matched_prior = matching_v8_verdict(
        prior_v8_verdict, sha256_jcs(bc.model_dump(mode="json"))
    )
    if (
        matched_prior is not None
        and not matched_prior.bucket_b_questions
        and (
            (post_steer and acc_cap)
            or acc_reg
            or (acc_low and not post_steer and not matched_prior.bucket_a_ops)
        )
    ):
        return _out("PROCEED", matched_prior)
    v = await _call_v8()
    if early := _hold_if_needed(v, is_post=post_steer):
        return early

    fb_ref = fb_ref or f"sha256:{sha256_jcs(bc.model_dump(mode='json'))}"
    fb_draft, fb_cert = fb_draft or bd, fb_cert or bc
    vctx = verifier_ctx
    pre_steer_score = compute_steering_model_score(
        bc, br, v, profiles=profiles, locks=locks, ontology=eff_ontology,
        justifications=list(vctx.persisted_waivers),
        ontology_waivers=list(vctx.ontology_waivers),
        horizon_assumptions=assumptions, run_id=run_id,
    )
    try:
        bver = verify_bucket_a_codemods(
            bd,
            bucket_a_ops=v.bucket_a_ops,
            verifier_ctx=vctx,
            locks=locks,
            prior_ir=prior_ir,
            modeling_preferences=modeling_preferences,
            best_cert=bc,
            v7_verdict=v7_verdict,
            prover=prover,
            active_decisions=active_modeling_decisions,
            apply_wave_delta=False,
            proving_row_store=proving_row_store,
        )
    except ValueError as exc:
        return _hold(v, [_q(
            "hq-v8-regression", "Horizon auto-steer regressed symbolic gates",
            f"Bucket A steer had incomplete operator parameters ({exc}); prior candidate retained.",
            "accept_best", "Accept retained schema", "Retains prior passing candidate.",
        )], {"v8_regression_ratchet": True})
    bres = bver.bucket_result
    if bres is not None and bres.requires_bucket_b:
        esc_b = deduplicate_horizon_questions(bres.bucket_b_escalations, ak)
        return _hold(v, esc_b or bres.bucket_b_escalations, {"v8_bucket_b_escalation": True})

    sd, sc = bver.draft_ir, bver.certified_ir
    assert bver.verifier_report is not None
    sr = bver.verifier_report
    if (
        sr.v1_v6_fail_count > 0 or sr.deterministic_energy > 0
        or (policy == "strict" and sr.v6b_fail_count > 0)
    ):
        return _hold(v, [_q(
            "hq-v8-regression", "Horizon auto-steer regressed symbolic gates",
            "Bucket A steer regressed gates; prior candidate retained.", "accept_best",
            "Accept retained schema", "Retains prior passing candidate.",
        )], {"v8_regression_ratchet": True})

    (
        sd, sc, sr, new_v7, _v7_e, v7_t, v7_tok, v7_tsrc,
    ) = await evaluate_v7_and_v6b(
        run_id=run_id, draft_l1=sd, cert_ir=sc, report=sr, base_ctx=vctx,
        profiles=profiles, ontology=vctx.ontology, policy=policy,
        budget=budget,
        harness=harness, secondary_critic_harness=secondary_critic_harness,
        turns_used_offset=turns_used + ta, tokens_used_offset=tokens_used + ka,
        v7_critic_tier=v7_critic_tier, model_overrides=model_overrides,
        modeling_preferences=modeling_preferences or ModelingPreferences(),
        business_context_hints=business_context_hints, guide_markdown=guide_markdown,
        pack_loader=pack_loader, horizon_assumptions=assumptions, prior_v8_verdict=v,
        event_sink=event_sink, active_modeling_decisions=active_modeling_decisions,
        telemetry=telemetry, disabled_secondary_providers=disabled_secondary_providers,
        seq_ref=seq_ref,
    )
    ta += v7_t
    ka += v7_tok
    if v7_tsrc == "reported":
        tok_src = "reported"
    pspec = CEGAR_POLICY_SPECS[policy]
    if new_v7 is not None and (
        (pspec.v7_floor is not None and new_v7.score < pspec.v7_floor)
        or sr.deterministic_energy > 0
        or (policy == "strict" and sr.v6b_fail_count > 0)
    ):
        return _hold(v, [_q(
            "hq-v8-regression", "Horizon auto-steer regressed semantic critic gate",
            "Bucket A steer regressed Gate V7; prior candidate retained.", "accept_best",
            "Accept retained schema", "Retains prior passing candidate.",
        )], {
            "v8_regression_ratchet": True,
            "v8_v7_regression": True,
            "post_steer_v7_score": new_v7.score,
        })
    if new_v7 is not None:
        cur_v7 = new_v7
        v7s = new_v7.score

    steers += 1
    bd, bc, br = sd, sc, sr

    v = await _call_v8(refresh_preview=True)
    steer_before = pre_steer_score
    steer_after = compute_steering_model_score(
        bc, br, v, profiles=profiles, locks=locks, ontology=eff_ontology,
        justifications=list(vctx.persisted_waivers),
        ontology_waivers=list(vctx.ontology_waivers),
        horizon_assumptions=assumptions, run_id=run_id,
    )
    emit_run_event(
        event_sink, seq_ref, run_id=run_id, event_type="STAGE_UPDATE",
        payload=stage_payload(
            "S6-06", attempt, energy_e=br.energy_e, status="STEERED",
            steering_score_before=steer_before, steering_score_after=steer_after,
        ),
    )
    return _hold_if_needed(v, is_post=True) or _out("PROCEED", v)


async def run_v8_step(ctx: Any, best: Any) -> HorizonOutcome:
    """Execute run_v8_outer_loop using RunCtx and CandidateState."""
    req = ctx.req
    max_att = 1 if req.policy == "symbolic_only" else max(1, CEGAR_POLICY_SPECS[req.policy].k_max)
    return await run_v8_outer_loop(
        run_id=req.run_id, draft_ir=best.draft_ir, certified_ir=best.certified_ir,
        verifier_report=best.report, verifier_ctx=ctx.base_ctx, profiles=req.profiles,
        locks=req.wave.evolution_locks, prior_ir=req.wave.prior_certified_ir, prover=ctx.prover,
        policy=req.policy, budget=ctx.budget, harness=ctx.harness,
        secondary_critic_harness=req.secondary_critic_harness,
        horizon_assumptions=ctx.assumptions, src_fingerprint=ctx.src_fp,
        turns_used=ctx.turns_used, tokens_used=ctx.tokens_used, token_count_source=ctx.tok_source,
        seq_ref=ctx.seq_ref, event_sink=ctx.sink, checkpoint_store=ctx.cp_store,
        model_overrides=req.model_overrides, modeling_preferences=req.modeling_preferences,
        business_context_hints=req.business_context_hints, guide_markdown=ctx.guide_text,
        pack_loader=req.pack_loader, v7_verdict=best.v7_verdict,
        v7_critic_tier=req.v7_critic_tier,
        horizon_review_requested=ctx.horizon_review_requested, last_sig_seq=ctx.last_sig_seq[0],
        hints=ctx.hints, accept_best_requested=ctx.accept_best_requested, post_steer=ctx.post_steer,
        pre_steer_fallback_ref=ctx.fb_ref, pre_steer_fallback_draft_ir=ctx.fb_draft,
        pre_steer_fallback_certified_ir=ctx.fb_cert, answered_horizon_keys=ctx.answered_hkeys,
        on_live_state=ctx.on_live_state, attempt=len(ctx.attempts), max_attempts=max_att,
        sanitize_text=req.sanitize_text, on_draft_preview=req.on_draft_preview,
        wave_number=ctx.wave_number, active_modeling_decisions=req.active_modeling_decisions,
        prior_v8_verdict=ctx.prior_v8_verdict, ontology=req.ontology,
        proving_row_store=req.proving_row_store,
        disabled_secondary_providers=ctx.disabled_secondary_providers, telemetry=ctx.telemetry,
    )


__all__ = [
    "HorizonOutcome", "deduplicate_horizon_questions", "format_horizon_key",
    "horizon_question_dedup_key", "make_post_steer_exhausted_question",
    "record_horizon_assumptions_from_answers", "resolve_s606_resume_action",
    "run_v8_outer_loop", "run_v8_step", "with_revert_option",
]

"""Gate V8 Horizon outer loop, S6-06 STEER/REVERT resolution, and question deduplication."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from opendv.modeling._engine_helpers import emit_run_event, save_checkpoint
from opendv.modeling._interrupt_policy import evaluate_steered_report
from opendv.modeling._modeling_progress import (
    OnLiveStateFn,
    emit_horizon_progress,
    notify_live_state,
    stage_payload,
)
from opendv.modeling.critics import run_v8_horizon_critic
from opendv.modeling.models import make_v8_low_score_question
from opendv.modeling.ports import (
    ModelingCheckpointStore,
    ModelingEventSink,
    ModelingHarnessPort,
    ModelingPackLoader,
)
from opendv.models.diagnostics import HorizonOptionSpec, HorizonQuestion
from opendv.models.events import RunCheckpointRecord
from opendv.models.json_hasher import sha256_jcs
from opendv.models.modeling_decisions import ProjectModelingDecision
from opendv.models.modeling_preferences import ModelingPreferences
from opendv.models.policy import CEGAR_POLICY_SPECS, CegarPolicy, HarnessBudget
from opendv.models.project import EvolutionLockSpec, HorizonAssumptionSpec
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir import DraftVaultIR
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.wire_dtos_discovery import HoldAnswersReq
from opendv.models.wire_dtos_vault import (
    DraftPreviewRecord,
    HorizonCriticVerdict,
    SemanticCriticVerdict,
)
from opendv.verifier.l1_codemods import run_l1_codemods
from opendv.verifier.ports import IRRuntimeProver, VerifierContext, VerifierReport

_ENTITY_COL_RE = re.compile(r"\b([a-z][a-z0-9_]*)\.([a-z][a-z0-9_]*)\b")
_DV_ENTITY_RE = re.compile(r"\b((?:hub|lnk|t_lnk|sat|mas|esat|ref|brg|pit|sal)_[a-z0-9_]+)\b")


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


def horizon_question_dedup_key(question: HorizonQuestion) -> tuple[str, str, str]:
    """Derive canonical (brk_code, entity_name, column_name) deduplication tuple."""
    brk = question.brk_code.strip().upper()
    text = " ".join(
        p for p in (*(o.operator_hint or "" for o in question.options),
                    question.title, question.prompt, question.question_id) if p
    )
    if (dot := _ENTITY_COL_RE.search(text)):
        return (brk, dot.group(1), dot.group(2))
    ent = _DV_ENTITY_RE.search(text)
    return (brk, ent.group(1), "") if ent else (brk, question.question_id, "")


def format_horizon_key(key: tuple[str, str, str]) -> str:
    """Serialize (brk_code, entity_name, column_name) key into a stable string."""
    return f"{key[0]}|{key[1]}|{key[2]}"


def deduplicate_horizon_questions(
    questions: Sequence[HorizonQuestion], answered_keys: Collection[str] = (),
) -> list[HorizonQuestion]:
    """Deduplicate HorizonQuestion items by (brk_code, entity_name, column_name)."""
    seen, out = set(answered_keys), []
    for q in questions:
        k = format_horizon_key(horizon_question_dedup_key(q))
        if k not in seen and q.question_id not in seen:
            seen.add(k)
            out.append(q)
    return out


def _classify_option(
    question: HorizonQuestion, answer: str,
) -> Literal["ACCEPT", "STEER", "REVERT"]:
    norm = answer.strip().lower()
    if norm in ("revert", "steer"):
        return "REVERT" if norm == "revert" else "STEER"
    for opt in question.options:
        if (oid := opt.option_id.strip().lower()) == norm:
            hint = (opt.operator_hint or "").strip().upper()
            if oid == "revert":
                return "REVERT"
            return "STEER" if oid == "steer" or hint.startswith("STEER") else "ACCEPT"
    return "ACCEPT"


def resolve_s606_resume_action(
    pending_questions: Sequence[HorizonQuestion], answers: HoldAnswersReq | None,
    *, revert_requested: bool = False,
) -> Literal["PROCEED", "STEER", "REVERT"]:
    """Resolve explicit Steward S6-06 resume mode from structured answers and flags."""
    if revert_requested:
        return "REVERT"
    if not (aa := answers.answers if answers else None):
        return "PROCEED"
    if (top := (aa.get("action") or aa.get("__action__") or "").strip().lower()) in (
        "revert", "steer",
    ):
        return "REVERT" if top == "revert" else "STEER"
    q_by_id = {q.question_id: q for q in pending_questions}
    decs = [
        _classify_option(q_by_id[qid], raw) if qid in q_by_id else raw.strip().upper()
        for qid, raw in aa.items() if qid not in ("action", "__action__")
    ]
    return "REVERT" if "REVERT" in decs else ("STEER" if "STEER" in decs else "PROCEED")


def record_horizon_assumptions_from_answers(
    existing: Sequence[HorizonAssumptionSpec], pending_questions: Sequence[HorizonQuestion],
    answers: HoldAnswersReq | None, *, existing_keys: Sequence[str] = (),
) -> tuple[list[HorizonAssumptionSpec], list[str]]:
    """Persist Steward Horizon choices into HorizonAssumptionSpec and answered dedup keys."""
    updated, keys = list(existing), list(dict.fromkeys(existing_keys))
    if not (aa := answers.answers if answers else None):
        return updated, keys
    idx_by_id = {a.assumption_id: i for i, a in enumerate(updated)}
    extra = [f.strip() for f in aa.get("added_fields", "").split(",") if f.strip()]
    for q in pending_questions:
        ans = aa.get(q.question_id)
        if not ans and q.question_id.startswith("hq-v8-"):
            ans = aa.get("action") or aa.get("__action__") or (
                aa.get("hq-v8-low-score") if q.question_id != "hq-v8-low-score" else None
            )
        if not ans or (dec := _classify_option(q, ans)) == "REVERT":
            continue
        aid = f"ha-{q.question_id}"
        spec = HorizonAssumptionSpec(
            assumption_id=aid, brk_code=q.brk_code, title=q.title, notes=ans,
            steward_decision="STEER" if dec == "STEER" else "ACCEPT",
            selected_option_ids=[ans], added_fields=extra,
        )
        if aid in idx_by_id:
            updated[idx_by_id[aid]] = spec
        else:
            idx_by_id[aid] = len(updated)
            updated.append(spec)
        if (k := format_horizon_key(horizon_question_dedup_key(q))) not in keys:
            keys.append(k)
    return updated, keys


def with_revert_option(question: HorizonQuestion) -> HorizonQuestion:
    """Append an explicit 'revert' HorizonOptionSpec when pre-steer fallback is available."""
    if any(opt.option_id == "revert" for opt in question.options):
        return question
    return question.model_copy(update={"options": [*question.options, HorizonOptionSpec(
        option_id="revert", label="Revert to pre-steer schema",
        description="Restore pre-steer snapshot without re-synthesis.",
        implications="Discards steered modifications.",
    )]})


def _q(
    qid: str, title: str, prompt: str, opt_id: str, opt_label: str, impact: str,
) -> HorizonQuestion:
    return HorizonQuestion(
        question_id=qid, brk_code="BRK-01", title=title, prompt=prompt,
        options=[HorizonOptionSpec(
            option_id=opt_id, label=opt_label,
            description="Proceed with choice.", implications="Updates S6-06 horizon state.",
        )],
        impact_summary=impact,
    )


def make_post_steer_exhausted_question() -> HorizonQuestion:
    """Build S6-06 hold question when post-STEER synthesis exhausts K_max."""
    return with_revert_option(_q(
        "hq-v8-post-steer-exhausted", "Post-steer synthesis did not reach certification",
        "Steered synthesis exhausted K_max without passing all gates. Revert or re-steer.",
        "steer", "Retry steer", "Preserves pre-steer certified snapshot for direct revert.",
    ))


async def run_v8_outer_loop(
    *,
    run_id: str, draft_ir: DraftVaultIR, certified_ir: CertifiedVaultIR,
    verifier_report: VerifierReport, verifier_ctx: VerifierContext,
    profiles: Sequence[SourceProfile], locks: EvolutionLockSpec | None,
    prior_ir: CertifiedVaultIR | None, prover: IRRuntimeProver | None, policy: CegarPolicy,
    budget: HarnessBudget, harness: ModelingHarnessPort,
    horizon_assumptions: Sequence[HorizonAssumptionSpec], src_fingerprint: str,
    turns_used: int, tokens_used: int, token_count_source: str, seq_ref: list[int],
    event_sink: ModelingEventSink | None, checkpoint_store: ModelingCheckpointStore | None,
    model_overrides: Mapping[str, str] | None = None,
    modeling_preferences: ModelingPreferences | None = None,
    business_context_hints: str | None = None, guide_markdown: str | None = None,
    pack_loader: ModelingPackLoader | None = None, v7_verdict: SemanticCriticVerdict | None = None,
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
    acc_cap = any(
        a.assumption_id in ("ha-hq-v8-steer-cap", "ha-hq-v8-regression")
        and a.steward_decision == "ACCEPT"
        for a in assumptions
    )
    v7s = v7_verdict.score if v7_verdict else None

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
            horizon_assumptions=assumptions, policy=policy, budget=budget, harness=harness,
            model_overrides=model_overrides, modeling_preferences=modeling_preferences,
            business_context_hints=business_context_hints, guide_markdown=guide_markdown,
            pack_loader=pack_loader, event_sink=event_sink,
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
        if not is_post and v.bucket_a_ops:
            return None
        if (is_post and (acc_cap or accept_best_requested)) or (not v.bucket_a_ops and acc_low):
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
    if post_steer and acc_cap and prior_v8_verdict is not None:
        return _out("PROCEED", prior_v8_verdict)
    v = await _call_v8()
    if early := _hold_if_needed(v, is_post=post_steer):
        return early

    fb_ref = fb_ref or f"sha256:{sha256_jcs(bc.model_dump(mode='json'))}"
    fb_draft, fb_cert = fb_draft or bd, fb_cert or bc
    vctx = verifier_ctx
    sd, sc, bres = run_l1_codemods(
        bd, profiles=profiles, ontology=vctx.ontology, locks=locks, prior_ir=prior_ir,
        bucket_a_ops=v.bucket_a_ops, cdc_volatility_by_table=vctx.cdc_volatility_by_table,
        fk_turnover_by_table=vctx.fk_turnover_by_table,
        entity_count_overrides=vctx.entity_count_overrides,
        modeling_preferences=modeling_preferences,
    )
    if bres is not None and bres.requires_bucket_b:
        esc_b = deduplicate_horizon_questions(bres.bucket_b_escalations, ak)
        return _hold(v, esc_b or bres.bucket_b_escalations, {"v8_bucket_b_escalation": True})

    sd, sc, sr = evaluate_steered_report(
        sd, sc, bc, v7_verdict, vctx, prover=prover, active_decisions=active_modeling_decisions,
    )
    if (
        sr.v1_v6_fail_count > 0 or sr.deterministic_energy > 0
        or (policy == "strict" and sr.v6b_fail_count > 0)
    ):
        return _hold(v, [_q(
            "hq-v8-regression", "Horizon auto-steer regressed symbolic gates",
            "Bucket A steer regressed gates; prior candidate retained.", "accept_best",
            "Accept retained schema", "Retains prior passing candidate.",
        )], {"v8_regression_ratchet": True})

    steers += 1
    bd, bc, br = sd, sc, sr

    v = await _call_v8(refresh_preview=True)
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
        horizon_assumptions=ctx.assumptions, src_fingerprint=ctx.src_fp,
        turns_used=ctx.turns_used, tokens_used=ctx.tokens_used, token_count_source=ctx.tok_source,
        seq_ref=ctx.seq_ref, event_sink=ctx.sink, checkpoint_store=ctx.cp_store,
        model_overrides=req.model_overrides, modeling_preferences=req.modeling_preferences,
        business_context_hints=req.business_context_hints, guide_markdown=ctx.guide_text,
        pack_loader=req.pack_loader, v7_verdict=best.v7_verdict,
        horizon_review_requested=ctx.horizon_review_requested, last_sig_seq=ctx.last_sig_seq[0],
        hints=ctx.hints, accept_best_requested=ctx.accept_best_requested, post_steer=ctx.post_steer,
        pre_steer_fallback_ref=ctx.fb_ref, pre_steer_fallback_draft_ir=ctx.fb_draft,
        pre_steer_fallback_certified_ir=ctx.fb_cert, answered_horizon_keys=ctx.answered_hkeys,
        on_live_state=ctx.on_live_state, attempt=len(ctx.attempts), max_attempts=max_att,
        sanitize_text=req.sanitize_text, on_draft_preview=req.on_draft_preview,
        wave_number=ctx.wave_number, active_modeling_decisions=req.active_modeling_decisions,
        prior_v8_verdict=ctx.prior_v8_verdict,
    )


__all__ = [
    "HorizonOutcome", "deduplicate_horizon_questions", "format_horizon_key",
    "horizon_question_dedup_key", "make_post_steer_exhausted_question",
    "record_horizon_assumptions_from_answers", "resolve_s606_resume_action",
    "run_v8_outer_loop", "run_v8_step", "with_revert_option",
]

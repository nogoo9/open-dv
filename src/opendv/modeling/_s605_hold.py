"""Helpers for Step-6 S6-05 hold state accumulation, interrupt sessions, and advisories."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

import opendv.modeling._engine_helpers as eh
from opendv.modeling._engine_helpers import _int_or, _PVal, _slist
from opendv.modeling._interrupt_policy import (
    attach_conflicting_decision_ids,
    can_hold_for_origin,
    deduplicate_clarifications,
    is_blocking_interrupts_enabled,
    question_dedup_key,
)
from opendv.modeling._progress_preview import emit_ctx_progress
from opendv.modeling.models import CandidateState, DVModelingResult
from opendv.models.diagnostics import ClarificationQuestion, HorizonQuestion
from opendv.models.modeling_preferences import ModelingPreferences
from opendv.models.pii_tokenizer import mask_pipe_tables_in_text, strip_pii_spans
from opendv.models.vault_ir import DraftVaultIR
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.wire_dtos_discovery import HoldAnswersReq
from opendv.models.wire_dtos_vault import SemanticCriticVerdict
from opendv.verifier.ports import VerifierReport
from opendv.verifier.v2_5_gates import run_v1_to_v6_gates

# Legacy alias; runtime uses ModelingPreferences.max_interrupt_rounds.
MAX_S605_HOLD_ROUNDS = ModelingPreferences().max_interrupt_rounds
_SYNTHESIS_HOLD_CAP = 5
_V7_HOLD_CAP = 3


@dataclass(frozen=True)
class S605HoldState:
    """Decoded S6-05 synthesis and V7 interrupt hold counters, answers, and dedup keys."""

    synthesis_hold_rounds: int
    total_hold_rounds: int
    answered_dedup_keys: set[str]
    interrupt_origin: str
    merged_ha: HoldAnswersReq | None
    answered_qids: set[str]
    extra: dict[str, _PVal]


def decode_s605_answers(raw: object) -> dict[str, str]:
    """Decode JSON-serialized prior S6-05 answers from checkpoint resume_payload."""
    if not isinstance(raw, str) or not raw.strip():
        return {}
    loaded = json.loads(raw)
    if not isinstance(loaded, dict):
        return {}
    return {str(k): str(v) for k, v in loaded.items()}


def load_s605_hold_state(
    cp_p: Mapping[str, object],
    ha_ans: HoldAnswersReq | None,
    prior_answered_qids: Iterable[str],
    *,
    pending_questions: Sequence[ClarificationQuestion | HorizonQuestion] = (),
) -> S605HoldState:
    """Accumulate S6-05 hold answers, round counters, and canonical dedup keys across resumes."""
    legacy_rounds = _int_or(cp_p.get("s605_hold_rounds"), 0)
    synthesis_rounds = _int_or(cp_p.get("s605_synthesis_hold_rounds"), legacy_rounds)
    total_rounds = _int_or(cp_p.get("s605_total_hold_rounds"), synthesis_rounds)
    interrupt_origin = str(cp_p.get("s605_interrupt_origin") or "")

    merged = decode_s605_answers(cp_p.get("s605_answered_answers_json"))
    if ha_ans and ha_ans.answers:
        merged.update(ha_ans.answers)
    merged_ha = HoldAnswersReq(answers=merged) if merged else None
    answered_qids = set(prior_answered_qids) | set(merged)

    dedup_keys = {
        k.strip().casefold() for k in _slist(cp_p.get("s605_answered_dedup_keys")) if k.strip()
    }
    for q in pending_questions:
        if isinstance(q, ClarificationQuestion) and q.question_id in answered_qids:
            dedup_keys.add(question_dedup_key(q))

    extra: dict[str, _PVal] = {}
    if synthesis_rounds > 0:
        extra["s605_synthesis_hold_rounds"] = synthesis_rounds
    if total_rounds > 0:
        extra["s605_total_hold_rounds"] = total_rounds
    if dedup_keys:
        extra["s605_answered_dedup_keys"] = sorted(dedup_keys)
    if merged:
        extra["s605_answered_answers_json"] = json.dumps(merged, sort_keys=True)
    return S605HoldState(
        synthesis_hold_rounds=synthesis_rounds,
        total_hold_rounds=total_rounds,
        answered_dedup_keys=dedup_keys,
        interrupt_origin=interrupt_origin,
        merged_ha=merged_ha,
        answered_qids=answered_qids,
        extra=extra,
    )


def merge_s605_hold_state(
    cp_p: Mapping[str, object],
    ha_ans: HoldAnswersReq | None,
    prior_answered_qids: Iterable[str],
    *,
    pending_questions: Sequence[ClarificationQuestion | HorizonQuestion] = (),
) -> tuple[int, HoldAnswersReq | None, set[str], dict[str, _PVal]]:
    """Backwards-compatible wrapper returning S6-05 synthesis round count and state."""
    st = load_s605_hold_state(
        cp_p, ha_ans, prior_answered_qids, pending_questions=pending_questions
    )
    return st.synthesis_hold_rounds, st.merged_ha, st.answered_qids, st.extra


def _clean_text(value: str) -> str:
    return strip_pii_spans(mask_pipe_tables_in_text(value), strip_placeholders=True)


def sanitize_clarification_question(question: ClarificationQuestion) -> ClarificationQuestion:
    """Strip raw PII spans and redaction placeholders from a ClarificationQuestion."""
    return question.model_copy(
        update={
            "title": _clean_text(question.title),
            "prompt": _clean_text(question.prompt),
            "impact_if_locked": _clean_text(question.impact_if_locked),
            "rationale": _clean_text(question.rationale) if question.rationale else None,
            "sample_rows": [_clean_text(row) for row in question.sample_rows],
        }
    )


def run_gates_and_tag(ctx: eh.RunCtx, cert_ir: CertifiedVaultIR) -> VerifierReport:
    """Run V1-V6b gates and tag diagnostics with colliding ACTIVE decision IDs."""
    report = run_v1_to_v6_gates(
        cert_ir,
        ctx.base_ctx,
        prover=ctx.prover,
        include_v6b=True,
        proving_row_store=ctx.req.proving_row_store,
    )
    attach_conflicting_decision_ids(
        report,
        cert_ir,
        ontology=ctx.req.ontology,
        active_decisions=ctx.req.active_modeling_decisions,
    )
    return report


@dataclass
class InterruptSession:
    """Mutable per-run S6-05 hold state, dedup ledger, and downgraded advisory tracker."""

    synthesis_hold_rounds: int
    total_hold_rounds: int
    answered_dedup_keys: set[str]
    interrupt_origin: str
    merged_ha: HoldAnswersReq | None
    answered_qids: set[str]
    extra: dict[str, _PVal]
    advisories: list[ClarificationQuestion] = field(default_factory=list)
    _seen_advisory_keys: set[str] = field(default_factory=set)

    def can_hold_survey(self, ctx: eh.RunCtx) -> bool:
        return is_blocking_interrupts_enabled(
            ctx.req.policy, ctx.req.modeling_preferences, ctx.req.interrupts_mode
        )

    def _record_advisories(
        self,
        ctx: eh.RunCtx,
        items: Sequence[ClarificationQuestion],
        *,
        origin: Literal["synthesis_interrupt", "v7_critic_interrupt"],
        attempt_idx: int,
        max_attempts: int,
    ) -> None:
        added: list[ClarificationQuestion] = []
        for raw in items:
            clean = sanitize_clarification_question(raw)
            dk = question_dedup_key(clean)
            if dk in self._seen_advisory_keys:
                continue
            self._seen_advisory_keys.add(dk)
            self.advisories.append(clean)
            added.append(clean)
        if not added:
            return
        emit_ctx_progress(
            ctx,
            phase="synthesis" if origin == "synthesis_interrupt" else "v7_critic",
            stage_id="S6-02" if origin == "synthesis_interrupt" else "S6-04",
            attempt=attempt_idx,
            max_attempts=max_attempts,
            item_kind="advisory",
            item_label=f"{len(added)} modeling advisory(s)",
            recent_items=[q.title for q in added[:10]],
        )

    def _evaluate_interrupts(
        self,
        ctx: eh.RunCtx,
        raw_questions: Sequence[ClarificationQuestion],
        *,
        origin: Literal["synthesis_interrupt", "v7_critic_interrupt"],
        cap: int,
        attempt_idx: int,
        max_attempts: int,
    ) -> tuple[list[ClarificationQuestion], list[ClarificationQuestion]]:
        deduped = deduplicate_clarifications(
            raw_questions,
            answered_qids=self.answered_qids,
            answered_dedup_keys=self.answered_dedup_keys,
            active_decisions=ctx.req.active_modeling_decisions,
        )
        blocking = [q for q in deduped if q.reversibility == "HIGH_LOCK_IN"]
        reversible = [q for q in deduped if q.reversibility != "HIGH_LOCK_IN"]
        hold_ok = can_hold_for_origin(
            origin,
            policy=ctx.req.policy,
            prefs=ctx.req.modeling_preferences,
            interrupts_mode=ctx.req.interrupts_mode,
            synthesis_hold_rounds=self.synthesis_hold_rounds,
            total_hold_rounds=self.total_hold_rounds,
        )
        if hold_ok and blocking:
            hold_qs = blocking[:cap]
            downgraded = [*reversible, *blocking[cap:]]
        else:
            hold_qs = []
            downgraded = [*blocking, *reversible]
        if downgraded:
            self._record_advisories(
                ctx, downgraded, origin=origin, attempt_idx=attempt_idx, max_attempts=max_attempts
            )
        return hold_qs, downgraded

    def maybe_hold_synthesis(
        self,
        ctx: eh.RunCtx,
        draft: DraftVaultIR,
        attempt_idx: int,
        max_attempts: int,
    ) -> DVModelingResult | None:
        hold_qs, downgraded = self._evaluate_interrupts(
            ctx,
            draft.pending_clarifications,
            origin="synthesis_interrupt",
            cap=_SYNTHESIS_HOLD_CAP,
            attempt_idx=attempt_idx,
            max_attempts=max_attempts,
        )
        if not hold_qs:
            if downgraded:
                prev = int(ctx.telemetry.get("s605_suppressed_clarifications", 0))
                ctx.telemetry["s605_suppressed_clarifications"] = prev + len(downgraded)
            return None
        extra: dict[str, _PVal] = {
            **self.extra,
            "attempt": attempt_idx,
            "s605_synthesis_hold_rounds": self.synthesis_hold_rounds + 1,
            "s605_total_hold_rounds": self.total_hold_rounds + 1,
            "s605_interrupt_origin": "synthesis_interrupt",
        }
        return self.attach_advisories(
            eh.checkpoint_result(
                ctx,
                status="HOLD_CHECKPOINTED",
                phase="S6-05",
                questions=hold_qs,
                extra=extra,
                draft_ir=draft,
            )
        )

    def maybe_hold_v7(
        self,
        ctx: eh.RunCtx,
        v7_v: SemanticCriticVerdict | None,
        cand: CandidateState,
        draft_l1: DraftVaultIR,
        attempt_idx: int,
        max_attempts: int,
    ) -> DVModelingResult | None:
        if v7_v is None or not v7_v.interrupt_questions:
            return None
        hold_qs, _downgraded = self._evaluate_interrupts(
            ctx,
            v7_v.interrupt_questions,
            origin="v7_critic_interrupt",
            cap=_V7_HOLD_CAP,
            attempt_idx=attempt_idx,
            max_attempts=max_attempts,
        )
        if not hold_qs:
            return None
        extra: dict[str, _PVal] = {
            **self.extra,
            "attempt": attempt_idx,
            "v7_score": v7_v.score,
            "s605_synthesis_hold_rounds": self.synthesis_hold_rounds,
            "s605_total_hold_rounds": self.total_hold_rounds + 1,
            "s605_interrupt_origin": "v7_critic_interrupt",
        }
        return self.attach_advisories(
            eh.checkpoint_result(
                ctx,
                status="HOLD_CHECKPOINTED",
                phase="S6-05",
                questions=hold_qs,
                extra=extra,
                best=cand,
                draft_ir=draft_l1,
            )
        )

    def attach_advisories(self, result: DVModelingResult) -> DVModelingResult:
        if not self.advisories:
            return result
        return result.model_copy(update={"advisories": list(self.advisories)})


def init_interrupt_session(
    ctx: eh.RunCtx,
    cp_p: Mapping[str, object],
    pending_questions: Sequence[ClarificationQuestion | HorizonQuestion] = (),
) -> InterruptSession:
    """Initialize InterruptSession from checkpoint resume_payload and HoldAnswersReq."""
    st = load_s605_hold_state(
        cp_p,
        ctx.req.resume.hold_answers,
        ctx.req.resume.answered_question_ids,
        pending_questions=pending_questions,
    )
    return InterruptSession(
        synthesis_hold_rounds=st.synthesis_hold_rounds,
        total_hold_rounds=st.total_hold_rounds,
        answered_dedup_keys=set(st.answered_dedup_keys),
        interrupt_origin=st.interrupt_origin,
        merged_ha=st.merged_ha,
        answered_qids=set(st.answered_qids),
        extra=dict(st.extra),
    )


__all__ = [
    "MAX_S605_HOLD_ROUNDS",
    "InterruptSession",
    "S605HoldState",
    "decode_s605_answers",
    "init_interrupt_session",
    "load_s605_hold_state",
    "merge_s605_hold_state",
    "run_gates_and_tag",
    "sanitize_clarification_question",
]

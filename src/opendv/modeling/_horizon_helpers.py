"""Stateless Gate V8 Horizon question deduplication and S6-06 resume helpers."""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from typing import Literal

from opendv.models.diagnostics import HorizonOptionSpec, HorizonQuestion
from opendv.models.project import HorizonAssumptionSpec
from opendv.models.wire_dtos_discovery import HoldAnswersReq
from opendv.models.wire_dtos_vault import HorizonCriticVerdict

_ENTITY_COL_RE = re.compile(r"\b([a-z][a-z0-9_]*)\.([a-z][a-z0-9_]*)\b")
_DV_ENTITY_RE = re.compile(r"\b((?:hub|lnk|t_lnk|hal|sat|mas|esat|ref|brg|pit|sal)_[a-z0-9_]+)\b")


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
            entity_names=list(q.entity_names),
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
    *, brk_code: str = "BRK-01", entity_names: Sequence[str] = (),
) -> HorizonQuestion:
    return HorizonQuestion(
        question_id=qid, brk_code=brk_code, title=title, prompt=prompt,
        options=[HorizonOptionSpec(
            option_id=opt_id, label=opt_label,
            description="Proceed with choice.", implications="Updates S6-06 horizon state.",
        )],
        impact_summary=impact, entity_names=list(entity_names),
    )


def matching_v8_verdict(
    verdict: HorizonCriticVerdict | None, ir_sha: str,
) -> HorizonCriticVerdict | None:
    """Return verdict only when its evaluated_ir_sha256 matches ir_sha."""
    return verdict if verdict is not None and verdict.evaluated_ir_sha256 == ir_sha else None


def make_post_steer_exhausted_question(budget_exhausted: bool = False) -> HorizonQuestion:
    """Build S6-06 hold question when post-STEER synthesis exhausts K_max or budget."""
    if budget_exhausted:
        return with_revert_option(_q(
            "hq-v8-post-steer-exhausted",
            "Post-steer synthesis skipped: budget exhausted",
            "Post-steer synthesis skipped: token/turn budget exhausted. "
            "Accept/revert pre-steer schema or raise budget.",
            "accept", "Accept pre-steer schema",
            "Preserves pre-steer certified snapshot for accept or direct revert.",
        ))
    return with_revert_option(_q(
        "hq-v8-post-steer-exhausted", "Post-steer synthesis did not reach certification",
        "Steered synthesis exhausted K_max without passing all gates. Revert or re-steer.",
        "steer", "Retry steer", "Preserves pre-steer certified snapshot for direct revert.",
    ))


def post_steer_exhausted_hold_spec(
    attempts_count: int, tokens_used: int, max_tokens: int, turns_used: int, max_turns: int,
) -> tuple[list[HorizonQuestion], dict[str, str | int | bool | list[str]]]:
    """Return S6-06 hold question list and resume_payload flags for post-steer exhaustion."""
    b_ex = attempts_count == 0 and (tokens_used >= max_tokens or turns_used >= max_turns)
    extra: dict[str, str | int | bool | list[str]] = {"v8_post_steer_exhausted": True}
    if b_ex:
        extra["v8_post_steer_budget_exhausted"] = True
    return [make_post_steer_exhausted_question(budget_exhausted=b_ex)], extra

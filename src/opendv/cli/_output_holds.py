"""Human-readable `HOLD_CHECKPOINTED` formatting and scoped hold remediation helpers."""

from __future__ import annotations

import json
import shlex
from typing import Any

from pydantic import ValidationError

from opendv.models import (
    ClarificationQuestion,
    ErrorCode,
    ErrorRemediation,
    HorizonQuestion,
    OpenDVError,
    RemediationAction,
    RunStateResp,
)


def _sample_answers_for_questions(
    questions: list[ClarificationQuestion | HorizonQuestion],
) -> dict[str, str]:
    answers: dict[str, str] = {}
    for q in questions:
        if isinstance(q, HorizonQuestion):
            answers[q.question_id] = q.options[0].option_id if q.options else "accept"
        else:
            if q.recommended_answer:
                answers[q.question_id] = q.recommended_answer
            elif q.options:
                answers[q.question_id] = q.options[0].option_id
            else:
                answers[q.question_id] = "<answer>"
    return answers


def build_hold_remediation(project_id: str, state: RunStateResp) -> ErrorRemediation:
    """Build step- and question-kind-scoped `ErrorRemediation` for `HOLD_CHECKPOINTED`."""
    eff_pid = (state.project_id or project_id).strip() or "<project_id>"
    pid_q = shlex.quote(eff_pid)
    rid_q = shlex.quote(state.run_id)
    questions = list(state.pending_questions)
    has_horizon = any(isinstance(q, HorizonQuestion) for q in questions)

    if has_horizon:
        answers = _sample_answers_for_questions(questions)
        payload_q = shlex.quote(json.dumps(answers))
        steer_cmd = (
            f"opendv vault horizon --project {pid_q} --run {rid_q} "
            f"--action steer --assumptions-json {payload_q} --wait"
        )
        accept_cmd = (
            f"opendv vault horizon --project {pid_q} --run {rid_q} --action accept --wait"
        )
        steer_action = RemediationAction(
            actor="human",
            label="Steer Horizon assumptions and resume",
            command=steer_cmd,
            requires_tty=False,
        )
        accept_action = RemediationAction(
            actor="human",
            label="Accept Horizon assumptions and resume",
            command=accept_cmd,
            requires_tty=False,
        )
        if any(
            q.question_id in ("hq-v8-post-steer-exhausted", "hq-v8-regression")
            for q in questions
        ):
            actions = [accept_action]
            if any(
                isinstance(q, HorizonQuestion)
                and any(opt.option_id == "revert" for opt in q.options)
                for q in questions
            ):
                actions.append(
                    RemediationAction(
                        actor="human",
                        label="Revert to pre-steer schema and resume",
                        command=(
                            f"opendv vault horizon --project {pid_q} --run {rid_q} "
                            "--action revert --wait"
                        ),
                        requires_tty=False,
                    )
                )
            actions.append(steer_action)
        else:
            actions = [steer_action, accept_action]
        return ErrorRemediation(
            summary=(
                f"Step 6 run '{state.run_id}' paused at Horizon Critic review "
                f"({len(questions)} question(s))."
            ),
            actions=actions,
        )

    answers = _sample_answers_for_questions(questions)
    payload_q = shlex.quote(json.dumps(answers))
    if state.step == "step4":
        if state.phase == "glossary_approval" or any(
            q.question_id == "glossary_approval" for q in questions
        ):
            show_cmd = f"opendv ontology glossary --project {pid_q} --action show"
            approve_cmd = (
                f"opendv ontology glossary --project {pid_q} "
                "--action approve --expected-sha256 <draft_sha256> --wait"
            )
            return ErrorRemediation(
                summary=(
                    f"Step 4 run '{state.run_id}' paused at glossary_approval "
                    "for steward glossary review."
                ),
                actions=[
                    RemediationAction(
                        actor="human",
                        label="Inspect staged glossary draft",
                        command=show_cmd,
                        requires_tty=False,
                    ),
                    RemediationAction(
                        actor="human",
                        label="Approve staged glossary and resume discovery",
                        command=approve_cmd,
                        requires_tty=False,
                    ),
                ],
            )
        cmd = (
            f"opendv ontology answer --project {pid_q} --run {rid_q} "
            f"--answers-json {payload_q} --wait"
        )
        return ErrorRemediation(
            summary=(
                f"Step 4 run '{state.run_id}' paused at HOLD_CHECKPOINTED "
                f"({len(questions)} question(s))."
            ),
            actions=[
                RemediationAction(
                    actor="human",
                    label="Submit Step 4 clarification answers and resume",
                    command=cmd,
                    requires_tty=False,
                )
            ],
        )

    cmd = (
        f"opendv vault hold --project {pid_q} --run {rid_q} "
        f"--answers-json {payload_q} --wait"
    )
    return ErrorRemediation(
        summary=(
            f"Step 6 run '{state.run_id}' paused at HOLD_CHECKPOINTED "
            f"({len(questions)} question(s))."
        ),
        actions=[
            RemediationAction(
                actor="human",
                label="Submit Step 6 hold answers and resume",
                command=cmd,
                requires_tty=False,
            )
        ],
    )


def _coerce_run_state(data: Any) -> RunStateResp | None:
    if isinstance(data, RunStateResp):
        return data
    if isinstance(data, dict):
        try:
            return RunStateResp.model_validate(data)
        except ValidationError:
            return None
    return None


def resolve_hold_remediation(
    error: OpenDVError, *, data: Any = None
) -> ErrorRemediation | None:
    """Return `error.remediation` or synthesize scoped hold remediation from `RunStateResp`."""
    if error.remediation is not None:
        return error.remediation
    if error.error_code == ErrorCode.HOLD_CHECKPOINTED:
        state = _coerce_run_state(data)
        if state is not None:
            return build_hold_remediation(state.project_id or "<project_id>", state)
    return None


def _format_horizon_question_lines(q: HorizonQuestion) -> list[str]:
    lines = [
        f"  [{q.question_id}] ({q.brk_code}) {q.title}",
        f"    Prompt: {q.prompt}",
    ]
    if q.impact_summary:
        lines.append(f"    Impact: {q.impact_summary}")
    if q.options:
        lines.append("    Options:")
        for opt in q.options:
            impl = f" ({opt.implications})" if opt.implications else ""
            lines.append(f"      - {opt.option_id}: {opt.label} - {opt.description}{impl}")
    return lines


def _format_clarification_question_lines(q: ClarificationQuestion) -> list[str]:
    meta_parts = [f"agent={q.source_agent}", f"reversibility={q.reversibility}"]
    if q.risk_category:
        meta_parts.append(f"risk={q.risk_category}")
    lines = [
        f"  [{q.question_id}] {q.title} [{', '.join(meta_parts)}]",
        f"    Prompt: {q.prompt}",
    ]
    entities = list(q.scope_entities)
    if not entities and q.concept_name:
        entities = [q.concept_name]
    if entities:
        lines.append(f"    Impacted entities: {', '.join(entities)}")
    if q.scope_tables:
        lines.append(f"    Impacted tables: {', '.join(q.scope_tables)}")
    if q.scope_concepts:
        lines.append(f"    Impacted concepts: {', '.join(q.scope_concepts)}")
    if q.impact_if_locked:
        lines.append(f"    Impact if locked: {q.impact_if_locked}")
    if q.options:
        lines.append("    Options:")
        for opt in q.options:
            rec_mark = (
                " [recommended]"
                if q.recommended_answer and opt.option_id == q.recommended_answer
                else ""
            )
            impl = f" ({opt.implications})" if opt.implications else ""
            lines.append(
                f"      - {opt.option_id}{rec_mark}: {opt.label} - {opt.description}{impl}"
            )
    elif q.recommended_answer:
        lines.append(f"    Recommended answer: {q.recommended_answer} [recommended]")
    if q.sample_rows:
        lines.append(f"    Sample rows: {'; '.join(q.sample_rows[:3])}")
    return lines


def format_hold_checkpoint_lines(error: OpenDVError, *, data: Any = None) -> list[str]:
    """Render human-readable `HOLD_CHECKPOINTED` question, option, and entity lines."""
    state = _coerce_run_state(data)
    if state is None:
        return []
    lines = [
        f"Hold checkpoint: step={state.step} phase={state.phase} run={state.run_id}"
        + (f" project={state.project_id}" if state.project_id else "")
    ]
    if not state.pending_questions:
        lines.append("Pending Questions: none (run paused cleanly).")
        return lines
    lines.append(f"Pending Questions ({len(state.pending_questions)}):")
    for q in state.pending_questions:
        if isinstance(q, HorizonQuestion):
            lines.extend(_format_horizon_question_lines(q))
        else:
            lines.extend(_format_clarification_question_lines(q))
    return lines


def build_uncertified_remediation(project_id: str, state: RunStateResp) -> ErrorRemediation:
    """Build actionable `ErrorRemediation` for `UNCERTIFIED_DRAFT` runs."""
    eff_pid = (state.project_id or project_id).strip() or "<project_id>"
    pid_q = shlex.quote(eff_pid)
    rid_q = shlex.quote(state.run_id)
    if state.step == "step6":
        return ErrorRemediation(
            summary=f"Step 6 run '{state.run_id}' ended as UNCERTIFIED_DRAFT.",
            actions=[
                RemediationAction(
                    actor="human",
                    label="Inspect vault status",
                    command=f"opendv vault status --project {pid_q} --run {rid_q}",
                    requires_tty=False,
                ),
                RemediationAction(
                    actor="human",
                    label="Preview uncertified draft IR",
                    command=f"opendv vault preview --project {pid_q} --run {rid_q}",
                    requires_tty=False,
                ),
                RemediationAction(
                    actor="human",
                    label="Inspect run logs",
                    command=f"opendv vault logs --project {pid_q} --run {rid_q}",
                    requires_tty=False,
                ),
            ],
        )
    return ErrorRemediation(
        summary=f"Step 4 run '{state.run_id}' ended as UNCERTIFIED_DRAFT.",
        actions=[
            RemediationAction(
                actor="human",
                label="Inspect staged concepts",
                command=f"opendv ontology concepts list --project {pid_q}",
                requires_tty=False,
            ),
            RemediationAction(
                actor="human",
                label="Inspect column accountability",
                command=f"opendv ontology accountability --project {pid_q}",
                requires_tty=False,
            ),
        ],
    )


__all__ = [
    "build_hold_remediation",
    "build_uncertified_remediation",
    "format_hold_checkpoint_lines",
    "resolve_hold_remediation",
]

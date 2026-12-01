"""Helpers for accumulating Step-6 S6-05 clarification hold answers across resumes."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping

from opendv.modeling._engine_helpers import _int_or, _PVal
from opendv.models.wire_dtos_discovery import HoldAnswersReq

MAX_S605_HOLD_ROUNDS = 2


def decode_s605_answers(raw: object) -> dict[str, str]:
    """Decode JSON-serialized prior S6-05 answers from checkpoint resume_payload."""
    if not isinstance(raw, str) or not raw.strip():
        return {}
    loaded = json.loads(raw)
    if not isinstance(loaded, dict):
        return {}
    return {str(k): str(v) for k, v in loaded.items()}


def merge_s605_hold_state(
    cp_p: Mapping[str, object],
    ha_ans: HoldAnswersReq | None,
    prior_answered_qids: Iterable[str],
) -> tuple[int, HoldAnswersReq | None, set[str], dict[str, _PVal]]:
    """Accumulate S6-05 hold answers and round count across resume checkpoints."""
    hold_rounds = _int_or(cp_p.get("s605_hold_rounds"), 0)
    merged = decode_s605_answers(cp_p.get("s605_answered_answers_json"))
    if ha_ans and ha_ans.answers:
        merged.update(ha_ans.answers)
    merged_ha = HoldAnswersReq(answers=merged) if merged else None
    answered_qids = set(prior_answered_qids) | set(merged)
    extra: dict[str, _PVal] = {}
    if hold_rounds > 0:
        extra["s605_hold_rounds"] = hold_rounds
    if merged:
        extra["s605_answered_answers_json"] = json.dumps(merged, sort_keys=True)
    return hold_rounds, merged_ha, answered_qids, extra

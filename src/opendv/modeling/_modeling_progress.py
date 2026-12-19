"""Layer-3 Step 6 stage labels and progressive telemetry emission helpers."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Final, Literal

from opendv.models.events import ModelingProgressPayload, RunStreamEvent
from opendv.models.merkle import DeltaSynthesisPlan
from opendv.models.pii_tokenizer import mask_pipe_tables_in_text, strip_pii_spans

ModelingPhase = Literal[
    "survey", "synthesis", "l1_codemods", "gates", "v7_critic", "v8_horizon", "certify"
]
ModelingStageId = Literal["S6-01", "S6-02", "S6-03", "S6-04", "S6-05", "S6-06", "S6-07"]
ModelingItemKind = Literal["shard", "codemod", "gate", "critic", "attempt", "advisory"]
OnLiveStateFn = Callable[[str, int, int, int, int], None]

_MAX_PROGRESS_FRAMES: Final[int] = 250
_MAX_PROGRESS_PAYLOAD_BYTES: Final[int] = 8192
_MAX_RECENT_ITEMS: Final[int] = 50
_SHARD_COALESCE_INTERVAL_SECS: Final[float] = 1.0
_SHARD_COALESCE_STRIDE: Final[int] = 10
_SHARD_COALESCE_MIN_TOTAL: Final[int] = 20
_SHARD_EMIT_STATE: dict[tuple[int, str, int], tuple[int, float]] = {}

_STAGE_INFO: Final[dict[str, tuple[ModelingPhase, str]]] = {
    "S6-01": ("survey", "Running modeling survey & ambiguity check"),
    "S6-02": ("synthesis", "Synthesizing Data Vault candidate"),
    "S6-03": ("l1_codemods", "Applying L1 deterministic lowering & codemods"),
    "S6-04": ("gates", "Running V1-V6 correctness checks"),
    "S6-05": ("synthesis", "Awaiting Steward clarification"),
    "S6-06": ("v8_horizon", "Running V8 Horizon resilience review"),
    "S6-07": ("certify", "Certifying and sealing Data Vault wave"),
}
for _ph, _lbl in list(_STAGE_INFO.values()):
    _STAGE_INFO.setdefault(_ph, (_ph, _lbl))
_ATTEMPT_SCOPED_STAGES: Final[frozenset[str]] = frozenset(
    {"S6-02", "S6-03", "S6-04", "synthesis", "l1_codemods", "gates"}
)


def stage_label_for(stage_id: str, attempt: int | None = None) -> str:
    """Return a plain-English narrator label for a Step 6 stage ID or canonical phase."""
    base = _STAGE_INFO[stage_id][1] if stage_id in _STAGE_INFO else stage_id
    if attempt is not None and attempt > 0 and stage_id in _ATTEMPT_SCOPED_STAGES:
        return f"{base} (Attempt {attempt})"
    return base


def phase_for_stage(stage_id: str) -> ModelingPhase:
    """Map a Step 6 stage ID ('S6-01'..'S6-07') to its canonical ModelingPhase."""
    return _STAGE_INFO[stage_id][0] if stage_id in _STAGE_INFO else "synthesis"


def stage_payload(
    stage_id: str, attempt: int, *, energy_e: int = 0, status: str = "RUNNING",
    steering_score_before: float | None = None, steering_score_after: float | None = None,
) -> dict[str, Any]:
    """Build a Step 6 STAGE_UPDATE narrator payload carrying stage_id and status."""
    payload: dict[str, Any] = {
        "stage_id": stage_id, "stage": stage_label_for(stage_id, attempt),
        "attempt": attempt, "energy_e": energy_e, "status": status,
    }
    if steering_score_before is not None:
        payload["steering_score_before"] = steering_score_before
    if steering_score_after is not None:
        payload["steering_score_after"] = steering_score_after
    return payload


def _sanitize_modeling_text(
    value: str, *, max_len: int, sanitize_text: Callable[[str], str] | None = None,
) -> str:
    raw = sanitize_text(value) if sanitize_text is not None else value
    clean = strip_pii_spans(mask_pipe_tables_in_text(raw), strip_placeholders=True)
    return " ".join(clean.split())[:max_len]


def _serialized_payload_bytes(dumped: dict[str, Any]) -> int:
    return len(json.dumps(dumped, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def _allow_sink_progress(sink: Any, run_id: str, *, is_milestone: bool) -> bool:
    if is_milestone or not callable(can_emit := getattr(sink, "can_emit_progress", None)):
        return True
    try:
        return bool(can_emit(run_id, is_milestone=False))
    except TypeError:
        return bool(can_emit(run_id, 1_000_000))


def emit_modeling_progress(
    sink: Any | None, run_id: str | None, *, phase: ModelingPhase, stage_id: ModelingStageId,
    attempt: int, max_attempts: int, item_kind: ModelingItemKind, item_label: str,
    completed: int, total: int, stage: str | None = None, energy_e: int | None = None,
    v1_v6_fail_count: int | None = None, v6b_fail_count: int | None = None,
    v7_score: int | None = None, hub_count: int = 0, link_count: int = 0, sat_count: int = 0,
    recent_items: Sequence[str] = (), turns_used: int = 0, tokens_used: int = 0,
    decision_overflow_dropped: int = 0, dropped_decision_ids: Sequence[str] = (),
    delta_synthesis_plan: DeltaSynthesisPlan | Mapping[str, Any] | None = None,
    refresh_preview: bool = False, sanitize_text: Callable[[str], str] | None = None,
    seq_ref: list[int] | None = None,
) -> bool:
    """Sanitize and emit a ModelingProgressPayload STAGE_UPDATE event (milestones uncapped)."""
    if sink is None or not run_id or not run_id.strip():
        return False
    is_milestone = item_kind != "shard" or completed >= total or refresh_preview
    if not _allow_sink_progress(sink, run_id, is_milestone=is_milestone):
        return False
    now_mono, shard_key = time.monotonic(), (id(sink), run_id, attempt)
    if not is_milestone and total > _SHARD_COALESCE_MIN_TOTAL and completed > 1:
        prev = _SHARD_EMIT_STATE.get(shard_key)
        if prev is not None:
            if completed < prev[0]:
                _SHARD_EMIT_STATE.pop(shard_key, None)
            elif (completed - prev[0]) < _SHARD_COALESCE_STRIDE and (
                now_mono - prev[1]
            ) < _SHARD_COALESCE_INTERVAL_SECS:
                return False

    clean_stage = _sanitize_modeling_text(
        stage if stage is not None else stage_label_for(stage_id, attempt),
        max_len=240, sanitize_text=sanitize_text,
    )
    clean_label = _sanitize_modeling_text(item_label, max_len=160, sanitize_text=sanitize_text)
    sanitized_recent = [
        c for r in recent_items
        if (c := _sanitize_modeling_text(str(r), max_len=160, sanitize_text=sanitize_text))
    ][:_MAX_RECENT_ITEMS]
    dropped_ids = list(dict.fromkeys(str(x) for x in dropped_decision_ids if str(x).strip()))
    plan_obj = (
        delta_synthesis_plan
        if delta_synthesis_plan is None or isinstance(delta_synthesis_plan, DeltaSynthesisPlan)
        else DeltaSynthesisPlan.model_validate(delta_synthesis_plan)
    )

    while True:
        dumped = ModelingProgressPayload(
            phase=phase, stage=clean_stage, stage_id=stage_id, attempt=max(0, attempt),
            max_attempts=max(1, max_attempts), item_kind=item_kind, item_label=clean_label,
            completed=max(0, completed), total=max(0, total), energy_e=energy_e,
            v1_v6_fail_count=v1_v6_fail_count, v6b_fail_count=v6b_fail_count,
            v7_score=v7_score, hub_count=max(0, hub_count), link_count=max(0, link_count),
            sat_count=max(0, sat_count), recent_items=sanitized_recent,
            turns_used=max(0, turns_used), tokens_used=max(0, tokens_used),
            decision_overflow_dropped=max(0, decision_overflow_dropped),
            dropped_decision_ids=dropped_ids, delta_synthesis_plan=plan_obj,
            refresh_preview=refresh_preview,
        ).model_dump(mode="json")
        if _serialized_payload_bytes(dumped) <= _MAX_PROGRESS_PAYLOAD_BYTES:
            break
        if sanitized_recent:
            sanitized_recent.pop()
        elif dropped_ids:
            dropped_ids.pop()
        elif plan_obj is not None:
            if any(len(getattr(plan_obj, f)) > 20 for f in (
                "carried_forward_entity_names", "dirty_entity_names", "dirty_table_ids"
            )):
                plan_obj = plan_obj.model_copy(update={
                    f: getattr(plan_obj, f)[:20] for f in (
                        "carried_forward_entity_names", "dirty_entity_names", "dirty_table_ids"
                    )
                })
            else:
                plan_obj = None
        elif len(clean_stage) > 32:
            clean_stage = clean_stage[: len(clean_stage) // 2]
        elif len(clean_label) > 16:
            clean_label = clean_label[: len(clean_label) // 2]
        else:
            return False

    cur_fn = getattr(sink, "current_seq", None)
    if seq_ref is not None:
        if callable(cur_fn):
            seq_ref[0] = max(seq_ref[0], int(cur_fn(run_id)))
        seq_ref[0] += 1
        next_seq = seq_ref[0]
    else:
        next_seq = (int(cur_fn(run_id)) + 1) if callable(cur_fn) else 1

    sink.emit(RunStreamEvent(
        seq=next_seq, run_id=run_id, ts=datetime.now(tz=UTC).isoformat(),
        event_type="STAGE_UPDATE", step="step6", payload=dumped,
    ))
    if not is_milestone and total > _SHARD_COALESCE_MIN_TOTAL:
        if len(_SHARD_EMIT_STATE) >= 512:
            _SHARD_EMIT_STATE.pop(next(iter(_SHARD_EMIT_STATE)))
        _SHARD_EMIT_STATE[shard_key] = (completed, now_mono)
    if callable(rec_fn := getattr(sink, "record_progress_frame", None)):
        rec_fn(run_id)
    elif isinstance(counts := getattr(sink, "_progress_counts", None), dict):
        counts[run_id] = counts.get(run_id, 0) + 1
    return True


__all__ = [
    "ModelingItemKind",
    "ModelingPhase",
    "ModelingStageId",
    "OnLiveStateFn",
    "emit_modeling_progress",
    "phase_for_stage",
    "stage_label_for",
    "stage_payload",
]

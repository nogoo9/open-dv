"""Layer-3 Step 6 stage labels, progressive telemetry emission, and draft preview helpers."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any, Final, Literal

from opendv.models.events import ModelingProgressPayload, RunStreamEvent
from opendv.models.json_hasher import sha256_jcs
from opendv.models.pii_tokenizer import mask_pipe_tables_in_text, strip_pii_spans
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.wire_dtos_vault import DraftPreviewRecord

ModelingPhase = Literal[
    "survey",
    "synthesis",
    "l1_codemods",
    "gates",
    "v7_critic",
    "v8_horizon",
    "certify",
]
ModelingStageId = Literal["S6-01", "S6-02", "S6-03", "S6-04", "S6-05", "S6-06", "S6-07"]
ModelingItemKind = Literal["shard", "codemod", "gate", "critic", "attempt", "advisory"]

OnLiveStateFn = Callable[[str, int, int, int, int], None]

_MAX_PROGRESS_FRAMES: Final[int] = 250
_MAX_PROGRESS_PAYLOAD_BYTES: Final[int] = 8192
_MAX_RECENT_ITEMS: Final[int] = 50

_STAGE_LABELS: Final[dict[str, str]] = {
    "S6-01": "Running modeling survey & ambiguity check",
    "S6-02": "Synthesizing Data Vault candidate",
    "S6-03": "Applying L1 deterministic lowering & codemods",
    "S6-04": "Running V1-V6 correctness checks",
    "S6-05": "Awaiting Steward clarification",
    "S6-06": "Running V8 Horizon resilience review",
    "S6-07": "Certifying and sealing Data Vault wave",
    "survey": "Running modeling survey & ambiguity check",
    "synthesis": "Synthesizing Data Vault candidate",
    "l1_codemods": "Applying L1 deterministic lowering & codemods",
    "gates": "Running V1-V6 correctness checks",
    "v7_critic": "Running V7 Semantic Critic review",
    "v8_horizon": "Running V8 Horizon resilience review",
    "certify": "Certifying and sealing Data Vault wave",
}

_ATTEMPT_SCOPED_STAGES: Final[frozenset[str]] = frozenset(
    {"S6-02", "S6-03", "S6-04", "synthesis", "l1_codemods", "gates"}
)

_STAGE_TO_PHASE: Final[dict[str, ModelingPhase]] = {
    "S6-01": "survey",
    "S6-02": "synthesis",
    "S6-03": "l1_codemods",
    "S6-04": "gates",
    "S6-05": "synthesis",
    "S6-06": "v8_horizon",
    "S6-07": "certify",
    "survey": "survey",
    "synthesis": "synthesis",
    "l1_codemods": "l1_codemods",
    "gates": "gates",
    "v7_critic": "v7_critic",
    "v8_horizon": "v8_horizon",
    "certify": "certify",
}


def stage_label_for(stage_id: str, attempt: int | None = None) -> str:
    """Return a plain-English narrator label for a Step 6 stage ID or canonical phase."""
    base = _STAGE_LABELS.get(stage_id, stage_id)
    if attempt is not None and attempt > 0 and stage_id in _ATTEMPT_SCOPED_STAGES:
        return f"{base} (Attempt {attempt})"
    return base


def phase_for_stage(stage_id: str) -> ModelingPhase:
    """Map a Step 6 stage ID ('S6-01'..'S6-07') to its canonical ModelingPhase."""
    return _STAGE_TO_PHASE.get(stage_id, "synthesis")


def stage_payload(
    stage_id: str,
    attempt: int,
    *,
    energy_e: int = 0,
    status: str = "RUNNING",
    steering_score_before: float | None = None,
    steering_score_after: float | None = None,
) -> dict[str, Any]:
    """Build a Step 6 STAGE_UPDATE narrator payload carrying stage_id and status."""
    payload: dict[str, Any] = {
        "stage_id": stage_id,
        "stage": stage_label_for(stage_id, attempt),
        "attempt": attempt,
        "energy_e": energy_e,
        "status": status,
    }
    if steering_score_before is not None:
        payload["steering_score_before"] = steering_score_before
    if steering_score_after is not None:
        payload["steering_score_after"] = steering_score_after
    return payload


def gate_stream_payload(report: Any) -> dict[str, Any]:
    """Format a GATE_CHECK_STREAM payload for V1-V6 diagnostics."""
    return {
        "gate_id": "V1-V6",
        "passed_count": 0 if report.v1_v6_fail_count else 1,
        "total_count": 1,
        "diagnostics": [d.model_dump(mode="json") for d in report.v1_v6_diagnostics[:10]],
    }


def attempt_snapshot_payload(
    attempt: int,
    energy_e: int,
    ir_sha: str,
    report: Any,
) -> dict[str, Any]:
    """Format an ATTEMPT_SNAPSHOT event payload."""
    return {
        "attempt": attempt,
        "energy_e": energy_e,
        "ir_sha256": ir_sha,
        "gate_summary": {
            "v1_v6_fail": report.v1_v6_fail_count,
            "v6b_fail": report.v6b_fail_count,
        },
    }


def notify_live_state(
    on_live_state: OnLiveStateFn | None,
    *,
    phase: ModelingPhase,
    attempt: int,
    turns_used: int,
    tokens_used: int,
    seq_ref: Sequence[int],
) -> None:
    """Invoke the coarse live run-state callback when configured."""
    if on_live_state is None:
        return
    last_seq = seq_ref[0] if seq_ref else 0
    on_live_state(phase, attempt, turns_used, tokens_used, last_seq)


def sync_ctx_live_state(ctx: Any, phase: ModelingPhase, attempt: int) -> None:
    """Persist coarse mid-run state from a RunCtx instance if on_live_state is attached."""
    notify_live_state(
        getattr(ctx, "on_live_state", None),
        phase=phase,
        attempt=attempt,
        turns_used=ctx.turns_used,
        tokens_used=ctx.tokens_used,
        seq_ref=ctx.seq_ref,
    )


def _sanitize_modeling_text(
    value: str,
    *,
    max_len: int,
    sanitize_text: Callable[[str], str] | None = None,
) -> str:
    cleaned = sanitize_text(value) if sanitize_text is not None else value
    cleaned = strip_pii_spans(mask_pipe_tables_in_text(cleaned), strip_placeholders=True)
    return " ".join(cleaned.split())[:max_len]


def _serialized_payload_bytes(dumped: dict[str, Any]) -> int:
    return len(json.dumps(dumped, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def emit_modeling_progress(
    sink: Any | None,
    run_id: str | None,
    *,
    phase: ModelingPhase,
    stage_id: ModelingStageId,
    attempt: int,
    max_attempts: int,
    item_kind: ModelingItemKind,
    item_label: str,
    completed: int,
    total: int,
    stage: str | None = None,
    energy_e: int | None = None,
    v1_v6_fail_count: int | None = None,
    v6b_fail_count: int | None = None,
    v7_score: int | None = None,
    hub_count: int = 0,
    link_count: int = 0,
    sat_count: int = 0,
    recent_items: Sequence[str] = (),
    turns_used: int = 0,
    tokens_used: int = 0,
    decision_overflow_dropped: int = 0,
    refresh_preview: bool = False,
    sanitize_text: Callable[[str], str] | None = None,
    seq_ref: list[int] | None = None,
) -> bool:
    """Sanitize and emit a bounded ModelingProgressPayload STAGE_UPDATE event (omits status)."""
    if sink is None or not run_id or not run_id.strip():
        return False

    can_emit = getattr(sink, "can_emit_progress", None)
    if callable(can_emit):
        if not can_emit(run_id, _MAX_PROGRESS_FRAMES):
            return False
    else:
        counts = getattr(sink, "_progress_counts", None)
        if isinstance(counts, dict) and counts.get(run_id, 0) >= _MAX_PROGRESS_FRAMES:
            return False

    raw_stage = stage if stage is not None else stage_label_for(stage_id, attempt)
    clean_stage = _sanitize_modeling_text(raw_stage, max_len=240, sanitize_text=sanitize_text)
    clean_label = _sanitize_modeling_text(item_label, max_len=160, sanitize_text=sanitize_text)
    sanitized_recent: list[str] = []
    for raw_item in recent_items:
        cleaned_item = _sanitize_modeling_text(
            str(raw_item), max_len=160, sanitize_text=sanitize_text
        )
        if cleaned_item:
            sanitized_recent.append(cleaned_item)
        if len(sanitized_recent) >= _MAX_RECENT_ITEMS:
            break

    while True:
        payload = ModelingProgressPayload(
            phase=phase,
            stage=clean_stage,
            stage_id=stage_id,
            attempt=max(0, attempt),
            max_attempts=max(1, max_attempts),
            item_kind=item_kind,
            item_label=clean_label,
            completed=max(0, completed),
            total=max(0, total),
            energy_e=energy_e,
            v1_v6_fail_count=v1_v6_fail_count,
            v6b_fail_count=v6b_fail_count,
            v7_score=v7_score,
            hub_count=max(0, hub_count),
            link_count=max(0, link_count),
            sat_count=max(0, sat_count),
            recent_items=sanitized_recent,
            turns_used=max(0, turns_used),
            tokens_used=max(0, tokens_used),
            decision_overflow_dropped=max(0, decision_overflow_dropped),
            refresh_preview=refresh_preview,
        )
        dumped = payload.model_dump(mode="json")
        if _serialized_payload_bytes(dumped) <= _MAX_PROGRESS_PAYLOAD_BYTES:
            break
        if sanitized_recent:
            sanitized_recent.pop()
            continue
        if len(clean_stage) > 32:
            clean_stage = clean_stage[: len(clean_stage) // 2]
            continue
        if len(clean_label) > 16:
            clean_label = clean_label[: len(clean_label) // 2]
            continue
        return False

    current_seq_fn = getattr(sink, "current_seq", None)
    if seq_ref is not None:
        if callable(current_seq_fn):
            seq_ref[0] = max(seq_ref[0], int(current_seq_fn(run_id)))
        seq_ref[0] += 1
        next_seq = seq_ref[0]
    else:
        next_seq = (int(current_seq_fn(run_id)) + 1) if callable(current_seq_fn) else 1

    sink.emit(
        RunStreamEvent(
            seq=next_seq,
            run_id=run_id,
            ts=datetime.now(tz=UTC).isoformat(),
            event_type="STAGE_UPDATE",
            step="step6",
            payload=dumped,
        )
    )
    record_fn = getattr(sink, "record_progress_frame", None)
    if callable(record_fn):
        record_fn(run_id)
    else:
        counts = getattr(sink, "_progress_counts", None)
        if isinstance(counts, dict):
            counts[run_id] = counts.get(run_id, 0) + 1
    return True


def serialize_draft_preview(
    *,
    run_id: str,
    cert_ir: CertifiedVaultIR,
    wave_number: int,
    attempt: int,
    max_attempts: int,
    energy_e: int | None = None,
    v1_v6_fail_count: int = 0,
    v6b_fail_count: int = 0,
    v7_score: int | None = None,
    updated_at: str | None = None,
) -> DraftPreviewRecord:
    """Construct a DraftPreviewRecord snapshot from a post-L1 CertifiedVaultIR."""
    ir_dict = cert_ir.model_dump(mode="json")
    return DraftPreviewRecord(
        run_id=run_id,
        wave_number=max(1, wave_number),
        attempt=max(0, attempt),
        max_attempts=max(1, max_attempts),
        energy_e=energy_e,
        v1_v6_fail_count=max(0, v1_v6_fail_count),
        v6b_fail_count=max(0, v6b_fail_count),
        v7_score=v7_score,
        certified_ir=ir_dict,
        ir_sha256=sha256_jcs(ir_dict),
        updated_at=updated_at or datetime.now(tz=UTC).isoformat(),
    )


def emit_draft_preview(
    on_draft_preview: Callable[[DraftPreviewRecord], None] | None,
    *,
    run_id: str,
    cert_ir: CertifiedVaultIR,
    wave_number: int,
    attempt: int,
    max_attempts: int,
    energy_e: int | None = None,
    v1_v6_fail_count: int = 0,
    v6b_fail_count: int = 0,
    v7_score: int | None = None,
    updated_at: str | None = None,
) -> DraftPreviewRecord | None:
    """Serialize and invoke on_draft_preview when configured."""
    if on_draft_preview is None:
        return None
    record = serialize_draft_preview(
        run_id=run_id,
        cert_ir=cert_ir,
        wave_number=wave_number,
        attempt=attempt,
        max_attempts=max_attempts,
        energy_e=energy_e,
        v1_v6_fail_count=v1_v6_fail_count,
        v6b_fail_count=v6b_fail_count,
        v7_score=v7_score,
        updated_at=updated_at,
    )
    on_draft_preview(record)
    return record


def emit_ctx_progress(
    ctx: Any,
    *,
    phase: ModelingPhase,
    stage_id: ModelingStageId,
    attempt: int,
    max_attempts: int,
    item_kind: ModelingItemKind,
    item_label: str,
    completed: int = 1,
    total: int = 1,
    stage: str | None = None,
    cert_ir: CertifiedVaultIR | None = None,
    report: Any | None = None,
    energy_e: int | None = None,
    v7_score: int | None = None,
    recent_items: Sequence[str] = (),
    refresh_preview: bool = False,
) -> bool:
    """Emit ModelingProgressPayload using RunCtx counters, IR counts, and VerifierReport metrics."""
    eff_e = energy_e if energy_e is not None else (report.energy_e if report is not None else None)
    return emit_modeling_progress(
        ctx.sink,
        ctx.req.run_id,
        seq_ref=ctx.seq_ref,
        sanitize_text=getattr(ctx.req, "sanitize_text", None),
        phase=phase,
        stage_id=stage_id,
        stage=stage,
        attempt=attempt,
        max_attempts=max_attempts,
        item_kind=item_kind,
        item_label=item_label,
        completed=completed,
        total=total,
        energy_e=eff_e,
        v1_v6_fail_count=report.v1_v6_fail_count if report is not None else None,
        v6b_fail_count=report.v6b_fail_count if report is not None else None,
        v7_score=v7_score,
        hub_count=len(cert_ir.hubs) if cert_ir is not None else 0,
        link_count=len(cert_ir.links) if cert_ir is not None else 0,
        sat_count=len(cert_ir.satellites) if cert_ir is not None else 0,
        recent_items=recent_items,
        turns_used=ctx.turns_used,
        tokens_used=ctx.tokens_used,
        decision_overflow_dropped=int(ctx.telemetry.get("decision_overflow_dropped", 0)),
        refresh_preview=refresh_preview,
    )


def emit_ctx_draft_preview(
    ctx: Any,
    cert_ir: CertifiedVaultIR,
    *,
    attempt: int,
    max_attempts: int,
    report: Any,
    v7_score: int | None = None,
    energy_e: int | None = None,
) -> DraftPreviewRecord | None:
    """Persist DraftPreviewRecord from RunCtx if on_draft_preview callback is configured."""
    return emit_draft_preview(
        getattr(ctx.req, "on_draft_preview", None),
        run_id=ctx.req.run_id,
        cert_ir=cert_ir,
        wave_number=ctx.wave_number,
        attempt=attempt,
        max_attempts=max_attempts,
        energy_e=energy_e if energy_e is not None else report.energy_e,
        v1_v6_fail_count=report.v1_v6_fail_count,
        v6b_fail_count=report.v6b_fail_count,
        v7_score=v7_score,
    )


def emit_horizon_progress(
    sink: Any | None,
    run_id: str,
    *,
    seq_ref: list[int] | None,
    sanitize_text: Callable[[str], str] | None,
    attempt: int,
    max_attempts: int,
    verdict: Any,
    cert_ir: CertifiedVaultIR,
    report: Any,
    v7_score: int | None,
    turns_used: int,
    tokens_used: int,
    refresh_preview: bool = False,
    on_draft_preview: Callable[[DraftPreviewRecord], None] | None = None,
    wave_number: int = 1,
) -> bool:
    """Emit V8 Horizon critic completion progress frame (and preview on post-steer)."""
    if refresh_preview and on_draft_preview is not None:
        emit_draft_preview(
            on_draft_preview, run_id=run_id, cert_ir=cert_ir, wave_number=wave_number,
            attempt=attempt, max_attempts=max_attempts, energy_e=report.energy_e,
            v1_v6_fail_count=report.v1_v6_fail_count,
            v6b_fail_count=report.v6b_fail_count, v7_score=v7_score,
        )
    return emit_modeling_progress(
        sink, run_id, seq_ref=seq_ref, sanitize_text=sanitize_text,
        phase="v8_horizon", stage_id="S6-06", stage=stage_label_for("S6-06", attempt),
        attempt=attempt, max_attempts=max_attempts, item_kind="critic",
        item_label=f"V8 Horizon Critic ({verdict.score}/100)", completed=1, total=1,
        energy_e=report.energy_e, v1_v6_fail_count=report.v1_v6_fail_count,
        v6b_fail_count=report.v6b_fail_count, v7_score=v7_score,
        hub_count=len(cert_ir.hubs), link_count=len(cert_ir.links),
        sat_count=len(cert_ir.satellites), recent_items=list(verdict.bucket_c_watchlist[:10]),
        turns_used=turns_used, tokens_used=tokens_used, refresh_preview=refresh_preview,
    )


def emit_survey_progress(ctx: Any, survey_qs: Sequence[Any], max_attempts: int) -> bool:
    """Emit coarse Step 6 survey completion progress frame."""
    label = f"{len(survey_qs)} ambiguity advisory question(s)" if survey_qs else "Survey complete"
    return emit_ctx_progress(
        ctx, phase="survey", stage_id="S6-01", attempt=0, max_attempts=max_attempts,
        item_kind="advisory", item_label=label, recent_items=[q.title for q in survey_qs[:10]],
    )


def emit_l1_progress(
    ctx: Any, cert_ir: CertifiedVaultIR, attempt: int, max_attempts: int,
) -> bool:
    """Emit coarse Step 6 L1 codemod completion progress frame."""
    return emit_ctx_progress(
        ctx, phase="l1_codemods", stage_id="S6-03", attempt=attempt, max_attempts=max_attempts,
        item_kind="codemod", item_label="L1 lowering & codemods", cert_ir=cert_ir,
    )


def emit_gates_progress_and_preview(
    ctx: Any, cert_ir: CertifiedVaultIR, report: Any, attempt: int, max_attempts: int,
) -> bool:
    """Persist DraftPreviewRecord and emit V1-V6/V6b gates progress frame."""
    emit_ctx_draft_preview(ctx, cert_ir, attempt=attempt, max_attempts=max_attempts, report=report)
    label = f"V1-V6 ({report.v1_v6_fail_count} fail) / V6b ({report.v6b_fail_count} fail)"
    return emit_ctx_progress(
        ctx, phase="gates", stage_id="S6-04", attempt=attempt, max_attempts=max_attempts,
        item_kind="gate", item_label=label, cert_ir=cert_ir, report=report,
        recent_items=[f"{d.rule_id}: {d.entity_name}" for d in report.all_diagnostics[:10]],
        refresh_preview=True,
    )


__all__ = [
    "ModelingItemKind",
    "ModelingPhase",
    "ModelingStageId",
    "OnLiveStateFn",
    "attempt_snapshot_payload",
    "emit_ctx_draft_preview",
    "emit_ctx_progress",
    "emit_draft_preview",
    "emit_gates_progress_and_preview",
    "emit_horizon_progress",
    "emit_l1_progress",
    "emit_modeling_progress",
    "emit_survey_progress",
    "gate_stream_payload",
    "notify_live_state",
    "phase_for_stage",
    "serialize_draft_preview",
    "stage_label_for",
    "stage_payload",
    "sync_ctx_live_state",
]

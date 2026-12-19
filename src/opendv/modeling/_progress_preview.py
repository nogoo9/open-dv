"""Layer-3 Step 6 stage payloads, live-state callbacks, and draft preview helpers."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from opendv.modeling._modeling_progress import (
    ModelingItemKind,
    ModelingPhase,
    ModelingStageId,
    OnLiveStateFn,
    emit_modeling_progress,
    stage_label_for,
)
from opendv.models.json_hasher import sha256_jcs
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.wire_dtos_vault import DraftPreviewRecord


def gate_stream_payload(report: Any) -> dict[str, Any]:
    """Format a GATE_CHECK_STREAM payload for V1-V6 diagnostics."""
    return {
        "gate_id": "V1-V6",
        "passed_count": 0 if report.v1_v6_fail_count else 1,
        "total_count": 1,
        "diagnostics": [d.model_dump(mode="json") for d in report.v1_v6_diagnostics[:10]],
    }


def attempt_snapshot_payload(
    attempt: int, energy_e: int, ir_sha: str, report: Any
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
    if on_live_state is not None:
        on_live_state(phase, attempt, turns_used, tokens_used, seq_ref[0] if seq_ref else 0)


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
        dropped_decision_ids=ctx.telemetry.get("dropped_decision_ids", ()),
        delta_synthesis_plan=ctx.telemetry.get("delta_synthesis_plan"),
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
    if refresh_preview:
        emit_draft_preview(
            on_draft_preview,
            run_id=run_id,
            cert_ir=cert_ir,
            wave_number=wave_number,
            attempt=attempt,
            max_attempts=max_attempts,
            energy_e=report.energy_e,
            v1_v6_fail_count=report.v1_v6_fail_count,
            v6b_fail_count=report.v6b_fail_count,
            v7_score=v7_score,
        )
    return emit_modeling_progress(
        sink,
        run_id,
        seq_ref=seq_ref,
        sanitize_text=sanitize_text,
        phase="v8_horizon",
        stage_id="S6-06",
        stage=stage_label_for("S6-06", attempt),
        attempt=attempt,
        max_attempts=max_attempts,
        item_kind="critic",
        item_label=f"V8 Horizon Critic ({verdict.score}/100)",
        completed=1,
        total=1,
        energy_e=report.energy_e,
        v1_v6_fail_count=report.v1_v6_fail_count,
        v6b_fail_count=report.v6b_fail_count,
        v7_score=v7_score,
        hub_count=len(cert_ir.hubs),
        link_count=len(cert_ir.links),
        sat_count=len(cert_ir.satellites),
        recent_items=list(verdict.bucket_c_watchlist[:10]),
        turns_used=turns_used,
        tokens_used=tokens_used,
        refresh_preview=refresh_preview,
    )


def emit_survey_progress(ctx: Any, survey_qs: Sequence[Any], max_attempts: int) -> bool:
    """Emit coarse Step 6 survey completion progress frame."""
    label = f"{len(survey_qs)} ambiguity advisory question(s)" if survey_qs else "Survey complete"
    return emit_ctx_progress(
        ctx,
        phase="survey",
        stage_id="S6-01",
        attempt=0,
        max_attempts=max_attempts,
        item_kind="advisory",
        item_label=label,
        recent_items=[q.title for q in survey_qs[:10]],
    )


def emit_l1_progress(
    ctx: Any,
    cert_ir: CertifiedVaultIR,
    attempt: int,
    max_attempts: int,
) -> bool:
    """Emit coarse Step 6 L1 codemod completion progress frame."""
    return emit_ctx_progress(
        ctx,
        phase="l1_codemods",
        stage_id="S6-03",
        attempt=attempt,
        max_attempts=max_attempts,
        item_kind="codemod",
        item_label="L1 lowering & codemods",
        cert_ir=cert_ir,
    )


def emit_gates_progress_and_preview(
    ctx: Any,
    cert_ir: CertifiedVaultIR,
    report: Any,
    attempt: int,
    max_attempts: int,
) -> bool:
    """Persist DraftPreviewRecord and emit V1-V6/V6b gates progress frame."""
    emit_ctx_draft_preview(ctx, cert_ir, attempt=attempt, max_attempts=max_attempts, report=report)
    label = f"V1-V6 ({report.v1_v6_fail_count} fail) / V6b ({report.v6b_fail_count} fail)"
    return emit_ctx_progress(
        ctx,
        phase="gates",
        stage_id="S6-04",
        attempt=attempt,
        max_attempts=max_attempts,
        item_kind="gate",
        item_label=label,
        cert_ir=cert_ir,
        report=report,
        recent_items=[f"{d.rule_id}: {d.entity_name}" for d in report.all_diagnostics[:10]],
        refresh_preview=True,
    )


__all__ = [
    "attempt_snapshot_payload",
    "emit_ctx_draft_preview",
    "emit_ctx_progress",
    "emit_draft_preview",
    "emit_gates_progress_and_preview",
    "emit_horizon_progress",
    "emit_l1_progress",
    "emit_survey_progress",
    "gate_stream_payload",
    "notify_live_state",
    "serialize_draft_preview",
    "sync_ctx_live_state",
]

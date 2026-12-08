"""Layer-3 Step 6 stage labels, canonical modeling phases, and coarse live-state hooks."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, Final, Literal

ModelingPhase = Literal[
    "survey",
    "synthesis",
    "l1_codemods",
    "gates",
    "v7_critic",
    "v8_horizon",
    "certify",
]

OnLiveStateFn = Callable[[str, int, int, int, int], None]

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
) -> dict[str, Any]:
    """Build a Step 6 STAGE_UPDATE payload carrying both stage_id and plain-English stage."""
    return {
        "stage_id": stage_id,
        "stage": stage_label_for(stage_id, attempt),
        "attempt": attempt,
        "energy_e": energy_e,
        "status": status,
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


__all__ = [
    "ModelingPhase",
    "OnLiveStateFn",
    "notify_live_state",
    "phase_for_stage",
    "stage_label_for",
    "stage_payload",
    "sync_ctx_live_state",
]

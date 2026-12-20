"""Volatile run-state telemetry, overlays, attempt snapshots, logs, and control signals."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import inspect
import threading
import uuid
from collections.abc import Coroutine, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import ControlSignalRecord, RunEventLogPage, RunStep, RunStreamEvent
from opendv.models.policy import CEGAR_POLICY_SPECS, STEP4_DEFAULT_BUDGET
from opendv.models.project_spi import ArtifactKind, RunStateRecord
from opendv.models.wire_dtos_discovery import RunControlReq, RunStateResp
from opendv.models.wire_dtos_vault import AttemptSnapshotSpec
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service.workflows._harness_factory import (
    active_job_lease_key,
    compute_job_lease_ttl,
    release_project_job_lease,
)


def record_run_state(
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    state: RunStateResp,
) -> int:
    """Persist a RunStateResp snapshot in RuntimeCoordinationStore."""
    existing = runtime_store.list_run_states(project_id, "run_state", run_id=state.run_id)
    next_seq = max((r.seq for r in existing), default=-1) + 1
    runtime_store.upsert_run_state(
        RunStateRecord(
            project_id=project_id,
            run_id=state.run_id,
            record_kind="run_state",
            seq=next_seq,
            payload_json=state.model_dump_json(),
            updated_at=datetime.now(tz=UTC).isoformat(),
        )
    )
    return next_seq


def update_live_run_state(
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    run_id: str,
    *,
    phase: str,
    attempt: int,
    budget_turns_used: int,
    budget_tokens_used: int,
    last_seq: int,
) -> None:
    """Persist coarse mid-run progress onto active run_state while keeping seq=0 immutable."""
    rows = runtime_store.list_run_states(project_id, "run_state", run_id=run_id)
    if not rows:
        return
    latest = max(rows, key=lambda r: r.seq)
    state = RunStateResp.model_validate_json(latest.payload_json)
    if state.status not in ("QUEUED", "RUNNING", "HOLD_REQUESTED"):
        return
    updated = state.model_copy(
        update={
            "phase": phase,
            "attempt": max(0, attempt),
            "budget_turns_used": max(state.budget_turns_used, budget_turns_used),
            "budget_tokens_used": max(state.budget_tokens_used, budget_tokens_used),
            "last_seq": max(state.last_seq, last_seq),
        }
    )
    runtime_store.upsert_run_state(
        RunStateRecord(
            project_id=project_id,
            run_id=run_id,
            record_kind="run_state",
            seq=max(1, latest.seq),
            payload_json=updated.model_dump_json(),
            updated_at=datetime.now(tz=UTC).isoformat(),
        )
    )


def mark_run_failed(
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    state: RunStateResp,
    *,
    error_code: ErrorCode | str,
    detail: str,
) -> None:
    """Persist FAILED RunStateResp and emit RUN_FAILED stream event if not already emitted."""
    from opendv.service.workflows._run_event_sink import ServiceRunEventSink

    if state.status != "FAILED":
        record_run_state(
            runtime_store,
            project_id,
            state.model_copy(update={"status": "FAILED", "phase": "error"}),
        )
    page = runtime_store.tail_run_events(project_id, state.run_id, since_seq=0)
    if page.events and page.events[-1].event_type == "RUN_FAILED":
        return
    ServiceRunEventSink(runtime_store, project_id).emit(
        RunStreamEvent(
            seq=1,
            run_id=state.run_id,
            ts=datetime.now(tz=UTC).isoformat(),
            event_type="RUN_FAILED",
            step=state.step,
            payload={"error_code": str(error_code), "detail": detail},
        )
    )


def mark_run_failed_from_exception(
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    state: RunStateResp,
    exc: BaseException,
) -> None:
    """Persist FAILED state and emit RUN_FAILED from an OpenDVError or generic Exception."""
    err_code = (
        str(exc.error_code)
        if isinstance(exc, OpenDVError)
        else str(ErrorCode.INTERNAL_SERVER_ERROR)
    )
    detail = exc.detail if isinstance(exc, OpenDVError) else str(exc)
    mark_run_failed(runtime_store, project_id, state, error_code=err_code, detail=detail)


def _apply_run_state_overlays(
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    run_id: str,
    entries: Sequence[tuple[RunStateResp, str]],
) -> RunStateResp:
    initial, start_iso = entries[0]
    base, latest_ts = entries[-1]
    end_iso = (
        datetime.now(tz=UTC).isoformat()
        if base.status in ("QUEUED", "RUNNING", "HOLD_REQUESTED")
        else latest_ts
    )
    try:
        dt_diff = datetime.fromisoformat(end_iso) - datetime.fromisoformat(start_iso)
        elapsed = max(0, int(dt_diff.total_seconds()))
    except ValueError:
        elapsed = base.elapsed_seconds

    base_budget = (
        CEGAR_POLICY_SPECS[base.policy].budget
        if base.step == "step6" and base.policy is not None
        else STEP4_DEFAULT_BUDGET
    )
    eff_turns = initial.effective_max_turns or base_budget.max_turns
    eff_tokens = initial.effective_max_tokens or base_budget.max_tokens
    eff_timeout = initial.effective_timeout_seconds or base_budget.timeout_seconds

    signals = runtime_store.poll_control_signals(project_id, run_id, after_seq=0)

    for sig in signals:
        if sig.action == "raise-budget":
            eff_turns += int(sig.extra_turns or 0)
            eff_tokens += int(sig.extra_tokens or 0)
            eff_timeout += int(sig.extra_timeout_seconds or 0)

    max_seq = max(base.last_seq, runtime_store.max_run_event_seq(project_id, run_id))
    return base.model_copy(
        update={
            "project_id": base.project_id or project_id,
            "elapsed_seconds": max(base.elapsed_seconds, elapsed),
            "effective_max_turns": eff_turns,
            "effective_max_tokens": eff_tokens,
            "effective_timeout_seconds": eff_timeout,
            "last_seq": max_seq,
        }
    )


def load_latest_run_state(
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    run_id: str,
) -> RunStateResp:
    """Return latest RunStateResp with elapsed time and raise-budget overlays."""
    if not run_id.strip():
        raise OpenDVError("run_id must not be blank.", error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT)
    rows = runtime_store.list_run_states(project_id, "run_state", run_id=run_id)
    entries = [(RunStateResp.model_validate_json(r.payload_json), r.updated_at) for r in rows]
    if not entries:
        raise OpenDVError(
            f"Run '{run_id}' not found in project '{project_id}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    return _apply_run_state_overlays(runtime_store, project_id, run_id, entries)


def list_project_runs(
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    *,
    step: RunStep | None = None,
    project_service: ProjectService | None = None,
) -> list[RunStateResp]:
    """Return latest RunStateResp for every run in project_id ordered newest-first."""
    if step is not None and step not in ("step4", "step6"):
        raise OpenDVError(
            f"Invalid step '{step}'; expected 'step4' or 'step6'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    by_run: dict[str, list[tuple[RunStateResp, str, int]]] = {}
    if project_service is not None:
        project_service.get_project_view(project_id)
    for rec in runtime_store.list_run_states(project_id, "run_state"):
        by_run.setdefault(rec.run_id, []).append(
            (RunStateResp.model_validate_json(rec.payload_json), rec.updated_at, rec.seq)
        )

    ordered = sorted(
        by_run.items(),
        key=lambda item: (item[1][-1][1], item[1][-1][2], item[0]),
        reverse=True,
    )
    runs: list[RunStateResp] = []
    for rid, items in ordered:
        state = _apply_run_state_overlays(
            runtime_store, project_id, rid, [(s, ts) for s, ts, _ in items]
        )
        if step is not None and state.step != step:
            continue
        if project_service is not None and state.step == "step6" and state.status == "RUNNING":
            from opendv.service.workflows._vault_run import reconcile_orphaned_step6_state

            state = reconcile_orphaned_step6_state(
                project_service, runtime_store, project_id, state
            )
        runs.append(state)
    return runs


def list_run_attempts(
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    run_id: str,
    *,
    project_service: ProjectService | None = None,
    include_draft_ir: bool = True,
) -> list[AttemptSnapshotSpec]:
    """Return persisted AttemptSnapshotSpec history for run_id (hydrating IR when requested)."""
    rows = runtime_store.list_run_states(project_id, "attempt_snapshot", run_id=run_id)
    if not rows:
        load_latest_run_state(runtime_store, project_id, run_id)
        return []
    snaps = [AttemptSnapshotSpec.model_validate_json(r.payload_json) for r in rows]
    if not include_draft_ir:
        return snaps
    from opendv.service.workflows._runtime_ir_blobs import hydrate_attempt_snapshot

    return [
        hydrate_attempt_snapshot(
            snap, runtime_store, project_id, project_service=project_service
        )
        for snap in snaps
    ]


def tail_run_logs(
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    run_id: str,
    *,
    since_seq: int = 0,
    limit: int | None = None,
    project_service: ProjectService | None = None,
) -> RunEventLogPage:
    """Tail RunStreamEvent log for run_id."""
    if since_seq < 0:
        raise OpenDVError(
            f"since_seq must be >= 0, got {since_seq}.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if limit is not None and limit < 1:
        raise OpenDVError(
            f"limit must be >= 1, got {limit}.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if project_service is not None:
        project_service.get_project_view(project_id)
    load_latest_run_state(runtime_store, project_id, run_id)
    return runtime_store.tail_run_events(
        project_id, run_id, since_seq=since_seq, limit=limit
    )


def enqueue_control_signal(
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    run_id: str,
    req: RunControlReq,
    *,
    project_service: ProjectService | None = None,
) -> ControlSignalRecord:
    """Validate run existence and persist a ControlSignalRecord."""
    state = load_latest_run_state(runtime_store, project_id, run_id)
    if req.action == "accept-best" and state.policy == "strict":
        raise OpenDVError(
            "Strict CEGAR policy forbids accept-best bypass.",
            error_code=ErrorCode.VERIFICATION_GATE_FAILED,
            run_id=run_id,
        )
    sig = ControlSignalRecord(
        signal_id=f"sig-{uuid.uuid4().hex[:10]}",
        run_id=run_id,
        action=req.action,
        hint=req.hint,
        extra_turns=req.extra_turns,
        extra_tokens=req.extra_tokens,
        extra_timeout_seconds=req.extra_timeout_seconds,
        created_at=datetime.now(tz=UTC).isoformat(),
    )
    runtime_store.append_control_signal(project_id, sig)

    if req.action == "raise-budget" and state.status in ("QUEUED", "RUNNING", "HOLD_REQUESTED"):
        updated = load_latest_run_state(runtime_store, project_id, run_id)
        ttl = compute_job_lease_ttl(
            updated.effective_max_turns,
            updated.effective_timeout_seconds,
        )
        lease_key = active_job_lease_key(project_id)
        with contextlib.suppress(OpenDVError):
            if project_service is not None:
                project_service.renew_job_lease(
                    project_id, lease_key=lease_key, holder_run_id=run_id, ttl_seconds=ttl
                )
            else:
                runtime_store.renew_lease(
                    project_id, lease_key=lease_key, holder_run_id=run_id, ttl_seconds=ttl
                )
    return sig


class RunPreflightCancelledError(Exception):
    """Internal signal raised inside a preflight worker when launch_run cancels."""


@dataclass
class RunPreflightGate:
    """Per-launch gate synchronizing RunTaskManager.launch_run with async preflight."""

    event: asyncio.Event = field(default_factory=asyncio.Event)
    deferred: bool = False
    cancel_event: threading.Event = field(default_factory=threading.Event)


_RUN_PREFLIGHT_GATE: contextvars.ContextVar[RunPreflightGate | None] = (
    contextvars.ContextVar("opendv_run_preflight_gate", default=None)
)


@contextlib.contextmanager
def bind_run_preflight_gate() -> Iterator[RunPreflightGate]:
    """Bind a fresh RunPreflightGate to the current context for RunTaskManager.launch_run."""
    gate = RunPreflightGate()
    token = _RUN_PREFLIGHT_GATE.set(gate)
    try:
        yield gate
    finally:
        _RUN_PREFLIGHT_GATE.reset(token)


def defer_run_preflight() -> None:
    """Mark the active launch_run gate as waiting on async preflight before 202."""
    gate = _RUN_PREFLIGHT_GATE.get()
    if gate is not None:
        gate.deferred = True


def signal_run_preflight_ready() -> None:
    """Signal that durable RUNNING state is persisted and launch_run may return 202."""
    gate = _RUN_PREFLIGHT_GATE.get()
    if gate is not None:
        gate.event.set()


def cancel_run_preflight() -> None:
    """Signal active preflight worker threads to abort before committing leases/state."""
    gate = _RUN_PREFLIGHT_GATE.get()
    if gate is not None:
        gate.cancel_event.set()


def is_run_preflight_cancelled() -> bool:
    """Return True if the active RunPreflightGate has been cancelled."""
    gate = _RUN_PREFLIGHT_GATE.get()
    return gate is not None and gate.cancel_event.is_set()


def check_run_preflight_not_cancelled() -> None:
    """Raise RunPreflightCancelledError if the active preflight gate was cancelled."""
    if is_run_preflight_cancelled():
        raise RunPreflightCancelledError("Run launch cancelled during preflight.")


def _cleanup_cancelled_preflight(
    *,
    project_service: ProjectService | None,
    runtime_store: RuntimeCoordinationStore | None,
    project_id: str | None,
    run_id: str | None,
) -> None:
    if project_id is None or run_id is None:
        return
    if project_service is not None:
        with contextlib.suppress(OpenDVError):
            release_project_job_lease(project_service, project_id, run_id)
    if runtime_store is not None:
        rows = runtime_store.list_run_states(project_id, "run_state", run_id=run_id)
        if rows:
            latest_row = max(rows, key=lambda r: r.seq)
            latest = RunStateResp.model_validate_json(latest_row.payload_json)
            if latest.status == "RUNNING":
                mark_run_failed(
                    runtime_store,
                    project_id,
                    latest,
                    error_code=ErrorCode.AGENT_EXECUTION_FAILED,
                    detail="Run launch cancelled during preflight.",
                )


async def await_cancellable_preflight[T](
    coro_or_future: Coroutine[Any, Any, T] | asyncio.Future[T],
    *,
    project_service: ProjectService | None = None,
    runtime_store: RuntimeCoordinationStore | None = None,
    project_id: str | None = None,
    run_id: str | None = None,
) -> T:
    """Await a to_thread preflight call, shielding worker drain & rollback on cancel."""
    gate = _RUN_PREFLIGHT_GATE.get()
    if gate is not None and gate.cancel_event.is_set():
        if inspect.iscoroutine(coro_or_future):
            coro_or_future.close()
        raise asyncio.CancelledError("Run launch cancelled during preflight.")

    inner_task: asyncio.Future[T] = asyncio.ensure_future(coro_or_future)
    try:
        return await asyncio.shield(inner_task)
    except RunPreflightCancelledError as exc:
        if gate is not None:
            gate.cancel_event.set()
        _cleanup_cancelled_preflight(
            project_service=project_service,
            runtime_store=runtime_store,
            project_id=project_id,
            run_id=run_id,
        )
        raise asyncio.CancelledError("Run launch cancelled during preflight.") from exc
    except BaseException as exc:
        if not isinstance(exc, asyncio.CancelledError):
            raise
        if gate is not None:
            gate.cancel_event.set()
        while not inner_task.done():
            with contextlib.suppress(BaseException):
                await asyncio.shield(inner_task)
        if not inner_task.cancelled():
            with contextlib.suppress(BaseException):
                inner_task.exception()
        _cleanup_cancelled_preflight(
            project_service=project_service,
            runtime_store=runtime_store,
            project_id=project_id,
            run_id=run_id,
        )
        raise


_MCP_REV_KIND_ALIASES: dict[str, ArtifactKind] = {
    "ontology_version": ArtifactKind.ONTOLOGY,
    "wave_ir": ArtifactKind.VAULT_IR,
    "evolution_lock": ArtifactKind.EVOLUTION_LOCK,
    "horizon_assumption": ArtifactKind.HORIZON_ASSUMPTION,
    "concept_memory": ArtifactKind.CONCEPT_MEMORY,
    "project_glossary": ArtifactKind.PROJECT_GLOSSARY,
    "catalog_descriptions": ArtifactKind.CATALOG_DESCRIPTIONS,
    "staged_candidate": ArtifactKind.STAGED_CANDIDATE,
    "ontology_proposal": ArtifactKind.ONTOLOGY_PROPOSAL,
    "vault_waiver": ArtifactKind.VAULT_WAIVER,
    "ontology_waiver": ArtifactKind.ONTOLOGY_WAIVER,
    "source_profile": ArtifactKind.SOURCE_PROFILE,
    "document_map": ArtifactKind.DOCUMENT_MAP,
    "source_attachment": ArtifactKind.SOURCE_ATTACHMENT,
    "target_manifest": ArtifactKind.TARGET_MANIFEST,
    "target_config": ArtifactKind.TARGET_CONFIG,
    "audit_log": ArtifactKind.AUDIT_LOG,
    "grounding_receipt": ArtifactKind.GROUNDING_RECEIPT,
    "ocr_receipt": ArtifactKind.OCR_RECEIPT,
    "mcp_receipt": ArtifactKind.MCP_RECEIPT,
    "modeling_decision": ArtifactKind.MODELING_DECISION,
    "conformance_snapshot": ArtifactKind.CONFORMANCE_SNAPSHOT,
    "mounted_contract": ArtifactKind.MOUNTED_CONTRACT,
}


def _resolve_artifact_kind(rev_kind: str) -> ArtifactKind:
    mapped = _MCP_REV_KIND_ALIASES.get(rev_kind)
    return mapped if mapped is not None else ArtifactKind(rev_kind)


__all__ = [
    "RunPreflightCancelledError",
    "RunPreflightGate",
    "_resolve_artifact_kind",
    "await_cancellable_preflight",
    "bind_run_preflight_gate",
    "cancel_run_preflight",
    "check_run_preflight_not_cancelled",
    "defer_run_preflight",
    "enqueue_control_signal",
    "is_run_preflight_cancelled",
    "list_project_runs",
    "list_run_attempts",
    "load_latest_run_state",
    "mark_run_failed",
    "mark_run_failed_from_exception",
    "record_run_state",
    "signal_run_preflight_ready",
    "tail_run_logs",
    "update_live_run_state",
]

"""Shared workflow adapters: harness resolution, leases, revisions, and run telemetry."""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel

from opendv.agents.ports import ControlSignalReader, RunCheckpointStore, RunEventSink
from opendv.models.diagnostics import ClarificationQuestion
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import (
    AuditLogRecord,
    ControlSignalRecord,
    ExternalMcpReceipt,
    RunCheckpointRecord,
    RunStreamEvent,
)
from opendv.models.project import EvolutionLockSpec, validate_project_id
from opendv.models.project_spi import (
    ArtifactEnvelope,
    ArtifactKind,
    ProjectChangeSet,
    RunRecordKind,
    RunStateRecord,
)
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.wire_dtos_discovery import RunStateResp
from opendv.models.wire_dtos_vault import AttemptSnapshotSpec
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service.workflows._harness_factory import (
    ServiceModelingHarnessAdapter,
    ServiceModelingPackLoader,
    acquire_project_job_lease,
    active_job_lease_key,
    coalesce_prior_state_budget,
    coalesce_snapshot_budget,
    compute_job_lease_ttl,
    duckdb_write_lease_key,
    release_project_job_lease,
    resolve_harness,
    stage1_lease_guard,
    wrap_modeling_harness,
)
from opendv.service.workflows._run_telemetry import (
    RunPreflightCancelledError,
    RunPreflightGate,
    await_cancellable_preflight,
    bind_run_preflight_gate,
    cancel_run_preflight,
    check_run_preflight_not_cancelled,
    defer_run_preflight,
    enqueue_control_signal,
    is_run_preflight_cancelled,
    list_project_runs,
    list_run_attempts,
    load_latest_run_state,
    mark_run_failed,
    mark_run_failed_from_exception,
    record_run_state,
    signal_run_preflight_ready,
    tail_run_logs,
)


def validate_project_id_or_error(project_id: str) -> str:
    """Validate project_id or raise OpenDVError(SYNTAX_INVALID_ARGUMENT)."""
    try:
        return validate_project_id(project_id)
    except ValueError as exc:
        raise OpenDVError(str(exc), error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT) from exc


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
}


def _resolve_artifact_kind(rev_kind: str) -> ArtifactKind:
    mapped = _MCP_REV_KIND_ALIASES.get(rev_kind)
    return mapped if mapped is not None else ArtifactKind(rev_kind)


def _drain_artifacts(
    project_service: ProjectService,
    project_id: str,
    *,
    kind: ArtifactKind,
    include_payload: bool = True,
) -> list[ArtifactEnvelope]:
    items: list[ArtifactEnvelope] = []
    cursor: str | None = None
    while True:
        page = project_service.list_artifacts(
            project_id, kind=kind, cursor=cursor, limit=200, include_payload=include_payload
        )
        items.extend(page.items)
        if page.next_cursor is None:
            return items
        cursor = page.next_cursor


class ServiceRunEventSink(RunEventSink):
    """Concrete Layer-4 RunEventSink backed by RuntimeCoordinationStore."""

    def __init__(
        self,
        runtime_store: RuntimeCoordinationStore,
        project_id: str,
        *,
        defer_terminal_events: bool = False,
    ) -> None:
        self._runtime_store = runtime_store
        self._project_id = project_id
        self._defer_terminal_events = defer_terminal_events
        self._seq_lock = threading.Lock()
        self._last_seq_by_run: dict[str, int] = {}
        self._deferred_events: list[RunStreamEvent] = []
        self._progress_counts: dict[str, int] = {}

    def can_emit_progress(self, run_id: str, max_frames: int = 250) -> bool:
        """Return True while progress frames emitted for run_id are below max_frames."""
        with self._seq_lock:
            return self._progress_counts.get(run_id, 0) < max_frames

    def record_progress_frame(self, run_id: str) -> int:
        """Increment and return emitted progress frame count for run_id."""
        with self._seq_lock:
            count = self._progress_counts.get(run_id, 0) + 1
            self._progress_counts[run_id] = count
            return count

    def enable_deferred_terminal_events(self) -> None:
        """Buffer RUN_COMPLETED and HOLD_CHECKPOINTED until flush_deferred_events()."""
        with self._seq_lock:
            self._defer_terminal_events = True

    def _tail_highest_seq(self, run_id: str) -> int:
        if run_id in self._last_seq_by_run:
            return self._last_seq_by_run[run_id]
        page = self._runtime_store.tail_run_events(self._project_id, run_id, since_seq=0)
        highest = max((ev.seq for ev in page.events), default=0)
        self._last_seq_by_run[run_id] = highest
        return highest

    def current_seq(self, run_id: str) -> int:
        """Return highest persisted stream sequence for run_id."""
        with self._seq_lock:
            return self._tail_highest_seq(run_id)

    def emit(self, event: RunStreamEvent) -> None:
        with self._seq_lock:
            seq = self._tail_highest_seq(event.run_id) + 1
            out = event if event.seq == seq else event.model_copy(update={"seq": seq})
            if self._defer_terminal_events and out.event_type in (
                "RUN_COMPLETED",
                "HOLD_CHECKPOINTED",
            ):
                self._deferred_events.append(out)
                self._last_seq_by_run[event.run_id] = seq
                return
            persisted_seq = self._runtime_store.append_run_event(self._project_id, out)
            self._last_seq_by_run[event.run_id] = max(seq, persisted_seq)

    def flush_deferred_events(self) -> None:
        """Persist buffered terminal events after lease release and terminal state write."""
        with self._seq_lock:
            pending = list(self._deferred_events)
            self._deferred_events.clear()
            for ev in pending:
                persisted_seq = self._runtime_store.append_run_event(self._project_id, ev)
                self._last_seq_by_run[ev.run_id] = max(
                    self._last_seq_by_run.get(ev.run_id, 0), persisted_seq
                )


class ServiceControlSignalReader(ControlSignalReader):
    """Concrete Layer-4 ControlSignalReader querying RuntimeCoordinationStore."""

    def __init__(
        self,
        runtime_store: RuntimeCoordinationStore,
        project_id: str,
    ) -> None:
        self._runtime_store = runtime_store
        self._project_id = project_id

    def poll_signals(self, run_id: str, *, after_seq: int = 0) -> list[ControlSignalRecord]:
        signals = self._runtime_store.poll_control_signals(
            self._project_id, run_id, after_seq=0
        )
        return signals[max(0, after_seq) :]


class ServiceRunCheckpointStore(RunCheckpointStore):
    """Concrete Layer-4 RunCheckpointStore backed by RuntimeCoordinationStore."""

    def __init__(
        self,
        runtime_store: RuntimeCoordinationStore,
        project_id: str,
        *,
        project_service: ProjectService | None = None,
        expected_lease_epoch: int | None = None,
    ) -> None:
        self._runtime_store = runtime_store
        self._project_id = project_id
        self._project_service = project_service
        self.expected_lease_epoch = expected_lease_epoch
        self.lease_released_by_checkpoint = False

    def _verify_lease(self, run_id: str) -> None:
        if self._project_service is not None and self.expected_lease_epoch is not None:
            self._project_service.commit_changeset(
                ProjectChangeSet(
                    project_id=self._project_id,
                    required_lease_epoch=self.expected_lease_epoch,
                ),
                holder_run_id=run_id,
            )

    def _save_run_record(
        self, record_kind: RunRecordKind, run_id: str, payload: BaseModel
    ) -> None:
        existing = self._runtime_store.list_run_states(
            self._project_id, record_kind, run_id=run_id
        )
        next_seq = max((r.seq for r in existing), default=-1) + 1
        self._runtime_store.upsert_run_state(
            RunStateRecord(
                project_id=self._project_id,
                run_id=run_id,
                record_kind=record_kind,
                seq=next_seq,
                attempt_id=None,
                payload_json=payload.model_dump_json(),
                updated_at=datetime.now(tz=UTC).isoformat(),
            )
        )

    def save_checkpoint(self, record: RunCheckpointRecord) -> None:
        self._verify_lease(record.run_id)
        self._save_run_record("run_checkpoint", record.run_id, record)

    def load_checkpoint(self, run_id: str) -> RunCheckpointRecord | None:
        rec = self._runtime_store.get_run_state(
            self._project_id, run_id, "run_checkpoint"
        )
        return RunCheckpointRecord.model_validate_json(rec.payload_json) if rec else None

    def save_attempt_snapshot(self, run_id: str, snapshot: AttemptSnapshotSpec) -> None:
        self._save_run_record("attempt_snapshot", run_id, snapshot)

    def release_active_lease(self, run_id: str) -> None:
        lease_key = active_job_lease_key(self._project_id)
        if self._project_service is not None:
            with self._project_service.project_lock(self._project_id):
                self._verify_lease(run_id)
                self._project_service.release_job_lease(
                    self._project_id, lease_key=lease_key, holder_run_id=run_id
                )
            self.lease_released_by_checkpoint = True
            return
        self._runtime_store.release_lease(
            self._project_id, lease_key=lease_key, holder_run_id=run_id
        )


def load_latest_revision_model[ModelT: BaseModel](
    store: ProjectService,
    project_id: str,
    rev_kind: str,
    model_cls: type[ModelT],
) -> tuple[str, ModelT] | None:
    """Load the most recent revision payload of rev_kind validated as model_cls."""
    arts = _drain_artifacts(store, project_id, kind=_resolve_artifact_kind(rev_kind))
    if not arts:
        return None
    latest = arts[-1]
    return latest.revision_id, model_cls.model_validate(latest.payload)


def list_revision_models[ModelT: BaseModel](
    store: ProjectService,
    project_id: str,
    rev_kind: str,
    model_cls: type[ModelT],
) -> list[tuple[str, ModelT]]:
    """Load all revisions of rev_kind validated as model_cls in creation order."""
    arts = _drain_artifacts(store, project_id, kind=_resolve_artifact_kind(rev_kind))
    return [(a.revision_id, model_cls.model_validate(a.payload)) for a in arts]


def load_latest_evolution_lock(
    store: ProjectService,
    project_id: str,
) -> EvolutionLockSpec | None:
    """Return latest EvolutionLockSpec for project_id, if any wave has sealed."""
    loaded = load_latest_revision_model(store, project_id, "evolution_lock", EvolutionLockSpec)
    return loaded[1] if loaded is not None else None


def load_active_certified_ir(
    store: ProjectService,
    project_id: str,
) -> CertifiedVaultIR:
    """Return active CertifiedVaultIR for project_id or raise RESOURCE_NOT_FOUND."""
    view = store.get_project_view(project_id)
    if view.active_vault_ir_rev_id is None:
        raise OpenDVError(
            f"Project '{project_id}' has no active certified Vault IR.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    env = store.get_artifact(project_id, revision_id=view.active_vault_ir_rev_id)
    return CertifiedVaultIR.model_validate(env.payload)


def append_audit_log(
    store: ProjectService,
    project_id: str,
    *,
    event_type: str,
    actor: str,
    step: str,
    summary: str,
    run_id: str | None = None,
    details: dict[str, str | int | float | bool | None] | None = None,
    holder_run_id: str | None = None,
    expected_lease_epoch: int | None = None,
) -> int:
    """Append an AuditLogRecord to core.audit_log via ProjectService."""
    _ = run_id
    norm_actor = actor if actor in ("human", "agent", "system") else "system"
    rec = AuditLogRecord(
        event_type=event_type,
        actor=norm_actor,  # type: ignore[arg-type]
        step=step,
        summary=summary,
        details=dict(details or {}),
    )
    with store.project_lock(project_id):
        required_epoch = (
            expected_lease_epoch
            if expected_lease_epoch is not None
            else store.get_project_view(project_id).lease_fence_epoch
        )
        res = store.commit_changeset(
            ProjectChangeSet(project_id=project_id, required_lease_epoch=required_epoch),
            audit_records=[rec],
            holder_run_id=holder_run_id,
        )
    return len(res.committed_revisions)


def list_external_mcp_receipts(
    store: ProjectService,
    project_id: str,
) -> list[ExternalMcpReceipt]:
    """List persisted ExternalMcpReceipt records for project_id."""
    store.get_project_view(project_id)
    arts = _drain_artifacts(store, project_id, kind=ArtifactKind.MCP_RECEIPT)
    return [ExternalMcpReceipt.model_validate(a.payload) for a in arts if a.payload is not None]


def release_lease_and_mark_run_failed(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    running_state: RunStateResp,
    exc: BaseException,
    *,
    lease_released: bool = False,
) -> bool:
    """Release active_job_lease (idempotently) BEFORE writing FAILED state/event."""
    if not lease_released:
        with contextlib.suppress(OpenDVError):
            release_project_job_lease(project_service, project_id, running_state.run_id)
        lease_released = True
    mark_run_failed_from_exception(runtime_store, project_id, running_state, exc)
    return lease_released


def finalize_discovery_turn_records(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    *,
    project_id: str,
    run_id: str,
    ontology_rev_id: str | None,
    eff_wave_id: str,
    eff_mode: str,
    fp: str,
    running_state: RunStateResp,
    turns_used: int,
    total_tokens: int,
    token_count_source: Literal["reported", "estimated"],
    clarification_questions: Sequence[ClarificationQuestion],
    lease_released: bool,
    hold_seq_watermark: int,
    hold_requested: bool,
    paused_by_control: bool,
    pre_ckpt_count: int,
    sink: ServiceRunEventSink,
    ckpt_store: ServiceRunCheckpointStore,
    expected_lease_epoch: int | None = None,
    resume_payload: dict[str, str | int | list[str]] | None = None,
) -> tuple[RunStateResp, bool]:
    """Commit Step 4 audit/checkpoint, release job lease, and publish terminal state/events."""
    all_ckpts = runtime_store.list_run_states(project_id, "run_checkpoint", run_id=run_id)
    new_ckpt = ckpt_store.load_checkpoint(run_id) if len(all_ckpts) > pre_ckpt_count else None
    pending_questions = list(new_ckpt.pending_questions) if new_ckpt is not None else []
    if not pending_questions and clarification_questions:
        pending_questions = list(clarification_questions)

    is_hold = bool(pending_questions or hold_requested)
    status_label = "HOLD_CHECKPOINTED" if is_hold else "COMPLETED"
    fenced_run_id = None if lease_released else run_id
    fenced_epoch = None if lease_released else expected_lease_epoch
    append_audit_log(
        project_service,
        project_id,
        event_type="STEP4_DISCOVERY_TURN",
        actor="agent",
        step="step4",
        run_id=run_id,
        summary=(
            f"Step 4 turn finished with status {status_label} "
            "(no autonomous Graph A commit)."
        ),
        holder_run_id=fenced_run_id,
        expected_lease_epoch=fenced_epoch,
    )

    if is_hold:
        if new_ckpt is None:
            hold_seq = max(hold_seq_watermark, sink.current_seq(run_id)) + 1
            ckpt_store.save_checkpoint(
                RunCheckpointRecord(
                    run_id=run_id,
                    step="step4",
                    phase="steward_hold",
                    status="HOLD_CHECKPOINTED",
                    last_seq=hold_seq,
                    ontology_rev_id=ontology_rev_id,
                    sources_fingerprint=fp,
                    pending_questions=pending_questions,
                    budget_turns_used=turns_used,
                    budget_tokens_used=total_tokens,
                    token_count_source=token_count_source,
                    resume_payload=(
                        dict(resume_payload)
                        if resume_payload is not None
                        else {"discovery_mode": eff_mode, "wave_id": eff_wave_id}
                    ),
                )
            )
            if not lease_released:
                ckpt_store.release_active_lease(run_id)
                lease_released = True
            final_state = running_state.model_copy(
                update={
                    "status": "HOLD_CHECKPOINTED",
                    "phase": "steward_hold",
                    "budget_turns_used": turns_used,
                    "budget_tokens_used": total_tokens,
                    "pending_questions": pending_questions,
                    "last_seq": hold_seq,
                }
            )
            record_run_state(runtime_store, project_id, final_state)
            sink.emit(
                RunStreamEvent(
                    seq=hold_seq,
                    run_id=run_id,
                    ts=datetime.now(tz=UTC).isoformat(),
                    event_type="HOLD_CHECKPOINTED",
                    step="step4",
                    payload={
                        "pending_questions": [
                            q.model_dump(mode="json") for q in pending_questions
                        ],
                        "reason": "steward_pause" if paused_by_control else "steward_hold",
                    },
                )
            )
        else:
            if not lease_released:
                ckpt_store.release_active_lease(run_id)
                lease_released = True
            cur_seq = sink.current_seq(run_id)
            final_state = running_state.model_copy(
                update={
                    "status": "HOLD_CHECKPOINTED",
                    "phase": "steward_hold",
                    "budget_turns_used": turns_used,
                    "budget_tokens_used": total_tokens,
                    "pending_questions": pending_questions,
                    "last_seq": cur_seq,
                }
            )
            record_run_state(runtime_store, project_id, final_state)
    else:
        if not lease_released:
            ckpt_store.release_active_lease(run_id)
            lease_released = True
        next_seq = max(hold_seq_watermark, sink.current_seq(run_id)) + 1
        final_state = running_state.model_copy(
            update={
                "status": "COMPLETED",
                "phase": "proposals_ready_for_steward",
                "budget_turns_used": turns_used,
                "budget_tokens_used": total_tokens,
                "last_seq": next_seq,
            }
        )
        record_run_state(runtime_store, project_id, final_state)
        sink.emit(
            RunStreamEvent(
                seq=next_seq,
                run_id=run_id,
                ts=datetime.now(tz=UTC).isoformat(),
                event_type="RUN_COMPLETED",
                step="step4",
                payload={
                    "status": "COMPLETED",
                    "phase": "proposals_ready_for_steward",
                },
            )
        )
    sink.flush_deferred_events()
    return load_latest_run_state(runtime_store, project_id, run_id), lease_released


__all__ = [
    "RunPreflightCancelledError",
    "RunPreflightGate",
    "ServiceControlSignalReader",
    "ServiceModelingHarnessAdapter",
    "ServiceModelingPackLoader",
    "ServiceRunCheckpointStore",
    "ServiceRunEventSink",
    "acquire_project_job_lease",
    "active_job_lease_key",
    "append_audit_log",
    "await_cancellable_preflight",
    "bind_run_preflight_gate",
    "cancel_run_preflight",
    "check_run_preflight_not_cancelled",
    "coalesce_prior_state_budget",
    "coalesce_snapshot_budget",
    "compute_job_lease_ttl",
    "defer_run_preflight",
    "duckdb_write_lease_key",
    "enqueue_control_signal",
    "finalize_discovery_turn_records",
    "is_run_preflight_cancelled",
    "list_external_mcp_receipts",
    "list_project_runs",
    "list_revision_models",
    "list_run_attempts",
    "load_active_certified_ir",
    "load_latest_evolution_lock",
    "load_latest_revision_model",
    "load_latest_run_state",
    "mark_run_failed",
    "mark_run_failed_from_exception",
    "record_run_state",
    "release_lease_and_mark_run_failed",
    "release_project_job_lease",
    "resolve_harness",
    "signal_run_preflight_ready",
    "stage1_lease_guard",
    "tail_run_logs",
    "validate_project_id_or_error",
    "wrap_modeling_harness",
]

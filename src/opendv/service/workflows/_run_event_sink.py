"""Layer-4 RunEventSink, ControlSignalReader, and RunCheckpointStore adapters."""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from typing import Final

from pydantic import BaseModel

from opendv.agents.ports import ControlSignalReader, RunCheckpointStore, RunEventSink
from opendv.models.events import ControlSignalRecord, RunCheckpointRecord, RunStreamEvent
from opendv.models.project_spi import ProjectChangeSet, RunRecordKind, RunStateRecord
from opendv.models.wire_dtos_vault import AttemptSnapshotSpec
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service.workflows._harness_factory import active_job_lease_key
from opendv.service.workflows._runtime_ir_blobs import compact_attempt_snapshot

_MILESTONE_EVENT_TYPES: Final[frozenset[str]] = frozenset(
    {
        "STAGE_UPDATE",
        "RUN_COMPLETED",
        "RUN_FAILED",
        "HOLD_REQUESTED",
        "HOLD_CHECKPOINTED",
    }
)
_COALESCED_DELTA_TYPES: Final[frozenset[str]] = frozenset(
    {
        "THOUGHT_DELTA",
        "TOOL_CALL",
        "TOOL_RESULT",
    }
)
_DELTA_COALESCE_MIN_EVENTS: Final[int] = 20
_DELTA_COALESCE_STRIDE: Final[int] = 10
_DELTA_COALESCE_INTERVAL_SECS: Final[float] = 1.0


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
        self._delta_throttle: dict[tuple[str, str], tuple[int, int, float]] = {}

    def can_emit_progress(
        self,
        run_id: str,
        max_frames: int | None = None,
        *,
        is_milestone: bool = False,
    ) -> bool:
        """Return True uncapped for milestones/default, or enforce explicit non-milestone cap."""
        if is_milestone or max_frames is None:
            return True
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
        highest = self._runtime_store.max_run_event_seq(self._project_id, run_id)
        self._last_seq_by_run[run_id] = highest
        return highest

    def current_seq(self, run_id: str) -> int:
        """Return highest persisted stream sequence for run_id."""
        with self._seq_lock:
            return self._tail_highest_seq(run_id)

    def emit(self, event: RunStreamEvent) -> None:
        with self._seq_lock:
            if (
                event.event_type not in _MILESTONE_EVENT_TYPES
                and event.event_type in _COALESCED_DELTA_TYPES
            ):
                key = (event.run_id, event.event_type)
                cnt, last_cnt, last_ts = self._delta_throttle.get(key, (0, 0, 0.0))
                cnt += 1
                now_mono = time.monotonic()
                if cnt > _DELTA_COALESCE_MIN_EVENTS and (
                    (cnt - last_cnt) < _DELTA_COALESCE_STRIDE
                    and (now_mono - last_ts) < _DELTA_COALESCE_INTERVAL_SECS
                ):
                    self._delta_throttle[key] = (cnt, last_cnt, last_ts)
                    return
                self._delta_throttle[key] = (cnt, cnt, now_mono)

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
        compact = compact_attempt_snapshot(
            snapshot,
            self._runtime_store,
            self._project_id,
            project_service=self._project_service,
        )
        self._save_run_record("attempt_snapshot", run_id, compact)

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


__all__ = [
    "ServiceControlSignalReader",
    "ServiceRunCheckpointStore",
    "ServiceRunEventSink",
]

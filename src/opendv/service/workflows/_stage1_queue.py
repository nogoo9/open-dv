"""In-memory Layer-4 Stage 1 job manager and workspace-wide dynamic concurrency scheduler."""

from __future__ import annotations

import asyncio
import concurrent.futures
import threading
import uuid
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from typing import cast

from opendv.models.errors import (
    ErrorCode,
    OpenDVError,
    ProblemDetails,
    create_problem_details,
)
from opendv.models.wire_dtos_ingestion import (
    Stage1JobEvent,
    Stage1JobKind,
    Stage1JobRecord,
    Stage1ProgressPhase,
    Stage1QueueSnapshotResp,
)
from opendv.service.workflows._stage1_queue_events import (
    MAX_TERMINAL_JOBS_PER_PROJECT,
    JobEntry,
    ProjectQueueState,
    build_project_snapshot,
    publish_project_event,
)

__all__ = [
    "Stage1JobCancelledError",
    "Stage1JobManager",
]

WorkFn = Callable[[threading.Event, Callable[..., None]], None]

_NON_RETRYABLE_ERROR_CODES: frozenset[ErrorCode] = frozenset(
    {
        ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
        ErrorCode.DRIVER_MISSING,
        ErrorCode.SYNTAX_INVALID_ARGUMENT,
        ErrorCode.UNREDACTED_SCAN_BLOCKED,
        ErrorCode.UNSUPPORTED_MEDIA_TYPE,
    }
)


def _utc_iso() -> str:
    return datetime.now(tz=UTC).isoformat()


class Stage1JobCancelledError(Exception):
    """Raised at cooperative cancellation checkpoints inside Stage 1 workers."""


class Stage1JobManager:
    """Manage Stage 1 async upload and OCR jobs across projects using worker threads."""

    def __init__(self, *, get_max_concurrency: Callable[[], int]) -> None:
        self._get_max_concurrency = get_max_concurrency
        self._cond = threading.Condition()
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=8, thread_name_prefix="opendv-stage1"
        )
        self._projects: dict[str, ProjectQueueState] = {}
        self._wait_queue: deque[tuple[str, str]] = deque()
        self._active_futures: set[concurrent.futures.Future[None]] = set()
        self._workspace_active_count = 0
        self._shutting_down = False

    def _effective_limit(self) -> int:
        try:
            raw = int(self._get_max_concurrency())
        except (OSError, RuntimeError, TypeError, ValueError):
            raw = 2
        return max(1, min(8, raw))

    def _state(self, project_id: str) -> ProjectQueueState:
        state = self._projects.get(project_id)
        if state is None:
            state = ProjectQueueState()
            self._projects[project_id] = state
        return state

    def _evict_terminal_unlocked(self, project_id: str) -> None:
        state = self._state(project_id)
        terminal_ids = [
            jid
            for jid, entry in state.jobs.items()
            if entry.record.status in ("COMPLETED", "FAILED", "CANCELLED")
        ]
        overflow = len(terminal_ids) - MAX_TERMINAL_JOBS_PER_PROJECT
        if overflow <= 0:
            return
        for jid in terminal_ids[:overflow]:
            state.jobs.pop(jid, None)
            publish_project_event(state, "job_removed", removed_job_id=jid)

    def _refresh_wait_flags_unlocked(self) -> None:
        limit = self._effective_limit()
        saturated = self._workspace_active_count >= limit
        for pid, jid in list(self._wait_queue):
            state = self._state(pid)
            entry = state.jobs.get(jid)
            if entry is None or entry.record.status != "QUEUED":
                continue
            if entry.record.waiting_for_workspace_slot != saturated:
                entry.record = entry.record.model_copy(
                    update={"waiting_for_workspace_slot": saturated}
                )
                publish_project_event(state, "job_updated", job=entry.record)

    def _dispatch_unlocked(self) -> None:
        if self._shutting_down:
            return
        limit = self._effective_limit()
        while self._workspace_active_count < limit and self._wait_queue:
            pid, jid = self._wait_queue.popleft()
            state = self._state(pid)
            entry = state.jobs.get(jid)
            if entry is None or entry.record.status != "QUEUED":
                continue
            if entry.cancel_event.is_set():
                entry.record = entry.record.model_copy(
                    update={
                        "status": "CANCELLED",
                        "progress_phase": "cancelled",
                        "waiting_for_workspace_slot": False,
                        "finished_at": _utc_iso(),
                    }
                )
                publish_project_event(state, "job_updated", job=entry.record)
                self._evict_terminal_unlocked(pid)
                continue

            self._workspace_active_count += 1
            entry.record = entry.record.model_copy(
                update={
                    "status": "RUNNING",
                    "progress_phase": (
                        "parsing" if entry.record.kind == "upload_ingest" else "rendering"
                    ),
                    "waiting_for_workspace_slot": False,
                    "started_at": _utc_iso(),
                }
            )
            publish_project_event(state, "job_updated", job=entry.record)
            fut = self._executor.submit(self._run_worker, pid, jid)
            self._active_futures.add(fut)
        self._refresh_wait_flags_unlocked()

    def _run_worker(self, project_id: str, job_id: str) -> None:
        with self._cond:
            entry = self._state(project_id).jobs.get(job_id)
            if entry is None:
                self._workspace_active_count = max(0, self._workspace_active_count - 1)
                self._dispatch_unlocked()
                return
            cancel_event = entry.cancel_event
            work_fn = cast(WorkFn, entry.work_fn)

        def _progress(**kwargs: object) -> None:
            self.update_progress(project_id, job_id, **kwargs)  # type: ignore[arg-type]

        terminal_status = "COMPLETED"
        terminal_phase: Stage1ProgressPhase = "completed"
        problem: ProblemDetails | None = None
        retryable = False
        try:
            if cancel_event.is_set():
                raise Stage1JobCancelledError()
            work_fn(cancel_event, _progress)
            if cancel_event.is_set():
                raise Stage1JobCancelledError()
        except Stage1JobCancelledError:
            terminal_status = "CANCELLED"
            terminal_phase = "cancelled"
        except OpenDVError as exc:
            terminal_status = "FAILED"
            terminal_phase = "failed"
            problem = exc.to_problem_details()
            retryable = exc.error_code not in _NON_RETRYABLE_ERROR_CODES
        except (OSError, RuntimeError, ValueError, TypeError, LookupError) as exc:
            terminal_status = "FAILED"
            terminal_phase = "failed"
            problem = create_problem_details(
                ErrorCode.INTERNAL_SERVER_ERROR,
                f"Stage 1 job failed: {exc}",
            )
            retryable = True

        with self._cond:
            self._workspace_active_count = max(0, self._workspace_active_count - 1)
            state = self._state(project_id)
            cur_entry = state.jobs.get(job_id)
            if cur_entry is not None:
                cur_rec = cur_entry.record
                upd: dict[str, object] = {
                    "status": terminal_status,
                    "progress_phase": terminal_phase,
                    "waiting_for_workspace_slot": False,
                    "retryable": retryable,
                    "error": problem,
                    "finished_at": _utc_iso(),
                }
                if terminal_status == "COMPLETED" and cur_rec.progress_total > 0:
                    upd["progress_current"] = cur_rec.progress_total
                cur_entry.record = cur_rec.model_copy(update=upd)
                publish_project_event(state, "job_updated", job=cur_entry.record)
                self._evict_terminal_unlocked(project_id)
            self._active_futures = {f for f in self._active_futures if not f.done()}
            self._dispatch_unlocked()
            self._cond.notify_all()

    def enqueue(
        self,
        project_id: str,
        kind: Stage1JobKind,
        label: str,
        work_fn: WorkFn,
        *,
        source_id: str | None = None,
        source_binary_sha256: str | None = None,
        dedup_key: tuple[str, str, str, str] | None = None,
        progress_total: int = 0,
        retry_factory: Callable[[], WorkFn] | None = None,
    ) -> Stage1JobRecord:
        """Enqueue a new Stage 1 job or return an active deduplicated job."""
        with self._cond:
            if self._shutting_down:
                raise OpenDVError(
                    "Server is shutting down; cannot enqueue Stage 1 jobs.",
                    error_code=ErrorCode.PROJECT_JOB_ACTIVE,
                )
            state = self._state(project_id)
            if dedup_key is not None:
                for existing in state.jobs.values():
                    if existing.dedup_key == dedup_key and existing.record.status in (
                        "QUEUED",
                        "RUNNING",
                    ):
                        return existing.record

            job_id = f"st1_{uuid.uuid4().hex[:12]}"
            saturated = self._workspace_active_count >= self._effective_limit()
            rec = Stage1JobRecord(
                job_id=job_id,
                project_id=project_id,
                kind=kind,
                status="QUEUED",
                label=label,
                source_id=source_id,
                source_binary_sha256=source_binary_sha256,
                attempt=1,
                progress_current=0,
                progress_total=max(0, progress_total),
                progress_phase="queued",
                waiting_for_workspace_slot=saturated,
                retryable=False,
                created_at=_utc_iso(),
            )
            state.jobs[job_id] = JobEntry(
                record=rec,
                work_fn=work_fn,
                dedup_key=dedup_key,
                retry_factory=retry_factory,
            )
            self._wait_queue.append((project_id, job_id))
            publish_project_event(state, "job_enqueued", job=rec)
            self._dispatch_unlocked()
            return state.jobs[job_id].record

    def update_progress(
        self,
        project_id: str,
        job_id: str,
        *,
        progress_current: int | None = None,
        progress_total: int | None = None,
        progress_phase: Stage1ProgressPhase | None = None,
        source_id: str | None = None,
        source_binary_sha256: str | None = None,
    ) -> None:
        """Update job progress fields and notify SSE subscribers."""
        with self._cond:
            state = self._state(project_id)
            entry = state.jobs.get(job_id)
            if entry is None:
                return
            updates: dict[str, object] = {}
            if progress_current is not None:
                updates["progress_current"] = max(0, progress_current)
            if progress_total is not None:
                updates["progress_total"] = max(0, progress_total)
            if progress_phase is not None:
                updates["progress_phase"] = progress_phase
            if source_id is not None:
                updates["source_id"] = source_id
            if source_binary_sha256 is not None:
                updates["source_binary_sha256"] = source_binary_sha256
            if updates:
                entry.record = entry.record.model_copy(update=updates)
                publish_project_event(state, "job_updated", job=entry.record)

    def wake_dispatchers(self) -> None:
        """Re-evaluate workspace concurrency limits and dispatch waiting queued jobs."""
        with self._cond:
            self._dispatch_unlocked()

    def get_snapshot(self, project_id: str) -> Stage1QueueSnapshotResp:
        """Return current project queue snapshot and workspace active counts."""
        with self._cond:
            return build_project_snapshot(
                project_id,
                self._state(project_id),
                max_concurrency=self._effective_limit(),
                workspace_active_count=self._workspace_active_count,
            )

    def get_job(self, project_id: str, job_id: str) -> Stage1JobRecord | None:
        """Look up a single Stage1JobRecord by project and job ID."""
        with self._cond:
            entry = self._state(project_id).jobs.get(job_id)
            return entry.record if entry is not None else None

    def retry_job(self, project_id: str, job_id: str) -> Stage1JobRecord:
        """Re-enqueue a failed server-owned ocr_local job."""
        with self._cond:
            state = self._state(project_id)
            entry = state.jobs.get(job_id)
            if entry is None:
                raise OpenDVError(
                    f"Stage 1 job '{job_id}' not found in project '{project_id}'.",
                    error_code=ErrorCode.RESOURCE_NOT_FOUND,
                )
            rec = entry.record
            if rec.kind == "upload_ingest":
                raise OpenDVError(
                    "Upload jobs must be retried by re-submitting the file from the client.",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                )
            if rec.status != "FAILED":
                raise OpenDVError(
                    f"Only FAILED Stage 1 jobs can be retried (current status={rec.status}).",
                    error_code=ErrorCode.PROJECT_JOB_ACTIVE,
                )
            if not rec.retryable or entry.retry_factory is None:
                raise OpenDVError(
                    f"Stage 1 job '{job_id}' is not retryable.",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                )
            factory = cast(Callable[[], WorkFn], entry.retry_factory)
            entry.work_fn = factory()
            entry.cancel_event = threading.Event()
            entry.record = rec.model_copy(
                update={
                    "status": "QUEUED",
                    "attempt": rec.attempt + 1,
                    "progress_current": 0,
                    "progress_phase": "queued",
                    "waiting_for_workspace_slot": (
                        self._workspace_active_count >= self._effective_limit()
                    ),
                    "retryable": False,
                    "error": None,
                    "started_at": None,
                    "finished_at": None,
                }
            )
            self._wait_queue.append((project_id, job_id))
            publish_project_event(state, "job_updated", job=entry.record)
            self._dispatch_unlocked()
            return entry.record

    def cancel_or_dismiss(self, project_id: str, job_id: str) -> None:
        """Cancel QUEUED/RUNNING jobs or remove terminal jobs from project registry."""
        with self._cond:
            state = self._state(project_id)
            entry = state.jobs.get(job_id)
            if entry is None:
                raise OpenDVError(
                    f"Stage 1 job '{job_id}' not found in project '{project_id}'.",
                    error_code=ErrorCode.RESOURCE_NOT_FOUND,
                )
            if entry.record.status == "QUEUED":
                entry.cancel_event.set()
                entry.record = entry.record.model_copy(
                    update={
                        "status": "CANCELLED",
                        "progress_phase": "cancelled",
                        "waiting_for_workspace_slot": False,
                        "finished_at": _utc_iso(),
                    }
                )
                publish_project_event(state, "job_updated", job=entry.record)
                self._evict_terminal_unlocked(project_id)
                return
            if entry.record.status == "RUNNING":
                entry.cancel_event.set()
                return
            state.jobs.pop(job_id, None)
            publish_project_event(state, "job_removed", removed_job_id=job_id)

    def has_active_jobs(self, project_id: str) -> bool:
        """Return True iff project_id has any QUEUED or RUNNING Stage 1 job."""
        with self._cond:
            state = self._projects.get(project_id)
            if state is None:
                return False
            return any(e.record.status in ("QUEUED", "RUNNING") for e in state.jobs.values())

    def has_active_ocr_for_source(self, project_id: str, source_id: str) -> bool:
        """Return True iff an active ocr_local job targets source_id in project_id."""
        with self._cond:
            state = self._projects.get(project_id)
            if state is None:
                return False
            return any(
                e.record.kind == "ocr_local"
                and e.record.source_id == source_id
                and e.record.status in ("QUEUED", "RUNNING")
                for e in state.jobs.values()
            )

    def get_source_ocr_job_state(
        self,
        project_id: str,
        source_id: str,
        source_binary_sha256: str | None = None,
    ) -> tuple[Stage1JobRecord | None, Stage1JobRecord | None]:
        """Return (active_ocr_job, latest_terminal_ocr_job) for source_id."""
        with self._cond:
            state = self._projects.get(project_id)
            if state is None:
                return None, None
            active: Stage1JobRecord | None = None
            terminal: Stage1JobRecord | None = None
            for entry in state.jobs.values():
                rec = entry.record
                if rec.kind != "ocr_local" or rec.source_id != source_id:
                    continue
                if (
                    source_binary_sha256 is not None
                    and rec.source_binary_sha256 is not None
                    and rec.source_binary_sha256 != source_binary_sha256
                ):
                    continue
                if rec.status in ("QUEUED", "RUNNING"):
                    active = rec
                else:
                    terminal = rec
            return active, terminal

    def assert_no_active_jobs(self, project_id: str) -> None:
        """Fail closed with 409 PROJECT_JOB_ACTIVE when QUEUED or RUNNING Stage 1 jobs exist."""
        with self._cond:
            state = self._projects.get(project_id)
            if state is None:
                return
            active = [
                e.record for e in state.jobs.values() if e.record.status in ("QUEUED", "RUNNING")
            ]
            if not active:
                return
            first = active[0]
            raise OpenDVError(
                f"Stage 1 job '{first.job_id}' ({first.status}) is still active on project "
                f"'{project_id}'.",
                error_code=ErrorCode.PROJECT_JOB_ACTIVE,
                context={
                    "reason": "stage1_queue_active",
                    "project_id": project_id,
                    "active_job_count": len(active),
                    "first_job_id": first.job_id,
                },
            )

    def subscribe(
        self,
        project_id: str,
        *,
        last_event_id: int | None = None,
    ) -> tuple[list[Stage1JobEvent], asyncio.Queue[Stage1JobEvent], Callable[[], None]]:
        """Subscribe the caller asyncio loop to project Stage 1 SSE events."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[Stage1JobEvent] = asyncio.Queue(maxsize=512)
        with self._cond:
            state = self._state(project_id)
            state.subscribers.append((loop, queue))
            min_buffered = state.events[0].seq if state.events else None
            if (
                last_event_id is not None
                and min_buffered is not None
                and last_event_id >= min_buffered - 1
            ):
                initial = [ev for ev in state.events if ev.seq > last_event_id]
            else:
                snap = build_project_snapshot(
                    project_id,
                    state,
                    max_concurrency=self._effective_limit(),
                    workspace_active_count=self._workspace_active_count,
                )
                initial = [Stage1JobEvent(seq=state.seq, event_type="snapshot", snapshot=snap)]

        def _unsubscribe() -> None:
            with self._cond:
                sub_state = self._projects.get(project_id)
                if sub_state is not None and (loop, queue) in sub_state.subscribers:
                    sub_state.subscribers.remove((loop, queue))

        return initial, queue, _unsubscribe

    def cancel_all(self) -> None:
        """Synchronously request cancellation of all queued and running Stage 1 jobs."""
        with self._cond:
            self._shutting_down = True
            for state in self._projects.values():
                for entry in state.jobs.values():
                    entry.cancel_event.set()
                    if entry.record.status == "QUEUED":
                        entry.record = entry.record.model_copy(
                            update={
                                "status": "CANCELLED",
                                "progress_phase": "cancelled",
                                "waiting_for_workspace_slot": False,
                                "finished_at": _utc_iso(),
                            }
                        )
                        publish_project_event(state, "job_updated", job=entry.record)
            self._wait_queue.clear()
            self._cond.notify_all()
        self._executor.shutdown(wait=False, cancel_futures=True)

    async def shutdown(self, *, timeout_s: float = 5.0) -> None:
        """Cancel pending Stage 1 work and drain running worker threads up to timeout_s."""
        with self._cond:
            self._shutting_down = True
            for state in self._projects.values():
                for entry in state.jobs.values():
                    entry.cancel_event.set()
            self._wait_queue.clear()
            futures = [f for f in self._active_futures if not f.done()]
            self._cond.notify_all()

        def _wait_futures() -> None:
            if futures:
                concurrent.futures.wait(futures, timeout=timeout_s)
            self._executor.shutdown(wait=False, cancel_futures=True)

        await asyncio.to_thread(_wait_futures)

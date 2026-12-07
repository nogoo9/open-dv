"""In-memory Stage 1 queue state, SSE snapshot builder, and subscriber fan-out helpers."""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections import deque
from dataclasses import dataclass, field

from opendv.models.wire_dtos_ingestion import (
    Stage1JobEvent,
    Stage1JobRecord,
    Stage1QueueSnapshotResp,
)

__all__ = [
    "JobEntry",
    "ProjectQueueState",
    "build_project_snapshot",
    "fan_out_event",
    "publish_project_event",
]

MAX_TERMINAL_JOBS_PER_PROJECT = 200
MAX_EVENT_RING_SIZE = 256


@dataclass(slots=True)
class JobEntry:
    """Internal mutable job record paired with cooperative cancel state and retry hook."""

    record: Stage1JobRecord
    work_fn: object
    cancel_event: threading.Event = field(default_factory=threading.Event)
    dedup_key: tuple[str, str, str, str] | None = None
    retry_factory: object | None = None


@dataclass(slots=True)
class ProjectQueueState:
    """Per-project job map, monotonic event sequence, replay buffer, and SSE subscribers."""

    jobs: dict[str, JobEntry] = field(default_factory=dict)
    seq: int = 0
    events: deque[Stage1JobEvent] = field(
        default_factory=lambda: deque(maxlen=MAX_EVENT_RING_SIZE)
    )
    subscribers: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[Stage1JobEvent]]] = field(
        default_factory=list
    )


def build_project_snapshot(
    project_id: str,
    state: ProjectQueueState,
    *,
    max_concurrency: int,
    workspace_active_count: int,
) -> Stage1QueueSnapshotResp:
    """Construct Stage1QueueSnapshotResp from in-memory ProjectQueueState."""
    records = [entry.record for entry in state.jobs.values()]
    return Stage1QueueSnapshotResp(
        project_id=project_id,
        max_concurrency=max_concurrency,
        workspace_active_count=workspace_active_count,
        queued_count=sum(1 for r in records if r.status == "QUEUED"),
        running_count=sum(1 for r in records if r.status == "RUNNING"),
        failed_count=sum(1 for r in records if r.status == "FAILED"),
        jobs=list(records),
        latest_seq=state.seq,
    )


def fan_out_event(state: ProjectQueueState, ev: Stage1JobEvent) -> None:
    """Deliver a Stage1JobEvent to all live subscriber queues via call_soon_threadsafe."""
    dead: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[Stage1JobEvent]]] = []
    for loop, queue in state.subscribers:
        if loop.is_closed():
            dead.append((loop, queue))
            continue

        def _put(q: asyncio.Queue[Stage1JobEvent] = queue, item: Stage1JobEvent = ev) -> None:
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait(item)

        try:
            loop.call_soon_threadsafe(_put)
        except RuntimeError:
            dead.append((loop, queue))
    for item in dead:
        if item in state.subscribers:
            state.subscribers.remove(item)


def publish_project_event(
    state: ProjectQueueState,
    event_type: str,
    *,
    job: Stage1JobRecord | None = None,
    removed_job_id: str | None = None,
) -> Stage1JobEvent:
    """Append event to replay ring buffer and broadcast to active SSE subscribers."""
    state.seq += 1
    ev = Stage1JobEvent(
        seq=state.seq,
        event_type=event_type,  # type: ignore[arg-type]
        snapshot=None,
        job=job,
        removed_job_id=removed_job_id,
    )
    state.events.append(ev)
    fan_out_event(state, ev)
    return ev

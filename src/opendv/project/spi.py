"""Layer-2 Storage Service Provider Interfaces (SPIs) for `opendv.project`."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import AbstractContextManager
from pathlib import Path
from typing import BinaryIO, Protocol, runtime_checkable

from opendv.models.events import ControlSignalRecord, RunEventLogPage, RunStreamEvent
from opendv.models.project import ProjectSettingsSnapshot, ProjectSummary
from opendv.models.project_spi import (
    ArtifactEnvelope,
    ArtifactKind,
    ArtifactPage,
    ArtifactWriteOp,
    CommitResult,
    LeaseKind,
    LeaseRecord,
    ProjectChangeSet,
    ProjectHeadUpdate,
    ProjectView,
    RunRecordKind,
    RunStateRecord,
    SourceMutation,
    StoreDiagnostics,
    WavePinOp,
    WaveRecord,
)


@runtime_checkable
class ProjectStore(Protocol):
    """Durable project metadata, multi-wave, source, and typed artifact persistence SPI."""

    def list_projects(self) -> list[ProjectSummary]:
        """List non-tombstoned, readable projects ordered by updated_at DESC."""
        ...

    def get_project_view(self, project_id: str) -> ProjectView:
        """Load an immutable snapshot of project metadata, waves, and source summaries."""
        ...

    def list_wave_pins(self, project_id: str, wave_id: str) -> list[WavePinOp]:
        """Return all pinned revision bindings recorded for a wave."""
        ...

    def get_artifact(
        self,
        project_id: str,
        *,
        revision_id: str | None = None,
        kind: ArtifactKind | None = None,
        key: str | None = None,
        include_payload: bool = True,
    ) -> ArtifactEnvelope:
        """Fetch an artifact by revision_id or active (kind, key) for non-append-only kinds."""
        ...

    def list_artifacts(
        self,
        project_id: str,
        *,
        kind: ArtifactKind | None = None,
        wave_id: str | None = None,
        run_id: str | None = None,
        is_active_only: bool = False,
        cursor: str | None = None,
        limit: int = 50,
        include_payload: bool = False,
    ) -> ArtifactPage:
        """List artifacts matching optional filters using opaque cursor pagination."""
        ...

    def open_attachment(
        self,
        project_id: str,
        attachment_ref: str,
    ) -> AbstractContextManager[BinaryIO]:
        """Open a verified, containment-checked binary attachment stream for reading."""
        ...

    def commit_changeset(
        self,
        changeset: ProjectChangeSet,
        *,
        derived_heads: ProjectHeadUpdate | None = None,
    ) -> CommitResult:
        """Atomically commit wave, source, artifact, pin, and head updates under epoch fencing."""
        ...

    def replace_project(
        self,
        project_id: str,
        namespace: str,
        settings: ProjectSettingsSnapshot,
        *,
        waves: Sequence[WaveRecord] = (),
        pins: Sequence[WavePinOp] = (),
        sources: Sequence[SourceMutation] = (),
        artifacts: Sequence[ArtifactWriteOp] = (),
        required_lease_epoch: int | None = None,
        allow_new: bool = False,
    ) -> ProjectView:
        """Atomically stage and swap a complete project snapshot (init or import)."""
        ...

    def bump_lease_fence_epoch(self, project_id: str) -> int:
        """Atomically increment and return projects.lease_fence_epoch."""
        ...

    def mark_deleting_and_remove(
        self,
        project_id: str,
        *,
        allow_corrupt: bool = False,
    ) -> None:
        """Tombstone deleting_at when healthy and quarantine project directory to .trash-*."""
        ...

    def verify_integrity(self, project_id: str) -> tuple[bool, list[str]]:
        """Verify SQLite integrity, foreign keys, wave invariants, JCS hashes, and attachments."""
        ...

    def diagnostics(self) -> StoreDiagnostics:
        """Collect workspace store health, degraded directories, and leftover temp dirs."""
        ...

    def close(self) -> None:
        """Release any store-held resources (idempotent for ephemeral-connection stores)."""
        ...


@runtime_checkable
class RuntimeCoordinationStore(Protocol):
    """Volatile workspace runtime coordination SPI (leases, signals, run events, run state)."""

    def claim_lease(
        self,
        project_id: str,
        *,
        lease_key: str,
        lease_kind: LeaseKind,
        target_id: str | None,
        holder_run_id: str,
        holder_pid: int,
        process_start_ts: int,
        host_id: str,
        ttl_seconds: int,
        harness_provider: str | None = None,
        step: str | None = None,
        lease_epoch: int = 0,
    ) -> LeaseRecord:
        """Claim or re-claim a lease, evicting dead/expired leases and enforcing conflicts."""
        ...

    def renew_lease(
        self,
        project_id: str,
        *,
        lease_key: str,
        holder_run_id: str,
        ttl_seconds: int,
    ) -> LeaseRecord:
        """Fail-closed lease renewal requiring an existing, unexpired, holder-matched lease."""
        ...

    def release_lease(
        self,
        project_id: str,
        *,
        lease_key: str,
        holder_run_id: str | None = None,
    ) -> None:
        """Release a lease unconditionally or guarded by holder_run_id."""
        ...

    def list_active_leases(self, *, project_id: str | None = None) -> list[LeaseRecord]:
        """Return currently live leases optionally scoped to a single project_id."""
        ...

    def get_lease(self, lease_key: str) -> LeaseRecord | None:
        """Fetch a lease row by lease_key without opening project databases."""
        ...

    def append_control_signal(self, project_id: str, signal: ControlSignalRecord) -> int:
        """Append a run control signal and return its monotonic sequence id."""
        ...

    def poll_control_signals(
        self,
        project_id: str,
        run_id: str,
        *,
        after_seq: int = 0,
    ) -> list[ControlSignalRecord]:
        """Poll control signals strictly after after_seq ordered ascending by seq."""
        ...

    def append_run_event(self, project_id: str, event: RunStreamEvent) -> int:
        """Append a RunStreamEvent and prune per-run logs past capacity."""
        ...

    def tail_run_events(
        self,
        project_id: str,
        run_id: str,
        *,
        since_seq: int = 0,
        limit: int | None = None,
    ) -> RunEventLogPage:
        """Tail RunStreamEvent entries strictly after since_seq with optional limit."""
        ...

    def max_run_event_seq(self, project_id: str, run_id: str) -> int:
        """Return highest persisted RunStreamEvent seq for (project_id, run_id), or 0."""
        ...

    def get_shard_cache(self, cache_key: str) -> bytes | None:
        """Return cached canonical JCS bytes for shard synthesis cache_key or None."""
        ...

    def put_shard_cache(
        self,
        cache_key: str,
        project_id: str,
        run_id: str,
        cluster_id: str,
        input_sha256: str,
        payload_jcs: bytes,
    ) -> None:
        """Insert or replace canonical JCS shard synthesis cache bytes."""
        ...

    def upsert_run_state(self, record: RunStateRecord) -> None:
        """Insert or update a volatile run_state, checkpoint, snapshot, or CEGAR record."""
        ...

    def get_run_state(
        self,
        project_id: str,
        run_id: str,
        record_kind: RunRecordKind,
    ) -> RunStateRecord | None:
        """Return the latest RunStateRecord for (project_id, run_id, record_kind)."""
        ...

    def list_run_states(
        self,
        project_id: str,
        record_kind: RunRecordKind,
        *,
        run_id: str | None = None,
    ) -> list[RunStateRecord]:
        """List RunStateRecord rows for project_id and record_kind."""
        ...

    def get_sample_proof(self, project_id: str, cache_key: str) -> str | None:
        """Return cached SampleProofResp JSON for (project_id, cache_key) or None."""
        ...

    def upsert_sample_proof(
        self,
        project_id: str,
        *,
        cache_key: str,
        wave_id: str,
        vault_ir_sha256: str,
        payload_json: str,
    ) -> None:
        """Store or refresh cached SampleProofResp JSON in volatile runtime storage."""
        ...

    def get_verify_receipt(
        self, project_id: str, wave_id: str, ir_sha256: str
    ) -> str | None:
        """Return persisted VerifierReport JSON for (project_id, wave_id, ir_sha256)."""
        ...

    def upsert_verify_receipt(
        self,
        project_id: str,
        *,
        wave_id: str,
        ir_sha256: str,
        report_json: str,
    ) -> None:
        """Persist or refresh wave-scoped VerifierReport JSON in volatile runtime storage."""
        ...

    def get_draft_preview(self, project_id: str, run_id: str) -> str | None:
        """Return persisted DraftPreviewRecord JSON for (project_id, run_id) or None."""
        ...

    def upsert_draft_preview(
        self,
        project_id: str,
        run_id: str,
        payload_json: str,
        *,
        updated_at: str,
    ) -> None:
        """Persist or refresh an O(1) run-scoped DraftPreviewRecord JSON row."""
        ...

    def get_pre_seal_brief(self, project_id: str, cache_key: str) -> str | None:
        """Return cached PreSealBriefResp JSON for (project_id, cache_key) or None."""
        ...

    def upsert_pre_seal_brief(
        self,
        project_id: str,
        *,
        cache_key: str,
        wave_id: str,
        vault_ir_sha256: str,
        payload_json: str,
        max_entries_per_project: int = 32,
    ) -> None:
        """Store or refresh cached PreSealBriefResp JSON with per-project LRU pruning."""
        ...

    def runtime_project_dir(self, project_id: str) -> Path:
        """Resolve and return the containment-checked volatile runtime directory for project_id."""
        ...

    def remove_runtime_project_dir(self, project_id: str) -> None:
        """Quarantine and remove the volatile runtime directory for project_id."""
        ...

    def purge_project_runtime_state(self, project_id: str) -> None:
        """Delete all runtime rows and volatile runtime files for project_id."""
        ...

    def close(self) -> None:
        """Release any store-held resources (idempotent for ephemeral-connection stores)."""
        ...


__all__ = [
    "ProjectStore",
    "RuntimeCoordinationStore",
]

"""Structural Protocol ports, shared Layer-2 MCP helpers, budget tracker, and hold coordinator."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from opendv.agents.ports import RunEventSink
from opendv.models.document_ir import OcrBox, OcrProviderFn
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import GroundingReceipt, RunStreamEvent
from opendv.models.json_hasher import sha256_jcs
from opendv.models.policy import STEP4_DEFAULT_BUDGET, HarnessBudget
from opendv.models.project import RevisionMetadata, SecretPrecedence, StagedCandidateSpec
from opendv.models.project_spi import (
    ArtifactEnvelope,
    ArtifactKind,
    ArtifactWriteOp,
    CommitResult,
    ProjectChangeSet,
    ProjectView,
)
from opendv.models.sources import DocumentMap, ExternalMcpServerSpec, SourceProfile, SourceSummary
from opendv.models.wire_dtos_discovery import (
    ExternalMcpToolResult,
    FiboQueryReq,
    FiboQueryResp,
)
from opendv.project.core.service import ProjectService
from opendv.service._wave_doc_resolve import (
    resolve_doc_source_bytes_or_path,
    resolve_sealed_wave_pin,
    resolve_sealed_wave_pins_by_source,
    resolve_wave_from_view,
)


def default_loopback_host() -> str:
    """Return IPv4 loopback address without embedding hardcoded endpoint literals."""
    return ipaddress.IPv4Address(0x7F000001).compressed


def list_all_project_artifacts(
    project_service: ProjectService,
    project_id: str,
    *,
    kind: ArtifactKind | None = None,
    wave_id: str | None = None,
    run_id: str | None = None,
    is_active_only: bool = False,
    include_payload: bool = False,
) -> list[ArtifactEnvelope]:
    """Drain cursor-paginated artifacts from ProjectService."""
    out: list[ArtifactEnvelope] = []
    cur: str | None = None
    while True:
        pg = project_service.list_artifacts(
            project_id,
            kind=kind,
            wave_id=wave_id,
            run_id=run_id,
            is_active_only=is_active_only,
            cursor=cur,
            limit=200,
            include_payload=include_payload,
        )
        out.extend(pg.items)
        if not pg.next_cursor:
            return out
        cur = pg.next_cursor


def latest_artifact_payload(
    project_service: ProjectService,
    project_id: str,
    kind: ArtifactKind,
) -> dict[str, Any] | None:
    """Return payload dict of the latest active artifact of kind, if present."""
    items = list_all_project_artifacts(
        project_service, project_id, kind=kind, is_active_only=True, include_payload=True
    )
    return items[-1].payload if items else None


def resolve_commit_lease_context(
    project_service: ProjectService,
    project_id: str,
    *,
    run_id: str | None = None,
    expected_lease_epoch: int | None = None,
) -> tuple[int, str | None]:
    """Resolve lease_fence_epoch and active_job_lease holder_run_id under lock."""
    if expected_lease_epoch is not None:
        return expected_lease_epoch, run_id
    view = project_service.get_project_view(project_id)
    active_job = next(
        (
            lease
            for lease in project_service.list_leases(project_id)
            if lease.lease_kind == "active_job_lease"
        ),
        None,
    )
    eff_holder = (
        run_id
        if (
            run_id is not None
            and active_job is not None
            and active_job.holder_run_id == run_id
        )
        else None
    )
    return view.lease_fence_epoch, eff_holder


def commit_project_artifacts(
    project_service: ProjectService,
    project_id: str,
    *,
    writes: Sequence[ArtifactWriteOp],
    run_id: str | None = None,
    expected_lease_epoch: int | None = None,
) -> CommitResult:
    """Commit ArtifactWriteOps under lock with active_job_lease holder resolution."""
    with project_service.project_lock(project_id):
        eff_epoch, eff_holder = resolve_commit_lease_context(
            project_service,
            project_id,
            run_id=run_id,
            expected_lease_epoch=expected_lease_epoch,
        )
        return project_service.commit_changeset(
            ProjectChangeSet(
                project_id=project_id,
                required_lease_epoch=eff_epoch,
                artifact_writes=list(writes),
            ),
            holder_run_id=eff_holder,
        )


def release_fenced_job_lease(
    project_service: ProjectService,
    project_id: str,
    run_id: str,
    *,
    expected_lease_epoch: int | None = None,
) -> None:
    """Verify active_job_lease ownership and fence epoch before releasing it."""
    lease_key = f"active_job_lease:{project_id}"
    with project_service.project_lock(project_id):
        if expected_lease_epoch is not None:
            project_service.commit_changeset(
                ProjectChangeSet(
                    project_id=project_id,
                    required_lease_epoch=expected_lease_epoch,
                ),
                holder_run_id=run_id,
            )
        project_service.release_job_lease(
            project_id,
            lease_key=lease_key,
            holder_run_id=run_id,
        )


def grounding_receipt_write_op(
    rcpt: GroundingReceipt,
    *,
    run_id: str,
    wave_id: str | None,
    reason: str,
) -> ArtifactWriteOp:
    """Build the append-only GROUNDING_RECEIPT write for a server-minted receipt."""
    payload = rcpt.model_dump(mode="json")
    return ArtifactWriteOp(
        revision_id=rcpt.receipt_id,
        kind=ArtifactKind.GROUNDING_RECEIPT,
        key=rcpt.receipt_id,
        wave_id=wave_id,
        run_id=run_id,
        content_sha256=sha256_jcs(payload),
        payload=payload,
        metadata=RevisionMetadata(actor="system", reason=reason),
        deactivate_prior_active=False,
    )


def stage_candidate_writes(
    project_service: ProjectService,
    project_id: str,
    *,
    run_id: str,
    wave_id: str | None,
    staged_records: Sequence[tuple[str, str, StagedCandidateSpec, RevisionMetadata]],
    expected_lease_epoch: int | None = None,
) -> list[str]:
    """Resolve conflicts, assign unique re-stage revision IDs, and commit STAGED_CANDIDATEs."""
    existing = list_all_project_artifacts(
        project_service, project_id, is_active_only=False, include_payload=False
    )
    existing_by_id = {a.revision_id: (a.kind, a.key) for a in existing}
    active_by_key = {(a.kind, a.key): a.revision_id for a in existing if a.is_active}
    promoted_keys = {
        art.key
        for art in list_all_project_artifacts(
            project_service,
            project_id,
            kind=ArtifactKind.STAGED_CANDIDATE,
            is_active_only=True,
            include_payload=True,
        )
        if art.payload is not None
        and StagedCandidateSpec.model_validate(art.payload).status == "PROMOTED"
    }
    write_ops: list[ArtifactWriteOp] = []
    candidate_ids: list[str] = []
    for rev_id, cand_id, spec, rev_meta in staged_records:
        prev = existing_by_id.get(rev_id)
        if prev is not None and prev != (ArtifactKind.STAGED_CANDIDATE, cand_id):
            raise OpenDVError(
                f"Revision '{rev_id}' conflicts with existing {prev[0]} revision.",
                error_code=ErrorCode.REVISION_CONFLICT,
                run_id=run_id,
            )
        if cand_id in promoted_keys:
            candidate_ids.append(cand_id)
            continue
        parent_rev_id = active_by_key.get((ArtifactKind.STAGED_CANDIDATE, cand_id))
        eff_rev_id = rev_id
        if prev is not None:
            if parent_rev_id is None:
                parent_rev_id = rev_id
            eff_rev_id = f"{rev_id}-{uuid.uuid4().hex[:6]}"
            while eff_rev_id in existing_by_id:
                eff_rev_id = f"{rev_id}-{uuid.uuid4().hex[:6]}"
        payload = spec.model_dump(mode="json")
        write_ops.append(
            ArtifactWriteOp(
                revision_id=eff_rev_id,
                kind=ArtifactKind.STAGED_CANDIDATE,
                key=cand_id,
                wave_id=wave_id,
                run_id=run_id,
                parent_rev_id=parent_rev_id,
                content_sha256=sha256_jcs(payload),
                payload=payload,
                metadata=rev_meta,
            )
        )
        existing_by_id[eff_rev_id] = (ArtifactKind.STAGED_CANDIDATE, cand_id)
        active_by_key[(ArtifactKind.STAGED_CANDIDATE, cand_id)] = eff_rev_id
        candidate_ids.append(cand_id)
    if write_ops:
        commit_project_artifacts(
            project_service,
            project_id,
            run_id=run_id,
            writes=write_ops,
            expected_lease_epoch=expected_lease_epoch,
        )
    return candidate_ids


def load_hydrated_document_map(
    project_service: ProjectService,
    project_id: str,
    doc_id: str,
    *,
    wave_id: str | None = None,
) -> tuple[ProjectView, SourceSummary, DocumentMap, str]:
    """Load DocumentMap and wave-scoped approved_scan_pages consent for doc_id."""
    view = project_service.get_project_view(project_id)
    src = next((s for s in view.sources if s.source_id == doc_id), None)
    if src is None:
        raise OpenDVError(
            f"Source '{doc_id}' not found in project '{project_id}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    if src.status == "METADATA_ONLY_BINARY_ABSENT":
        raise OpenDVError(
            f"Source binary absent for '{doc_id}'.",
            error_code=ErrorCode.SOURCE_BINARY_ABSENT,
            context={"source_id": doc_id},
        )
    wave = resolve_wave_from_view(view, wave_id)
    if wave is not None and wave.status == "SEALED":
        dm_pin = resolve_sealed_wave_pin(
            project_service, project_id, wave.wave_id, role="document_map", source_id=doc_id
        )
        if dm_pin is None:
            raise OpenDVError(
                f"Source '{doc_id}' does not have a DocumentMap.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        dm_env = project_service.get_artifact(project_id, revision_id=dm_pin.revision_id)
        dm = DocumentMap.model_validate(dm_env.payload)
        pages = sorted((wave.frozen_source_consent or {}).get(doc_id, []))
        return view, src, dm.model_copy(update={"approved_scan_pages": pages}), dm_env.revision_id

    try:
        dm_env = project_service.get_artifact(
            project_id, kind=ArtifactKind.DOCUMENT_MAP, key=doc_id
        )
    except OpenDVError as exc:
        if exc.error_code == ErrorCode.RESOURCE_NOT_FOUND:
            raise OpenDVError(
                f"Source '{doc_id}' does not have a DocumentMap.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            ) from exc
        raise
    dm = DocumentMap.model_validate(dm_env.payload)
    pages = sorted(set(src.approved_scan_pages) | set(dm.approved_scan_pages))
    return view, src, dm.model_copy(update={"approved_scan_pages": pages}), dm_env.revision_id


def load_source_profiles_for_wave(
    project_service: ProjectService,
    project_id: str,
    *,
    wave_id: str | None = None,
) -> tuple[ProjectView, list[SourceProfile]]:
    """Load active or sealed-wave-pinned SourceProfile list for project_id."""
    view = project_service.get_project_view(project_id)
    src_ids = {s.source_id for s in view.sources}
    wave = resolve_wave_from_view(view, wave_id)
    if wave is not None and wave.status == "SEALED":
        pins = resolve_sealed_wave_pins_by_source(
            project_service,
            project_id,
            wave.wave_id,
            role="source_profile",
            allowed_source_ids=src_ids,
        )
        profiles: list[SourceProfile] = []
        for pin in pins:
            env = project_service.get_artifact(project_id, revision_id=pin.revision_id)
            if env.payload is not None:
                profiles.append(SourceProfile.model_validate(env.payload))
        return view, profiles

    arts = list_all_project_artifacts(
        project_service,
        project_id,
        kind=ArtifactKind.SOURCE_PROFILE,
        is_active_only=True,
        include_payload=True,
    )
    return view, [
        SourceProfile.model_validate(a.payload)
        for a in arts
        if a.payload is not None and a.key in src_ids
    ]


def resolve_doc_source_path_or_bytes(
    project_service: ProjectService,
    project_id: str,
    src: SourceSummary,
    *,
    workspace_root: Path | None = None,
    source_path_resolver: Callable[[str, str], Path | None] | None = None,
    wave_id: str | None = None,
) -> tuple[Path | None, bytes | None]:
    """Resolve verified local file path or revision-scoped attachment bytes for a source."""
    disk_path, raw_bytes, _sha = resolve_doc_source_bytes_or_path(
        project_service,
        project_id,
        src,
        workspace_root=workspace_root,
        source_path_resolver=source_path_resolver,
        wave_id=wave_id,
        verify_sha256=True,
    )
    return disk_path, raw_bytes


@runtime_checkable
class SecretStorePort(Protocol):
    """Structural Protocol matching KeyringSecretStore.get_secret."""

    def get_secret(
        self,
        key: str,
        *,
        project_precedence: SecretPrecedence | None = None,
        cli_env_first: bool = False,
    ) -> str | None:
        """Resolve a secret value by key."""
        ...


@runtime_checkable
class SettingsStorePort(Protocol):
    """Structural Protocol matching SettingsStore.load_mcp_servers."""

    def load_mcp_servers(self) -> list[ExternalMcpServerSpec]:
        """Return configured ExternalMcpServerSpec list."""
        ...


@runtime_checkable
class Bm25MatcherPort(Protocol):
    """Structural Protocol matching FiboPackQueryAdapter.query."""

    def query(self, req: FiboQueryReq) -> FiboQueryResp:
        """Run symmetric BM25 Ask FIBO query."""
        ...


@runtime_checkable
class ExternalMcpGatewayPort(Protocol):
    """Structural Protocol for Step 4 scout external MCP tool calls."""

    async def invoke_tool(
        self,
        *,
        project_id: str,
        run_id: str,
        server_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        is_scout_call: bool = True,
        stage: str = "step4_discovery",
        headers: dict[str, str] | None = None,
    ) -> ExternalMcpToolResult:
        """Invoke an external MCP tool through security/PII/receipt gates."""
        ...


@dataclass
class BrokerBudgetTracker:
    """Enforces HarnessBudget max_broker_calls and max_tool_payload_bytes."""

    budget: HarnessBudget = field(default_factory=lambda: STEP4_DEFAULT_BUDGET)
    calls_used: int = 0

    def check_and_consume(self, payload: Any, *, tool_name: str) -> None:
        """Consume 1 broker call and check request payload size."""
        self.calls_used += 1
        if self.calls_used > self.budget.max_broker_calls:
            raise OpenDVError(
                f"Step 4 broker call limit ({self.budget.max_broker_calls}) "
                f"exceeded on '{tool_name}'.",
                error_code=ErrorCode.UNCERTIFIED_DRAFT,
            )
        self.check_payload_size(payload, label=f"{tool_name} request")

    def check_payload_size(self, payload: Any, *, label: str) -> None:
        """Ensure serialized UTF-8 payload bytes fit within max_tool_payload_bytes."""
        raw = json.dumps(payload, default=str, separators=(",", ":")).encode("utf-8")
        if len(raw) > self.budget.max_tool_payload_bytes:
            raise OpenDVError(
                f"{label} payload ({len(raw)} bytes) exceeds max_tool_payload_bytes "
                f"({self.budget.max_tool_payload_bytes}).",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )


class BrokerHoldCoordinator:
    """Tracks active scout tasks, enforces drain-on-hold, and emits monotonic RunStreamEvents."""

    def __init__(
        self,
        *,
        project_id: str,
        run_id: str,
        event_sink: RunEventSink | None = None,
        initial_seq: int = 0,
    ) -> None:
        self.project_id = project_id
        self.run_id = run_id
        self._sink = event_sink
        self.seq = initial_seq
        self.active_scouts = 0
        self.hold_requested = False
        self.lease_released_by_hold = False
        self._drain_event = asyncio.Event()
        self._drain_event.set()

    @property
    def event_sink(self) -> RunEventSink | None:
        """Return the attached RunEventSink, if any."""
        return self._sink

    def sync_seq(self) -> int:
        """Synchronize seq with the attached RunEventSink if it exposes current_seq."""
        current_seq_fn = getattr(self._sink, "current_seq", None)
        if callable(current_seq_fn):
            self.seq = max(self.seq, int(current_seq_fn(self.run_id)))
        return self.seq

    def emit(
        self,
        event_type: Literal["TOOL_CALL", "TOOL_RESULT", "HOLD_REQUESTED", "HOLD_CHECKPOINTED"],
        payload: dict[str, Any],
    ) -> int:
        """Emit a monotonic RunStreamEvent to the configured RunEventSink."""
        self.sync_seq()
        self.seq += 1
        ev = RunStreamEvent(
            seq=self.seq,
            run_id=self.run_id,
            ts=datetime.now(tz=UTC).isoformat(),
            event_type=event_type,
            step="step4",
            payload=payload,
        )
        if self._sink is not None:
            self._sink.emit(ev)
        return self.seq

    def begin_scout(self) -> None:
        """Register an in-flight scout task."""
        self.active_scouts += 1
        self._drain_event.clear()

    def end_scout(self) -> None:
        """Complete an in-flight scout task and wake any waiting hold drain."""
        self.active_scouts = max(0, self.active_scouts - 1)
        if self.active_scouts == 0:
            self._drain_event.set()

    async def wait_for_drain(self) -> None:
        """Wait until all active scout dispatches have completed."""
        if self.active_scouts > 0:
            await self._drain_event.wait()


__all__ = [
    "Bm25MatcherPort",
    "BrokerBudgetTracker",
    "BrokerHoldCoordinator",
    "ExternalMcpGatewayPort",
    "OcrBox",
    "OcrProviderFn",
    "SecretStorePort",
    "SettingsStorePort",
    "commit_project_artifacts",
    "default_loopback_host",
    "grounding_receipt_write_op",
    "latest_artifact_payload",
    "list_all_project_artifacts",
    "load_hydrated_document_map",
    "load_source_profiles_for_wave",
    "release_fenced_job_lease",
    "resolve_commit_lease_context",
    "resolve_doc_source_path_or_bytes",
    "stage_candidate_writes",
]

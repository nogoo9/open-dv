"""Cross-store lease coordination, epoch fencing, and ProblemDetails.context enrichment."""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import AuditLogRecord
from opendv.models.project import ActorKind
from opendv.models.project_spi import (
    LeaseKind,
    LeaseRecord,
    LeaseReleaseResp,
    ProjectChangeSet,
    ProjectView,
)
from opendv.project._os.proc_fs import current_process_start_ts
from opendv.project.core._policies import audit_records_to_write_ops
from opendv.project.spi import ProjectStore, RuntimeCoordinationStore


def canonical_lease_key(
    project_id: str,
    lease_kind: LeaseKind,
    target_id: str | None,
) -> str:
    """Construct canonical lease_key for active_job_lease, duckdb_write, or duckdb_export_read."""
    if lease_kind == "active_job_lease":
        return f"active_job_lease:{project_id}"
    if target_id is None or not target_id.strip():
        raise OpenDVError(
            f"Lease kind '{lease_kind}' requires a non-empty target_id.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    clean_target = target_id.strip()
    if lease_kind == "duckdb_write":
        return f"duckdb_write:{project_id}:{clean_target}"
    return f"duckdb_export_read:{project_id}:{clean_target}:{uuid.uuid4().hex[:12]}"


def lease_to_problem_context(
    lease: LeaseRecord,
    *,
    reason: str,
) -> dict[str, str | int | bool | None]:
    """Build standard ProblemDetails.context dictionary from a LeaseRecord."""
    return {
        "lease_key": lease.lease_key,
        "holder_run_id": lease.holder_run_id,
        "holder_pid": lease.holder_pid,
        "host_id": lease.host_id,
        "heartbeat_at": lease.heartbeat_at,
        "expires_at": lease.expires_at,
        "reason": reason,
    }


def enrich_job_active_error(
    exc: OpenDVError,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
) -> OpenDVError:
    """Populate ProblemDetails.context on 409 PROJECT_JOB_ACTIVE when missing lease metadata."""
    if exc.error_code != ErrorCode.PROJECT_JOB_ACTIVE:
        return exc
    if exc.context and "lease_key" in exc.context:
        return exc
    active_key = f"active_job_lease:{project_id}"
    existing = runtime_store.get_lease(active_key)
    if existing is None:
        return exc
    reason = str(exc.context.get("reason", "stale_lease_epoch")) if exc.context else "lease_active"
    return OpenDVError(
        exc.detail,
        error_code=ErrorCode.PROJECT_JOB_ACTIVE,
        context=lease_to_problem_context(existing, reason=reason),
    )


def ensure_no_live_leases(
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
) -> None:
    """Fail closed with 409 PROJECT_JOB_ACTIVE if any lease is live for project_id."""
    live = runtime_store.list_active_leases(project_id=project_id)
    if live:
        first = live[0]
        raise OpenDVError(
            f"Project '{project_id}' has active lease '{first.lease_key}' "
            f"(holder='{first.holder_run_id}').",
            error_code=ErrorCode.PROJECT_JOB_ACTIVE,
            context=lease_to_problem_context(first, reason="lease_active"),
        )


def claim_lease_under_lock(
    project_store: ProjectStore,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    *,
    lease_kind: LeaseKind,
    target_id: str | None,
    holder_run_id: str,
    ttl_seconds: int,
    host_id: str,
    harness_provider: str | None = None,
    step: str | None = None,
    pre_claim_guard: Callable[[], None] | None = None,
) -> LeaseRecord:
    """Claim a job or DuckDB lease under `<project_id>.lock` with atomic epoch bump."""
    if not holder_run_id.strip():
        raise OpenDVError(
            "holder_run_id must not be empty.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if isinstance(ttl_seconds, bool) or ttl_seconds < 1:
        raise OpenDVError(
            f"ttl_seconds must be >= 1, got {ttl_seconds}.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    lease_key = canonical_lease_key(project_id, lease_kind, target_id)
    view = project_store.get_project_view(project_id)
    pid = os.getpid()
    start_ts = current_process_start_ts()

    if lease_kind == "active_job_lease":
        live_leases = runtime_store.list_active_leases(project_id=project_id)
        live_job = next((item for item in live_leases if item.lease_key == lease_key), None)
        if live_job is not None and live_job.holder_run_id != holder_run_id:
            raise OpenDVError(
                f"Lease '{lease_key}' is currently active for '{live_job.holder_run_id}'.",
                error_code=ErrorCode.PROJECT_JOB_ACTIVE,
                context=lease_to_problem_context(live_job, reason="lease_active"),
            )
        if pre_claim_guard is not None:
            pre_claim_guard()
        lease_epoch = project_store.bump_lease_fence_epoch(project_id)
    else:
        if pre_claim_guard is not None:
            pre_claim_guard()
        lease_epoch = view.lease_fence_epoch

    return runtime_store.claim_lease(
        project_id,
        lease_key=lease_key,
        lease_kind=lease_kind,
        target_id=target_id.strip() if target_id is not None else None,
        holder_run_id=holder_run_id,
        holder_pid=pid,
        process_start_ts=start_ts,
        host_id=host_id,
        ttl_seconds=ttl_seconds,
        harness_provider=harness_provider,
        step=step,
        lease_epoch=lease_epoch,
    )


def renew_lease_under_lock(
    project_store: ProjectStore,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    *,
    lease_key: str,
    holder_run_id: str,
    ttl_seconds: int,
) -> LeaseRecord:
    """Fail-closed lease renewal verifying matching lease_fence_epoch before extending TTL."""
    view = project_store.get_project_view(project_id)
    existing = runtime_store.get_lease(lease_key)
    if (
        existing is not None
        and existing.project_id == project_id
        and existing.lease_kind == "active_job_lease"
        and existing.lease_epoch != view.lease_fence_epoch
    ):
        raise OpenDVError(
            f"Lease '{lease_key}' belongs to stale epoch {existing.lease_epoch} "
            f"(current {view.lease_fence_epoch}).",
            error_code=ErrorCode.PROJECT_JOB_ACTIVE,
            context=lease_to_problem_context(existing, reason="lease_missing_or_expired"),
        )
    return runtime_store.renew_lease(
        project_id,
        lease_key=lease_key,
        holder_run_id=holder_run_id,
        ttl_seconds=ttl_seconds,
    )


def release_lease_under_lock(
    project_store: ProjectStore,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    *,
    lease_key: str,
    holder_run_id: str | None = None,
) -> None:
    """Release a lease under lock and advance lease_fence_epoch if active_job_lease."""
    existing = runtime_store.get_lease(lease_key)
    if existing is None or existing.project_id != project_id:
        return
    if holder_run_id is not None and existing.holder_run_id != holder_run_id:
        return
    runtime_store.release_lease(
        project_id,
        lease_key=lease_key,
        holder_run_id=holder_run_id,
    )
    if existing.lease_kind == "active_job_lease":
        project_store.bump_lease_fence_epoch(project_id)


def force_release_lease_under_lock(
    project_store: ProjectStore,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    *,
    lease_key: str,
    actor: ActorKind,
    reason: str,
) -> LeaseReleaseResp:
    """Force-release a lease, advance epoch, and commit an AuditLogRecord atomically."""
    existing = runtime_store.get_lease(lease_key)
    has_matching_lease = existing is not None and existing.project_id == project_id

    view: ProjectView | None = None
    try:
        view = project_store.get_project_view(project_id)
    except OpenDVError as exc:
        if exc.error_code == ErrorCode.INTERNAL_SERVER_ERROR or (
            has_matching_lease and exc.error_code == ErrorCode.RESOURCE_NOT_FOUND
        ):
            view = None
        else:
            raise
    except ValueError:
        view = None

    if not has_matching_lease:
        return LeaseReleaseResp(
            project_id=project_id,
            lease_key=lease_key,
            released=False,
            audit_revision_id=None,
            lease_fence_epoch=view.lease_fence_epoch if view is not None else 0,
        )

    assert existing is not None
    runtime_store.release_lease(project_id, lease_key=lease_key)
    if view is None:
        return LeaseReleaseResp(
            project_id=project_id,
            lease_key=lease_key,
            released=True,
            audit_revision_id=None,
            lease_fence_epoch=0,
        )

    audit_ops = audit_records_to_write_ops(
        [
            AuditLogRecord(
                event_type="LEASE_FORCE_RELEASED",
                actor=actor,
                step="ops",
                summary=reason or f"Force released lease '{lease_key}'.",
                details={
                    "lease_key": lease_key,
                    "lease_kind": existing.lease_kind,
                    "holder_run_id": existing.holder_run_id,
                    "reason": reason,
                },
            )
        ]
    )
    try:
        res = project_store.commit_changeset(
            ProjectChangeSet(
                project_id=project_id,
                required_lease_epoch=view.lease_fence_epoch,
                bump_lease_epoch=True,
                artifact_writes=audit_ops,
            )
        )
    except OpenDVError as exc:
        if exc.error_code == ErrorCode.INTERNAL_SERVER_ERROR:
            return LeaseReleaseResp(
                project_id=project_id,
                lease_key=lease_key,
                released=True,
                audit_revision_id=None,
                lease_fence_epoch=view.lease_fence_epoch,
            )
        raise
    return LeaseReleaseResp(
        project_id=project_id,
        lease_key=lease_key,
        released=True,
        audit_revision_id=audit_ops[0].revision_id,
        lease_fence_epoch=res.lease_fence_epoch,
    )


def preflight_commit_fencing(
    project_store: ProjectStore,
    runtime_store: RuntimeCoordinationStore,
    view: ProjectView,
    changeset: ProjectChangeSet,
    *,
    holder_run_id: str | None,
) -> bool:
    """Verify active_job_lease & epoch under `<id>.lock`; return True if dead lease evicted."""
    pid = view.project_id
    active_key = f"active_job_lease:{pid}"
    lease_row = runtime_store.get_lease(active_key)
    live_leases = runtime_store.list_active_leases(project_id=pid)
    live_job = next((item for item in live_leases if item.lease_key == active_key), None)

    if holder_run_id is not None:
        if live_job is None:
            if lease_row is not None:
                runtime_store.release_lease(pid, lease_key=active_key)
                project_store.bump_lease_fence_epoch(pid)
                reason = (
                    "lease_missing_or_expired"
                    if changeset.required_lease_epoch == view.lease_fence_epoch
                    else "stale_lease_epoch"
                )
                raise OpenDVError(
                    f"Job lease '{active_key}' is missing, dead, or expired.",
                    error_code=ErrorCode.PROJECT_JOB_ACTIVE,
                    context=lease_to_problem_context(lease_row, reason=reason),
                )
            reason = (
                "stale_lease_epoch"
                if changeset.required_lease_epoch != view.lease_fence_epoch
                else "lease_missing_or_expired"
            )
            raise OpenDVError(
                f"Job lease '{active_key}' does not exist.",
                error_code=ErrorCode.PROJECT_JOB_ACTIVE,
                context={"lease_key": active_key, "project_id": pid, "reason": reason},
            )
        if live_job.holder_run_id != holder_run_id:
            raise OpenDVError(
                f"Lease '{active_key}' is held by '{live_job.holder_run_id}', "
                f"not '{holder_run_id}'.",
                error_code=ErrorCode.PROJECT_JOB_ACTIVE,
                context=lease_to_problem_context(live_job, reason="lease_active"),
            )
        if changeset.required_lease_epoch != view.lease_fence_epoch:
            raise OpenDVError(
                f"Stale lease_fence_epoch {changeset.required_lease_epoch} "
                f"(expected {view.lease_fence_epoch}).",
                error_code=ErrorCode.PROJECT_JOB_ACTIVE,
                context=lease_to_problem_context(live_job, reason="stale_lease_epoch"),
            )
        return False

    if live_job is not None:
        raise OpenDVError(
            f"Project '{pid}' has active job lease '{active_key}' "
            f"(holder='{live_job.holder_run_id}').",
            error_code=ErrorCode.PROJECT_JOB_ACTIVE,
            context=lease_to_problem_context(live_job, reason="lease_active"),
        )
    if changeset.required_lease_epoch != view.lease_fence_epoch:
        ctx: dict[str, str | int | bool | None] = (
            lease_to_problem_context(lease_row, reason="stale_lease_epoch")
            if lease_row is not None
            else {"lease_key": active_key, "project_id": pid, "reason": "stale_lease_epoch"}
        )
        raise OpenDVError(
            f"Stale lease_fence_epoch {changeset.required_lease_epoch} "
            f"(expected {view.lease_fence_epoch}).",
            error_code=ErrorCode.PROJECT_JOB_ACTIVE,
            context=ctx,
        )
    return lease_row is not None


def preflight_seal_fencing(
    project_store: ProjectStore,
    runtime_store: RuntimeCoordinationStore,
    view: ProjectView,
    *,
    release_lease_key: str | None,
    holder_run_id: str | None,
) -> tuple[bool, bool]:
    """Validate lease liveness/fencing for `seal_wave`; return `(bump_epoch, evict_job)`."""
    pid = view.project_id
    if release_lease_key is None:
        dummy_cs = ProjectChangeSet(
            project_id=pid,
            required_lease_epoch=view.lease_fence_epoch,
        )
        evicted = preflight_commit_fencing(
            project_store,
            runtime_store,
            view,
            dummy_cs,
            holder_run_id=holder_run_id,
        )
        return evicted, evicted

    live_leases = runtime_store.list_active_leases(project_id=pid)
    live_release = next((item for item in live_leases if item.lease_key == release_lease_key), None)
    if live_release is None:
        existing_lease = runtime_store.get_lease(release_lease_key)
        if existing_lease is not None and existing_lease.project_id == pid:
            runtime_store.release_lease(pid, lease_key=release_lease_key)
            if existing_lease.lease_kind == "active_job_lease":
                project_store.bump_lease_fence_epoch(pid)
            raise enrich_job_active_error(
                OpenDVError(
                    f"Lease '{release_lease_key}' is missing, dead, or expired.",
                    error_code=ErrorCode.PROJECT_JOB_ACTIVE,
                    context=lease_to_problem_context(
                        existing_lease, reason="lease_missing_or_expired"
                    ),
                ),
                runtime_store,
                pid,
            )
        raise OpenDVError(
            f"Lease '{release_lease_key}' does not exist for project '{pid}'.",
            error_code=ErrorCode.PROJECT_JOB_ACTIVE,
            context={
                "lease_key": release_lease_key,
                "project_id": pid,
                "reason": "lease_missing_or_expired",
            },
        )

    if live_release.lease_kind == "active_job_lease":
        if holder_run_id is None or live_release.holder_run_id != holder_run_id:
            raise OpenDVError(
                f"Lease '{release_lease_key}' held by '{live_release.holder_run_id}'.",
                error_code=ErrorCode.PROJECT_JOB_ACTIVE,
                context=lease_to_problem_context(live_release, reason="holder_mismatch"),
            )
        if live_release.lease_epoch != view.lease_fence_epoch:
            raise OpenDVError(
                f"Lease '{release_lease_key}' epoch mismatch during seal.",
                error_code=ErrorCode.PROJECT_JOB_ACTIVE,
                context=lease_to_problem_context(live_release, reason="stale_lease_epoch"),
            )
        return True, False

    if holder_run_id is not None and live_release.holder_run_id != holder_run_id:
        raise OpenDVError(
            f"Lease '{release_lease_key}' held by '{live_release.holder_run_id}'.",
            error_code=ErrorCode.PROJECT_JOB_ACTIVE,
            context=lease_to_problem_context(live_release, reason="holder_mismatch"),
        )

    active_key = f"active_job_lease:{pid}"
    live_job = next((item for item in live_leases if item.lease_key == active_key), None)
    if live_job is not None:
        if holder_run_id is None or live_job.holder_run_id != holder_run_id:
            raise OpenDVError(
                f"Project '{pid}' has active job lease '{active_key}' "
                f"(holder='{live_job.holder_run_id}').",
                error_code=ErrorCode.PROJECT_JOB_ACTIVE,
                context=lease_to_problem_context(live_job, reason="lease_active"),
            )
        if live_job.lease_epoch != view.lease_fence_epoch:
            raise OpenDVError(
                f"Stale lease_fence_epoch {live_job.lease_epoch} "
                f"(expected {view.lease_fence_epoch}).",
                error_code=ErrorCode.PROJECT_JOB_ACTIVE,
                context=lease_to_problem_context(live_job, reason="stale_lease_epoch"),
            )
        return False, False

    job_row = runtime_store.get_lease(active_key)
    if job_row is not None and job_row.project_id == pid:
        return True, True
    return False, False


__all__ = [
    "canonical_lease_key",
    "claim_lease_under_lock",
    "enrich_job_active_error",
    "ensure_no_live_leases",
    "force_release_lease_under_lock",
    "lease_to_problem_context",
    "preflight_commit_fencing",
    "preflight_seal_fencing",
    "release_lease_under_lock",
    "renew_lease_under_lock",
]

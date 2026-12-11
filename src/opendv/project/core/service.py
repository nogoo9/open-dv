"""Layer-2 backend-agnostic `ProjectService` coordinating waves, policies, and leases."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import BinaryIO

from opendv.models._security_guards import _is_reparse_or_symlink, build_stop_roots
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import AuditLogRecord
from opendv.models.project import (
    ActorKind,
    ProjectSettingsSnapshot,
    ProjectSummary,
    validate_domain_namespace,
    validate_project_id,
)
from opendv.models.project_spi import (
    ArtifactEnvelope,
    ArtifactKind,
    ArtifactPage,
    ArtifactWriteOp,
    CommitResult,
    InputProvenance,
    LeaseKind,
    LeaseRecord,
    LeaseReleaseResp,
    ProjectChangeSet,
    ProjectVerifyReport,
    ProjectView,
    SourceMutation,
    StoreDiagnostics,
    WaveDetailResp,
    WaveMutation,
    WavePinOp,
    WaveRecord,
    WaveSealResp,
)
from opendv.project._os.locks import locked_file_access
from opendv.project._os.proc_fs import local_host_id
from opendv.project.core._leases import (
    claim_lease_under_lock,
    enrich_job_active_error,
    ensure_no_live_leases,
    force_release_lease_under_lock,
    preflight_commit_fencing,
    release_lease_under_lock,
    renew_lease_under_lock,
)
from opendv.project.core._policies import (
    audit_records_to_write_ops,
    build_derived_heads_and_mutations,
    validate_and_normalize_artifact_op,
    validate_expected_revision_keys,
    validate_sealed_wave_and_source_guards,
)
from opendv.project.core._seal import (
    list_all_artifacts,
    seal_wave_under_lock,
    verify_project_under_lock,
)
from opendv.project.core._sweep import DEFAULT_SWEEP_AGE_SECONDS, sweep_stale_workspace_dirs
from opendv.project.core.waves import (
    open_next_wave_if_needed as compute_next_wave_open,
)
from opendv.project.core.waves import utc_now_iso
from opendv.project.spi import ProjectStore, RuntimeCoordinationStore


class ProjectService:
    """Layer-2 project lifecycle, multi-wave governance, and lease coordination facade."""

    def __init__(
        self,
        project_store: ProjectStore,
        runtime_store: RuntimeCoordinationStore,
        *,
        opendv_home: Path | str | None = None,
        user_state_dir: Path | str | None = None,
        host_id: str | None = None,
        sweep_on_init: bool = True,
    ) -> None:
        self._project_store = project_store
        self._runtime_store = runtime_store
        self._user_state_dir = Path(user_state_dir) if user_state_dir is not None else None

        resolved_home = self._resolve_opendv_home(project_store, runtime_store, opendv_home)
        self._opendv_home = resolved_home
        self._projects_root = Path(
            getattr(project_store, "projects_root", None)
            or getattr(project_store, "root_path", None)
            or (resolved_home / "projects")
        )
        self._locks_dir = Path(
            getattr(project_store, "locks_dir", None) or (resolved_home / ".locks")
        )
        self._runtime_projects_dir = Path(
            getattr(runtime_store, "projects_runtime_dir", None)
            or (resolved_home / ".runtime" / "projects")
        )
        raw_stops = getattr(project_store, "stop_roots", None)
        self._stop_roots: tuple[Path, ...] = (
            tuple(raw_stops) if raw_stops is not None else build_stop_roots([resolved_home])
        )
        self._host_id: str = (
            host_id
            or getattr(runtime_store, "host_id", None)
            or local_host_id(state_dir=self._user_state_dir)
        )
        if sweep_on_init:
            self.sweep_stale_dirs()

    @staticmethod
    def _resolve_opendv_home(
        project_store: ProjectStore,
        runtime_store: RuntimeCoordinationStore,
        explicit_home: Path | str | None,
    ) -> Path:
        if explicit_home is not None:
            return Path(explicit_home)
        for candidate in (
            getattr(project_store, "opendv_home", None),
            getattr(runtime_store, "opendv_home", None),
        ):
            if candidate is not None:
                return Path(candidate)
        proj_root = getattr(project_store, "projects_root", None) or getattr(
            project_store, "root_path", None
        )
        if proj_root is not None:
            return Path(proj_root).parent
        raise OpenDVError(
            "opendv_home is required when store adapters do not expose root paths.",
            error_code=ErrorCode.INTERNAL_SERVER_ERROR,
        )

    @staticmethod
    def _validate_pid(project_id: str) -> str:
        try:
            return validate_project_id(project_id)
        except ValueError as exc:
            raise OpenDVError(str(exc), error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT) from exc

    @staticmethod
    def _validate_ns(namespace: str) -> str:
        try:
            return validate_domain_namespace(namespace)
        except ValueError as exc:
            raise OpenDVError(str(exc), error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT) from exc

    @property
    def opendv_home(self) -> Path:
        """Resolved `<opendv_home>` state root managed by ProjectService."""
        return self._opendv_home

    @property
    def projects_root(self) -> Path:
        """Resolved `<opendv_home>/projects` root managed by ProjectStore."""
        return self._projects_root

    @contextmanager
    def project_lock(self, project_id: str) -> Iterator[None]:
        """Acquire `.opendv/.locks/<project_id>.lock` (reentrant on the same thread)."""
        pid = self._validate_pid(project_id)
        lock_path = self._locks_dir / f"{pid}.lock"
        with locked_file_access(lock_path, owner_only=True, stop_roots=self._stop_roots):
            yield

    @contextmanager
    def registry_and_project_lock(self, project_id: str) -> Iterator[None]:
        """Acquire global `_registry.lock` followed by `<project_id>.lock`."""
        pid = self._validate_pid(project_id)
        reg_lock = self._locks_dir / "_registry.lock"
        with (
            locked_file_access(reg_lock, owner_only=True, stop_roots=self._stop_roots),
            self.project_lock(pid),
        ):
            yield

    def sweep_stale_dirs(
        self,
        *,
        max_age_seconds: float = DEFAULT_SWEEP_AGE_SECONDS,
    ) -> list[str]:
        """Sweep stale `.trash-*`, `.staging-*`, `.backup-replace-*`, and `parse_spill` entries."""
        return sweep_stale_workspace_dirs(
            projects_root=self._projects_root,
            runtime_projects_dir=self._runtime_projects_dir,
            user_state_dir=self._user_state_dir,
            max_age_seconds=max_age_seconds,
        )

    def init_project(
        self,
        project_id: str,
        namespace: str,
        settings: ProjectSettingsSnapshot,
        *,
        initial_artifacts: Sequence[ArtifactWriteOp] = (),
        audit_records: Sequence[AuditLogRecord] = (),
    ) -> ProjectView:
        """Atomically initialize a new project with Wave 1 (`OPEN`) and initial artifacts."""
        pid = self._validate_pid(project_id)
        ns = self._validate_ns(namespace)
        normalized = [validate_and_normalize_artifact_op(op) for op in initial_artifacts]
        audit_ops = audit_records_to_write_ops(audit_records, wave_id="wave-1")
        all_artifacts = [*normalized, *audit_ops]

        init_ont_rev = next(
            (op.revision_id for op in normalized if op.kind == ArtifactKind.ONTOLOGY),
            None,
        )
        now = utc_now_iso()
        wave1 = WaveRecord(
            wave_id="wave-1",
            wave_number=1,
            status="OPEN",
            ontology_rev_id=init_ont_rev,
            created_at=now,
            updated_at=now,
        )

        with self.registry_and_project_lock(pid):
            target_dir = self._projects_root / pid
            if target_dir.exists() or _is_reparse_or_symlink(target_dir):
                raise OpenDVError(
                    f"Project '{pid}' already exists.",
                    error_code=ErrorCode.PROJECT_ID_CONFLICT,
                    context={"project_id": pid},
                )
            return self._project_store.replace_project(
                pid,
                ns,
                settings,
                waves=[wave1],
                artifacts=all_artifacts,
                allow_new=True,
            )

    def list_projects(self) -> list[ProjectSummary]:
        """List non-tombstoned, readable projects ordered by updated_at DESC."""
        return self._project_store.list_projects()

    def get_project_view(self, project_id: str) -> ProjectView:
        """Load an immutable ProjectView snapshot."""
        return self._project_store.get_project_view(self._validate_pid(project_id))

    def list_waves(self, project_id: str) -> list[WaveRecord]:
        """Return ordered WaveRecord list for project_id."""
        return self.get_project_view(project_id).waves

    def get_wave_detail(self, project_id: str, wave_id: str) -> WaveDetailResp:
        """Return WaveRecord and all pinned revisions for wave_id."""
        if not wave_id.strip():
            raise OpenDVError(
                "wave_id must not be blank.", error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT
            )
        pid = self._validate_pid(project_id)
        view = self._project_store.get_project_view(pid)
        wave = next((w for w in view.waves if w.wave_id == wave_id), None)
        if wave is None:
            raise OpenDVError(
                f"Wave '{wave_id}' not found in project '{pid}'.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        return WaveDetailResp(
            wave=wave,
            pinned_revisions=self._project_store.list_wave_pins(pid, wave_id),
        )

    def list_wave_pins(self, project_id: str, wave_id: str) -> list[WavePinOp]:
        """Return pinned revisions for wave_id."""
        if not wave_id.strip():
            raise OpenDVError(
                "wave_id must not be blank.", error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT
            )
        return self._project_store.list_wave_pins(self._validate_pid(project_id), wave_id)

    def get_artifact(
        self,
        project_id: str,
        *,
        revision_id: str | None = None,
        kind: ArtifactKind | None = None,
        key: str | None = None,
        include_payload: bool = True,
    ) -> ArtifactEnvelope:
        """Fetch an ArtifactEnvelope by revision_id or active (kind, key)."""
        return self._project_store.get_artifact(
            self._validate_pid(project_id),
            revision_id=revision_id,
            kind=kind,
            key=key,
            include_payload=include_payload,
        )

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
        """Query cursor-paginated ArtifactEnvelope rows."""
        return self._project_store.list_artifacts(
            self._validate_pid(project_id),
            kind=kind,
            wave_id=wave_id,
            run_id=run_id,
            is_active_only=is_active_only,
            cursor=cursor,
            limit=limit,
            include_payload=include_payload,
        )

    def open_attachment(
        self,
        project_id: str,
        attachment_ref: str,
    ) -> AbstractContextManager[BinaryIO]:
        """Open a containment-checked binary source attachment stream."""
        return self._project_store.open_attachment(self._validate_pid(project_id), attachment_ref)

    def commit_changeset(
        self,
        changeset: ProjectChangeSet,
        *,
        audit_records: Sequence[AuditLogRecord] = (),
        holder_run_id: str | None = None,
    ) -> CommitResult:
        """Commit an atomic multi-record changeset under `.locks/<id>.lock` and epoch fencing."""
        pid = self._validate_pid(changeset.project_id)
        validate_expected_revision_keys(changeset.expected_revisions)
        normalized_writes = [
            validate_and_normalize_artifact_op(op) for op in changeset.artifact_writes
        ]
        all_writes = [*normalized_writes, *audit_records_to_write_ops(audit_records)]

        with self.project_lock(pid):
            view = self._project_store.get_project_view(pid)
            evicted_expired = preflight_commit_fencing(
                self._project_store,
                self._runtime_store,
                view,
                changeset,
                holder_run_id=holder_run_id,
            )
            validate_sealed_wave_and_source_guards(
                view,
                changeset,
                normalized_writes=all_writes,
                list_wave_pins_fn=self._project_store.list_wave_pins,
            )
            needs_src_heads = any(
                op.kind in (ArtifactKind.SOURCE_PROFILE, ArtifactKind.DOCUMENT_MAP)
                for op in all_writes
            )
            active_src_arts = (
                [
                    *list_all_artifacts(
                        self._project_store,
                        pid,
                        kind=ArtifactKind.SOURCE_PROFILE,
                        is_active_only=True,
                    ),
                    *list_all_artifacts(
                        self._project_store,
                        pid,
                        kind=ArtifactKind.DOCUMENT_MAP,
                        is_active_only=True,
                    ),
                ]
                if needs_src_heads
                else []
            )
            wave_mutations, derived_heads = build_derived_heads_and_mutations(
                view,
                changeset,
                normalized_writes=all_writes,
                active_source_artifacts=active_src_arts,
            )
            effective_bump = (
                evicted_expired if holder_run_id is None else changeset.bump_lease_epoch
            )
            effective_cs = changeset.model_copy(
                update={
                    "bump_lease_epoch": effective_bump,
                    "wave_mutations": wave_mutations,
                    "artifact_writes": all_writes,
                }
            )
            try:
                res = self._project_store.commit_changeset(
                    effective_cs,
                    derived_heads=derived_heads,
                )
            except OpenDVError as exc:
                raise enrich_job_active_error(exc, self._runtime_store, pid) from exc
            if holder_run_id is None and evicted_expired:
                self._runtime_store.release_lease(pid, lease_key=f"active_job_lease:{pid}")
            return res

    def open_next_wave_if_needed(
        self,
        view: ProjectView,
        *,
        allow_auto_open: bool,
    ) -> tuple[WaveMutation, list[WavePinOp]] | None:
        """Compute Wave N+1 open mutation & inherited pins when no wave is currently OPEN."""
        if view.open_wave_id is not None:
            return None
        if not allow_auto_open:
            raise OpenDVError(
                f"Project '{view.project_id}' has no OPEN wave and auto-open is disallowed.",
                error_code=ErrorCode.VERIFICATION_GATE_FAILED,
                context={"project_id": view.project_id, "reason": "no_open_wave"},
            )
        active_artifacts = list_all_artifacts(
            self._project_store, view.project_id, is_active_only=True
        )
        modeling_decisions = list_all_artifacts(
            self._project_store,
            view.project_id,
            kind=ArtifactKind.MODELING_DECISION,
            is_active_only=True,
            include_payload=True,
        )
        if modeling_decisions:
            by_rev = {d.revision_id: d for d in modeling_decisions}
            active_artifacts = [by_rev.get(a.revision_id, a) for a in active_artifacts]
        return compute_next_wave_open(
            view,
            allow_auto_open=allow_auto_open,
            active_artifacts=active_artifacts,
        )

    def seal_wave(
        self,
        project_id: str,
        *,
        wave_id: str | None = None,
        actor: ActorKind,
        expected_provenance: InputProvenance | None = None,
        release_lease_key: str | None = None,
        holder_run_id: str | None = None,
    ) -> WaveSealResp:
        """Verify CERTIFIED status & undrifted InputProvenance, pin wave, and seal atomically."""
        pid = self._validate_pid(project_id)
        with self.project_lock(pid):
            return seal_wave_under_lock(
                self._project_store,
                self._runtime_store,
                pid,
                wave_id=wave_id,
                actor=actor,
                expected_provenance=expected_provenance,
                release_lease_key=release_lease_key,
                holder_run_id=holder_run_id,
            )

    def claim_job_lease(
        self,
        project_id: str,
        *,
        lease_kind: LeaseKind,
        target_id: str | None = None,
        holder_run_id: str,
        ttl_seconds: int,
        harness_provider: str | None = None,
        step: str | None = None,
        pre_claim_guard: Callable[[], None] | None = None,
    ) -> LeaseRecord:
        """Claim an active_job_lease, duckdb_write, or duckdb_export_read lease under lock."""
        pid = self._validate_pid(project_id)
        with self.project_lock(pid):
            return claim_lease_under_lock(
                self._project_store,
                self._runtime_store,
                pid,
                lease_kind=lease_kind,
                target_id=target_id,
                holder_run_id=holder_run_id,
                ttl_seconds=ttl_seconds,
                host_id=self._host_id,
                harness_provider=harness_provider,
                step=step,
                pre_claim_guard=pre_claim_guard,
            )

    def renew_job_lease(
        self,
        project_id: str,
        *,
        lease_key: str,
        holder_run_id: str,
        ttl_seconds: int,
    ) -> LeaseRecord:
        """Fail-closed lease renewal under `.locks/<id>.lock` checking current fence epoch."""
        pid = self._validate_pid(project_id)
        with self.project_lock(pid):
            return renew_lease_under_lock(
                self._project_store,
                self._runtime_store,
                pid,
                lease_key=lease_key,
                holder_run_id=holder_run_id,
                ttl_seconds=ttl_seconds,
            )

    def release_job_lease(
        self,
        project_id: str,
        *,
        lease_key: str,
        holder_run_id: str | None = None,
    ) -> None:
        """Release a lease under lock and advance fence epoch on active_job_lease."""
        pid = self._validate_pid(project_id)
        with self.project_lock(pid):
            release_lease_under_lock(
                self._project_store,
                self._runtime_store,
                pid,
                lease_key=lease_key,
                holder_run_id=holder_run_id,
            )

    def list_leases(self, project_id: str | None = None) -> list[LeaseRecord]:
        """List currently live leases from RuntimeCoordinationStore."""
        pid = self._validate_pid(project_id) if project_id is not None else None
        return self._runtime_store.list_active_leases(project_id=pid)

    def force_release_lease(
        self,
        project_id: str,
        *,
        lease_key: str,
        actor: ActorKind,
        reason: str,
    ) -> LeaseReleaseResp:
        """Force-release a lease, bump epoch, and persist an AuditLogRecord."""
        if not lease_key.strip():
            raise OpenDVError(
                "lease_key must not be blank.", error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT
            )
        pid = self._validate_pid(project_id)
        with self.project_lock(pid):
            return force_release_lease_under_lock(
                self._project_store,
                self._runtime_store,
                pid,
                lease_key=lease_key,
                actor=actor,
                reason=reason,
            )

    def delete_project(self, project_id: str, *, allow_corrupt: bool = False) -> None:
        """Delete project under `_registry.lock -> <id>.lock` and purge runtime state."""
        pid = self._validate_pid(project_id)
        with self.registry_and_project_lock(pid):
            ensure_no_live_leases(self._runtime_store, pid)
            self._project_store.mark_deleting_and_remove(pid, allow_corrupt=allow_corrupt)
            self._runtime_store.purge_project_runtime_state(pid)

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
        """Atomically stage and replace (or create) a project snapshot and purge runtime state."""
        pid = self._validate_pid(project_id)
        ns = self._validate_ns(namespace)
        normalized = [validate_and_normalize_artifact_op(op) for op in artifacts]
        with self.registry_and_project_lock(pid):
            ensure_no_live_leases(self._runtime_store, pid)
            view = self._project_store.replace_project(
                pid,
                ns,
                settings,
                waves=waves,
                pins=pins,
                sources=sources,
                artifacts=normalized,
                required_lease_epoch=required_lease_epoch,
                allow_new=allow_new,
            )
            self._runtime_store.purge_project_runtime_state(pid)
            return view

    def verify_project(self, project_id: str) -> ProjectVerifyReport:
        """Verify SQLite integrity, JCS digests, binary attachments, and wave invariants."""
        pid = self._validate_pid(project_id)
        with self.project_lock(pid):
            return verify_project_under_lock(self._project_store, pid)

    def diagnostics(self) -> StoreDiagnostics:
        """Merge durable StoreDiagnostics with workspace active leases."""
        diag = self._project_store.diagnostics()
        return diag.model_copy(update={"active_leases": self._runtime_store.list_active_leases()})

    def close(self) -> None:
        """Close underlying ProjectStore and RuntimeCoordinationStore."""
        self._project_store.close()
        self._runtime_store.close()


__all__ = ["ProjectService"]

"""Durable per-project SQLite WAL store implementing `opendv.project.spi.ProjectStore`."""

from __future__ import annotations

import os
import shutil
import sqlite3
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, suppress
from pathlib import Path
from typing import Any, BinaryIO, cast

from opendv.models._security_guards import (
    _is_reparse_or_symlink,
    build_stop_roots,
    reject_symlinks_on_path_and_ancestors,
    safe_open_no_follow,
    validate_containment,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.merkle import MerkleEntityKind, ScopedVaultSlice
from opendv.models.project import (
    ProjectSettingsSnapshot,
    ProjectSummary,
    validate_domain_namespace,
    validate_project_id,
)
from opendv.models.project_spi import (
    ARTIFACT_KIND_POLICIES,
    ArtifactEnvelope,
    ArtifactKind,
    ArtifactPage,
    ArtifactWriteOp,
    CommitResult,
    ProjectChangeSet,
    ProjectHeadUpdate,
    ProjectVerifyReport,
    ProjectView,
    SourceMutation,
    StoreDiagnostics,
    WavePinOp,
    WaveRecord,
)
from opendv.project._os.acl import replace_with_retry, set_owner_only_permissions
from opendv.project._os.proc_fs import check_wal_filesystem_safe
from opendv.project.stores._sqlite_ddl import (
    PROJECT_DDL,
    open_sqlite_conn,
    run_ro_query,
    rw_transaction,
    utc_now_iso,
)
from opendv.project.stores._sqlite_lifecycle import (
    collect_store_diagnostics,
    list_projects_in_root,
    mark_deleting_and_remove_project,
    populate_staged_project,
)
from opendv.project.stores._sqlite_merkle import (
    diff_revisions_except,
    gc_unpinned_blobs,
    get_entity_blob_for_db,
    hydrate_scoped_slice,
    put_entity_blob_for_db,
)
from opendv.project.stores._sqlite_merkle_blobs import (
    iter_entity_blobs_for_revisions as _iter_entity_blobs_for_revisions,
)
from opendv.project.stores._sqlite_mutations import (
    apply_project_head_updates,
    apply_source_mutations,
    apply_wave_mutations,
    apply_wave_pins,
    check_expected_revisions,
    insert_artifact_row,
    prepare_attachment_dest,
    resolve_attachment_path,
    write_attachment_for_op,
)
from opendv.project.stores._sqlite_queries import (
    list_artifacts_page,
    read_artifact,
    read_project_view,
    read_wave_pins,
    require_active_project_row,
    verify_project_db,
)


class SqliteProjectStore:
    """Durable SQLite WAL adapter storing per-project databases at `.opendv/projects/<id>/`."""

    def __init__(self, opendv_home: Path | str) -> None:
        self.opendv_home: Path = Path(opendv_home)
        self.projects_root: Path = self.opendv_home / "projects"
        self.root_path: Path = self.projects_root
        self.locks_dir: Path = self.opendv_home / ".locks"
        self.stop_roots: tuple[Path, ...] = build_stop_roots([self.opendv_home])

    def _validate_pid(self, project_id: str) -> str:
        try:
            return validate_project_id(project_id)
        except ValueError as exc:
            raise OpenDVError(str(exc), error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT) from exc

    def project_dir(self, project_id: str) -> Path:
        """Resolve containment-checked project directory under projects_root."""
        pid = self._validate_pid(project_id)
        target = self.projects_root / pid
        reject_symlinks_on_path_and_ancestors(target, stop_roots=self.stop_roots)
        validate_containment(self.projects_root, target)
        return target

    def project_db_path(self, project_id: str) -> Path:
        """Return `.opendv/projects/<project_id>/project.sqlite`."""
        return self.project_dir(project_id) / "project.sqlite"

    def project_lock_path(self, project_id: str) -> Path:
        """Return `.opendv/.locks/<project_id>.lock`."""
        return self.locks_dir / f"{self._validate_pid(project_id)}.lock"

    def _require_project_db(self, project_id: str) -> Path:
        db_path = self.project_db_path(project_id)
        if not db_path.is_file():
            raise OpenDVError(
                f"Project '{project_id}' not found.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        return db_path

    def list_projects(self) -> list[ProjectSummary]:
        return list_projects_in_root(self.projects_root, self.locks_dir, self.stop_roots)

    def get_project_view(self, project_id: str) -> ProjectView:
        pid = self._validate_pid(project_id)
        return run_ro_query(
            self._require_project_db(pid),
            lambda c: read_project_view(c, pid),
            stop_roots=self.stop_roots,
            recovery_lock_path=self.project_lock_path(pid),
            project_id=pid,
        )

    def list_wave_pins(self, project_id: str, wave_id: str) -> list[WavePinOp]:
        pid = self._validate_pid(project_id)
        return run_ro_query(
            self._require_project_db(pid),
            lambda c: read_wave_pins(c, pid, wave_id),
            stop_roots=self.stop_roots,
            recovery_lock_path=self.project_lock_path(pid),
            project_id=pid,
        )

    def get_artifact(
        self,
        project_id: str,
        *,
        revision_id: str | None = None,
        kind: ArtifactKind | None = None,
        key: str | None = None,
        include_payload: bool = True,
        include_manifest: bool = False,
    ) -> ArtifactEnvelope:
        pid = self._validate_pid(project_id)
        return run_ro_query(
            self._require_project_db(pid),
            lambda c: read_artifact(
                c,
                pid,
                revision_id=revision_id,
                kind=kind,
                key=key,
                include_payload=include_payload,
                include_manifest=include_manifest,
            ),
            stop_roots=self.stop_roots,
            recovery_lock_path=self.project_lock_path(pid),
            project_id=pid,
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
        include_manifest: bool = False,
    ) -> ArtifactPage:
        pid = self._validate_pid(project_id)
        return run_ro_query(
            self._require_project_db(pid),
            lambda c: list_artifacts_page(
                c,
                pid,
                kind=kind,
                wave_id=wave_id,
                run_id=run_id,
                is_active_only=is_active_only,
                cursor=cursor,
                limit=limit,
                include_payload=include_payload,
                include_manifest=include_manifest,
            ),
            stop_roots=self.stop_roots,
            recovery_lock_path=self.project_lock_path(pid),
            project_id=pid,
        )

    def open_attachment(
        self,
        project_id: str,
        attachment_ref: str,
    ) -> AbstractContextManager[BinaryIO]:
        pid = self._validate_pid(project_id)
        proj_dir = self.project_dir(pid)
        target = resolve_attachment_path(proj_dir, attachment_ref, self.stop_roots)
        if not target.is_file():
            raise OpenDVError(
                f"Attachment '{attachment_ref}' not found in project '{pid}'.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )

        @contextmanager
        def _stream_ctx() -> Iterator[BinaryIO]:
            fd = safe_open_no_follow(target, os.O_RDONLY, stop_roots=self.stop_roots)
            with os.fdopen(fd, "rb") as stream:
                yield cast(BinaryIO, stream)

        return _stream_ctx()

    def commit_changeset(
        self,
        changeset: ProjectChangeSet,
        *,
        derived_heads: ProjectHeadUpdate | None = None,
    ) -> CommitResult:
        pid = self._validate_pid(changeset.project_id)
        proj_dir = self.project_dir(pid)
        db_path = self._require_project_db(pid)
        now_iso = utc_now_iso()
        created_files: list[Path] = []
        committed_revs: list[str] = []

        try:
            with rw_transaction(
                db_path, stop_roots=self.stop_roots, project_id=pid
            ) as conn:
                proj_row = require_active_project_row(conn, pid)
                current_epoch = int(proj_row["lease_fence_epoch"])
                if changeset.required_lease_epoch != current_epoch:
                    raise OpenDVError(
                        f"Stale lease_fence_epoch {changeset.required_lease_epoch} "
                        f"(expected {current_epoch}) for project '{pid}'.",
                        error_code=ErrorCode.PROJECT_JOB_ACTIVE,
                        context={
                            "project_id": pid,
                            "reason": "stale_lease_epoch",
                            "required_lease_epoch": changeset.required_lease_epoch,
                            "actual_lease_epoch": current_epoch,
                        },
                    )
                next_epoch = current_epoch + (1 if changeset.bump_lease_epoch else 0)
                check_expected_revisions(conn, changeset.expected_revisions)
                auto_opened, sealed_wave = apply_wave_mutations(
                    conn, changeset.wave_mutations, now_iso
                )
                apply_source_mutations(conn, changeset.source_mutations, now_iso)

                for del_op in changeset.artifact_deletes:
                    try:
                        cur = conn.execute(
                            "DELETE FROM artifacts WHERE revision_id = ?",
                            (del_op.revision_id,),
                        )
                    except sqlite3.IntegrityError as exc:
                        raise OpenDVError(
                            f"Cannot delete pinned revision '{del_op.revision_id}': {exc}",
                            error_code=ErrorCode.WAVE_SEALED,
                        ) from exc
                    if cur.rowcount == 0:
                        raise OpenDVError(
                            f"Artifact revision '{del_op.revision_id}' not found.",
                            error_code=ErrorCode.RESOURCE_NOT_FOUND,
                        )

                deactivated_revs: set[str] = set()
                for write_op in changeset.artifact_writes:
                    att_ref: str | None = None
                    is_binary = ARTIFACT_KIND_POLICIES[write_op.kind].is_binary
                    if is_binary:
                        att_ref, _ = prepare_attachment_dest(
                            proj_dir, write_op, self.stop_roots
                        )
                    deactivated_revs.update(
                        insert_artifact_row(
                            conn, write_op, attachment_ref=att_ref, now_iso=now_iso
                        )
                    )
                    if is_binary:
                        _, dest_path = write_attachment_for_op(
                            proj_dir, write_op, self.stop_roots
                        )
                        created_files.append(dest_path)
                    committed_revs.append(write_op.revision_id)

                replace_wave_id = (
                    sealed_wave
                    if sealed_wave is not None
                    and any(p.wave_id == sealed_wave for p in changeset.pin_revisions)
                    else None
                )
                apply_wave_pins(
                    conn,
                    changeset.pin_revisions,
                    replace_wave_id=replace_wave_id,
                    skip_open_revs=deactivated_revs,
                )
                apply_project_head_updates(
                    conn, pid, changeset, derived_heads, next_epoch=next_epoch, now_iso=now_iso
                )
        except Exception:
            for created in created_files:
                created.unlink(missing_ok=True)
            raise

        return CommitResult(
            project_id=pid,
            committed_revisions=committed_revs,
            auto_opened_wave_id=auto_opened,
            sealed_wave_id=sealed_wave,
            lease_fence_epoch=next_epoch,
            committed_at=now_iso,
        )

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
        entity_blobs: Iterable[tuple[str, str, str, bytes]] | None = None,
        artifact_stream: Iterable[ArtifactWriteOp] | None = None,
        on_source_tables_index: Callable[[], Mapping[str, Sequence[dict[str, Any]]]] | None = None,
    ) -> ProjectView:
        pid = self._validate_pid(project_id)
        try:
            validate_domain_namespace(namespace)
        except ValueError as exc:
            raise OpenDVError(str(exc), error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT) from exc

        check_wal_filesystem_safe(self.opendv_home)
        self.projects_root.mkdir(parents=True, exist_ok=True)
        reject_symlinks_on_path_and_ancestors(self.projects_root, stop_roots=self.stop_roots)
        set_owner_only_permissions(self.projects_root)

        target_dir = self.projects_root / pid
        exists = target_dir.exists() or _is_reparse_or_symlink(target_dir)
        if not exists and not allow_new:
            raise OpenDVError(
                f"Project '{pid}' not found for replacement.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )

        if exists:
            if _is_reparse_or_symlink(target_dir) or not target_dir.is_dir():
                raise OpenDVError(
                    f"Project directory '{pid}' is a symlink or non-directory.",
                    error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
                )
            old_epoch = 0
            existing_db = target_dir / "project.sqlite"
            if existing_db.is_file():
                old_epoch = run_ro_query(
                    existing_db,
                    lambda c: int(require_active_project_row(c, pid)["lease_fence_epoch"]),
                    stop_roots=self.stop_roots,
                    recovery_lock_path=self.project_lock_path(pid),
                    project_id=pid,
                )
            if required_lease_epoch is not None and old_epoch != required_lease_epoch:
                raise OpenDVError(
                    f"Stale lease_fence_epoch {required_lease_epoch} (expected {old_epoch}).",
                    error_code=ErrorCode.PROJECT_JOB_ACTIVE,
                    context={
                        "project_id": pid,
                        "reason": "stale_lease_epoch",
                        "required_lease_epoch": required_lease_epoch,
                        "actual_lease_epoch": old_epoch,
                    },
                )
            new_epoch = old_epoch + 1
        else:
            new_epoch = required_lease_epoch if required_lease_epoch is not None else 0

        staging_dir = self.projects_root / f".staging-{uuid.uuid4().hex[:12]}"
        staging_dir.mkdir(parents=True, exist_ok=True)
        set_owner_only_permissions(staging_dir)
        staging_roots = build_stop_roots([self.opendv_home, staging_dir])
        staging_db = staging_dir / "project.sqlite"
        now_iso = utc_now_iso()

        try:
            with rw_transaction(
                staging_db, stop_roots=staging_roots, init_ddl=PROJECT_DDL, project_id=pid
            ) as conn:
                populate_staged_project(
                    conn,
                    staging_dir=staging_dir,
                    staging_roots=staging_roots,
                    project_id=pid,
                    namespace=namespace,
                    settings=settings,
                    waves=waves,
                    pins=pins,
                    sources=sources,
                    artifacts=artifacts,
                    new_epoch=new_epoch,
                    now_iso=now_iso,
                    entity_blobs=entity_blobs,
                    artifact_stream=artifact_stream,
                    on_source_tables_index=on_source_tables_index,
                )

            ckpt_conn: sqlite3.Connection | None = None
            try:
                ckpt_conn = open_sqlite_conn(staging_db, read_only=False, ensure_wal=False)
                ckpt_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                if ckpt_conn is not None:
                    ckpt_conn.close()

            if exists:
                backup_dir = self.projects_root / f".backup-replace-{uuid.uuid4().hex[:12]}"
                reject_symlinks_on_path_and_ancestors(backup_dir, stop_roots=self.stop_roots)
                if backup_dir.exists() or _is_reparse_or_symlink(backup_dir):
                    raise OpenDVError(
                        f"Backup target '{backup_dir.name}' already exists.",
                        error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
                    )
                replace_with_retry(target_dir, backup_dir)
                try:
                    replace_with_retry(staging_dir, target_dir)
                except Exception:
                    with suppress(OSError):
                        replace_with_retry(backup_dir, target_dir)
                    raise
                shutil.rmtree(backup_dir, ignore_errors=True)
            else:
                replace_with_retry(staging_dir, target_dir)
        except Exception:
            shutil.rmtree(staging_dir, ignore_errors=True)
            raise

        return self.get_project_view(pid)

    def bump_lease_fence_epoch(self, project_id: str) -> int:
        pid = self._validate_pid(project_id)
        db_path = self._require_project_db(pid)
        now_iso = utc_now_iso()
        with rw_transaction(db_path, stop_roots=self.stop_roots, project_id=pid) as conn:
            row = require_active_project_row(conn, pid)
            next_epoch = int(row["lease_fence_epoch"]) + 1
            conn.execute(
                "UPDATE projects SET lease_fence_epoch = ?, updated_at = ? WHERE project_id = ?",
                (next_epoch, now_iso, pid),
            )
            return next_epoch

    def mark_deleting_and_remove(self, project_id: str, *, allow_corrupt: bool = False) -> None:
        pid = self._validate_pid(project_id)
        mark_deleting_and_remove_project(
            opendv_home=self.opendv_home,
            projects_root=self.projects_root,
            proj_dir=self.project_dir(pid),
            project_id=pid,
            allow_corrupt=allow_corrupt,
            stop_roots=self.stop_roots,
        )

    def verify_project_report(
        self, project_id: str, *, deep_verify: bool = False
    ) -> ProjectVerifyReport:
        """Detailed verification report used by ProjectService.verify_project."""
        pid = self._validate_pid(project_id)
        proj_dir = self.project_dir(pid)
        return run_ro_query(
            self._require_project_db(pid),
            lambda c: verify_project_db(c, pid, proj_dir, self.stop_roots, deep_verify=deep_verify),
            stop_roots=self.stop_roots,
            recovery_lock_path=self.project_lock_path(pid),
            project_id=pid,
        )

    def hydrate_scoped_slice(
        self,
        project_id: str,
        revision_id: str,
        entity_keys_by_kind: Mapping[MerkleEntityKind, Sequence[str]],
        *,
        deep_verify: bool = False,
    ) -> ScopedVaultSlice:
        """Hydrate only requested Merkle leaf entities for a revision."""
        pid = self._validate_pid(project_id)
        return run_ro_query(
            self._require_project_db(pid),
            lambda c: hydrate_scoped_slice(
                c, pid, revision_id, entity_keys_by_kind, deep_verify=deep_verify
            ),
            stop_roots=self.stop_roots,
            recovery_lock_path=self.project_lock_path(pid),
            project_id=pid,
        )

    def diff_revisions(
        self, project_id: str, base_revision_id: str, target_revision_id: str
    ) -> dict[str, list[tuple[str, str, str | None, str | None]]]:
        """Compute entity-level revision diff via SQL EXCEPT over entity_lookup."""
        pid = self._validate_pid(project_id)
        return run_ro_query(
            self._require_project_db(pid),
            lambda c: diff_revisions_except(c, base_revision_id, target_revision_id),
            stop_roots=self.stop_roots,
            recovery_lock_path=self.project_lock_path(pid),
            project_id=pid,
        )

    def put_entity_blob(
        self,
        project_id: str,
        entity_sha256: str,
        entity_kind: str,
        entity_key: str,
        jcs_bytes: bytes,
        *,
        skip_canonical_reparse: bool = False,
    ) -> None:
        """Persist a verified canonical JCS blob into `project.sqlite` `entity_blobs`."""
        pid = self._validate_pid(project_id)
        put_entity_blob_for_db(
            self, pid, entity_sha256, entity_kind, entity_key, jcs_bytes,
            skip_canonical_reparse=skip_canonical_reparse,
        )

    def get_entity_blob(
        self,
        project_id: str,
        entity_sha256: str,
        *,
        deep_verify: bool = False,
    ) -> dict[str, Any] | None:
        """Load and SHA-256 verify a JSON object blob from `project.sqlite` `entity_blobs`."""
        pid = self._validate_pid(project_id)
        return get_entity_blob_for_db(self, pid, entity_sha256, deep_verify=deep_verify)

    def iter_entity_blobs_for_revisions(
        self, project_id: str, revision_ids: Iterable[str]
    ) -> Iterator[tuple[str, str, str, bytes]]:
        """Stream deduplicated `entity_blobs` for `revision_ids`, skipping runtime IR blobs."""
        pid = self._validate_pid(project_id)
        yield from _iter_entity_blobs_for_revisions(self, pid, revision_ids)

    def gc_unpinned_blobs(
        self, project_id: str, *, pinned_extra_sha256s: Iterable[str] = ()
    ) -> int:
        """Reap unpinned inactive Merkle revisions and unreferenced entity_blobs rows."""
        pid = self._validate_pid(project_id)
        with rw_transaction(
            self._require_project_db(pid), stop_roots=self.stop_roots, project_id=pid
        ) as conn:
            return gc_unpinned_blobs(conn, pinned_extra_sha256s=pinned_extra_sha256s)

    def verify_integrity(self, project_id: str) -> tuple[bool, list[str]]:
        report = self.verify_project_report(project_id)
        return report.ok, report.errors

    def diagnostics(self) -> StoreDiagnostics:
        return collect_store_diagnostics(
            opendv_home=self.opendv_home,
            projects_root=self.projects_root,
            locks_dir=self.locks_dir,
            stop_roots=self.stop_roots,
        )

    def close(self) -> None:
        """No-op for ephemeral per-call SQLite connections."""
        return None


__all__ = ["SqliteProjectStore"]

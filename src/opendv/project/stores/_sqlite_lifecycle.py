"""Deletion quarantine and store-wide diagnostics helpers for `SqliteProjectStore`."""

from __future__ import annotations

import json
import shutil
import sqlite3
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from opendv.models._security_guards import _is_reparse_or_symlink
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.project import ProjectSettingsSnapshot, ProjectSummary
from opendv.models.project_spi import (
    ARTIFACT_KIND_POLICIES,
    ArtifactKind,
    ArtifactWriteOp,
    DegradedProjectEntry,
    SourceMutation,
    StoreDiagnostics,
    WavePinOp,
    WaveRecord,
)
from opendv.project._os.acl import replace_with_retry
from opendv.project._os.proc_fs import check_wal_filesystem_safe
from opendv.project.stores._sqlite_ddl import (
    check_db_symlinks,
    is_busy_sqlite_error,
    is_corrupt_sqlite_error,
    map_sqlite_error,
    open_sqlite_conn,
    run_ro_query,
    utc_now_iso,
)
from opendv.project.stores._sqlite_merkle_blobs import insert_entity_blobs_stream
from opendv.project.stores._sqlite_mutations import (
    apply_source_mutations,
    apply_wave_pins,
    insert_artifact_row,
    write_attachment_for_op,
)


def _tombstone_project_db(
    db_path: Path,
    project_id: str,
    *,
    allow_corrupt: bool,
    stop_roots: Sequence[Path],
) -> None:
    check_db_symlinks(db_path, stop_roots)
    conn: sqlite3.Connection | None = None
    try:
        conn = open_sqlite_conn(db_path, read_only=False, ensure_wal=False)
        qc = conn.execute("PRAGMA quick_check(1)").fetchone()
        if qc is None or str(qc[0]).lower() != "ok":
            if not allow_corrupt:
                raise OpenDVError(
                    f"Project database '{project_id}' failed quick_check.",
                    error_code=ErrorCode.INTERNAL_SERVER_ERROR,
                    context={"project_id": project_id, "reason": "SQLITE_CORRUPT"},
                )
            return
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='projects'"
        ).fetchone()
        if has_tbl is None:
            if not allow_corrupt:
                raise OpenDVError(
                    f"Project database '{project_id}' is missing projects table.",
                    error_code=ErrorCode.INTERNAL_SERVER_ERROR,
                    context={"project_id": project_id, "reason": "SQLITE_CORRUPT"},
                )
            return
        row = conn.execute(
            "SELECT deleting_at FROM projects WHERE project_id = ?",
            (project_id,),
        ).fetchone()
        if row is None:
            if not allow_corrupt:
                raise OpenDVError(
                    f"Project '{project_id}' not found.",
                    error_code=ErrorCode.RESOURCE_NOT_FOUND,
                )
            return
        if row["deleting_at"] is None:
            now_iso = utc_now_iso()
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE projects SET deleting_at = ?, updated_at = ? WHERE project_id = ?",
                (now_iso, now_iso, project_id),
            )
            conn.execute("COMMIT")
        with suppress(sqlite3.Error):
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except OpenDVError:
        raise
    except sqlite3.Error as exc:
        if conn is not None and conn.in_transaction:
            with suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
        if is_busy_sqlite_error(exc):
            raise map_sqlite_error(exc, db_path.name, project_id=project_id) from exc
        if not allow_corrupt or not is_corrupt_sqlite_error(exc):
            raise map_sqlite_error(exc, db_path.name, project_id=project_id) from exc
    finally:
        if conn is not None:
            conn.close()


def mark_deleting_and_remove_project(
    *,
    opendv_home: Path,
    projects_root: Path,
    proj_dir: Path,
    project_id: str,
    allow_corrupt: bool,
    stop_roots: Sequence[Path],
) -> None:
    """Tombstone healthy project DBs (or bypass if corrupt & allow_corrupt) and quarantine."""
    if _is_reparse_or_symlink(proj_dir):
        raise OpenDVError(
            f"Refusing to delete symlinked project directory '{project_id}'.",
            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        )
    if not proj_dir.exists():
        raise OpenDVError(
            f"Project '{project_id}' not found.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )

    db_path = proj_dir / "project.sqlite"
    if not db_path.is_file() or _is_reparse_or_symlink(db_path):
        if not allow_corrupt:
            raise OpenDVError(
                f"Missing or invalid project database for '{project_id}'.",
                error_code=ErrorCode.INTERNAL_SERVER_ERROR,
            )
    else:
        check_wal_filesystem_safe(opendv_home)
        _tombstone_project_db(
            db_path,
            project_id,
            allow_corrupt=allow_corrupt,
            stop_roots=stop_roots,
        )

    trash_dir = projects_root / f".trash-{uuid.uuid4().hex[:12]}"
    replace_with_retry(proj_dir, trash_dir)
    shutil.rmtree(trash_dir, ignore_errors=True)


def _diagnose_single_db(conn: sqlite3.Connection, project_id: str) -> tuple[str, str] | None:
    qc = conn.execute("PRAGMA quick_check(1)").fetchone()
    if qc is None or str(qc[0]).lower() != "ok":
        return "integrity_check_failed", f"quick_check returned {qc[0] if qc else None!r}"
    row = conn.execute(
        "SELECT deleting_at FROM projects WHERE project_id = ?",
        (project_id,),
    ).fetchone()
    if row is None:
        return "missing_project_row", f"No projects row found for '{project_id}'."
    if row["deleting_at"] is not None:
        return (
            "deleting_tombstone",
            f"Project '{project_id}' is marked deleting_at={row['deleting_at']}.",
        )
    return None


def collect_store_diagnostics(
    *,
    opendv_home: Path,
    projects_root: Path,
    locks_dir: Path,
    stop_roots: Sequence[Path],
) -> StoreDiagnostics:
    """Scan projects_root for healthy, degraded, and leftover internal directories."""
    degraded: list[DegradedProjectEntry] = []
    trash_dirs: list[str] = []
    staging_dirs: list[str] = []
    backup_dirs: list[str] = []
    total_projects = 0

    if projects_root.is_dir() and not _is_reparse_or_symlink(projects_root):
        for entry in sorted(projects_root.iterdir(), key=lambda p: p.name):
            name = entry.name
            if name.startswith(".trash-"):
                trash_dirs.append(name)
                continue
            if name.startswith(".staging-"):
                staging_dirs.append(name)
                continue
            if name.startswith(".backup-replace-"):
                backup_dirs.append(name)
                continue
            if name.startswith("."):
                continue
            if _is_reparse_or_symlink(entry) or not entry.is_dir():
                degraded.append(
                    DegradedProjectEntry(
                        project_id=name,
                        path=str(entry),
                        reason="symlink_or_non_dir",
                        detail="Project entry is a symlink, reparse point, or non-directory.",
                    )
                )
                continue
            db_path = entry / "project.sqlite"
            if _is_reparse_or_symlink(db_path) or not db_path.is_file():
                degraded.append(
                    DegradedProjectEntry(
                        project_id=name,
                        path=str(entry),
                        reason="missing_or_symlink_db",
                        detail="Missing or symlinked project.sqlite.",
                    )
                )
                continue

            def _check_one(c: sqlite3.Connection, pid: str = name) -> tuple[str, str] | None:
                return _diagnose_single_db(c, pid)

            try:
                issue = run_ro_query(
                    db_path,
                    _check_one,
                    stop_roots=stop_roots,
                    recovery_lock_path=locks_dir / f"{name}.lock",
                    project_id=name,
                )
                if issue is None:
                    total_projects += 1
                else:
                    degraded.append(
                        DegradedProjectEntry(
                            project_id=name,
                            path=str(entry),
                            reason=issue[0],
                            detail=issue[1],
                        )
                    )
            except OpenDVError as exc:
                reason = (
                    str(exc.context.get("reason", exc.error_code))
                    if exc.context
                    else str(exc.error_code)
                )
                degraded.append(
                    DegradedProjectEntry(
                        project_id=name,
                        path=str(entry),
                        reason=reason,
                        detail=exc.detail,
                    )
                )
            except (sqlite3.Error, ValidationError, OSError) as exc:
                degraded.append(
                    DegradedProjectEntry(
                        project_id=name,
                        path=str(entry),
                        reason="unreadable_db",
                        detail=str(exc),
                    )
                )

    return StoreDiagnostics(
        backend="sqlite",
        root_path=str(projects_root),
        total_projects=total_projects,
        degraded_projects=degraded,
        active_leases=[],
        leftover_trash_dirs=trash_dirs,
        leftover_staging_dirs=staging_dirs,
        leftover_backup_dirs=backup_dirs,
        obsolete_root_sqlite=(opendv_home / "project.sqlite").exists(),
    )


def populate_staged_project(
    conn: sqlite3.Connection,
    *,
    staging_dir: Path,
    staging_roots: Sequence[Path],
    project_id: str,
    namespace: str,
    settings: ProjectSettingsSnapshot,
    waves: Sequence[WaveRecord],
    pins: Sequence[WavePinOp],
    sources: Sequence[SourceMutation],
    artifacts: Sequence[ArtifactWriteOp],
    new_epoch: int,
    now_iso: str,
    entity_blobs: Iterable[tuple[str, str, str, bytes]] | None = None,
    artifact_stream: Iterable[ArtifactWriteOp] | None = None,
    on_source_tables_index: Callable[[], Mapping[str, Sequence[dict[str, Any]]]] | None = None,
) -> None:
    """Populate a freshly created staging SQLite DB and binary attachments."""
    open_waves = [w for w in waves if w.status == "OPEN"]
    if len(open_waves) > 1:
        raise OpenDVError(
            "Cannot stage multiple OPEN waves.",
            error_code=ErrorCode.REVISION_CONFLICT,
        )
    sealed_waves = [w for w in waves if w.status == "SEALED"]
    open_wave = open_waves[0] if open_waves else None
    latest_sealed = max(sealed_waves, key=lambda w: w.wave_number) if sealed_waves else None

    active_ont: str | None = None
    active_ir: str | None = (
        open_wave.active_vault_ir_rev_id
        if open_wave and open_wave.active_vault_ir_rev_id is not None
        else (latest_sealed.active_vault_ir_rev_id if latest_sealed else None)
    )
    source_heads: dict[str, list[str | None]] = {}
    for op in artifacts:
        if op.kind == ArtifactKind.ONTOLOGY:
            active_ont = op.revision_id
        elif op.kind == ArtifactKind.VAULT_IR:
            active_ir = op.revision_id
        elif op.kind == ArtifactKind.SOURCE_PROFILE:
            source_heads.setdefault(op.key, [None, None])[0] = op.revision_id
        elif op.kind == ArtifactKind.DOCUMENT_MAP:
            source_heads.setdefault(op.key, [None, None])[1] = op.revision_id

    conn.execute(
        """
        INSERT INTO projects (
            project_id, domain_namespace, open_wave_id, latest_sealed_wave_id,
            active_ontology_rev_id, active_vault_ir_rev_id, settings_snapshot_json,
            lease_fence_epoch, deleting_at, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
        """,
        (
            project_id,
            namespace,
            open_wave.wave_id if open_wave else None,
            latest_sealed.wave_id if latest_sealed else None,
            active_ont,
            active_ir,
            settings.model_dump_json(),
            new_epoch,
            now_iso,
            now_iso,
        ),
    )
    for wr in waves:
        conn.execute(
            """
            INSERT INTO waves (
                wave_id, wave_number, status, certification_status, ontology_rev_id,
                active_vault_ir_rev_id, evolution_lock_rev_id, frozen_consent_json,
                sealed_at, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                wr.wave_id,
                wr.wave_number,
                wr.status,
                wr.certification_status,
                wr.ontology_rev_id,
                wr.active_vault_ir_rev_id,
                wr.evolution_lock_rev_id,
                (
                    json.dumps(wr.frozen_source_consent)
                    if wr.frozen_source_consent is not None
                    else None
                ),
                wr.sealed_at,
                wr.created_at,
                wr.updated_at,
            ),
        )
    apply_source_mutations(conn, sources, now_iso)
    if entity_blobs is not None:
        insert_entity_blobs_stream(conn, entity_blobs)
    if on_source_tables_index is not None:
        for src_id, entries in on_source_tables_index().items():
            conn.execute(
                "UPDATE sources SET tables_index_json = ? WHERE source_id = ?",
                (json.dumps(list(entries)), src_id),
            )
    for op in artifacts:
        policy = ARTIFACT_KIND_POLICIES[op.kind]
        att_ref: str | None = None
        if policy.is_binary:
            att_ref, _ = write_attachment_for_op(staging_dir, op, staging_roots)
        insert_artifact_row(conn, op, attachment_ref=att_ref, now_iso=now_iso)
    if artifact_stream is not None:
        for op in artifact_stream:
            policy = ARTIFACT_KIND_POLICIES[op.kind]
            att_ref = None
            if policy.is_binary:
                att_ref, _ = write_attachment_for_op(staging_dir, op, staging_roots)
            insert_artifact_row(conn, op, attachment_ref=att_ref, now_iso=now_iso)
            if op.kind == ArtifactKind.ONTOLOGY:
                active_ont = op.revision_id
            elif op.kind == ArtifactKind.VAULT_IR:
                active_ir = op.revision_id
            elif op.kind == ArtifactKind.SOURCE_PROFILE:
                source_heads.setdefault(op.key, [None, None])[0] = op.revision_id
            elif op.kind == ArtifactKind.DOCUMENT_MAP:
                source_heads.setdefault(op.key, [None, None])[1] = op.revision_id
        conn.execute(
            "UPDATE projects SET active_ontology_rev_id = ?, active_vault_ir_rev_id = ? "
            "WHERE project_id = ?",
            (active_ont, active_ir, project_id),
        )
    for src_id, (prof_rev, doc_rev) in source_heads.items():
        conn.execute(
            "UPDATE sources SET active_profile_rev_id = ?, active_doc_map_rev_id = ? "
            "WHERE source_id = ?",
            (prof_rev, doc_rev, src_id),
        )
    apply_wave_pins(conn, pins)


def read_project_summary_row(conn: sqlite3.Connection) -> ProjectSummary | None:
    """Read a single non-tombstoned ProjectSummary row from an open project DB."""
    row = conn.execute(
        "SELECT project_id, domain_namespace, open_wave_id, latest_sealed_wave_id, "
        "active_ontology_rev_id, active_vault_ir_rev_id, deleting_at, updated_at "
        "FROM projects LIMIT 1"
    ).fetchone()
    if row is None or row["deleting_at"] is not None:
        return None
    return ProjectSummary(
        project_id=str(row["project_id"]),
        domain_namespace=str(row["domain_namespace"]),
        active_ontology_rev_id=(
            str(row["active_ontology_rev_id"])
            if row["active_ontology_rev_id"] is not None
            else None
        ),
        open_wave_id=str(row["open_wave_id"]) if row["open_wave_id"] is not None else None,
        latest_sealed_wave_id=(
            str(row["latest_sealed_wave_id"])
            if row["latest_sealed_wave_id"] is not None
            else None
        ),
        active_vault_ir_rev_id=(
            str(row["active_vault_ir_rev_id"])
            if row["active_vault_ir_rev_id"] is not None
            else None
        ),
        updated_at=str(row["updated_at"]),
    )


def list_projects_in_root(
    projects_root: Path, locks_dir: Path, stop_roots: Sequence[Path]
) -> list[ProjectSummary]:
    """Scan projects_root for readable non-tombstoned projects ordered by updated_at DESC."""
    if not projects_root.is_dir() or _is_reparse_or_symlink(projects_root):
        return []
    summaries: list[ProjectSummary] = []
    for entry in projects_root.iterdir():
        if entry.name.startswith(".") or _is_reparse_or_symlink(entry) or not entry.is_dir():
            continue
        db_path = entry / "project.sqlite"
        if not db_path.is_file() or _is_reparse_or_symlink(db_path):
            continue
        try:
            summary = run_ro_query(
                db_path,
                read_project_summary_row,
                stop_roots=stop_roots,
                recovery_lock_path=locks_dir / f"{entry.name}.lock",
                project_id=entry.name,
            )
        except (sqlite3.Error, OpenDVError, ValidationError, OSError, ValueError):
            continue
        if summary is not None:
            summaries.append(summary)
    summaries.sort(key=lambda item: item.project_id)
    summaries.sort(key=lambda item: item.updated_at, reverse=True)
    return summaries

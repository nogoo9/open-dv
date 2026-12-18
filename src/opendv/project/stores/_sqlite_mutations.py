"""Pure SQL mutation, attachment-staging, and project-snapshot helpers for `project.sqlite`."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import tempfile
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import Any, Final, get_args

from opendv.models._security_guards import (
    ARCHIVE_STREAM_CHUNK_BYTES,
    _is_reparse_or_symlink,
    reject_symlinks_on_path_and_ancestors,
    validate_containment,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.json_hasher import dumps_jcs_bytes
from opendv.models.project import WINDOWS_RESERVED_NAMES, validate_domain_namespace
from opendv.models.project_spi import (
    ARTIFACT_KIND_POLICIES,
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    ProjectHeadUpdate,
    SourceMutation,
    WaveMutation,
    WavePinOp,
)
from opendv.models.sources import SourceKind, SourceStatus
from opendv.project._os.acl import (
    atomic_write_bytes,
    open_staged_file_no_follow,
    replace_with_retry,
    set_owner_only_permissions,
)
from opendv.project.stores._sqlite_merkle import (
    DECOMPOSABLE_KINDS,
    deconstruct_to_merkle,
    write_entity_lookup,
)

_VALID_SOURCE_KINDS: Final[frozenset[str]] = frozenset(get_args(SourceKind))
_VALID_SOURCE_STATUSES: Final[frozenset[str]] = frozenset(get_args(SourceStatus))
_SHORT_8_3_RE: Final[re.Pattern[str]] = re.compile(r"~\d+(?:\.|$)")


def safe_attachment_filename(raw_name: str) -> str:
    """Validate and return a safe single-segment attachment filename."""
    if not raw_name or any(ord(c) < 32 or ord(c) == 127 for c in raw_name):
        raise OpenDVError(
            "Attachment filename is empty or contains control characters.",
            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        )
    if (
        "/" in raw_name
        or "\\" in raw_name
        or ":" in raw_name
        or any(ch in '<>"|?*' for ch in raw_name)
    ):
        raise OpenDVError(
            f"Attachment filename '{raw_name}' contains path separator, colon, or illegal char.",
            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        )
    name = PurePosixPath(raw_name).name
    if name in ("", ".", "..") or name.endswith((".", " ")):
        raise OpenDVError(
            f"Unsafe attachment filename '{raw_name}'.",
            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        )
    if _SHORT_8_3_RE.search(name):
        raise OpenDVError(
            f"Windows 8.3 short-name segment '{raw_name}' rejected.",
            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        )
    lowered = name.lower()
    if lowered in WINDOWS_RESERVED_NAMES or lowered.split(".", 1)[0] in WINDOWS_RESERVED_NAMES:
        raise OpenDVError(
            f"Reserved Windows device filename '{raw_name}' rejected.",
            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        )
    return name


def safe_attachment_key_segment(key: str) -> str:
    """Validate an artifact key or revision_id used as a subdirectory segment under sources/."""
    if not key or "/" in key or "\\" in key or ":" in key or ".." in key:
        raise OpenDVError(
            f"Unsafe artifact key segment '{key}' for attachment path.",
            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        )
    return safe_attachment_filename(key)


def resolve_attachment_path(
    proj_dir: Path,
    attachment_ref: str,
    stop_roots: Sequence[Path],
) -> Path:
    """Validate attachment_ref segments, containment, and symlinks, returning target Path."""
    if (
        not attachment_ref.startswith("sources/")
        or "\\" in attachment_ref
        or ":" in attachment_ref
    ):
        raise OpenDVError(
            f"Unsafe attachment_ref '{attachment_ref}'.",
            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        )
    parts = attachment_ref.split("/")
    if len(parts) != 4:
        raise OpenDVError(
            f"Unsafe attachment_ref '{attachment_ref}'.",
            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        )
    safe_attachment_key_segment(parts[1])
    safe_attachment_key_segment(parts[2])
    safe_attachment_filename(parts[3])
    target = proj_dir.joinpath(*parts)
    reject_symlinks_on_path_and_ancestors(target, stop_roots=stop_roots)
    validate_containment(proj_dir / "sources", target)
    return target


def prepare_attachment_dest(
    proj_dir: Path,
    op: ArtifactWriteOp,
    stop_roots: Sequence[Path],
) -> tuple[str, Path]:
    """Validate attachment segments and containment, returning canonical `(rel_ref, dest)`."""
    safe_key = safe_attachment_key_segment(op.key)
    safe_rev = safe_attachment_key_segment(op.revision_id)
    safe_name = safe_attachment_filename(op.attachment_filename or "")
    rel_ref = f"sources/{safe_key}/{safe_rev}/{safe_name}"
    dest = proj_dir / "sources" / safe_key / safe_rev / safe_name
    sources_root = proj_dir / "sources"
    reject_symlinks_on_path_and_ancestors(dest, stop_roots=stop_roots)
    validate_containment(sources_root, dest)
    return rel_ref, dest


def write_attachment_for_op(
    proj_dir: Path,
    op: ArtifactWriteOp,
    stop_roots: Sequence[Path],
) -> tuple[str, Path]:
    """Write binary attachment payload or stream staged file safely under sources/."""
    rel_ref, dest = prepare_attachment_dest(proj_dir, op, stop_roots)
    if dest.exists() or _is_reparse_or_symlink(dest):
        raise OpenDVError(
            f"Attachment target '{rel_ref}' already exists on disk.",
            error_code=ErrorCode.REVISION_CONFLICT,
        )

    if op.attachment_bytes is not None:
        atomic_write_bytes(dest, op.attachment_bytes, owner_only=True, stop_roots=stop_roots)
        return rel_ref, dest

    staged = Path(op.staged_attachment_path or "")
    fd = open_staged_file_no_follow(staged)
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        set_owner_only_permissions(dest.parent)
    except Exception:
        os.close(fd)
        raise
    tmp_path: Path | None = None
    swapped = False
    try:
        with (
            os.fdopen(fd, "rb") as src_fh,
            tempfile.NamedTemporaryFile(
                mode="wb",
                dir=dest.parent,
                prefix=f".{dest.name}.",
                suffix=".tmp",
                delete=False,
            ) as tmp_fh,
        ):
            tmp_path = Path(tmp_fh.name)
            while chunk := src_fh.read(ARCHIVE_STREAM_CHUNK_BYTES):
                tmp_fh.write(chunk)
            tmp_fh.flush()
            os.fsync(tmp_fh.fileno())
        set_owner_only_permissions(tmp_path)
        replace_with_retry(tmp_path, dest)
        swapped = True
    except OSError as exc:
        raise OpenDVError(
            f"Failed to stage attachment '{dest.name}': {exc}",
            error_code=ErrorCode.INTERNAL_SERVER_ERROR,
        ) from exc
    finally:
        if not swapped and tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
    return rel_ref, dest


def check_expected_revisions(conn: sqlite3.Connection, expected: dict[str, str | None]) -> None:
    """Validate expected active revision IDs inside BEGIN IMMEDIATE."""
    for kind_key, expected_rev in expected.items():
        if ":" not in kind_key:
            raise OpenDVError(
                f"Malformed expected_revisions key '{kind_key}'; expected '<kind>:<key>'.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        kind_str, key = kind_key.split(":", 1)
        try:
            kind = ArtifactKind(kind_str)
        except ValueError as exc:
            raise OpenDVError(
                f"Unknown artifact_kind '{kind_str}'.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                context={"artifact_kind": kind_str},
            ) from exc
        row = conn.execute(
            "SELECT revision_id FROM artifacts "
            "WHERE kind = ? AND artifact_key = ? AND is_active = 1",
            (str(kind), key),
        ).fetchone()
        actual_rev = str(row["revision_id"]) if row is not None else None
        if actual_rev != expected_rev:
            raise OpenDVError(
                f"CAS mismatch for '{kind_key}': expected {expected_rev!r}, found {actual_rev!r}.",
                error_code=ErrorCode.REVISION_CONFLICT,
                context={"key": kind_key},
            )


def apply_wave_mutations(
    conn: sqlite3.Connection,
    mutations: Sequence[WaveMutation],
    now_iso: str,
) -> tuple[str | None, str | None]:
    """Apply wave insert/update mutations honoring model_fields_set for nullable fields."""
    auto_opened: str | None = None
    sealed_wave: str | None = None
    field_col_map = {
        "wave_number": "wave_number",
        "status": "status",
        "certification_status": "certification_status",
        "ontology_rev_id": "ontology_rev_id",
        "active_vault_ir_rev_id": "active_vault_ir_rev_id",
        "evolution_lock_rev_id": "evolution_lock_rev_id",
        "sealed_at": "sealed_at",
    }
    for wm in mutations:
        if wm.action == "insert":
            if wm.wave_number is None or wm.status is None:
                raise OpenDVError(
                    f"Wave insert '{wm.wave_id}' requires wave_number and status.",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                )
            frozen_json = (
                json.dumps(wm.frozen_source_consent)
                if wm.frozen_source_consent is not None
                else None
            )
            try:
                conn.execute(
                    """
                    INSERT INTO waves (
                        wave_id, wave_number, status, certification_status, ontology_rev_id,
                        active_vault_ir_rev_id, evolution_lock_rev_id, frozen_consent_json,
                        sealed_at, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        wm.wave_id,
                        wm.wave_number,
                        wm.status,
                        wm.certification_status,
                        wm.ontology_rev_id,
                        wm.active_vault_ir_rev_id,
                        wm.evolution_lock_rev_id,
                        frozen_json,
                        wm.sealed_at,
                        now_iso,
                        now_iso,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise OpenDVError(
                    f"Wave insert conflict on '{wm.wave_id}': {exc}",
                    error_code=ErrorCode.REVISION_CONFLICT,
                ) from exc
            if wm.status == "OPEN":
                auto_opened = wm.wave_id
            continue

        update_cols: list[str] = []
        update_vals: list[Any] = []
        for fname in wm.model_fields_set - {"action", "wave_id"}:
            if fname == "frozen_source_consent":
                update_cols.append("frozen_consent_json = ?")
                update_vals.append(
                    json.dumps(wm.frozen_source_consent)
                    if wm.frozen_source_consent is not None
                    else None
                )
            elif fname in field_col_map:
                update_cols.append(f"{field_col_map[fname]} = ?")
                update_vals.append(getattr(wm, fname))
        update_cols.append("updated_at = ?")
        update_vals.extend([now_iso, wm.wave_id])
        try:
            cur = conn.execute(
                f"UPDATE waves SET {', '.join(update_cols)} WHERE wave_id = ?",
                update_vals,
            )
        except sqlite3.IntegrityError as exc:
            raise OpenDVError(
                f"Wave update conflict on '{wm.wave_id}': {exc}",
                error_code=ErrorCode.REVISION_CONFLICT,
            ) from exc
        if cur.rowcount == 0:
            raise OpenDVError(
                f"Wave '{wm.wave_id}' not found.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        if wm.status == "SEALED":
            sealed_wave = wm.wave_id
    return auto_opened, sealed_wave


def apply_source_mutations(
    conn: sqlite3.Connection,
    mutations: Sequence[SourceMutation],
    now_iso: str,
) -> None:
    """Apply source registry upserts, consent updates, and deletes."""
    for sm in mutations:
        if sm.action == "delete":
            cur = conn.execute("DELETE FROM sources WHERE source_id = ?", (sm.source_id,))
            if cur.rowcount == 0:
                raise OpenDVError(
                    f"Source '{sm.source_id}' not found.",
                    error_code=ErrorCode.RESOURCE_NOT_FOUND,
                )
            continue

        if sm.action == "update_consent":
            if sm.approved_scan_pages is None:
                raise OpenDVError(
                    f"update_consent for '{sm.source_id}' requires approved_scan_pages.",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                )
            cur = conn.execute(
                "UPDATE sources SET approved_scan_pages_json = ? WHERE source_id = ?",
                (json.dumps(sm.approved_scan_pages), sm.source_id),
            )
            if cur.rowcount == 0:
                raise OpenDVError(
                    f"Source '{sm.source_id}' not found.",
                    error_code=ErrorCode.RESOURCE_NOT_FOUND,
                )
            continue

        if (
            sm.kind not in _VALID_SOURCE_KINDS
            or sm.status not in _VALID_SOURCE_STATUSES
            or sm.uri_or_filename is None
            or sm.connector_config is None
        ):
            raise OpenDVError(
                f"Invalid source upsert mutation for '{sm.source_id}'.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        existing = conn.execute(
            "SELECT attached_at FROM sources WHERE source_id = ?",
            (sm.source_id,),
        ).fetchone()
        attached_at = sm.attached_at or (
            str(existing["attached_at"]) if existing is not None else now_iso
        )
        conn.execute(
            """
            INSERT INTO sources (
                source_id, kind, uri_or_filename, binary_sha256, connector_config_json,
                status, table_count, page_count, tables_index_json,
                approved_scan_pages_json, attached_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source_id) DO UPDATE SET
                kind = excluded.kind,
                uri_or_filename = excluded.uri_or_filename,
                binary_sha256 = excluded.binary_sha256,
                connector_config_json = excluded.connector_config_json,
                status = excluded.status,
                table_count = excluded.table_count,
                page_count = excluded.page_count,
                tables_index_json = excluded.tables_index_json,
                approved_scan_pages_json = excluded.approved_scan_pages_json
            """,
            (
                sm.source_id,
                sm.kind,
                sm.uri_or_filename,
                sm.binary_sha256,
                json.dumps(sm.connector_config),
                sm.status,
                sm.table_count or 0,
                sm.page_count or 0,
                json.dumps(sm.tables_index if sm.tables_index is not None else []),
                json.dumps(sm.approved_scan_pages if sm.approved_scan_pages is not None else []),
                attached_at,
            ),
        )


def insert_artifact_row(
    conn: sqlite3.Connection,
    op: ArtifactWriteOp,
    *,
    attachment_ref: str | None,
    now_iso: str,
) -> list[str]:
    """Deactivate prior active row, prune superseded OPEN pins, and insert revision."""
    policy = ARTIFACT_KIND_POLICIES[op.kind]
    deactivated_revs: list[str] = []
    if op.deactivate_prior_active and policy.mutability != "append_only":
        prior_rows = conn.execute(
            "SELECT revision_id FROM artifacts "
            "WHERE kind = ? AND artifact_key = ? AND is_active = 1",
            (str(op.kind), op.key),
        ).fetchall()
        deactivated_revs = [str(r["revision_id"]) for r in prior_rows]
        if deactivated_revs:
            conn.execute(
                "UPDATE artifacts SET is_active = 0 "
                "WHERE kind = ? AND artifact_key = ? AND is_active = 1",
                (str(op.kind), op.key),
            )
            placeholders = ", ".join("?" for _ in deactivated_revs)
            conn.execute(
                f"DELETE FROM wave_pinned_revisions "
                f"WHERE revision_id IN ({placeholders}) "
                "AND wave_id IN (SELECT wave_id FROM waves WHERE status = 'OPEN')",
                deactivated_revs,
            )
    is_active = 0 if policy.mutability == "append_only" else 1
    manifest = None
    payload_json: str | None
    if op.payload is not None and op.kind in DECOMPOSABLE_KINDS:
        manifest, payload_json, _ = deconstruct_to_merkle(
            conn,
            op.revision_id,
            op.kind,
            op.payload,
            write_lookup=False,
            logical_content_sha256=op.content_sha256,
        )
    else:
        payload_json = (
            dumps_jcs_bytes(op.payload).decode("utf-8") if op.payload is not None else None
        )
    prov_json = op.input_provenance.model_dump_json() if op.input_provenance is not None else None
    try:
        conn.execute(
            """
            INSERT INTO artifacts (
                revision_id, kind, artifact_key, wave_id, run_id, parent_rev_id,
                content_sha256, payload_json, input_provenance_json, attachment_ref,
                metadata_json, is_active, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                op.revision_id,
                str(op.kind),
                op.key,
                op.wave_id,
                op.run_id,
                op.parent_rev_id,
                op.content_sha256,
                payload_json,
                prov_json,
                attachment_ref,
                op.metadata.model_dump_json(),
                is_active,
                now_iso,
            ),
        )
    except sqlite3.IntegrityError as exc:
        raise OpenDVError(
            f"Artifact write conflict on '{op.revision_id}' ({op.kind}:{op.key}): {exc}",
            error_code=ErrorCode.REVISION_CONFLICT,
        ) from exc
    if manifest is not None:
        try:
            write_entity_lookup(conn, op.revision_id, manifest)
        except sqlite3.IntegrityError as exc:
            raise OpenDVError(
                f"Failed to index Merkle entity_lookup for '{op.revision_id}': {exc}",
                error_code=ErrorCode.INTERNAL_SERVER_ERROR,
                context={"revision_id": op.revision_id, "reason": "SQLITE_CORRUPT"},
            ) from exc
    return deactivated_revs


def apply_wave_pins(
    conn: sqlite3.Connection,
    pins: Sequence[WavePinOp],
    *,
    replace_wave_id: str | None = None,
    skip_open_revs: set[str] | frozenset[str] = frozenset(),
) -> None:
    """Upsert wave_pinned_revisions rows, replacing wave pins on seal and skipping stale ones."""
    if replace_wave_id is not None:
        conn.execute("DELETE FROM wave_pinned_revisions WHERE wave_id = ?", (replace_wave_id,))
    for pin in pins:
        if skip_open_revs and pin.wave_id != replace_wave_id and pin.revision_id in skip_open_revs:
            continue
        try:
            conn.execute(
                """
                INSERT INTO wave_pinned_revisions (wave_id, revision_id, role, source_id)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(wave_id, revision_id, role) DO UPDATE SET
                    source_id = excluded.source_id
                """,
                (pin.wave_id, pin.revision_id, pin.role, pin.source_id),
            )
        except sqlite3.IntegrityError as exc:
            raise OpenDVError(
                f"Cannot pin revision '{pin.revision_id}' to wave '{pin.wave_id}': {exc}",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            ) from exc


def apply_project_head_updates(
    conn: sqlite3.Connection,
    project_id: str,
    changeset: ProjectChangeSet,
    derived_heads: ProjectHeadUpdate | None,
    *,
    next_epoch: int,
    now_iso: str,
) -> None:
    """Apply caller + derived project pointer updates and source head pointers."""
    update_cols: list[str] = []
    update_vals: list[Any] = []
    scalar_map = {
        "open_wave_id": "open_wave_id",
        "latest_sealed_wave_id": "latest_sealed_wave_id",
        "active_ontology_rev_id": "active_ontology_rev_id",
        "active_vault_ir_rev_id": "active_vault_ir_rev_id",
    }
    for patch in (changeset.project_updates, derived_heads):
        if patch is None:
            continue
        for src_id, (prof_rev, doc_rev) in patch.source_head_updates.items():
            conn.execute(
                "UPDATE sources SET active_profile_rev_id = ?, active_doc_map_rev_id = ? "
                "WHERE source_id = ?",
                (prof_rev, doc_rev, src_id),
            )
        for fname in patch.model_fields_set - {"source_head_updates"}:
            if fname == "domain_namespace" and patch.domain_namespace is not None:
                try:
                    validate_domain_namespace(patch.domain_namespace)
                except ValueError as exc:
                    raise OpenDVError(
                        str(exc), error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT
                    ) from exc
                update_cols.append("domain_namespace = ?")
                update_vals.append(patch.domain_namespace)
            elif fname == "settings_snapshot" and patch.settings_snapshot is not None:
                update_cols.append("settings_snapshot_json = ?")
                update_vals.append(patch.settings_snapshot.model_dump_json())
            elif fname in scalar_map:
                update_cols.append(f"{scalar_map[fname]} = ?")
                update_vals.append(getattr(patch, fname))

    update_cols.extend(["lease_fence_epoch = ?", "updated_at = ?"])
    update_vals.extend([next_epoch, now_iso, project_id])
    conn.execute(
        f"UPDATE projects SET {', '.join(update_cols)} WHERE project_id = ?",
        update_vals,
    )

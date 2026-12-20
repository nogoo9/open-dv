"""Pure SQL read, pagination, and integrity-verification helpers for `project.sqlite`."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final, cast

from pydantic import TypeAdapter, ValidationError

from opendv.models._security_guards import ARCHIVE_STREAM_CHUNK_BYTES, safe_open_no_follow
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.json_hasher import CanonicalizationError, dumps_jcs_bytes, loads_jcs, sha256_jcs
from opendv.models.project import ProjectSettingsSnapshot, RevisionMetadata
from opendv.models.project_spi import (
    ARTIFACT_KIND_POLICIES,
    ArtifactEnvelope,
    ArtifactKind,
    ArtifactPage,
    InputProvenance,
    ProjectVerifyReport,
    ProjectView,
    WavePinOp,
    WavePinRole,
    WaveRecord,
)
from opendv.models.sources import SourceStatus, SourceSummary
from opendv.project.stores._sqlite_merkle import (
    DECOMPOSABLE_KINDS,
    hydrate_from_merkle,
    is_merkle_manifest_dict,
    verify_entity_blobs_stream,
    verify_merkle_manifest_lookup,
)
from opendv.project.stores._sqlite_merkle import (
    list_artifacts_page as _list_artifacts_page_impl,
)
from opendv.project.stores._sqlite_merkle_blobs import verify_merkle_fast_batch
from opendv.project.stores._sqlite_mutations import resolve_attachment_path

_INT_LIST_ADAPTER: Final[TypeAdapter[list[int]]] = TypeAdapter(list[int])
_DICT_INT_LIST_ADAPTER: Final[TypeAdapter[dict[str, list[int]]]] = TypeAdapter(dict[str, list[int]])


def require_active_project_row(conn: sqlite3.Connection, project_id: str) -> sqlite3.Row:
    """Fetch projects row asserting existence and deleting_at IS NULL."""
    row = conn.execute(
        "SELECT * FROM projects WHERE project_id = ?",
        (project_id,),
    ).fetchone()
    if row is None or row["deleting_at"] is not None:
        raise OpenDVError(
            f"Project '{project_id}' not found.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    return cast(sqlite3.Row, row)


def row_to_wave_record(row: sqlite3.Row) -> WaveRecord:
    """Convert a SQLite waves row to WaveRecord."""
    frozen_raw = row["frozen_consent_json"]
    frozen = (
        _DICT_INT_LIST_ADAPTER.validate_json(str(frozen_raw))
        if frozen_raw is not None
        else None
    )
    return WaveRecord(
        wave_id=str(row["wave_id"]),
        wave_number=int(row["wave_number"]),
        status=cast(Any, str(row["status"])),
        certification_status=cast(Any, row["certification_status"]),
        ontology_rev_id=str(row["ontology_rev_id"]) if row["ontology_rev_id"] is not None else None,
        active_vault_ir_rev_id=(
            str(row["active_vault_ir_rev_id"])
            if row["active_vault_ir_rev_id"] is not None
            else None
        ),
        evolution_lock_rev_id=(
            str(row["evolution_lock_rev_id"])
            if row["evolution_lock_rev_id"] is not None
            else None
        ),
        frozen_source_consent=frozen,
        sealed_at=str(row["sealed_at"]) if row["sealed_at"] is not None else None,
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def row_to_artifact_envelope(
    row: sqlite3.Row,
    *,
    include_payload: bool,
    include_manifest: bool = False,
    conn: sqlite3.Connection | None = None,
) -> ArtifactEnvelope:
    """Convert a SQLite artifacts row to ArtifactEnvelope (rehydrating Merkle manifests)."""
    rev_id = str(row["revision_id"])
    try:
        kind = ArtifactKind(str(row["kind"]))
        raw_payload = row["payload_json"]
        if include_payload and raw_payload is not None:
            parsed = loads_jcs(str(raw_payload))
            if (
                kind in DECOMPOSABLE_KINDS
                and is_merkle_manifest_dict(parsed)
                and not include_manifest
            ):
                if conn is None:
                    raise OpenDVError(
                        f"Connection required to hydrate Merkle artifact '{rev_id}'.",
                        error_code=ErrorCode.INTERNAL_SERVER_ERROR,
                    )
                payload: dict[str, Any] | None = hydrate_from_merkle(conn, rev_id, parsed)
            else:
                payload = parsed
        else:
            payload = None
        raw_prov = row["input_provenance_json"]
        prov = (
            InputProvenance.model_validate_json(str(raw_prov))
            if raw_prov is not None
            else None
        )
        meta = RevisionMetadata.model_validate_json(str(row["metadata_json"]))
    except (json.JSONDecodeError, CanonicalizationError, OverflowError, ValueError) as exc:
        raise OpenDVError(
            f"Corrupt artifact metadata for '{rev_id}': {exc}",
            error_code=ErrorCode.INTERNAL_SERVER_ERROR,
            context={"revision_id": rev_id, "reason": "SQLITE_CORRUPT"},
        ) from exc
    return ArtifactEnvelope(
        revision_id=rev_id,
        kind=kind,
        key=str(row["artifact_key"]),
        wave_id=str(row["wave_id"]) if row["wave_id"] is not None else None,
        run_id=str(row["run_id"]) if row["run_id"] is not None else None,
        parent_rev_id=str(row["parent_rev_id"]) if row["parent_rev_id"] is not None else None,
        content_sha256=str(row["content_sha256"]),
        payload=payload,
        input_provenance=prov,
        attachment_ref=str(row["attachment_ref"]) if row["attachment_ref"] is not None else None,
        metadata=meta,
        is_active=bool(int(row["is_active"])),
        created_at=str(row["created_at"]),
    )


def read_project_view(conn: sqlite3.Connection, project_id: str) -> ProjectView:
    """Read full ProjectView from an open connection."""
    proj = require_active_project_row(conn, project_id)
    wave_rows = conn.execute("SELECT * FROM waves ORDER BY wave_number ASC").fetchall()
    locked_rows = conn.execute(
        """
        SELECT p.source_id, MIN(w.wave_number) AS min_wave_num
        FROM wave_pinned_revisions p
        JOIN waves w ON w.wave_id = p.wave_id
        WHERE p.source_id IS NOT NULL AND w.status = 'SEALED'
        GROUP BY p.source_id
        """
    ).fetchall()
    locked_map = {str(r["source_id"]): f"wave-{int(r['min_wave_num'])}" for r in locked_rows}

    src_rows = conn.execute(
        "SELECT source_id, kind, uri_or_filename, status, table_count, page_count, "
        "attached_at, approved_scan_pages_json, connector_config_json "
        "FROM sources ORDER BY attached_at ASC, source_id ASC"
    ).fetchall()
    try:
        sources: list[SourceSummary] = []
        for sr in src_rows:
            sid = str(sr["source_id"])
            raw_pages = int(sr["page_count"])
            sources.append(
                SourceSummary(
                    source_id=sid,
                    kind=str(sr["kind"]),
                    uri_or_filename=str(sr["uri_or_filename"]),
                    status=cast(SourceStatus, str(sr["status"])),
                    table_count=int(sr["table_count"]),
                    page_count=raw_pages if raw_pages > 0 else None,
                    attached_at=str(sr["attached_at"]),
                    locked_in_wave=locked_map.get(sid),
                    approved_scan_pages=_INT_LIST_ADAPTER.validate_json(
                        str(sr["approved_scan_pages_json"])
                    ),
                    connector_config=json.loads(str(sr["connector_config_json"])),
                )
            )

        return ProjectView(
            project_id=str(proj["project_id"]),
            domain_namespace=str(proj["domain_namespace"]),
            settings_snapshot=ProjectSettingsSnapshot.model_validate_json(
                str(proj["settings_snapshot_json"])
            ),
            open_wave_id=str(proj["open_wave_id"]) if proj["open_wave_id"] is not None else None,
            latest_sealed_wave_id=(
                str(proj["latest_sealed_wave_id"])
                if proj["latest_sealed_wave_id"] is not None
                else None
            ),
            active_ontology_rev_id=(
                str(proj["active_ontology_rev_id"])
                if proj["active_ontology_rev_id"] is not None
                else None
            ),
            active_vault_ir_rev_id=(
                str(proj["active_vault_ir_rev_id"])
                if proj["active_vault_ir_rev_id"] is not None
                else None
            ),
            lease_fence_epoch=int(proj["lease_fence_epoch"]),
            waves=[row_to_wave_record(wr) for wr in wave_rows],
            sources=sources,
            created_at=str(proj["created_at"]),
            updated_at=str(proj["updated_at"]),
        )
    except (ValidationError, ValueError) as exc:
        raise OpenDVError(
            f"Corrupt project metadata for '{project_id}': {exc}",
            error_code=ErrorCode.INTERNAL_SERVER_ERROR,
            context={"project_id": project_id, "reason": "SQLITE_CORRUPT"},
        ) from exc


def read_wave_pins(conn: sqlite3.Connection, project_id: str, wave_id: str) -> list[WavePinOp]:
    """Read all pinned revisions for wave_id, verifying project and wave exist."""
    require_active_project_row(conn, project_id)
    exists = conn.execute("SELECT 1 FROM waves WHERE wave_id = ?", (wave_id,)).fetchone()
    if exists is None:
        raise OpenDVError(
            f"Wave '{wave_id}' not found in project '{project_id}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    rows = conn.execute(
        """
        SELECT wave_id, revision_id, role, source_id
        FROM wave_pinned_revisions
        WHERE wave_id = ?
        ORDER BY role ASC, revision_id ASC
        """,
        (wave_id,),
    ).fetchall()
    return [
        WavePinOp(
            wave_id=str(r["wave_id"]),
            revision_id=str(r["revision_id"]),
            role=cast(WavePinRole, str(r["role"])),
            source_id=str(r["source_id"]) if r["source_id"] is not None else None,
        )
        for r in rows
    ]


def read_artifact(
    conn: sqlite3.Connection,
    project_id: str,
    *,
    revision_id: str | None = None,
    kind: ArtifactKind | None = None,
    key: str | None = None,
    include_payload: bool = True,
    include_manifest: bool = False,
) -> ArtifactEnvelope:
    """Fetch a single ArtifactEnvelope by revision_id or active (kind, key)."""
    require_active_project_row(conn, project_id)
    if revision_id is not None:
        row = conn.execute(
            "SELECT * FROM artifacts WHERE revision_id = ?",
            (revision_id,),
        ).fetchone()
    else:
        if kind is None or key is None:
            raise OpenDVError(
                "get_artifact requires revision_id or both kind and key.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        policy = ARTIFACT_KIND_POLICIES[kind]
        if policy.mutability == "append_only":
            raise OpenDVError(
                f"Append-only kind '{kind}' requires revision_id or list_artifacts.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        row = conn.execute(
            "SELECT * FROM artifacts WHERE kind = ? AND artifact_key = ? AND is_active = 1",
            (str(kind), key),
        ).fetchone()
    if row is None:
        raise OpenDVError(
            "Requested artifact revision not found.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    return row_to_artifact_envelope(
        row, include_payload=include_payload, include_manifest=include_manifest, conn=conn
    )


def list_artifacts_page(
    conn: sqlite3.Connection,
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
    """Query a cursor-paginated slice of artifacts via `_sqlite_merkle`."""
    return _list_artifacts_page_impl(
        conn,
        project_id,
        kind=kind,
        wave_id=wave_id,
        run_id=run_id,
        is_active_only=is_active_only,
        cursor=cursor,
        limit=limit,
        include_payload=include_payload,
        include_manifest=include_manifest,
        row_to_envelope=row_to_artifact_envelope,
    )


def _hash_attachment_stream(
    proj_dir: Path,
    attachment_ref: str,
    stop_roots: Sequence[Path],
) -> str:
    target = resolve_attachment_path(proj_dir, attachment_ref, stop_roots)
    if not target.is_file():
        raise OpenDVError(
            f"Missing binary attachment '{attachment_ref}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    fd = safe_open_no_follow(target, os.O_RDONLY, stop_roots=stop_roots)
    hasher = hashlib.sha256()
    with os.fdopen(fd, "rb") as stream:
        while chunk := stream.read(ARCHIVE_STREAM_CHUNK_BYTES):
            hasher.update(chunk)
    return hasher.hexdigest()


def verify_project_db(
    conn: sqlite3.Connection,
    project_id: str,
    proj_dir: Path,
    stop_roots: Sequence[Path],
    *,
    deep_verify: bool = False,
) -> ProjectVerifyReport:
    """Run SQLite integrity, FK, wave invariant, Merkle JCS, and binary attachment checks."""
    proj = require_active_project_row(conn, project_id)
    errors: list[str] = []

    ic_pragma = "PRAGMA integrity_check" if deep_verify else "PRAGMA quick_check"
    prev_mmap = conn.execute("PRAGMA mmap_size").fetchone() if not deep_verify else None
    if not deep_verify:
        conn.execute("PRAGMA mmap_size = 268435456")
    try:
        ic_rows = conn.execute(ic_pragma).fetchall()
        integrity_ok = len(ic_rows) == 1 and str(ic_rows[0][0]).lower() == "ok"
        if not integrity_ok:
            errors.extend(f"{ic_pragma}: {r[0]}" for r in ic_rows)

        fk_queries = (
            ("PRAGMA foreign_key_check",)
            if deep_verify
            else (
                "PRAGMA foreign_key_check(wave_pinned_revisions)",
                "PRAGMA foreign_key_check(artifacts)",
            )
        )
        fk_rows = [r for q in fk_queries for r in conn.execute(q).fetchall()]
        if fk_rows:
            integrity_ok = False
            errors.extend(
                f"PRAGMA foreign_key_check table={r[0]} rowid={r[1]} target={r[2]}" for r in fk_rows
            )

        waves = [row_to_wave_record(r) for r in conn.execute("SELECT * FROM waves").fetchall()]
        open_waves = [w for w in waves if w.status == "OPEN"]
        if len(open_waves) > 1:
            errors.append(f"Multiple OPEN waves found: {[w.wave_id for w in open_waves]}")
        wave_by_id = {w.wave_id: w for w in waves}
        for w in waves:
            if w.status == "SEALED" and w.certification_status != "CERTIFIED":
                errors.append(
                    f"SEALED wave '{w.wave_id}' has invalid "
                    f"certification_status={w.certification_status!r}"
                )
        if proj["open_wave_id"] is not None:
            ow = wave_by_id.get(str(proj["open_wave_id"]))
            if ow is None or ow.status != "OPEN":
                errors.append(
                    f"open_wave_id '{proj['open_wave_id']}' does not point to an OPEN wave"
                )
        if proj["latest_sealed_wave_id"] is not None:
            sw = wave_by_id.get(str(proj["latest_sealed_wave_id"]))
            if sw is None or sw.status != "SEALED":
                errors.append(
                    f"latest_sealed_wave_id '{proj['latest_sealed_wave_id']}' is not SEALED"
                )

        pins_count_row = conn.execute("SELECT COUNT(*) FROM wave_pinned_revisions").fetchone()
        checked_pins = int(pins_count_row[0]) if pins_count_row is not None else 0

        checked_revisions = 0
        checked_attachments = 0
        merkle_rev_ids: set[str] = set()
        artifact_rev_ids: set[str] = set()
        fast_merkle_candidates: list[tuple[str, ArtifactKind, str, str]] = []
        for ar in conn.execute("SELECT * FROM artifacts ORDER BY seq_id ASC"):
            checked_revisions += 1
            rev_id = str(ar["revision_id"])
            artifact_rev_ids.add(rev_id)
            try:
                kind = ArtifactKind(str(ar["kind"]))
            except ValueError:
                errors.append(f"Artifact '{rev_id}' has unknown kind {ar['kind']!r}")
                continue
            policy = ARTIFACT_KIND_POLICIES[kind]
            if policy.is_binary:
                checked_attachments += 1
                ref = ar["attachment_ref"]
                if ref is None:
                    errors.append(f"Binary artifact '{rev_id}' has attachment_ref=None")
                    continue
                try:
                    digest = _hash_attachment_stream(proj_dir, str(ref), stop_roots)
                    if digest != str(ar["content_sha256"]):
                        errors.append(
                            f"Attachment SHA-256 mismatch for '{rev_id}': "
                            f"expected {ar['content_sha256']}, got {digest}"
                        )
                except (OpenDVError, OSError) as exc:
                    errors.append(f"Attachment check failed for '{rev_id}': {exc}")
            else:
                raw_payload = ar["payload_json"]
                if raw_payload is None:
                    errors.append(f"JSON artifact '{rev_id}' has payload_json=None")
                    continue
                raw_str = str(raw_payload)
                if (
                    not deep_verify
                    and kind in DECOMPOSABLE_KINDS
                    and raw_str.startswith(
                        f'{{"artifact_kind":"{kind}","envelope_version":"merkle_v1","header":'
                    )
                ):
                    merkle_rev_ids.add(rev_id)
                    fast_merkle_candidates.append(
                        (rev_id, kind, str(ar["content_sha256"]), raw_str)
                    )
                    continue
                try:
                    parsed = loads_jcs(raw_str)
                    if kind in DECOMPOSABLE_KINDS and is_merkle_manifest_dict(parsed):
                        merkle_rev_ids.add(rev_id)
                        if deep_verify and dumps_jcs_bytes(parsed) != raw_str.encode("utf-8"):
                            errors.append(f"Non-canonical Merkle manifest JCS for '{rev_id}'")
                        errors.extend(
                            verify_merkle_manifest_lookup(
                                conn,
                                rev_id,
                                kind,
                                parsed,
                                expected_logical_sha=str(ar["content_sha256"]),
                            )
                        )
                    else:
                        digest = sha256_jcs(parsed)
                        if digest != str(ar["content_sha256"]):
                            errors.append(
                                f"JCS SHA-256 mismatch for '{rev_id}': "
                                f"expected {ar['content_sha256']}, got {digest}"
                            )
                except (
                    json.JSONDecodeError,
                    CanonicalizationError,
                    OverflowError,
                    ValueError,
                ) as exc:
                    errors.append(f"JCS verification failed for '{rev_id}': {exc}")

        if deep_verify:
            for lrow in conn.execute("SELECT DISTINCT revision_id FROM entity_lookup"):
                lrev = str(lrow["revision_id"])
                if lrev not in merkle_rev_ids:
                    errors.append(f"entity_lookup references non-merkle revision '{lrev}'")
            errors.extend(verify_entity_blobs_stream(conn, deep_verify=True))
        else:
            fast_errs, fk_failed = verify_merkle_fast_batch(
                conn, fast_merkle_candidates, merkle_rev_ids, artifact_rev_ids
            )
            errors.extend(fast_errs)
            if fk_failed:
                integrity_ok = False
    finally:
        if prev_mmap is not None:
            conn.execute(f"PRAGMA mmap_size = {int(prev_mmap[0])}")

    return ProjectVerifyReport(
        project_id=project_id,
        ok=len(errors) == 0,
        integrity_ok=integrity_ok,
        checked_revisions=checked_revisions,
        checked_attachments=checked_attachments,
        checked_pins=checked_pins,
        errors=errors,
    )

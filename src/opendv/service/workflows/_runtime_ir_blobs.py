"""Layer-4 content-addressed JCS blob compaction and hydration for runtime IR snapshots."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any, Literal

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.json_hasher import CanonicalizationError, dumps_jcs_bytes, loads_jcs
from opendv.models.project_spi import RunStateRecord
from opendv.models.vault_ir import DraftVaultIR
from opendv.models.wire_dtos_vault import (
    AttemptSnapshotSpec,
    DraftPreviewRecord,
    draft_ir_snapshot_meta,
)
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore

_BLOB_RUN_PREFIX = "__ir_blob__:"


def _decode_runtime_blob(raw_json: str, expected_sha: str) -> dict[str, Any]:
    raw_bytes = raw_json.encode("utf-8")
    actual_sha = hashlib.sha256(raw_bytes).hexdigest()
    if actual_sha != expected_sha:
        raise OpenDVError(
            f"Runtime IR blob SHA-256 mismatch for '{expected_sha}': got '{actual_sha}'.",
            error_code=ErrorCode.INTERNAL_SERVER_ERROR,
            context={"reason": "runtime_ir_blob_corrupt"},
        )
    try:
        parsed = loads_jcs(raw_bytes)
    except (CanonicalizationError, ValueError) as exc:
        raise OpenDVError(
            f"Runtime IR blob JCS decode failed for '{expected_sha}': {exc}",
            error_code=ErrorCode.INTERNAL_SERVER_ERROR,
            context={"reason": "runtime_ir_blob_corrupt"},
        ) from exc
    if not isinstance(parsed, dict):
        raise OpenDVError(
            f"Runtime IR blob '{expected_sha}' payload must be a JSON object.",
            error_code=ErrorCode.INTERNAL_SERVER_ERROR,
            context={"reason": "runtime_ir_blob_corrupt"},
        )
    return parsed


def store_runtime_ir_blob(
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    payload: dict[str, Any],
    *,
    entity_kind: Literal["runtime_draft_ir", "runtime_certified_ir"],
    fallback_table: Literal["run_state_records", "run_draft_previews"],
    project_service: ProjectService | None = None,
    updated_at: str | None = None,
) -> str:
    """Persist payload once as canonical JCS (in `entity_blobs` or deduplicated runtime row)."""
    raw_bytes = dumps_jcs_bytes(payload)
    sha = hashlib.sha256(raw_bytes).hexdigest()
    if project_service is not None:
        try:
            project_service.put_entity_blob(
                project_id, sha, entity_kind, sha, raw_bytes, skip_canonical_reparse=True
            )
            return sha
        except OpenDVError as exc:
            if exc.error_code != ErrorCode.RESOURCE_NOT_FOUND:
                raise

    ts = updated_at or datetime.now(tz=UTC).isoformat()
    blob_key = f"{_BLOB_RUN_PREFIX}{sha}"
    raw_str = raw_bytes.decode("utf-8")
    if fallback_table == "run_draft_previews":
        runtime_store.upsert_draft_preview(project_id, blob_key, raw_str, updated_at=ts)
    else:
        runtime_store.upsert_run_state(
            RunStateRecord(
                project_id=project_id,
                run_id=blob_key,
                record_kind="attempt_snapshot",
                seq=0,
                attempt_id=sha,
                payload_json=raw_str,
                updated_at=ts,
            )
        )
    return sha


def load_runtime_ir_blob(
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    blob_sha256: str,
    *,
    project_service: ProjectService | None = None,
) -> dict[str, Any] | None:
    """Load and SHA-256 verify a runtime IR JCS blob from `entity_blobs` or runtime fallback."""
    if project_service is not None:
        found = project_service.get_entity_blob(project_id, blob_sha256)
        if found is not None:
            return found

    blob_key = f"{_BLOB_RUN_PREFIX}{blob_sha256}"
    rec = runtime_store.get_run_state(project_id, blob_key, "attempt_snapshot")
    if rec is not None:
        return _decode_runtime_blob(rec.payload_json, blob_sha256)
    raw_preview = runtime_store.get_draft_preview(project_id, blob_key)
    if raw_preview is not None:
        return _decode_runtime_blob(raw_preview, blob_sha256)
    return None


def compact_attempt_snapshot(
    snapshot: AttemptSnapshotSpec,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    *,
    project_service: ProjectService | None = None,
) -> AttemptSnapshotSpec:
    """Externalize `snapshot.draft_ir` into a deduplicated JCS blob and retain summary metadata."""
    if snapshot.draft_ir is None:
        return snapshot
    counts, summary = draft_ir_snapshot_meta(snapshot.draft_ir)
    merged_counts = snapshot.entity_counts or counts
    merged_summary = dict(summary)
    merged_summary.update(snapshot.summary_json)
    draft_sha = store_runtime_ir_blob(
        runtime_store,
        project_id,
        snapshot.draft_ir.model_dump(mode="json"),
        entity_kind="runtime_draft_ir",
        fallback_table="run_state_records",
        project_service=project_service,
    )
    merged_summary["draft_ir_sha256"] = draft_sha
    return snapshot.model_copy(
        update={
            "ir_sha256": snapshot.ir_sha256 or draft_sha,
            "draft_ir": None,
            "entity_counts": merged_counts,
            "summary_json": merged_summary,
        }
    )


def hydrate_attempt_snapshot(
    snapshot: AttemptSnapshotSpec,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    *,
    project_service: ProjectService | None = None,
) -> AttemptSnapshotSpec:
    """Rehydrate `snapshot.draft_ir` from content-addressed storage when compacted."""
    if snapshot.draft_ir is not None:
        return snapshot
    raw_sha = snapshot.summary_json.get("draft_ir_sha256")
    lookup_sha = raw_sha if isinstance(raw_sha, str) and raw_sha else snapshot.ir_sha256
    if not lookup_sha:
        return snapshot
    payload = load_runtime_ir_blob(
        runtime_store, project_id, lookup_sha, project_service=project_service
    )
    if payload is None:
        return snapshot
    return snapshot.model_copy(update={"draft_ir": DraftVaultIR.model_validate(payload)})


def compact_draft_preview(
    record: DraftPreviewRecord,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    *,
    project_service: ProjectService | None = None,
) -> DraftPreviewRecord:
    """Externalize `record.certified_ir` into a deduplicated JCS blob referenced by `ir_sha256`."""
    if record.certified_ir is None:
        return record
    ir_sha = store_runtime_ir_blob(
        runtime_store,
        project_id,
        record.certified_ir,
        entity_kind="runtime_certified_ir",
        fallback_table="run_draft_previews",
        project_service=project_service,
        updated_at=record.updated_at,
    )
    return record.model_copy(update={"certified_ir": None, "ir_sha256": ir_sha})


def hydrate_draft_preview(
    record: DraftPreviewRecord,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    *,
    project_service: ProjectService | None = None,
) -> DraftPreviewRecord:
    """Rehydrate `record.certified_ir` from `record.ir_sha256` when compacted."""
    if record.certified_ir is not None or not record.ir_sha256:
        return record
    payload = load_runtime_ir_blob(
        runtime_store, project_id, record.ir_sha256, project_service=project_service
    )
    if payload is None:
        return record
    return record.model_copy(update={"certified_ir": payload})


__all__ = [
    "compact_attempt_snapshot",
    "compact_draft_preview",
    "hydrate_attempt_snapshot",
    "hydrate_draft_preview",
    "load_runtime_ir_blob",
    "store_runtime_ir_blob",
]

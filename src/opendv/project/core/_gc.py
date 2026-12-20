"""Content-addressed `entity_blobs` access and runtime-root GC helpers for `ProjectService`."""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Sequence
from typing import Any

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.project.spi import ProjectStore, RuntimeCoordinationStore


def _extract_roots(obj: Any, roots: set[str]) -> None:
    if not isinstance(obj, dict):
        return
    ir_sha = obj.get("ir_sha256")
    if isinstance(ir_sha, str) and ir_sha:
        roots.add(ir_sha)
    summary = obj.get("summary_json")
    if isinstance(summary, dict):
        draft_sha = summary.get("draft_ir_sha256")
        if isinstance(draft_sha, str) and draft_sha:
            roots.add(draft_sha)


def collect_runtime_ir_roots(
    runtime_store: RuntimeCoordinationStore, project_id: str
) -> set[str]:
    """Collect live runtime `ir_sha256` and `draft_ir_sha256` roots for `project_id`."""
    roots_fn = getattr(runtime_store, "list_runtime_ir_roots", None)
    if callable(roots_fn):
        return set(roots_fn(project_id))
    roots: set[str] = set()
    for rec in runtime_store.list_run_states(project_id, "attempt_snapshot"):
        try:
            _extract_roots(json.loads(rec.payload_json), roots)
        except ValueError:
            continue
    for rec in runtime_store.list_run_states(project_id, "cegar_result"):
        try:
            parsed = json.loads(rec.payload_json)
        except ValueError:
            continue
        if isinstance(parsed, dict) and isinstance(parsed.get("attempts"), list):
            for snap in parsed["attempts"]:
                _extract_roots(snap, roots)
    return roots


def put_entity_blob_op(
    project_store: ProjectStore,
    project_id: str,
    entity_sha256: str,
    entity_kind: str,
    entity_key: str,
    jcs_bytes: bytes,
    *,
    skip_canonical_reparse: bool = False,
) -> None:
    """Delegate content-addressed `entity_blobs` write to `project_store` when supported."""
    put_fn = getattr(project_store, "put_entity_blob", None)
    if not callable(put_fn):
        raise OpenDVError(
            "Configured ProjectStore does not support entity_blobs writes.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    put_fn(
        project_id,
        entity_sha256,
        entity_kind,
        entity_key,
        jcs_bytes,
        skip_canonical_reparse=skip_canonical_reparse,
    )


def get_entity_blob_op(
    project_store: ProjectStore,
    project_id: str,
    entity_sha256: str,
    *,
    deep_verify: bool = False,
) -> dict[str, Any] | None:
    """Delegate content-addressed `entity_blobs` lookup to `project_store` when supported."""
    get_fn = getattr(project_store, "get_entity_blob", None)
    if not callable(get_fn):
        return None
    result = get_fn(project_id, entity_sha256, deep_verify=deep_verify)
    return result if isinstance(result, dict) else None


def gc_unpinned_blobs_op(
    project_store: ProjectStore,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    *,
    pinned_extra_sha256s: Sequence[str] = (),
) -> int:
    """Reap unpinned `entity_blobs` while preserving active runtime preview and attempt roots."""
    gc_fn = getattr(project_store, "gc_unpinned_blobs", None)
    if not callable(gc_fn):
        return 0
    runtime_roots = collect_runtime_ir_roots(runtime_store, project_id)
    merged_roots = runtime_roots | {s for s in pinned_extra_sha256s if s}
    return int(gc_fn(project_id, pinned_extra_sha256s=merged_roots))


def iter_entity_blobs_for_revisions_op(
    project_store: ProjectStore,
    project_id: str,
    revision_ids: Iterable[str],
) -> Iterator[tuple[str, str, str, bytes]]:
    """Delegate streaming deduplicated `entity_blobs` reads when supported by store."""
    iter_fn = getattr(project_store, "iter_entity_blobs_for_revisions", None)
    if not callable(iter_fn):
        return
    yield from iter_fn(project_id, revision_ids)


__all__ = [
    "collect_runtime_ir_roots",
    "gc_unpinned_blobs_op",
    "get_entity_blob_op",
    "iter_entity_blobs_for_revisions_op",
    "put_entity_blob_op",
]

"""Unified `core.project_glossary` (`PinnedGlossaryRevision`) helpers over ProjectService."""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding_ext import PinnedGlossaryRevision
from opendv.models.json_hasher import sha256_jcs
from opendv.models.project import ProjectState, RevisionMetadata
from opendv.models.project_spi import (
    ArtifactEnvelope,
    ArtifactKind,
    ArtifactWriteOp,
    CommitResult,
    ProjectChangeSet,
)
from opendv.project.core.service import ProjectService
from opendv.service._mcp_ports import resolve_commit_lease_context

_PIN_VERSION_RE = re.compile(r"^v(\d+)$")


def ensure_no_active_lease(
    project_service: ProjectService,
    project_id: str,
) -> None:
    """Raise PROJECT_JOB_ACTIVE if project_id currently holds an active lease."""
    active = project_service.list_leases(project_id)
    if active:
        raise OpenDVError(
            f"Project '{project_id}' has an active lease ({active[0].lease_kind}).",
            error_code=ErrorCode.PROJECT_JOB_ACTIVE,
        )


def list_pinned_glossary_envelopes(
    project_service: ProjectService,
    project_id: str,
) -> list[ArtifactEnvelope]:
    """List all `core.project_glossary` artifact envelopes in chronological order."""
    items: list[ArtifactEnvelope] = []
    cursor: str | None = None
    while True:
        page = project_service.list_artifacts(
            project_id,
            kind=ArtifactKind.PROJECT_GLOSSARY,
            is_active_only=False,
            cursor=cursor,
            limit=200,
            include_payload=True,
        )
        items.extend(page.items)
        if page.next_cursor is None:
            return items
        cursor = page.next_cursor


def list_pinned_glossaries(
    project_service: ProjectService,
    project_id: str,
) -> list[PinnedGlossaryRevision]:
    """List all PinnedGlossaryRevision payloads in deterministic chronological order."""
    return [
        PinnedGlossaryRevision.model_validate(env.payload)
        for env in list_pinned_glossary_envelopes(project_service, project_id)
        if env.payload is not None
    ]


def get_latest_pinned_glossary(
    project_service: ProjectService,
    project_id: str,
) -> PinnedGlossaryRevision | None:
    """Return the most recent PinnedGlossaryRevision (active or cleared), or None."""
    pins = list_pinned_glossaries(project_service, project_id)
    return pins[-1] if pins else None


def get_active_glossary(
    project_service: ProjectService,
    project_id: str,
) -> PinnedGlossaryRevision | None:
    """Return the most recent PinnedGlossaryRevision only when it is active."""
    latest = get_latest_pinned_glossary(project_service, project_id)
    return latest if latest is not None and latest.active else None


def _extract_version_key(entry: ArtifactEnvelope | Mapping[str, Any]) -> str:
    if isinstance(entry, ArtifactEnvelope):
        return entry.key.removeprefix("pinned:").strip()
    return str(entry.get("rev_key", "")).removeprefix("pinned:").strip()


def next_pinned_glossary_key(
    entries: Sequence[ArtifactEnvelope | Mapping[str, Any]],
) -> tuple[str, str | None, str | None]:
    """Return (next_vNNNN_key, latest_revision_id, latest_active_glossary_sha256)."""
    if not entries:
        return ("v0001", None, None)

    max_num = 0
    for entry in entries:
        match = _PIN_VERSION_RE.fullmatch(_extract_version_key(entry))
        if match is not None:
            max_num = max(max_num, int(match.group(1)))

    latest = entries[-1]
    if isinstance(latest, ArtifactEnvelope):
        latest_rev_id = latest.revision_id or None
        payload: Any = latest.payload
    else:
        latest_rev_id = str(latest.get("revision_id") or "") or None
        payload = latest.get("payload")

    latest_sha: str | None = None
    if isinstance(payload, PinnedGlossaryRevision):
        latest_sha = payload.glossary_sha256 if payload.active else None
    elif isinstance(payload, Mapping) and payload.get("active", True) is not False:
        raw_sha = payload.get("glossary_sha256")
        if isinstance(raw_sha, str) and raw_sha:
            latest_sha = raw_sha

    next_num = max(max_num + 1, len(entries) + 1)
    return (f"v{next_num:04d}", latest_rev_id, latest_sha)


def build_pinned_glossary_write(
    pinned: PinnedGlossaryRevision,
    *,
    parent_rev_id: str | None,
    metadata: RevisionMetadata,
) -> ArtifactWriteOp:
    """Build monotonic ArtifactWriteOp for a `core.project_glossary` revision."""
    v_key = pinned.rev_key.strip()
    payload = pinned.model_dump(mode="json")
    return ArtifactWriteOp(
        revision_id=f"rev-pin-{v_key}-{uuid.uuid4().hex[:8]}",
        kind=ArtifactKind.PROJECT_GLOSSARY,
        key=v_key,
        parent_rev_id=parent_rev_id,
        content_sha256=sha256_jcs(payload),
        payload=payload,
        metadata=metadata,
        deactivate_prior_active=False,
    )


def commit_pinned_glossary_op(
    project_service: ProjectService,
    project_id: str,
    pinned: PinnedGlossaryRevision,
    *,
    parent_rev_id: str | None,
    metadata: RevisionMetadata,
    require_no_active_lease: bool = False,
    run_id: str | None = None,
    expected_lease_epoch: int | None = None,
) -> tuple[str, CommitResult]:
    """Commit a `core.project_glossary` revision under caller's project_lock."""
    if require_no_active_lease:
        ensure_no_active_lease(project_service, project_id)
    eff_epoch, eff_holder = resolve_commit_lease_context(
        project_service,
        project_id,
        run_id=run_id,
        expected_lease_epoch=expected_lease_epoch,
    )
    op = build_pinned_glossary_write(pinned, parent_rev_id=parent_rev_id, metadata=metadata)
    res = project_service.commit_changeset(
        ProjectChangeSet(
            project_id=project_id,
            required_lease_epoch=eff_epoch,
            artifact_writes=[op],
        ),
        holder_run_id=eff_holder,
    )
    return op.revision_id, res


def save_pinned_glossary(
    project_service: ProjectService,
    project_id: str,
    pinned: PinnedGlossaryRevision,
    *,
    parent_rev_id: str | None,
    metadata: RevisionMetadata | None = None,
    require_no_active_lease: bool = True,
) -> str:
    """Persist an immutable `vNNNN` `core.project_glossary` revision via ProjectService."""
    meta = metadata or RevisionMetadata(
        actor="human",
        reason="approve_glossary",
        base_revision_id=parent_rev_id,
    )
    with project_service.project_lock(project_id):
        rev_id, _ = commit_pinned_glossary_op(
            project_service,
            project_id,
            pinned,
            parent_rev_id=parent_rev_id,
            metadata=meta,
            require_no_active_lease=require_no_active_lease,
        )
    return rev_id


def confirm_imported_glossary_rev(
    project_service: ProjectService,
    project_id: str,
    *,
    expected_glossary_sha256: str,
    confirmed_by: str,
    require_no_active_lease: bool = True,
) -> PinnedGlossaryRevision:
    """Append immutable v{N+1:04d} local_steward_pinned revision from latest pin."""
    actor = confirmed_by.strip()
    if not actor:
        raise OpenDVError(
            "confirmed_by must not be blank.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )

    now_iso = datetime.now(tz=UTC).isoformat()
    with project_service.project_lock(project_id):
        if require_no_active_lease:
            ensure_no_active_lease(project_service, project_id)
        envs = list_pinned_glossary_envelopes(project_service, project_id)
        if not envs or envs[-1].payload is None:
            raise OpenDVError(
                f"No pinned_glossary revision found in project '{project_id}'.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        latest_env = envs[-1]
        latest_pin = PinnedGlossaryRevision.model_validate(latest_env.payload)
        if not latest_pin.active:
            raise OpenDVError(
                f"Latest glossary in project '{project_id}' was cleared and cannot be confirmed.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        if expected_glossary_sha256.strip().lower() != latest_pin.glossary_sha256.lower():
            raise OpenDVError(
                f"Expected glossary_sha256 mismatch for project '{project_id}'.",
                error_code=ErrorCode.REVISION_CONFLICT,
            )
        next_key, parent_rev_id, _ = next_pinned_glossary_key(envs)
        confirmed_pin = PinnedGlossaryRevision(
            rev_key=next_key,
            glossary_sha256=latest_pin.glossary_sha256,
            parent_sha256=latest_pin.glossary_sha256,
            approved_by=actor,
            approved_at_utc=now_iso,
            provenance="local_steward_pinned",
            yaml_text=latest_pin.yaml_text,
            term_count=latest_pin.term_count,
            label=latest_pin.label,
            active=True,
        )
        meta = RevisionMetadata(
            actor="human",
            reason="confirm_imported_glossary",
            base_revision_id=parent_rev_id,
        )
        commit_pinned_glossary_op(
            project_service,
            project_id,
            confirmed_pin,
            parent_rev_id=parent_rev_id,
            metadata=meta,
            require_no_active_lease=False,
        )
        return confirmed_pin


def has_pinned_glossary_workflow(
    project_service: ProjectService,
    project_id: str,
    *,
    domain_mode: str = "fibo",
) -> bool:
    """Return True when the active glossary revision requires Phase-B grounding."""
    envs = list_pinned_glossary_envelopes(project_service, project_id)
    if not envs or envs[-1].payload is None:
        return False
    latest = PinnedGlossaryRevision.model_validate(envs[-1].payload)
    if not latest.active:
        return False
    if domain_mode != "fibo":
        return True
    reason = str(envs[-1].metadata.reason or "").strip()
    return reason != "project_glossary:set"


def with_glossary_head(
    state: ProjectState, glossary: PinnedGlossaryRevision | None
) -> ProjectState:
    """Return state with active glossary sha256/label populated from latest glossary revision."""
    active = glossary if glossary is not None and glossary.active else None
    return state.model_copy(
        update={
            "active_glossary_sha256": active.glossary_sha256 if active is not None else None,
            "active_glossary_label": active.label if active is not None else None,
        }
    )


__all__ = [
    "build_pinned_glossary_write",
    "commit_pinned_glossary_op",
    "confirm_imported_glossary_rev",
    "ensure_no_active_lease",
    "get_active_glossary",
    "get_latest_pinned_glossary",
    "has_pinned_glossary_workflow",
    "list_pinned_glossaries",
    "list_pinned_glossary_envelopes",
    "next_pinned_glossary_key",
    "save_pinned_glossary",
    "with_glossary_head",
]

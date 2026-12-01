"""ProjectService helpers for pinned glossaries, staged drafts/patches, and catalog descriptions."""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding_ext import (
    CatalogDescriptionBundle,
    GlossaryDraftBundle,
    GlossaryPatchProposal,
    PinnedGlossaryRevision,
)
from opendv.models.json_hasher import sha256_jcs
from opendv.models.project import RevisionMetadata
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

PINNED_KEY_PREFIX = "pinned:"
DRAFT_ARTIFACT_KEY = "draft:active"
PATCH_ARTIFACT_KEY = "patch:active"
CATALOG_DESC_KEY_PREFIX = "catalog_desc:"


def _drain_glossary_artifacts(
    project_service: ProjectService,
    project_id: str,
    *,
    is_active_only: bool = False,
    include_payload: bool = True,
) -> list[ArtifactEnvelope]:
    items: list[ArtifactEnvelope] = []
    cursor: str | None = None
    while True:
        page = project_service.list_artifacts(
            project_id,
            kind=ArtifactKind.PROJECT_GLOSSARY,
            is_active_only=is_active_only,
            cursor=cursor,
            limit=200,
            include_payload=include_payload,
        )
        items.extend(page.items)
        if page.next_cursor is None:
            return items
        cursor = page.next_cursor


def _get_glossary_artifact_or_none(
    project_service: ProjectService,
    project_id: str,
    key: str,
    *,
    include_payload: bool = True,
) -> ArtifactEnvelope | None:
    try:
        return project_service.get_artifact(
            project_id,
            kind=ArtifactKind.PROJECT_GLOSSARY,
            key=key,
            include_payload=include_payload,
        )
    except OpenDVError as exc:
        if exc.error_code != ErrorCode.RESOURCE_NOT_FOUND:
            raise
        return None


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


def _commit_glossary_op_unlocked(
    project_service: ProjectService,
    project_id: str,
    *,
    key: str,
    revision_id: str,
    parent_rev_id: str | None,
    payload: dict[str, Any],
    metadata: RevisionMetadata,
    expected_revision_keys: Mapping[str, str | None] | None = None,
    require_no_active_lease: bool = False,
    run_id: str | None = None,
    expected_lease_epoch: int | None = None,
    deactivate_prior_active: bool = True,
) -> CommitResult:
    if require_no_active_lease:
        ensure_no_active_lease(project_service, project_id)
    eff_epoch, eff_holder = resolve_commit_lease_context(
        project_service,
        project_id,
        run_id=run_id,
        expected_lease_epoch=expected_lease_epoch,
    )
    op = ArtifactWriteOp(
        revision_id=revision_id,
        kind=ArtifactKind.PROJECT_GLOSSARY,
        key=key,
        parent_rev_id=parent_rev_id,
        content_sha256=sha256_jcs(payload),
        payload=payload,
        metadata=metadata,
        deactivate_prior_active=deactivate_prior_active,
    )
    return project_service.commit_changeset(
        ProjectChangeSet(
            project_id=project_id,
            required_lease_epoch=eff_epoch,
            expected_revisions=dict(expected_revision_keys or {}),
            artifact_writes=[op],
        ),
        holder_run_id=eff_holder,
    )


def check_expected_draft_sha256(
    current_payload: Mapping[str, Any] | None,
    expected_draft_sha256: str | None,
    *,
    rev_kind: Literal["staged_glossary_draft", "staged_glossary_patch"],
) -> None:
    """Validate optimistic-concurrency draft_sha256/patch_sha256 before overwriting staged row."""
    if expected_draft_sha256 is None:
        return
    clean_expected = expected_draft_sha256.strip().lower()
    if not clean_expected:
        raise OpenDVError(
            "expected_draft_sha256 must not be empty.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if current_payload is None or current_payload.get("_cleared") is True:
        raise OpenDVError(
            f"Cannot apply {rev_kind} CAS check: no existing active revision.",
            error_code=ErrorCode.REVISION_CONFLICT,
        )
    sha_field = "draft_sha256" if rev_kind == "staged_glossary_draft" else "patch_sha256"
    actual_sha = str(current_payload.get(sha_field) or "").strip().lower()
    if actual_sha != clean_expected:
        raise OpenDVError(
            f"{sha_field} mismatch (expected '{clean_expected}', got '{actual_sha}').",
            error_code=ErrorCode.REVISION_CONFLICT,
        )


def _extract_version_key(entry: ArtifactEnvelope | Mapping[str, Any]) -> str:
    if isinstance(entry, ArtifactEnvelope):
        raw = entry.key.removeprefix(PINNED_KEY_PREFIX).strip()
        return raw
    return str(entry.get("rev_key", "")).removeprefix(PINNED_KEY_PREFIX).strip()


def next_pinned_glossary_key(
    entries: Sequence[ArtifactEnvelope | Mapping[str, Any]],
) -> tuple[str, str | None, str | None]:
    """Return (next_vNNNN_key, latest_revision_id, latest_glossary_sha256)."""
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
        latest_sha = payload.glossary_sha256
    elif isinstance(payload, Mapping) and isinstance(payload.get("glossary_sha256"), str):
        latest_sha = str(payload["glossary_sha256"])

    next_num = max(max_num + 1, len(entries) + 1)
    return (f"v{next_num:04d}", latest_rev_id, latest_sha)


def list_pinned_glossary_envelopes(
    project_service: ProjectService,
    project_id: str,
) -> list[ArtifactEnvelope]:
    """List all pinned glossary artifact envelopes in deterministic chronological order."""
    return [
        env
        for env in _drain_glossary_artifacts(project_service, project_id, include_payload=True)
        if env.key.startswith(PINNED_KEY_PREFIX)
    ]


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
    """Return the most recent PinnedGlossaryRevision for project_id, or None."""
    pins = list_pinned_glossaries(project_service, project_id)
    return pins[-1] if pins else None


def save_pinned_glossary(
    project_service: ProjectService,
    project_id: str,
    pinned: PinnedGlossaryRevision,
    *,
    parent_rev_id: str | None,
    metadata: RevisionMetadata | None = None,
    require_no_active_lease: bool = True,
) -> str:
    """Persist an immutable pinned:vNNNN glossary revision via ProjectService."""
    v_key = pinned.rev_key.strip()
    art_key = f"{PINNED_KEY_PREFIX}{v_key}"
    rev_id = f"rev-pin-{v_key}-{uuid.uuid4().hex[:8]}"
    meta = metadata or RevisionMetadata(
        actor="human",
        reason="approve_glossary",
        base_revision_id=parent_rev_id,
    )
    with project_service.project_lock(project_id):
        _commit_glossary_op_unlocked(
            project_service,
            project_id,
            key=art_key,
            revision_id=rev_id,
            parent_rev_id=parent_rev_id,
            payload=pinned.model_dump(mode="json"),
            metadata=meta,
            require_no_active_lease=require_no_active_lease,
            deactivate_prior_active=False,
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
    """Append immutable v{N+1:04d} local_steward_pinned glossary revision from latest pin."""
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
        )
        meta = RevisionMetadata(
            actor="human",
            reason="confirm_imported_glossary",
            base_revision_id=parent_rev_id,
        )
        _commit_glossary_op_unlocked(
            project_service,
            project_id,
            key=f"{PINNED_KEY_PREFIX}{next_key}",
            revision_id=f"rev-pin-{next_key}-{uuid.uuid4().hex[:8]}",
            parent_rev_id=parent_rev_id,
            payload=confirmed_pin.model_dump(mode="json"),
            metadata=meta,
            require_no_active_lease=False,
            deactivate_prior_active=False,
        )
        return confirmed_pin


def _get_active_staged_model[ModelT: BaseModel](
    project_service: ProjectService,
    project_id: str,
    *,
    key: str,
    model_cls: type[ModelT],
) -> ModelT | None:
    env = _get_glossary_artifact_or_none(project_service, project_id, key, include_payload=True)
    if env is None or env.payload is None or env.payload.get("_cleared") is True:
        return None
    return model_cls.model_validate(env.payload)


def _save_staged_model(
    project_service: ProjectService,
    project_id: str,
    *,
    key: str,
    rev_prefix: str,
    rev_kind: Literal["staged_glossary_draft", "staged_glossary_patch"],
    model: BaseModel,
    metadata: RevisionMetadata,
    expected_draft_sha256: str | None = None,
    require_no_active_lease: bool = False,
    run_id: str | None = None,
    expected_lease_epoch: int | None = None,
) -> str:
    expected_key = f"{ArtifactKind.PROJECT_GLOSSARY}:{key}"
    rev_id = f"{rev_prefix}-{uuid.uuid4().hex[:10]}"
    with project_service.project_lock(project_id):
        if require_no_active_lease:
            ensure_no_active_lease(project_service, project_id)
        cur = _get_glossary_artifact_or_none(project_service, project_id, key, include_payload=True)
        check_expected_draft_sha256(
            cur.payload if cur is not None else None,
            expected_draft_sha256,
            rev_kind=rev_kind,
        )
        parent_rev_id = cur.revision_id if cur is not None else None
        _commit_glossary_op_unlocked(
            project_service,
            project_id,
            key=key,
            revision_id=rev_id,
            parent_rev_id=parent_rev_id,
            payload=model.model_dump(mode="json"),
            metadata=metadata,
            expected_revision_keys={expected_key: parent_rev_id},
            require_no_active_lease=False,
            run_id=run_id,
            expected_lease_epoch=expected_lease_epoch,
            deactivate_prior_active=True,
        )
    return rev_id


def _clear_staged_model(
    project_service: ProjectService,
    project_id: str,
    *,
    key: str,
    rev_prefix: str,
    reason: str,
    require_no_active_lease: bool = False,
) -> int:
    expected_key = f"{ArtifactKind.PROJECT_GLOSSARY}:{key}"
    with project_service.project_lock(project_id):
        if require_no_active_lease:
            ensure_no_active_lease(project_service, project_id)
        cur = _get_glossary_artifact_or_none(project_service, project_id, key, include_payload=True)
        if cur is None or cur.payload is None or cur.payload.get("_cleared") is True:
            return 0
        _commit_glossary_op_unlocked(
            project_service,
            project_id,
            key=key,
            revision_id=f"{rev_prefix}-clr-{uuid.uuid4().hex[:8]}",
            parent_rev_id=cur.revision_id,
            payload={"_cleared": True},
            metadata=RevisionMetadata(
                actor="human", reason=reason, base_revision_id=cur.revision_id
            ),
            expected_revision_keys={expected_key: cur.revision_id},
            require_no_active_lease=False,
            deactivate_prior_active=True,
        )
        return 1


def get_staged_glossary_draft(
    project_service: ProjectService,
    project_id: str,
) -> GlossaryDraftBundle | None:
    """Return active non-cleared GlossaryDraftBundle for project_id, or None."""
    return _get_active_staged_model(
        project_service,
        project_id,
        key=DRAFT_ARTIFACT_KEY,
        model_cls=GlossaryDraftBundle,
    )


def save_staged_glossary_draft(
    project_service: ProjectService,
    project_id: str,
    bundle: GlossaryDraftBundle,
    *,
    metadata: RevisionMetadata,
    expected_draft_sha256: str | None = None,
    require_no_active_lease: bool = False,
    run_id: str | None = None,
    expected_lease_epoch: int | None = None,
) -> str:
    """Persist or replace active staged glossary draft under draft:active."""
    return _save_staged_model(
        project_service,
        project_id,
        key=DRAFT_ARTIFACT_KEY,
        rev_prefix="rev-gdraft",
        rev_kind="staged_glossary_draft",
        model=bundle,
        metadata=metadata,
        expected_draft_sha256=expected_draft_sha256,
        require_no_active_lease=require_no_active_lease,
        run_id=run_id,
        expected_lease_epoch=expected_lease_epoch,
    )


def clear_staged_glossary_draft(
    project_service: ProjectService,
    project_id: str,
    *,
    reason: str = "clear_staged_glossary_draft",
    require_no_active_lease: bool = False,
) -> int:
    """Mark active staged glossary draft as cleared; returns 1 if cleared else 0."""
    return _clear_staged_model(
        project_service,
        project_id,
        key=DRAFT_ARTIFACT_KEY,
        rev_prefix="rev-gdraft",
        reason=reason,
        require_no_active_lease=require_no_active_lease,
    )


def get_staged_glossary_patch(
    project_service: ProjectService,
    project_id: str,
) -> GlossaryPatchProposal | None:
    """Return active non-cleared GlossaryPatchProposal for project_id, or None."""
    return _get_active_staged_model(
        project_service,
        project_id,
        key=PATCH_ARTIFACT_KEY,
        model_cls=GlossaryPatchProposal,
    )


def save_staged_glossary_patch(
    project_service: ProjectService,
    project_id: str,
    proposal: GlossaryPatchProposal,
    *,
    metadata: RevisionMetadata,
    expected_draft_sha256: str | None = None,
    require_no_active_lease: bool = False,
    run_id: str | None = None,
    expected_lease_epoch: int | None = None,
) -> str:
    """Persist or replace active staged glossary patch under patch:active."""
    return _save_staged_model(
        project_service,
        project_id,
        key=PATCH_ARTIFACT_KEY,
        rev_prefix="rev-gpatch",
        rev_kind="staged_glossary_patch",
        model=proposal,
        metadata=metadata,
        expected_draft_sha256=expected_draft_sha256,
        require_no_active_lease=require_no_active_lease,
        run_id=run_id,
        expected_lease_epoch=expected_lease_epoch,
    )


def clear_staged_glossary_patch(
    project_service: ProjectService,
    project_id: str,
    *,
    reason: str = "clear_staged_glossary_patch",
    require_no_active_lease: bool = False,
) -> int:
    """Mark active staged glossary patch as cleared; returns 1 if cleared else 0."""
    return _clear_staged_model(
        project_service,
        project_id,
        key=PATCH_ARTIFACT_KEY,
        rev_prefix="rev-gpatch",
        reason=reason,
        require_no_active_lease=require_no_active_lease,
    )


def save_catalog_descriptions(
    project_service: ProjectService,
    project_id: str,
    source_id: str,
    bundle: CatalogDescriptionBundle,
    *,
    metadata: RevisionMetadata | None = None,
) -> str:
    """Persist mutable per-source CatalogDescriptionBundle under key='catalog_desc:{source_id}'."""
    clean_sid = source_id.strip()
    if not clean_sid:
        raise OpenDVError(
            "source_id must be non-empty.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    art_key = f"{CATALOG_DESC_KEY_PREFIX}{clean_sid}"
    expected_key = f"{ArtifactKind.PROJECT_GLOSSARY}:{art_key}"
    meta = metadata or RevisionMetadata(actor="human", reason="catalog_descriptions_upsert")
    rev_id = f"rev-catdesc-{clean_sid[:24]}-{uuid.uuid4().hex[:8]}"
    with project_service.project_lock(project_id):
        cur = _get_glossary_artifact_or_none(
            project_service, project_id, art_key, include_payload=False
        )
        parent_rev_id = cur.revision_id if cur is not None else None
        _commit_glossary_op_unlocked(
            project_service,
            project_id,
            key=art_key,
            revision_id=rev_id,
            parent_rev_id=parent_rev_id,
            payload=bundle.model_dump(mode="json"),
            metadata=meta,
            expected_revision_keys={expected_key: parent_rev_id},
            require_no_active_lease=False,
            deactivate_prior_active=True,
        )
    return rev_id


def clear_catalog_descriptions(
    project_service: ProjectService,
    project_id: str,
    source_id: str,
) -> int:
    """Mark per-source catalog_desc:{source_id} cleared when a source is detached."""
    clean_sid = source_id.strip()
    if not clean_sid:
        return 0
    return _clear_staged_model(
        project_service,
        project_id,
        key=f"{CATALOG_DESC_KEY_PREFIX}{clean_sid}",
        rev_prefix="rev-catdesc",
        reason="detach_source_clear_catalog_descriptions",
        require_no_active_lease=False,
    )


def list_catalog_description_bundles(
    project_service: ProjectService,
    project_id: str,
) -> dict[str, CatalogDescriptionBundle]:
    """Return {source_id: CatalogDescriptionBundle} for all active persisted source bundles."""
    out: dict[str, CatalogDescriptionBundle] = {}
    envs = _drain_glossary_artifacts(
        project_service, project_id, is_active_only=True, include_payload=True
    )
    for env in envs:
        if not env.key.startswith(CATALOG_DESC_KEY_PREFIX) or env.payload is None:
            continue
        if env.payload.get("_cleared") is True:
            continue
        sid = env.key.removeprefix(CATALOG_DESC_KEY_PREFIX)
        out[sid] = CatalogDescriptionBundle.model_validate(env.payload)
    return out


__all__ = [
    "CATALOG_DESC_KEY_PREFIX",
    "DRAFT_ARTIFACT_KEY",
    "PATCH_ARTIFACT_KEY",
    "PINNED_KEY_PREFIX",
    "check_expected_draft_sha256",
    "clear_catalog_descriptions",
    "clear_staged_glossary_draft",
    "clear_staged_glossary_patch",
    "confirm_imported_glossary_rev",
    "ensure_no_active_lease",
    "get_latest_pinned_glossary",
    "get_staged_glossary_draft",
    "get_staged_glossary_patch",
    "list_catalog_description_bundles",
    "list_pinned_glossaries",
    "list_pinned_glossary_envelopes",
    "next_pinned_glossary_key",
    "save_catalog_descriptions",
    "save_pinned_glossary",
    "save_staged_glossary_draft",
    "save_staged_glossary_patch",
]

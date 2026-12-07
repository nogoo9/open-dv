"""ProjectService helpers for staged glossary drafts/patches and per-source catalog descriptions."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding_ext import (
    CatalogDescriptionBundle,
    GlossaryDraftBundle,
    GlossaryPatchProposal,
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
from opendv.service._project_glossary import (
    confirm_imported_glossary_rev,
    ensure_no_active_lease,
    get_active_glossary,
    get_latest_pinned_glossary,
    has_pinned_glossary_workflow,
    list_pinned_glossaries,
    list_pinned_glossary_envelopes,
    next_pinned_glossary_key,
    save_pinned_glossary,
)

DRAFT_ARTIFACT_KEY = "active"
PATCH_ARTIFACT_KEY = "active"


def _drain_kind_artifacts(
    project_service: ProjectService,
    project_id: str,
    *,
    kind: ArtifactKind,
    is_active_only: bool = False,
    include_payload: bool = True,
) -> list[ArtifactEnvelope]:
    items: list[ArtifactEnvelope] = []
    cursor: str | None = None
    while True:
        page = project_service.list_artifacts(
            project_id,
            kind=kind,
            is_active_only=is_active_only,
            cursor=cursor,
            limit=200,
            include_payload=include_payload,
        )
        items.extend(page.items)
        if page.next_cursor is None:
            return items
        cursor = page.next_cursor


def _get_artifact_or_none(
    project_service: ProjectService,
    project_id: str,
    *,
    kind: ArtifactKind,
    key: str,
    include_payload: bool = True,
) -> ArtifactEnvelope | None:
    try:
        return project_service.get_artifact(
            project_id,
            kind=kind,
            key=key,
            include_payload=include_payload,
        )
    except OpenDVError as exc:
        if exc.error_code != ErrorCode.RESOURCE_NOT_FOUND:
            raise
        return None


def _commit_kind_op_unlocked(
    project_service: ProjectService,
    project_id: str,
    *,
    kind: ArtifactKind,
    key: str,
    revision_id: str,
    parent_rev_id: str | None,
    payload: dict[str, Any],
    metadata: RevisionMetadata,
    expected_revision_keys: Mapping[str, str | None] | None = None,
    require_no_active_lease: bool = False,
    run_id: str | None = None,
    expected_lease_epoch: int | None = None,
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
        kind=kind,
        key=key,
        parent_rev_id=parent_rev_id,
        content_sha256=sha256_jcs(payload),
        payload=payload,
        metadata=metadata,
        deactivate_prior_active=True,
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


def _get_active_staged_model[ModelT: BaseModel](
    project_service: ProjectService,
    project_id: str,
    *,
    kind: ArtifactKind,
    key: str,
    model_cls: type[ModelT],
) -> ModelT | None:
    env = _get_artifact_or_none(
        project_service, project_id, kind=kind, key=key, include_payload=True
    )
    if env is None or env.payload is None or env.payload.get("_cleared") is True:
        return None
    return model_cls.model_validate(env.payload)


def _save_staged_model(
    project_service: ProjectService,
    project_id: str,
    *,
    kind: ArtifactKind,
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
    expected_key = f"{kind}:{key}"
    rev_id = f"{rev_prefix}-{uuid.uuid4().hex[:10]}"
    with project_service.project_lock(project_id):
        if require_no_active_lease:
            ensure_no_active_lease(project_service, project_id)
        cur = _get_artifact_or_none(
            project_service, project_id, kind=kind, key=key, include_payload=True
        )
        check_expected_draft_sha256(
            cur.payload if cur is not None else None,
            expected_draft_sha256,
            rev_kind=rev_kind,
        )
        parent_rev_id = cur.revision_id if cur is not None else None
        _commit_kind_op_unlocked(
            project_service,
            project_id,
            kind=kind,
            key=key,
            revision_id=rev_id,
            parent_rev_id=parent_rev_id,
            payload=model.model_dump(mode="json"),
            metadata=metadata,
            expected_revision_keys={expected_key: parent_rev_id},
            require_no_active_lease=False,
            run_id=run_id,
            expected_lease_epoch=expected_lease_epoch,
        )
    return rev_id


def _clear_staged_model(
    project_service: ProjectService,
    project_id: str,
    *,
    kind: ArtifactKind,
    key: str,
    rev_prefix: str,
    reason: str,
    require_no_active_lease: bool = False,
) -> int:
    expected_key = f"{kind}:{key}"
    with project_service.project_lock(project_id):
        if require_no_active_lease:
            ensure_no_active_lease(project_service, project_id)
        cur = _get_artifact_or_none(
            project_service, project_id, kind=kind, key=key, include_payload=True
        )
        if cur is None or cur.payload is None or cur.payload.get("_cleared") is True:
            return 0
        _commit_kind_op_unlocked(
            project_service,
            project_id,
            kind=kind,
            key=key,
            revision_id=f"{rev_prefix}-clr-{uuid.uuid4().hex[:8]}",
            parent_rev_id=cur.revision_id,
            payload={"_cleared": True},
            metadata=RevisionMetadata(
                actor="human", reason=reason, base_revision_id=cur.revision_id
            ),
            expected_revision_keys={expected_key: cur.revision_id},
            require_no_active_lease=False,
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
        kind=ArtifactKind.GLOSSARY_DRAFT,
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
    """Persist or replace active staged glossary draft under `core.glossary_draft`."""
    return _save_staged_model(
        project_service,
        project_id,
        kind=ArtifactKind.GLOSSARY_DRAFT,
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
        kind=ArtifactKind.GLOSSARY_DRAFT,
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
        kind=ArtifactKind.GLOSSARY_PATCH,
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
    """Persist or replace active staged glossary patch under `core.glossary_patch`."""
    return _save_staged_model(
        project_service,
        project_id,
        kind=ArtifactKind.GLOSSARY_PATCH,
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
        kind=ArtifactKind.GLOSSARY_PATCH,
        key=PATCH_ARTIFACT_KEY,
        rev_prefix="rev-gpatch",
        reason=reason,
        require_no_active_lease=require_no_active_lease,
    )


def save_catalog_descriptions_unlocked(
    project_service: ProjectService,
    project_id: str,
    source_id: str,
    bundle: CatalogDescriptionBundle,
    *,
    metadata: RevisionMetadata | None = None,
) -> str:
    """Persist per-source CatalogDescriptionBundle assuming `<project_id>.lock` is held."""
    clean_sid = source_id.strip()
    if not clean_sid:
        raise OpenDVError(
            "source_id must be non-empty.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    expected_key = f"{ArtifactKind.CATALOG_DESCRIPTIONS}:{clean_sid}"
    meta = metadata or RevisionMetadata(actor="human", reason="catalog_descriptions_upsert")
    rev_id = f"rev-catdesc-{clean_sid[:24]}-{uuid.uuid4().hex[:8]}"
    cur = _get_artifact_or_none(
        project_service,
        project_id,
        kind=ArtifactKind.CATALOG_DESCRIPTIONS,
        key=clean_sid,
        include_payload=False,
    )
    parent_rev_id = cur.revision_id if cur is not None else None
    _commit_kind_op_unlocked(
        project_service,
        project_id,
        kind=ArtifactKind.CATALOG_DESCRIPTIONS,
        key=clean_sid,
        revision_id=rev_id,
        parent_rev_id=parent_rev_id,
        payload=bundle.model_dump(mode="json"),
        metadata=meta,
        expected_revision_keys={expected_key: parent_rev_id},
        require_no_active_lease=False,
    )
    return rev_id


def save_catalog_descriptions(
    project_service: ProjectService,
    project_id: str,
    source_id: str,
    bundle: CatalogDescriptionBundle,
    *,
    metadata: RevisionMetadata | None = None,
) -> str:
    """Persist mutable per-source CatalogDescriptionBundle under `core.catalog_descriptions`."""
    with project_service.project_lock(project_id):
        return save_catalog_descriptions_unlocked(
            project_service,
            project_id,
            source_id,
            bundle,
            metadata=metadata,
        )


def clear_catalog_descriptions(
    project_service: ProjectService,
    project_id: str,
    source_id: str,
) -> int:
    """Mark per-source `core.catalog_descriptions` cleared when a source is detached."""
    clean_sid = source_id.strip()
    if not clean_sid:
        return 0
    return _clear_staged_model(
        project_service,
        project_id,
        kind=ArtifactKind.CATALOG_DESCRIPTIONS,
        key=clean_sid,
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
    envs = _drain_kind_artifacts(
        project_service,
        project_id,
        kind=ArtifactKind.CATALOG_DESCRIPTIONS,
        is_active_only=True,
        include_payload=True,
    )
    for env in envs:
        if env.payload is None or env.payload.get("_cleared") is True:
            continue
        out[env.key] = CatalogDescriptionBundle.model_validate(env.payload)
    return out


__all__ = [
    "DRAFT_ARTIFACT_KEY",
    "PATCH_ARTIFACT_KEY",
    "check_expected_draft_sha256",
    "clear_catalog_descriptions",
    "clear_staged_glossary_draft",
    "clear_staged_glossary_patch",
    "confirm_imported_glossary_rev",
    "ensure_no_active_lease",
    "get_active_glossary",
    "get_latest_pinned_glossary",
    "get_staged_glossary_draft",
    "get_staged_glossary_patch",
    "has_pinned_glossary_workflow",
    "list_catalog_description_bundles",
    "list_pinned_glossaries",
    "list_pinned_glossary_envelopes",
    "next_pinned_glossary_key",
    "save_catalog_descriptions",
    "save_pinned_glossary",
    "save_staged_glossary_draft",
    "save_staged_glossary_patch",
]

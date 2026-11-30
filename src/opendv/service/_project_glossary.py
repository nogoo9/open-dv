"""Project glossary (`core.project_glossary`) read/write helpers over ProjectService."""

from __future__ import annotations

import uuid

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.json_hasher import sha256_jcs
from opendv.models.project import ActorKind, ProjectGlossarySpec, ProjectState, RevisionMetadata
from opendv.models.project_spi import ArtifactKind, ArtifactWriteOp
from opendv.project.core.service import ProjectService

GLOSSARY_ARTIFACT_KEY = "default"
GLOSSARY_EXPECTED_KEY = f"{ArtifactKind.PROJECT_GLOSSARY}:{GLOSSARY_ARTIFACT_KEY}"


def load_project_glossary(
    project_service: ProjectService, project_id: str
) -> ProjectGlossarySpec | None:
    """Return the latest persisted ProjectGlossarySpec (active or cleared), or None."""
    try:
        env = project_service.get_artifact(
            project_id,
            kind=ArtifactKind.PROJECT_GLOSSARY,
            key=GLOSSARY_ARTIFACT_KEY,
            include_payload=True,
        )
    except OpenDVError as exc:
        if exc.error_code != ErrorCode.RESOURCE_NOT_FOUND:
            raise
        return None
    if env.payload is None:
        return None
    return ProjectGlossarySpec.model_validate(env.payload)


def load_active_project_glossary(
    project_service: ProjectService, project_id: str
) -> ProjectGlossarySpec | None:
    """Return the latest glossary only when it is active (not cleared)."""
    spec = load_project_glossary(project_service, project_id)
    return spec if spec is not None and spec.active else None


def latest_glossary_revision_id(project_service: ProjectService, project_id: str) -> str | None:
    """Return the revision id of the latest glossary artifact, or None when absent."""
    try:
        return project_service.get_artifact(
            project_id,
            kind=ArtifactKind.PROJECT_GLOSSARY,
            key=GLOSSARY_ARTIFACT_KEY,
            include_payload=False,
        ).revision_id
    except OpenDVError as exc:
        if exc.error_code != ErrorCode.RESOURCE_NOT_FOUND:
            raise
        return None


def build_glossary_write(
    spec: ProjectGlossarySpec,
    *,
    prior_rev_id: str | None,
    actor: ActorKind = "human",
) -> tuple[ArtifactWriteOp, dict[str, str | None]]:
    """Build the monotonic glossary write op and its expected-revision guard."""
    payload = spec.model_dump(mode="json")
    tag = spec.sha256[:8] if spec.sha256 else "cleared"
    op = ArtifactWriteOp(
        revision_id=f"rev-gloss-{tag}-{uuid.uuid4().hex[:8]}",
        kind=ArtifactKind.PROJECT_GLOSSARY,
        key=GLOSSARY_ARTIFACT_KEY,
        parent_rev_id=prior_rev_id,
        content_sha256=sha256_jcs(payload),
        payload=payload,
        metadata=RevisionMetadata(
            actor=actor,
            reason="project_glossary:set" if spec.active else "project_glossary:clear",
        ),
    )
    return op, {GLOSSARY_EXPECTED_KEY: prior_rev_id}


def with_glossary_head(state: ProjectState, glossary: ProjectGlossarySpec | None) -> ProjectState:
    """Return state with active glossary sha256/label populated from glossary."""
    active = glossary if glossary is not None and glossary.active else None
    return state.model_copy(
        update={
            "active_glossary_sha256": active.sha256 if active is not None else None,
            "active_glossary_label": active.label if active is not None else None,
        }
    )

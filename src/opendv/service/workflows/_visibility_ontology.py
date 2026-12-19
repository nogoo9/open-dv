"""Layer 4 Stage-2 Visibility Read Models (Glossary, Paginated Concepts, Concept Detail)."""

from __future__ import annotations

from typing import Any, Literal

import yaml

from opendv.grounding.providers.glossary.loader import load_glossary
from opendv.models.errors import OpenDVError
from opendv.models.grounding_ext import GlossaryPatchOp
from opendv.models.wire_dtos_visibility import (
    ColumnAccountabilityResp,
    OntologyGlossaryResp,
)
from opendv.project.core.service import ProjectService
from opendv.service._glossary_store import (
    get_active_glossary,
    get_staged_glossary_draft,
    get_staged_glossary_patch,
)
from opendv.service.workflows._glossary_approval import (
    apply_glossary_patch_ops,
    dump_glossary_yaml,
)
from opendv.service.workflows._run_adapters import validate_project_id_or_error
from opendv.service.workflows._visibility_accountability import (
    get_ontology_accountability as _get_ontology_accountability,
)
from opendv.service.workflows._visibility_freshness import compute_freshness_envelope
from opendv.service.workflows._visibility_ontology_concepts import (
    get_ontology_concept_detail,
    list_ontology_concepts,
)


def get_ontology_glossary(project_service: ProjectService, project_id: str) -> OntologyGlossaryResp:
    """Return active pinned glossary + pending staged draft/patch for Stage 2 Holds tab."""
    clean_pid = validate_project_id_or_error(project_id)
    freshness = compute_freshness_envelope(project_service, clean_pid)
    active = get_active_glossary(project_service, clean_pid)
    draft = get_staged_glossary_draft(project_service, clean_pid)
    patch = get_staged_glossary_patch(project_service, clean_pid)
    p_patch = patch if patch and patch.approval_status == "PENDING_STEWARD_APPROVAL" else None
    p_draft = draft if draft and draft.approval_status == "PENDING_STEWARD_APPROVAL" else None

    draft_yaml = draft_sha = draft_kind = draft_approval_status = preview_yaml = None
    patch_ops: list[GlossaryPatchOp] = []
    if p_patch is not None:
        draft_yaml = yaml.safe_dump(p_patch.model_dump(mode="json"), sort_keys=False)
        draft_sha, draft_kind = p_patch.patch_sha256, "patch"
        draft_approval_status = p_patch.approval_status
        patch_ops = list(p_patch.operations)
        if active is not None:
            try:
                base_doc = load_glossary(glossary_text=active.yaml_text).document
                preview_yaml = dump_glossary_yaml(apply_glossary_patch_ops(base_doc, patch_ops))
            except (OpenDVError, ValueError):
                preview_yaml = None
    elif p_draft is not None:
        draft_yaml, draft_sha = p_draft.draft_glossary_yaml, p_draft.draft_sha256
        draft_kind, draft_approval_status = "draft", p_draft.approval_status

    status: Literal["ACTIVE", "DRAFT_PENDING", "EMPTY"] = (
        "DRAFT_PENDING" if draft_yaml is not None else ("ACTIVE" if active is not None else "EMPTY")
    )
    return OntologyGlossaryResp(
        freshness=freshness,
        status=status,
        provenance=active.provenance if active is not None else "none",
        active_yaml=active.yaml_text if active is not None else None,
        active_sha256=active.glossary_sha256 if active is not None else None,
        draft_yaml=draft_yaml,
        draft_sha256=draft_sha,
        draft_kind=draft_kind,  # type: ignore[arg-type]
        draft_approval_status=draft_approval_status,
        patch_operations=patch_ops,
        draft_merged_preview_yaml=preview_yaml,
    )


def get_ontology_accountability(
    project_service: ProjectService,
    project_id: str,
    **kwargs: Any,
) -> ColumnAccountabilityResp:
    """Delegate Stage 2 column accountability projection to _visibility_accountability."""
    return _get_ontology_accountability(project_service, project_id, **kwargs)


__all__ = [
    "get_ontology_accountability",
    "get_ontology_concept_detail",
    "get_ontology_glossary",
    "list_ontology_concepts",
]

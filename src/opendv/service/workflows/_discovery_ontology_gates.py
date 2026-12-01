"""Active glossary/FIBO matcher resolution and Step 5 ontology commit gates."""

from __future__ import annotations

from opendv.grounding.kernel.overlay import OverlayKnowledgeSource
from opendv.grounding.providers.fibo.loader import FiboPackQueryAdapter
from opendv.grounding.providers.glossary.knowledge_source import GlossaryKnowledgeSource
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.ontology import GraphAOntology
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._glossary_store import (
    get_latest_pinned_glossary,
    get_staged_glossary_draft,
    get_staged_glossary_patch,
)
from opendv.service._mcp_grounding_helpers import load_active_concept_memories
from opendv.service.workflows._ontology_rescore import ConceptMatcher
from opendv.service.workflows._run_adapters import list_project_runs


def resolve_active_glossary_matcher(
    project_service: ProjectService,
    base_matcher: FiboPackQueryAdapter,
    project_id: str,
    base_ontology: GraphAOntology,
) -> ConceptMatcher:
    """Return pinned-glossary overlay matcher if pinned, else default FIBO matcher."""
    pin = get_latest_pinned_glossary(project_service, project_id)
    if pin is None:
        return base_matcher
    g_src = GlossaryKnowledgeSource(
        glossary_text=pin.yaml_text,
        source_id="glossary",
        version=pin.rev_key,
        approval_state=(
            "draft_glossary" if pin.provenance == "imported_unverified" else "approved"
        ),
    )
    view = project_service.get_project_view(project_id)
    mem_specs = load_active_concept_memories(project_service, project_id)
    return OverlayKnowledgeSource(
        g_src,
        ontology=base_ontology,
        concept_memory=mem_specs,
        discovery_mode=view.settings_snapshot.discovery_mode,
    )


def enforce_ontology_commit_gates(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    candidate: GraphAOntology,
) -> None:
    """Fail-closed Step 5 commit gates for holds, unconfirmed imports, and draft mappings."""
    for run in list_project_runs(
        runtime_store, project_id, step="step4", project_service=project_service
    ):
        if run.status in ("HOLD_CHECKPOINTED", "HOLD_REQUESTED"):
            raise OpenDVError(
                f"Cannot commit while Step-4 run '{run.run_id}' is in '{run.status}'.",
                error_code=ErrorCode.HOLD_CHECKPOINTED,
            )
    pin = get_latest_pinned_glossary(project_service, project_id)
    if pin is not None and pin.provenance == "imported_unverified":
        raise OpenDVError(
            "Imported glossary revision must be confirmed via glossary --action confirm.",
            error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
        )
    draft_bundle = get_staged_glossary_draft(project_service, project_id)
    if draft_bundle is not None and draft_bundle.approval_status == "PENDING_STEWARD_APPROVAL":
        raise OpenDVError(
            "Cannot commit while a staged glossary draft/patch awaits approval.",
            error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
        )
    patch_prop = get_staged_glossary_patch(project_service, project_id)
    if patch_prop is not None and patch_prop.approval_status == "PENDING_STEWARD_APPROVAL":
        raise OpenDVError(
            "Cannot commit while a staged glossary draft/patch awaits approval.",
            error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
        )
    for concept in candidate.concepts:
        if any(m.reference_pack_id == "draft_glossary" for m in concept.external_mappings):
            raise OpenDVError(
                f"Draft glossary mapping on '{concept.concept_uri}' cannot be committed.",
                error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
            )


__all__ = [
    "enforce_ontology_commit_gates",
    "resolve_active_glossary_matcher",
]

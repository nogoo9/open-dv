"""Commit telemetry helper for Step 5 ONTOLOGY_COMMITTED audit events."""

from __future__ import annotations

from opendv.models.ontology import GraphAOntology
from opendv.models.ontology_deltas import AddConcept, AddTableBinding
from opendv.models.project import StagedCandidateSpec
from opendv.models.project_spi import ArtifactKind
from opendv.models.wire_dtos_discovery import OntologyCommitReq
from opendv.project.core.service import ProjectService
from opendv.service._mcp_ports import list_all_project_artifacts


def compute_commit_steward_telemetry(
    project_service: ProjectService,
    project_id: str,
    req: OntologyCommitReq,
    base: GraphAOntology,
) -> dict[str, int]:
    """Compute PII-free steward confirmation, manual bind, and user exclusion counts."""
    tentative_ids: set[str] = set()
    staged_binding_triples: set[tuple[str, str, str]] = set()
    for art in list_all_project_artifacts(
        project_service,
        project_id,
        kind=ArtifactKind.STAGED_CANDIDATE,
        is_active_only=True,
        include_payload=True,
    ):
        if art.payload is None:
            continue
        cand = StagedCandidateSpec.model_validate(art.payload)
        if cand.status in ("PROMOTED", "DISMISSED"):
            continue
        if cand.requires_confirmation:
            tentative_ids.add(cand.candidate_id)
        for tb in cand.table_bindings:
            staged_binding_triples.add((cand.concept_uri, tb.table_id, tb.col_name))
        for sop in cand.staged_ops:
            if isinstance(sop, AddConcept):
                for tb in sop.table_bindings:
                    staged_binding_triples.add((sop.concept_uri, tb.table_id, tb.col_name))
            elif isinstance(sop, AddTableBinding):
                staged_binding_triples.add(
                    (sop.concept_uri, sop.binding.table_id, sop.binding.col_name)
                )

    tentative_confirmed = sum(
        1 for cid in req.committed_proposal_ids if cid in tentative_ids
    )
    manual_bind = sum(
        1
        for op in (req.operations or ())
        if isinstance(op, AddTableBinding)
        and (op.concept_uri, op.binding.table_id, op.binding.col_name)
        not in staged_binding_triples
    )
    base_ex_keys = {(e.source_id, e.table_id, e.col_name) for e in base.column_exclusions}
    user_excluded = sum(
        1
        for ex in req.confirmed_exclusions
        if ex.category == "user_excluded"
        and (ex.source_id, ex.table_id, ex.col_name) not in base_ex_keys
    )
    return {
        "steward_tentative_confirmed_count": tentative_confirmed,
        "steward_manual_bind_count": manual_bind,
        "steward_user_excluded_count": user_excluded,
    }


__all__ = ["compute_commit_steward_telemetry"]

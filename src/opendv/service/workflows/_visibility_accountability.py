"""Layer 4 Stage-2 Column Accountability Read Model."""

from __future__ import annotations

from opendv.models.wire_dtos_visibility import ColumnAccountabilityResp
from opendv.project.core.service import ProjectService
from opendv.service._mcp_ports import load_source_profiles_for_wave
from opendv.service.workflows._discovery_wave_ops import load_active_ontology_from_service
from opendv.service.workflows._run_adapters import validate_project_id_or_error
from opendv.service.workflows._staged_merge import merge_staged_candidates
from opendv.service.workflows._visibility_freshness import compute_freshness_envelope
from opendv.verifier._ontology_accountability import (
    detect_suggested_system_exclusions,
    evaluate_column_accountability,
)


def get_ontology_accountability(
    project_service: ProjectService,
    project_id: str,
    *,
    wave_id: str | None = None,
) -> ColumnAccountabilityResp:
    """Compute Stage 2 column accountability over committed+staged Graph A and active profiles."""
    clean_pid = validate_project_id_or_error(project_id)
    freshness = compute_freshness_envelope(project_service, clean_pid, wave_id=wave_id)
    _, _, base_ont = load_active_ontology_from_service(project_service, clean_pid)
    merged = merge_staged_candidates(project_service, clean_pid, base_ont)
    _, loaded_profiles = load_source_profiles_for_wave(
        project_service, clean_pid, wave_id=wave_id
    )
    table_profiles = [tbl for prof in loaded_profiles for tbl in prof.tables]
    suggested = detect_suggested_system_exclusions(table_profiles, merged)
    acc = evaluate_column_accountability(merged, table_profiles, suggested)
    return ColumnAccountabilityResp(
        freshness=freshness,
        commit_allowed=acc.commit_allowed,
        total_columns=acc.total_columns,
        mapped_count=acc.mapped_count,
        confirmed_exclusion_count=acc.confirmed_exclusion_count,
        suggested_exclusion_count=acc.suggested_exclusion_count,
        unmapped_count=acc.unmapped_count,
        entries=list(acc.entries),
    )


__all__ = ["get_ontology_accountability"]

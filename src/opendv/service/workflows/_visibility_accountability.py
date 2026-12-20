"""Layer 4 Stage-2 Column Accountability Read Model and Compiled-Draft Preview."""

from __future__ import annotations

from collections.abc import Sequence

from opendv.grounding.providers.fibo.loader import FiboReferenceOntologyLoader
from opendv.models.ontology_deltas import (
    AddConcept,
    AddEnumeration,
    AddRelationship,
    AddTableBinding,
)
from opendv.models.project import StagedCandidateSpec
from opendv.models.project_spi import ArtifactKind
from opendv.models.wire_dtos_visibility import (
    ColumnAccountabilityEntry,
    ColumnAccountabilityResp,
    FreshnessEnvelope,
    OntologyAccountabilityPreviewReq,
)
from opendv.project.core.service import ProjectService
from opendv.service._mcp_ports import load_source_profiles_for_wave
from opendv.service._mcp_tool_helpers import load_grounding_receipts_index
from opendv.service.workflows._discovery_ontology import compile_ontology_candidate
from opendv.service.workflows._discovery_ontology_gates import (
    check_base_revision_match,
    merge_confirmed_exclusions,
)
from opendv.service.workflows._discovery_wave_ops import (
    active_evolution_locks_for_project,
    load_active_ontology_from_service,
)
from opendv.service.workflows._run_adapters import validate_project_id_or_error
from opendv.service.workflows._staged_merge import active_payloads
from opendv.service.workflows._visibility_freshness import (
    build_page_meta,
    compute_freshness_envelope,
    enforce_max_inline_bytes,
    validate_page_bounds,
)
from opendv.verifier._ontology_accountability import (
    ColumnAccountabilityResult,
    detect_suggested_system_exclusions,
    evaluate_column_accountability,
)


def _load_active_staged_candidates(
    project_service: ProjectService, project_id: str
) -> list[StagedCandidateSpec]:
    out: list[StagedCandidateSpec] = []
    for raw in active_payloads(project_service, project_id, ArtifactKind.STAGED_CANDIDATE):
        cand = StagedCandidateSpec.model_validate(raw)
        if cand.status not in ("PROMOTED", "DISMISSED"):
            out.append(cand)
    return out


def _collect_staged_rel_pairs(op: AddRelationship) -> list[tuple[str, str]]:
    rel = op.relationship
    if not rel.source_table_id:
        return []
    cols: list[str] = []
    if rel.source_col_name:
        cols.append(rel.source_col_name)
    cols.extend(rel.source_col_names)
    if rel.source_anchor_col_name:
        cols.append(rel.source_anchor_col_name)
    cols.extend(rel.source_anchor_col_names)
    cols.extend(attr.name for attr in rel.link_attributes)
    return [(rel.source_table_id, cn) for cn in cols if cn]


def _apply_staged_accountability_overlay(
    acc: ColumnAccountabilityResult,
    active_cands: Sequence[StagedCandidateSpec],
    freshness: FreshnessEnvelope,
    *,
    table_id: str | None = None,
    status: str | None = None,
    search: str | None = None,
    limit: int = 50,
    offset: int = 0,
    max_inline_bytes: int | None = None,
) -> ColumnAccountabilityResp:
    eff_limit, eff_offset = validate_page_bounds(limit, offset)
    tentative_by_pair: dict[tuple[str, str], StagedCandidateSpec] = {}
    staged_cids_by_pair: dict[tuple[str, str], list[str]] = {}
    staged_pii_pairs: set[tuple[str, str]] = set()

    for cand in active_cands:
        if cand.requires_confirmation and cand.tentative_match is not None:
            tm = cand.tentative_match
            tentative_by_pair.setdefault((tm.table_id, tm.col_name), cand)
            continue
        pairs: list[tuple[str, str]] = [(tb.table_id, tb.col_name) for tb in cand.table_bindings]
        for op in cand.staged_ops:
            if isinstance(op, AddConcept):
                pii_attrs = {a.name.lower() for a in op.attributes if a.is_pii}
                for tb in op.table_bindings:
                    pair = (tb.table_id, tb.col_name)
                    pairs.append(pair)
                    attr_key = (tb.attribute_name or tb.col_name).lower()
                    if attr_key in pii_attrs:
                        staged_pii_pairs.add(pair)
            elif isinstance(op, AddTableBinding):
                pairs.append((op.binding.table_id, op.binding.col_name))
            elif isinstance(op, AddEnumeration):
                pairs.extend(
                    (tb.table_id, tb.col_name) for tb in op.enumeration.source_table_bindings
                )
            elif isinstance(op, AddRelationship):
                pairs.extend(_collect_staged_rel_pairs(op))
        for pair in pairs:
            cids = staged_cids_by_pair.setdefault(pair, [])
            if cand.candidate_id not in cids:
                cids.append(cand.candidate_id)

    final_entries: list[ColumnAccountabilityEntry] = []
    mapped = confirmed = staged_unaccepted = needs_confirmation = suggested = unmapped = 0
    for entry in acc.entries:
        pair = (entry.table_id, entry.col_name)
        if entry.state in ("MAPPED", "CONFIRMED_EXCLUSION"):
            final_entries.append(entry)
        elif (t_cand := tentative_by_pair.get(pair)) is not None:
            final_entries.append(
                entry.model_copy(
                    update={
                        "state": "NEEDS_CONFIRMATION",
                        "tentative_candidate_id": t_cand.candidate_id,
                        "tentative_concept_uri": t_cand.concept_uri,
                        "tentative_ops": [op.model_dump(mode="json") for op in t_cand.staged_ops],
                        "tentative_match": t_cand.tentative_match,
                        "suggested_category": None,
                        "suggested_rationale": None,
                    }
                )
            )
        elif (s_cids := staged_cids_by_pair.get(pair)) is not None:
            final_entries.append(
                entry.model_copy(
                    update={
                        "state": "STAGED_UNACCEPTED",
                        "is_pii": entry.is_pii or (pair in staged_pii_pairs),
                        "staged_candidate_ids": list(s_cids),
                        "suggested_category": None,
                        "suggested_rationale": None,
                    }
                )
            )
        else:
            final_entries.append(entry)

    for e in final_entries:
        if e.state == "MAPPED":
            mapped += 1
        elif e.state == "CONFIRMED_EXCLUSION":
            confirmed += 1
        elif e.state == "STAGED_UNACCEPTED":
            staged_unaccepted += 1
        elif e.state == "NEEDS_CONFIRMATION":
            needs_confirmation += 1
        elif e.state == "SUGGESTED_EXCLUSION":
            suggested += 1
        else:
            unmapped += 1

    commit_allowed = (
        staged_unaccepted == 0 and needs_confirmation == 0 and suggested == 0 and unmapped == 0
    )
    facets: dict[str, dict[str, int]] = {"state": {}, "source_id": {}}
    tid_clean = (table_id or "").strip().lower()
    st_clean = (status or "").strip().upper()
    q_clean = (search or "").strip().lower()
    filtered: list[ColumnAccountabilityEntry] = []
    for e in final_entries:
        facets["state"][e.state] = facets["state"].get(e.state, 0) + 1
        facets["source_id"][e.source_id] = facets["source_id"].get(e.source_id, 0) + 1
        if tid_clean and e.table_id.lower() != tid_clean:
            continue
        if st_clean and e.state != st_clean:
            continue
        if (
            q_clean
            and q_clean not in e.table_id.lower()
            and q_clean not in e.col_name.lower()
            and q_clean not in e.source_id.lower()
            and q_clean not in e.state.lower()
        ):
            continue
        filtered.append(e)

    page_meta, sliced = build_page_meta(
        filtered, limit=eff_limit, offset=eff_offset, facets=facets
    )
    resp = ColumnAccountabilityResp(
        freshness=freshness,
        commit_allowed=commit_allowed,
        total_columns=len(final_entries),
        mapped_count=mapped,
        confirmed_exclusion_count=confirmed,
        staged_unaccepted_count=staged_unaccepted,
        needs_confirmation_count=needs_confirmation,
        suggested_exclusion_count=suggested,
        unmapped_count=unmapped,
        page=page_meta,
        entries=sliced,
    )
    enforce_max_inline_bytes(resp, max_inline_bytes)
    return resp


def get_ontology_accountability(
    project_service: ProjectService,
    project_id: str,
    *,
    wave_id: str | None = None,
    table_id: str | None = None,
    status: str | None = None,
    search: str | None = None,
    limit: int = 50,
    offset: int = 0,
    max_inline_bytes: int | None = None,
) -> ColumnAccountabilityResp:
    """Compute Stage 2 column accountability over committed Graph A and active staged overlay."""
    validate_page_bounds(limit, offset)
    clean_pid = validate_project_id_or_error(project_id)
    freshness = compute_freshness_envelope(project_service, clean_pid, wave_id=wave_id)
    _, _, base_ont = load_active_ontology_from_service(project_service, clean_pid)
    _, loaded_profiles = load_source_profiles_for_wave(
        project_service, clean_pid, wave_id=wave_id
    )
    table_profiles = [tbl for prof in loaded_profiles for tbl in prof.tables]
    suggested = detect_suggested_system_exclusions(table_profiles, base_ont)
    acc = evaluate_column_accountability(base_ont, table_profiles, suggested)
    active_cands = _load_active_staged_candidates(project_service, clean_pid)
    return _apply_staged_accountability_overlay(
        acc,
        active_cands,
        freshness,
        table_id=table_id,
        status=status,
        search=search,
        limit=limit,
        offset=offset,
        max_inline_bytes=max_inline_bytes,
    )


def preview_ontology_accountability(
    project_service: ProjectService,
    project_id: str,
    req: OntologyAccountabilityPreviewReq,
    *,
    fibo_loader: FiboReferenceOntologyLoader | None = None,
    wave_id: str | None = None,
    table_id: str | None = None,
    status: str | None = None,
    search: str | None = None,
    limit: int | None = None,
    offset: int | None = None,
    max_inline_bytes: int | None = None,
) -> ColumnAccountabilityResp:
    """Evaluate read-only column accountability on compiled draft delta ops or YAML text."""
    eff_table_id = table_id if table_id is not None else req.table_id
    eff_status = status if status is not None else req.status
    eff_search = search if search is not None else req.search
    eff_limit = limit if limit is not None else (req.limit if req.limit is not None else 50)
    eff_offset = offset if offset is not None else (req.offset if req.offset is not None else 0)
    validate_page_bounds(eff_limit, eff_offset)
    clean_pid = validate_project_id_or_error(project_id)
    freshness = compute_freshness_envelope(project_service, clean_pid, wave_id=wave_id)
    _, active_rev, base_ont = load_active_ontology_from_service(project_service, clean_pid)
    check_base_revision_match(active_rev, req.base_revision_id, allow_none=True)
    _, loaded_profiles = load_source_profiles_for_wave(
        project_service, clean_pid, wave_id=wave_id
    )
    table_profiles = [tbl for prof in loaded_profiles for tbl in prof.tables]
    if req.operations is None and req.yaml_text is None:
        candidate = base_ont
    else:
        locks = active_evolution_locks_for_project(project_service, clean_pid)
        receipts_by_id = load_grounding_receipts_index(project_service, clean_pid)
        candidate = compile_ontology_candidate(
            project_service,
            project_id=clean_pid,
            base=base_ont,
            operations=req.operations,
            yaml_text=req.yaml_text,
            locks=locks,
            receipts_by_id=receipts_by_id,
            profiles=loaded_profiles,
            fibo_loader=fibo_loader,
        )
    candidate = merge_confirmed_exclusions(candidate, req.confirmed_exclusions)
    suggested = detect_suggested_system_exclusions(table_profiles, candidate)
    acc = evaluate_column_accountability(candidate, table_profiles, suggested)
    active_cands = _load_active_staged_candidates(project_service, clean_pid)
    return _apply_staged_accountability_overlay(
        acc,
        active_cands,
        freshness,
        table_id=eff_table_id,
        status=eff_status,
        search=eff_search,
        limit=eff_limit,
        offset=eff_offset,
        max_inline_bytes=max_inline_bytes,
    )


__all__ = ["get_ontology_accountability", "preview_ontology_accountability"]

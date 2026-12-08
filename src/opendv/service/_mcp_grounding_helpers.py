"""Shared grounding hydration and description-cleaning helpers for Step-4 MCP and Phase B."""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet

from opendv.grounding.providers.glossary.loader import load_glossary
from opendv.grounding.spi import KnowledgeSource
from opendv.grounding.structured._desc_cleaner import (
    compute_boilerplate_stoplist_from_bundles,
    sanitize_description,
    strip_boilerplate_spans,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding_ext import (
    CatalogDescriptionBundle,
    PinnedGlossaryRevision,
    SidecarMatchReport,
)
from opendv.models.grounding_packets import ContainmentDiagnostics
from opendv.models.json_hasher import sha256_jcs
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.ontology import GraphAOntology
from opendv.models.project import (
    ConceptMemorySpec,
    EvolutionLockSpec,
    ProjectSettingsSnapshot,
    RevisionMetadata,
)
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactWriteOp,
    ProjectView,
)
from opendv.models.sources import SourceProfile, TableProfile
from opendv.models.wire_dtos_discovery import ClientAdditiveOp
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._glossary_store import (
    get_active_glossary,
    list_catalog_description_bundles,
)
from opendv.service._mcp_ports import (
    Bm25MatcherPort,
    commit_project_artifacts,
    latest_artifact_payload,
    list_all_project_artifacts,
    load_source_profiles_for_wave,
)
from opendv.service._wave_doc_resolve import iter_active_staged_candidates
from opendv.service.secrets import KeyringSecretStore
from opendv.service.workflows._containment_projection import get_or_compute_project_containment
from opendv.service.workflows._ontology_knowledge_ctx import build_reference_knowledge_source
from opendv.sources.clustering import cluster_tables
from opendv.sources.containment import compute_pk_containment_overlaps_with_diagnostics

_COL_DESC_CAP = 512
_TBL_DESC_CAP = 1024


def _parse_steward_notes(
    steward_notes: dict[str, str] | None,
) -> tuple[dict[str, list[str]], dict[tuple[str, str], str], list[str]]:
    table_notes: dict[str, list[str]] = {}
    col_notes: dict[tuple[str, str], str] = {}
    global_notes: list[str] = []
    if not steward_notes:
        return table_notes, col_notes, global_notes
    for raw_key, raw_val in steward_notes.items():
        key = str(raw_key).strip()
        val = str(raw_val)
        if not key or not val.strip():
            continue
        if key in ("global", "*"):
            global_notes.append(val)
        elif "." in key:
            tbl_part, col_part = key.split(".", 1)
            col_notes[(tbl_part.strip(), col_part.strip())] = val
        else:
            table_notes.setdefault(key, []).append(val)
    return table_notes, col_notes, global_notes


def load_active_concept_memories(
    project_service: ProjectService, project_id: str
) -> list[ConceptMemorySpec]:
    """Load active ConceptMemorySpec artifacts for a project."""
    return [
        ConceptMemorySpec.model_validate(art.payload)
        for art in list_all_project_artifacts(
            project_service,
            project_id,
            kind=ArtifactKind.CONCEPT_MEMORY,
            is_active_only=True,
            include_payload=True,
        )
        if art.payload is not None
    ]


def load_project_evolution_locks(
    project_service: ProjectService, project_id: str
) -> list[EvolutionLockSpec]:
    """Load all persisted EvolutionLockSpec artifacts for a project."""
    return [
        EvolutionLockSpec.model_validate(art.payload)
        for art in list_all_project_artifacts(
            project_service,
            project_id,
            kind=ArtifactKind.EVOLUTION_LOCK,
            is_active_only=False,
            include_payload=True,
        )
        if art.payload is not None
    ]


def _hydrate_project_state(
    project_service: ProjectService,
    project_id: str,
    domain_namespace: str,
) -> tuple[GraphAOntology, list[ConceptMemorySpec], list[EvolutionLockSpec]]:
    raw_ont = latest_artifact_payload(project_service, project_id, ArtifactKind.ONTOLOGY)
    existing_ont = (
        GraphAOntology.model_validate(raw_ont)
        if raw_ont is not None
        else GraphAOntology(ontology_version="0.0.0", domain_namespace=domain_namespace)
    )
    return (
        existing_ont,
        load_active_concept_memories(project_service, project_id),
        load_project_evolution_locks(project_service, project_id),
    )


def load_catalog_bundles_from_port(
    project_service: ProjectService, project_id: str
) -> dict[str, CatalogDescriptionBundle]:
    """Load persisted per-source CatalogDescriptionBundles via ProjectService."""
    return list_catalog_description_bundles(project_service, project_id)


def resolve_latest_pinned_glossary(
    project_service: ProjectService, project_id: str
) -> PinnedGlossaryRevision | None:
    """Return active PinnedGlossaryRevision via ProjectService, or None."""
    return get_active_glossary(project_service, project_id)


def resolve_active_glossary_labels(
    project_service: ProjectService,
    project_id: str,
    fallback_source: KnowledgeSource | None = None,
) -> frozenset[str]:
    """Return active glossary labels from active project glossary or fallback source."""
    pin = resolve_latest_pinned_glossary(project_service, project_id)
    if pin is not None:
        loaded = load_glossary(glossary_text=pin.yaml_text)
        return frozenset(spec.label for spec in loaded.document.terms.values() if spec.label)
    labels = getattr(fallback_source, "glossary_labels", None)
    return frozenset(labels) if labels else frozenset()


def resolve_active_base_source(
    project_service: ProjectService,
    project_id: str,
    *,
    settings_snapshot: ProjectSettingsSnapshot | None = None,
    fibo_source: KnowledgeSource | None = None,
    bm25_matcher: Bm25MatcherPort | None = None,
    allow_unverified_as_draft: bool = True,
) -> KnowledgeSource:
    """Resolve active reference KnowledgeSource (domain_mode aware)."""
    if fibo_source is not None:
        return fibo_source
    eff_settings = (
        settings_snapshot
        if settings_snapshot is not None
        else project_service.get_project_view(project_id).settings_snapshot
    )
    pin = resolve_latest_pinned_glossary(project_service, project_id)
    if pin is None and eff_settings.domain_mode == "glossary":
        raise OpenDVError(
            f"Project '{project_id}' requires a pinned glossary before grounding.",
            error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
        )
    return build_reference_knowledge_source(
        project_service,
        project_id,
        fibo_loader=getattr(bm25_matcher, "loader", None),
        allow_unverified_as_draft=allow_unverified_as_draft,
    )


def load_project_grounding_inputs(
    project_service: ProjectService,
    project_id: str,
    *,
    runtime_store: RuntimeCoordinationStore | None = None,
    secret_store: KeyringSecretStore | None = None,
    wave_id: str | None = None,
) -> tuple[
    ProjectView,
    list[SourceProfile],
    list[TableProfile],
    dict[str, str],
    dict[str, str],
    dict[str, CatalogDescriptionBundle],
    list[PkContainmentOverlap],
    ContainmentDiagnostics,
    list[tuple[str, list[str]]],
]:
    """Load project view, profiles, maps, catalog bundles, containment, and shards."""
    view, loaded_profiles = load_source_profiles_for_wave(
        project_service, project_id, wave_id=wave_id
    )
    source_profiles: list[SourceProfile] = []
    table_profiles: list[TableProfile] = []
    table_fp_map: dict[str, str] = {}
    table_id_map: dict[str, str] = {}
    for prof in loaded_profiles:
        if prof.tables:
            source_profiles.append(prof)
            for tbl in prof.tables:
                table_profiles.append(tbl)
                table_fp_map[tbl.table_id] = prof.schema_fingerprint
                table_id_map[tbl.table_id] = tbl.table_id
                table_id_map.setdefault(tbl.table_name, tbl.table_id)

    cluster_map: dict[str, str]
    if not table_profiles:
        cluster_map = {}
    elif len(view.sources) == 1 and all(tbl.cluster_id for tbl in table_profiles):
        cluster_map = {tbl.table_id: tbl.cluster_id or "cluster_0" for tbl in table_profiles}
    else:
        cluster_map = cluster_tables(table_profiles).table_to_cluster
    cluster_groups: dict[str, list[str]] = {}
    for tbl in table_profiles:
        cid = cluster_map.get(tbl.table_id) or tbl.cluster_id or "cluster_0"
        cluster_groups.setdefault(cid, []).append(tbl.table_id)
    cluster_shards = [(cid, sorted(tids)) for cid, tids in sorted(cluster_groups.items())]

    catalog_metadata = load_catalog_bundles_from_port(project_service, project_id)
    if runtime_store is not None and source_profiles:
        overlaps, diagnostics = get_or_compute_project_containment(
            runtime_store,
            secret_store,
            project_id,
            source_profiles,
            proving_sample_rows=view.settings_snapshot.proving_sample_rows,
            real_row_proving=view.settings_snapshot.real_row_proving,
        )
    elif source_profiles:
        overlaps, diagnostics = compute_pk_containment_overlaps_with_diagnostics(
            source_profiles, {}
        )
    else:
        overlaps, diagnostics = [], ContainmentDiagnostics()

    return (
        view,
        source_profiles,
        table_profiles,
        table_fp_map,
        table_id_map,
        catalog_metadata,
        overlaps,
        diagnostics,
        cluster_shards,
    )


def build_clean_cluster_descriptions(
    source_profiles: Sequence[SourceProfile],
    catalog_metadata: Mapping[str, CatalogDescriptionBundle],
    wanted_tids: AbstractSet[str],
    active_labels: AbstractSet[str],
) -> tuple[dict[str, dict[str, str]], SidecarMatchReport | None]:
    """Compute DF-cleaned cluster descriptions (sidecar > catalog) and aggregate sidecar stats."""
    all_t_names = {tbl.table_name for prof in source_profiles for tbl in prof.tables}
    bundles = [b for _, b in sorted(catalog_metadata.items())]
    stoplist = compute_boilerplate_stoplist_from_bundles(
        bundles,
        table_names=all_t_names,
        active_glossary_labels=active_labels,
    )

    merged: dict[tuple[str, str | None], tuple[int, str]] = {}
    reports: list[SidecarMatchReport] = []
    for bundle in bundles:
        if bundle.sidecar_report is not None:
            reports.append(bundle.sidecar_report)
        for entry in bundle.entries:
            if entry.table_id not in wanted_tids:
                continue
            prio = 1 if entry.origin == "catalog_comment" else 2
            key = (entry.table_id, entry.column_name)
            prev = merged.get(key)
            if prev is None or prio >= prev[0]:
                merged[key] = (prio, entry.raw_text)

    descriptions_by_table: dict[str, dict[str, str]] = {}
    for (tid, col_name), (_, raw_text) in sorted(
        merged.items(), key=lambda kv: (kv[0][0], kv[0][1] or "")
    ):
        max_len = _COL_DESC_CAP if col_name is not None else _TBL_DESC_CAP
        san = sanitize_description(raw_text, col_name=col_name, max_len=max_len)
        cleaned = strip_boilerplate_spans(san, stoplist)
        if cleaned:
            descriptions_by_table.setdefault(tid, {})[
                col_name if col_name is not None else "__table__"
            ] = cleaned

    sidecar_summary: SidecarMatchReport | None = None
    if reports:
        matched_tables = sum(r.matched_tables for r in reports)
        matched_columns = sum(r.matched_columns for r in reports)
        unmatched_total = sum(r.unmatched_total for r in reports)
        ambiguous_total = sum(r.ambiguous_total for r in reports)
        unmatched_entries = [x for r in reports for x in r.unmatched_sidecar_entries][:100]
        ambiguous_matches = [x for r in reports for x in r.ambiguous_table_matches][:100]
        parse_warnings = [x for r in reports for x in r.parse_warnings][:100]
        avg_cov = sum(r.coverage_pct for r in reports) / len(reports)
        sidecar_summary = SidecarMatchReport(
            matched_tables=matched_tables,
            matched_columns=matched_columns,
            unmatched_total=unmatched_total,
            ambiguous_total=ambiguous_total,
            unmatched_sidecar_entries=unmatched_entries,
            ambiguous_table_matches=ambiguous_matches,
            parse_warnings=parse_warnings,
            coverage_pct=max(0.0, min(100.0, avg_cov)),
        )
    return descriptions_by_table, sidecar_summary


def chunk_additive_ops(
    wrapped_ops: Sequence[ClientAdditiveOp],
    *,
    max_payload_bytes: int,
) -> list[list[ClientAdditiveOp]]:
    """Partition additive ops into serialized JSON chunks bounded by max_payload_bytes."""
    target_bytes = min(max_payload_bytes, max(1024, max_payload_bytes - 2048))
    chunks: list[list[ClientAdditiveOp]] = []
    cur_chunk: list[ClientAdditiveOp] = []
    cur_bytes = 2
    for op in wrapped_ops:
        item_bytes = len(
            json.dumps(op.model_dump(mode="json"), default=str, separators=(",", ":")).encode(
                "utf-8"
            )
        )
        added_bytes = item_bytes + (1 if cur_chunk else 0)
        if cur_chunk and (cur_bytes + added_bytes) > target_bytes:
            chunks.append(cur_chunk)
            cur_chunk = [op]
            cur_bytes = 2 + item_bytes
        else:
            cur_chunk.append(op)
            cur_bytes += added_bytes
    if cur_chunk:
        chunks.append(cur_chunk)
    return chunks


def supersede_prior_staged_candidates(
    project_service: ProjectService,
    project_id: str,
    *,
    run_id: str,
    wave_id: str | None,
    expected_lease_epoch: int | None = None,
) -> int:
    """Dismiss uncommitted STAGED_CANDIDATE rows from earlier runs before staging a new run."""
    write_ops: list[ArtifactWriteOp] = []
    for row, cand in iter_active_staged_candidates(project_service, project_id):
        if cand.status in ("PROMOTED", "DISMISSED") or cand.run_id == run_id:
            continue
        updated = cand.model_copy(update={"status": "DISMISSED"})
        payload = updated.model_dump(mode="json")
        rev_id = f"cand-{cand.candidate_id}-superseded-{uuid.uuid4().hex[:6]}"
        write_ops.append(
            ArtifactWriteOp(
                revision_id=rev_id,
                kind=ArtifactKind.STAGED_CANDIDATE,
                key=cand.candidate_id,
                wave_id=wave_id,
                run_id=run_id,
                parent_rev_id=row.revision_id,
                content_sha256=sha256_jcs(payload),
                payload=payload,
                metadata=RevisionMetadata(
                    actor="system",
                    reason=f"Superseded by Stage 2 discovery run {run_id}",
                ),
            )
        )
    if write_ops:
        commit_project_artifacts(
            project_service,
            project_id,
            run_id=run_id,
            writes=write_ops,
            expected_lease_epoch=expected_lease_epoch,
        )
    return len(write_ops)


__all__ = [
    "_hydrate_project_state",
    "_parse_steward_notes",
    "build_clean_cluster_descriptions",
    "chunk_additive_ops",
    "load_active_concept_memories",
    "load_catalog_bundles_from_port",
    "load_project_evolution_locks",
    "load_project_grounding_inputs",
    "resolve_active_base_source",
    "resolve_active_glossary_labels",
    "resolve_latest_pinned_glossary",
    "supersede_prior_staged_candidates",
]

"""Shared grounding hydration and description-cleaning helpers for Step-4 MCP and Phase B."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Literal

from opendv.grounding.providers.glossary.loader import load_glossary
from opendv.grounding.spi import KnowledgeSource
from opendv.grounding.structured._desc_cleaner import (
    compute_boilerplate_stoplist_from_bundles,
    sanitize_description,
    strip_boilerplate_spans,
)
from opendv.models.diagnostics import DocumentCitationRef
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import GroundingReceipt
from opendv.models.grounding import CandidateMapping, DocumentGroundingResult
from opendv.models.grounding_ext import (
    CatalogDescriptionBundle,
    PinnedGlossaryRevision,
    SidecarMatchReport,
)
from opendv.models.grounding_packets import ContainmentDiagnostics
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.ontology import CanonicalBusinessConcept, ExternalMapping, GraphAOntology
from opendv.models.ontology_deltas import (
    AddConcept,
    AddExternalMapping,
    AddSourceCitation,
    AddSynonym,
    OntologyDelta,
)
from opendv.models.project import (
    ConceptMemorySpec,
    EvolutionLockSpec,
    ProjectSettingsSnapshot,
)
from opendv.models.project_spi import ArtifactKind, ProjectView
from opendv.models.sources import SourceProfile, TableProfile
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._glossary_store import (
    get_active_glossary,
    list_catalog_description_bundles,
)
from opendv.service._mcp_ports import (
    Bm25MatcherPort,
    latest_artifact_payload,
    list_all_project_artifacts,
    load_source_profiles_for_wave,
)
from opendv.service.secrets import KeyringSecretStore
from opendv.service.workflows._containment_projection import get_or_compute_project_containment
from opendv.service.workflows._grounding_reranker import pascal_identifier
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


def project_doc_deltas(
    doc_res: DocumentGroundingResult,
    *,
    domain_namespace: str,
    active_ont: GraphAOntology | None,
    receipts_by_id: dict[str, GroundingReceipt],
) -> list[OntologyDelta]:
    """Project verified DocumentGroundingResult mentions/tables into additive OntologyDeltas."""
    existing_by_uri: dict[str, CanonicalBusinessConcept] = (
        {c.concept_uri: c for c in active_ont.concepts} if active_ont is not None else {}
    )
    deltas: list[OntologyDelta] = []
    added_concepts: dict[str, AddConcept] = {}
    queued_citations: dict[str, set[str]] = {}
    queued_synonyms: dict[str, set[str]] = {}
    queued_mappings: dict[str, set[str]] = {}

    def _emit_existing(
        uri: str,
        cit: DocumentCitationRef,
        top: CandidateMapping | None,
        rcpt_id: str | None,
        synonym: str | None,
    ) -> None:
        cur = existing_by_uri[uri]
        seen_cits = queued_citations.setdefault(
            uri, {c.model_dump_json() for c in cur.source_citations}
        )
        cit_key = cit.model_dump_json()
        if cit_key not in seen_cits:
            seen_cits.add(cit_key)
            deltas.append(AddSourceCitation(concept_uri=uri, citation=cit))
        if synonym:
            seen_syns = queued_synonyms.setdefault(
                uri,
                {cur.concept_name.casefold(), *(s.casefold() for s in cur.synonyms)},
            )
            if synonym.casefold() not in seen_syns:
                seen_syns.add(synonym.casefold())
                deltas.append(AddSynonym(concept_uri=uri, synonym=synonym))
        rcpt = receipts_by_id.get(rcpt_id) if rcpt_id else None
        if (
            top is not None
            and rcpt is not None
            and rcpt.mapping_type in ("skos:exactMatch", "skos:closeMatch")
        ):
            pred: Literal["skos:exactMatch", "skos:closeMatch"] = (
                "skos:exactMatch" if rcpt.mapping_type == "skos:exactMatch" else "skos:closeMatch"
            )
            seen_maps = queued_mappings.setdefault(
                uri, {m.standard_uri for m in cur.external_mappings}
            )
            if top.entry_id not in seen_maps:
                seen_maps.add(top.entry_id)
                deltas.append(
                    AddExternalMapping(
                        concept_uri=uri,
                        mapping=ExternalMapping(
                            standard_uri=top.entry_id,
                            reference_pack_id=rcpt.reference_pack_id,
                            reference_pack_sha256=rcpt.reference_pack_sha256,
                            mapping_type=pred,
                            confidence=rcpt.confidence,
                            grounding_receipt_id=rcpt.receipt_id,
                        ),
                    )
                )

    def _emit_new(
        raw_name: str,
        cit: DocumentCitationRef,
        top: CandidateMapping | None,
        rcpt_id: str | None,
        desc: str,
    ) -> None:
        slug = pascal_identifier(raw_name) or "DocumentConcept"
        uri = f"urn:opendv:{domain_namespace}:{slug}"
        if uri in existing_by_uri:
            _emit_existing(uri, cit, top, rcpt_id, raw_name)
            return
        rcpt = receipts_by_id.get(rcpt_id) if rcpt_id else None
        ext_map: ExternalMapping | None = None
        if (
            top is not None
            and rcpt is not None
            and rcpt.mapping_type in ("skos:exactMatch", "skos:closeMatch")
        ):
            pred_new: Literal["skos:exactMatch", "skos:closeMatch"] = (
                "skos:exactMatch" if rcpt.mapping_type == "skos:exactMatch" else "skos:closeMatch"
            )
            ext_map = ExternalMapping(
                standard_uri=top.entry_id,
                reference_pack_id=rcpt.reference_pack_id,
                reference_pack_sha256=rcpt.reference_pack_sha256,
                mapping_type=pred_new,
                confidence=rcpt.confidence,
                grounding_receipt_id=rcpt.receipt_id,
            )
        if uri in added_concepts:
            cur_add = added_concepts[uri]
            cits = list(cur_add.source_citations)
            if all(c.model_dump_json() != cit.model_dump_json() for c in cits):
                cits.append(cit)
            maps = list(cur_add.external_mappings)
            if ext_map is not None and all(m.standard_uri != ext_map.standard_uri for m in maps):
                maps.append(ext_map)
            added_concepts[uri] = cur_add.model_copy(
                update={"source_citations": cits, "external_mappings": maps}
            )
        else:
            added_concepts[uri] = AddConcept(
                concept_uri=uri,
                concept_name=raw_name,
                description=desc,
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                table_bindings=[],
                source_citations=[cit],
                external_mappings=[ext_map] if ext_map is not None else [],
            )

    for m in doc_res.mentions:
        top = m.choices[0] if m.choices else None
        if m.existing_concept_uri is not None and m.existing_concept_uri in existing_by_uri:
            _emit_existing(
                m.existing_concept_uri, m.citation, top, m.grounding_receipt_id, m.surface_form
            )
        elif m.existing_concept_uri is None and m.is_scen04_candidate:
            _emit_new(
                m.surface_form,
                m.citation,
                top,
                m.grounding_receipt_id,
                f"Document concept extracted from {doc_res.filename}.",
            )

    for tbl in doc_res.embedded_tables:
        top = tbl.concept_choices[0] if tbl.concept_choices else None
        if tbl.existing_concept_uri is not None and tbl.existing_concept_uri in existing_by_uri:
            _emit_existing(
                tbl.existing_concept_uri, tbl.citation, top, tbl.grounding_receipt_id, None
            )
        elif tbl.existing_concept_uri is None and tbl.is_scen04_candidate:
            cand_name = tbl.suggested_concept_name or tbl.table_caption or "DocumentTable"
            _emit_new(
                cand_name,
                tbl.citation,
                top,
                tbl.grounding_receipt_id,
                f"Document table concept extracted from {doc_res.filename}.",
            )

    return [*added_concepts.values(), *deltas]


__all__ = [
    "_hydrate_project_state",
    "_parse_steward_notes",
    "build_clean_cluster_descriptions",
    "load_active_concept_memories",
    "load_catalog_bundles_from_port",
    "load_project_evolution_locks",
    "load_project_grounding_inputs",
    "project_doc_deltas",
    "resolve_active_base_source",
    "resolve_active_glossary_labels",
    "resolve_latest_pinned_glossary",
]

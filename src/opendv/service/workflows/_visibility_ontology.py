"""Layer 4 Stage-2 Visibility Read Models (Glossary, Paginated Concepts, Concept Detail)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

import yaml

from opendv.models.diagnostics import DocumentCitationRef
from opendv.models.enrichment import EnrichmentRiskTier
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.project_spi import ArtifactKind
from opendv.models.wire_dtos_visibility import (
    ConceptAttrSpec,
    ConceptRelSpec,
    OntologyConceptDetailResp,
    OntologyConceptsPageResp,
    OntologyConceptSummary,
    OntologyGlossaryResp,
    OntologyGroundingSource,
    TableBindingSpec,
)
from opendv.project.core.service import ProjectService
from opendv.service._glossary_store import (
    get_active_glossary,
    get_staged_glossary_draft,
    get_staged_glossary_patch,
)
from opendv.service._mcp_ports import list_all_project_artifacts
from opendv.service.workflows._discovery_wave_ops import active_evolution_locks_for_project
from opendv.service.workflows._run_adapters import validate_project_id_or_error
from opendv.service.workflows._visibility_freshness import (
    build_page_meta,
    compute_freshness_envelope,
    derive_concept_cluster,
    derive_source_origin,
    load_active_ontology_raw,
    map_confidence_tier,
    validate_page_bounds,
)


def _derive_grounding_source(raw: Mapping[str, Any]) -> OntologyGroundingSource:
    exts = [e for e in (raw.get("external_mappings") or ()) if isinstance(e, Mapping)]
    has_fibo = any(
        "glossary" not in str(e.get("reference_pack_id") or "").lower()
        and str(e.get("standard_uri") or "")
        for e in exts
    )
    has_glossary = any("glossary" in str(e.get("reference_pack_id") or "").lower() for e in exts)
    if has_fibo and has_glossary:
        return "mixed"
    if has_fibo:
        return "fibo"
    if has_glossary:
        return "glossary"
    gp = str(raw.get("grounding_path") or "").upper()
    if gp == "PATH_A1":
        return "fibo"
    if gp in ("PATH_A2", "PATH_B1"):
        return "glossary"
    return "inferred"


def _locked_concept_hub_names(project_service: ProjectService, project_id: str) -> set[str]:
    locks = active_evolution_locks_for_project(project_service, project_id)
    locked: set[str] = set()
    for lk in locks:
        for hub_name in lk.locked_hub_bks:
            locked.add(hub_name.lower())
            locked.add(hub_name.lower().removeprefix("hub_"))
    return locked


def _is_concept_locked(name: str, uri: str, locked_hubs: set[str]) -> bool:
    slug = name.strip().lower().replace(" ", "_")
    return (
        slug in locked_hubs
        or f"hub_{slug}" in locked_hubs
        or uri.split(":")[-1].strip().lower() in locked_hubs
    )


def get_ontology_glossary(project_service: ProjectService, project_id: str) -> OntologyGlossaryResp:
    """Return active pinned glossary + pending staged draft/patch for Stage 2 Holds tab."""
    clean_pid = validate_project_id_or_error(project_id)
    freshness = compute_freshness_envelope(project_service, clean_pid)
    active = get_active_glossary(project_service, clean_pid)
    draft = get_staged_glossary_draft(project_service, clean_pid)
    patch = get_staged_glossary_patch(project_service, clean_pid)

    draft_yaml: str | None = None
    draft_sha: str | None = None
    if draft is not None:
        draft_yaml = draft.draft_glossary_yaml
        draft_sha = draft.draft_sha256
    elif patch is not None:
        draft_yaml = yaml.safe_dump(patch.model_dump(mode="json"), sort_keys=False)
        draft_sha = patch.patch_sha256

    provenance: Literal["local_steward_pinned", "imported_unverified", "none"]
    if active is not None:
        status: Literal["ACTIVE", "DRAFT_PENDING", "EMPTY"] = (
            "DRAFT_PENDING" if draft_yaml is not None else "ACTIVE"
        )
        provenance = active.provenance
        active_yaml: str | None = active.yaml_text
        active_sha: str | None = active.glossary_sha256
    else:
        status = "DRAFT_PENDING" if draft_yaml is not None else "EMPTY"
        provenance = "none"
        active_yaml = None
        active_sha = None

    return OntologyGlossaryResp(
        freshness=freshness,
        status=status,
        provenance=provenance,
        active_yaml=active_yaml,
        active_sha256=active_sha,
        draft_yaml=draft_yaml,
        draft_sha256=draft_sha,
    )


def _concept_rel_counts(raw_ont: Mapping[str, Any] | None) -> dict[str, int]:
    counts: dict[str, int] = {}
    if not raw_ont:
        return counts
    for rel in raw_ont.get("relationships") or ():
        if not isinstance(rel, Mapping):
            continue
        for key in ("source_concept_uri", "target_concept_uri"):
            uri = str(rel.get(key) or "")
            if uri:
                counts[uri] = counts.get(uri, 0) + 1
    return counts


def _raw_to_concept_summary(
    raw: Mapping[str, Any],
    *,
    layer: Literal["committed", "staged"],
    rel_count: int,
    locked_hubs: set[str],
) -> OntologyConceptSummary:
    uri = str(raw.get("concept_uri") or "")
    name = str(raw.get("concept_name") or uri)
    tbs = raw.get("table_bindings") or []
    cits = raw.get("source_citations") or []
    attrs = raw.get("attributes") or []
    tier = (
        map_confidence_tier(raw.get("grounding_path") or raw.get("status"))
        if layer == "staged"
        else None
    )
    raw_rt = raw.get("risk_tier")
    risk_tier: EnrichmentRiskTier | None = (
        raw_rt
        if layer == "staged" and raw_rt in ("LOW_DESCRIPTIVE", "HIGH_STRUCTURAL")
        else ("LOW_DESCRIPTIVE" if layer == "staged" else None)
    )
    return OntologyConceptSummary(
        concept_uri=uri,
        concept_name=name,
        cluster=derive_concept_cluster(raw),
        layer=layer,
        grounding_source=_derive_grounding_source(raw),
        source_origin=derive_source_origin(tbs, cits),
        confidence_tier=tier,
        key_tier=str(raw.get("key_authority_tier") or "TIER_2_ENTERPRISE_SOR"),
        bkcc=str(raw["bkcc_default"]) if raw.get("bkcc_default") else None,
        attr_count=len(attrs),
        rel_count=rel_count,
        binding_count=len(tbs) + len(cits),
        is_locked=_is_concept_locked(name, uri, locked_hubs),
        risk_tier=risk_tier,
    )


def list_ontology_concepts(
    project_service: ProjectService,
    project_id: str,
    *,
    layer: Literal["committed", "staged"] = "committed",
    q: str | None = None,
    cluster: str | None = None,
    source_origin: str | None = None,
    grounding: str | None = None,
    tier: str | None = None,
    locked: bool | None = None,
    limit: int = 50,
    offset: int = 0,
) -> OntologyConceptsPageResp:
    """List paginated committed Graph-A concepts or staged Extracted Evidence candidates."""
    clean_pid = validate_project_id_or_error(project_id)
    eff_limit, eff_offset = validate_page_bounds(limit, offset)
    freshness = compute_freshness_envelope(project_service, clean_pid)
    locked_hubs = _locked_concept_hub_names(project_service, clean_pid)
    _, raw_ont = load_active_ontology_raw(project_service, clean_pid)
    rel_counts = _concept_rel_counts(raw_ont)

    entries: list[OntologyConceptSummary] = []
    if layer == "staged":
        staged_envs = list_all_project_artifacts(
            project_service,
            clean_pid,
            kind=ArtifactKind.STAGED_CANDIDATE,
            is_active_only=True,
            include_payload=True,
        )
        for env in staged_envs:
            if not isinstance(env.payload, dict):
                continue
            entries.append(
                _raw_to_concept_summary(
                    env.payload,
                    layer="staged",
                    rel_count=0,
                    locked_hubs=locked_hubs,
                )
            )
    else:
        for raw in (raw_ont or {}).get("concepts") or ():
            if not isinstance(raw, Mapping):
                continue
            uri = str(raw.get("concept_uri") or "")
            entries.append(
                _raw_to_concept_summary(
                    raw,
                    layer="committed",
                    rel_count=rel_counts.get(uri, 0),
                    locked_hubs=locked_hubs,
                )
            )

    facets: dict[str, dict[str, int]] = {
        "cluster": {},
        "source_origin": {},
        "grounding_source": {},
        "confidence_tier": {},
    }
    q_clean = (q or "").strip().lower()
    filtered: list[OntologyConceptSummary] = []
    for item in entries:
        facets["cluster"][item.cluster] = facets["cluster"].get(item.cluster, 0) + 1
        facets["source_origin"][item.source_origin] = (
            facets["source_origin"].get(item.source_origin, 0) + 1
        )
        facets["grounding_source"][item.grounding_source] = (
            facets["grounding_source"].get(item.grounding_source, 0) + 1
        )
        if item.confidence_tier:
            facets["confidence_tier"][item.confidence_tier] = (
                facets["confidence_tier"].get(item.confidence_tier, 0) + 1
            )
        if cluster and item.cluster.lower() != cluster.strip().lower():
            continue
        if source_origin and item.source_origin != source_origin:
            continue
        if grounding and item.grounding_source != grounding:
            continue
        if tier and (item.confidence_tier or "").upper() != tier.strip().upper():
            continue
        if locked is not None and item.is_locked != locked:
            continue
        if (
            q_clean
            and q_clean not in item.concept_name.lower()
            and q_clean not in item.concept_uri.lower()
            and q_clean not in item.cluster.lower()
        ):
            continue
        filtered.append(item)

    page_meta, sliced = build_page_meta(filtered, limit=eff_limit, offset=eff_offset, facets=facets)
    return OntologyConceptsPageResp(freshness=freshness, page=page_meta, items=sliced)


def get_ontology_concept_detail(
    project_service: ProjectService,
    project_id: str,
    concept_uri: str,
) -> OntologyConceptDetailResp:
    """Return scoped detail, citations, table bindings, neighbors, and read-only YAML slice."""
    clean_pid = validate_project_id_or_error(project_id)
    freshness = compute_freshness_envelope(project_service, clean_pid)
    locked_hubs = _locked_concept_hub_names(project_service, clean_pid)
    _, raw_ont = load_active_ontology_raw(project_service, clean_pid)

    target_raw: dict[str, Any] | None = None
    target_layer: Literal["committed", "staged"] = "committed"
    for raw in (raw_ont or {}).get("concepts") or ():
        if isinstance(raw, dict) and raw.get("concept_uri") == concept_uri:
            target_raw = raw
            break

    if target_raw is None:
        staged_envs = list_all_project_artifacts(
            project_service,
            clean_pid,
            kind=ArtifactKind.STAGED_CANDIDATE,
            is_active_only=True,
            include_payload=True,
        )
        for env in staged_envs:
            if isinstance(env.payload, dict) and env.payload.get("concept_uri") == concept_uri:
                target_raw = env.payload
                target_layer = "staged"
                break

    if target_raw is None:
        raise OpenDVError(
            f"Concept '{concept_uri}' not found in project '{clean_pid}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )

    rels: list[ConceptRelSpec] = []
    neighbors: set[str] = set()
    for rel in (raw_ont or {}).get("relationships") or ():
        if not isinstance(rel, Mapping):
            continue
        src_u = str(rel.get("source_concept_uri") or "")
        dst_u = str(rel.get("target_concept_uri") or "")
        if src_u != concept_uri and dst_u != concept_uri:
            continue
        direction: Literal["outgoing", "incoming"] = (
            "outgoing" if src_u == concept_uri else "incoming"
        )
        other = dst_u if direction == "outgoing" else src_u
        if other and other != concept_uri:
            neighbors.add(other)
        rels.append(
            ConceptRelSpec(
                relationship_uri=str(rel.get("relationship_uri") or ""),
                relationship_name=str(rel.get("relationship_name") or ""),
                source_concept_uri=src_u,
                target_concept_uri=dst_u,
                cardinality=str(rel.get("cardinality") or "MANY_TO_ONE"),
                target_link=str(rel.get("target_link") or ""),
                direction=direction,
                source_citations=[
                    DocumentCitationRef.model_validate(c)
                    for c in (rel.get("source_citations") or ())
                    if isinstance(c, Mapping)
                ],
            )
        )

    summary = _raw_to_concept_summary(
        target_raw,
        layer=target_layer,
        rel_count=len(rels),
        locked_hubs=locked_hubs,
    )
    attrs = [
        ConceptAttrSpec(
            name=str(a.get("name") or ""),
            logical_type=str(a.get("logical_type") or "UTF8_STRING"),
            sql_type_hint=str(a["sql_type_hint"]) if a.get("sql_type_hint") else None,
            nullable=bool(a.get("nullable", True)),
            is_business_key=bool(a.get("is_business_key", False)),
            is_pii=bool(a.get("is_pii", False)),
            description=str(a.get("description") or ""),
            synonyms=[str(s) for s in (a.get("synonyms") or ())],
            source_citations=[
                DocumentCitationRef.model_validate(c)
                for c in (a.get("source_citations") or ())
                if isinstance(c, Mapping)
            ],
        )
        for a in (target_raw.get("attributes") or ())
        if isinstance(a, Mapping)
    ]
    bindings = [
        TableBindingSpec(
            source_id=str(tb.get("source_id") or ""),
            table_id=str(tb.get("table_id") or ""),
            col_name=str(tb.get("col_name") or ""),
            match_confidence="exact_column"
            if str(tb.get("col_name") or "")
            else "table_level_inferred",
        )
        for tb in (target_raw.get("table_bindings") or ())
        if isinstance(tb, Mapping)
    ]
    citations = [
        DocumentCitationRef.model_validate(c)
        for c in (target_raw.get("source_citations") or ())
        if isinstance(c, Mapping)
    ]
    scoped_yaml = yaml.safe_dump(
        {"concept": target_raw, "relationships": [r.model_dump(mode="json") for r in rels]},
        sort_keys=False,
    )
    return OntologyConceptDetailResp(
        freshness=freshness,
        summary=summary,
        description=str(target_raw.get("description") or target_raw.get("rationale") or ""),
        synonyms=[str(s) for s in (target_raw.get("synonyms") or ())],
        attributes=attrs,
        relationships=rels,
        table_bindings=bindings,
        document_citations=citations,
        neighbor_uris=sorted(neighbors),
        scoped_yaml=scoped_yaml,
    )

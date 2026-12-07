"""Layer 4 Stage-2 Visibility Read Models (Glossary, Paginated Concepts, Concept Detail)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Literal

import yaml

from opendv.grounding.providers.glossary.loader import load_glossary
from opendv.models.diagnostics import DocumentCitationRef, ExternalMcpEvidenceRef
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding_ext import GlossaryPatchOp
from opendv.models.ontology import ExternalMapping
from opendv.models.wire_dtos_visibility import (
    ColumnAccountabilityResp,
    ConceptAttrSpec,
    ConceptRelSpec,
    OntologyConceptDetailResp,
    OntologyConceptsPageResp,
    OntologyConceptSummary,
    OntologyGlossaryResp,
    TableBindingSpec,
)
from opendv.project.core.service import ProjectService
from opendv.service._glossary_store import (
    get_active_glossary,
    get_staged_glossary_draft,
    get_staged_glossary_patch,
)
from opendv.service.workflows._discovery_wave_ops import active_evolution_locks_for_project
from opendv.service.workflows._glossary_approval import (
    apply_glossary_patch_ops,
    dump_glossary_yaml,
)
from opendv.service.workflows._run_adapters import validate_project_id_or_error
from opendv.service.workflows._staged_merge import dedupe_models
from opendv.service.workflows._visibility_accountability import (
    get_ontology_accountability as _get_ontology_accountability,
)
from opendv.service.workflows._visibility_freshness import (
    build_page_meta,
    compute_freshness_envelope,
    derive_concept_cluster,
    derive_source_origin,
    load_active_ontology_raw,
    map_confidence_tier,
    validate_page_bounds,
)
from opendv.service.workflows._visibility_ontology_staged import (
    StagedConceptAggregate,
    append_unique_str,
    derive_grounding_source_from_parts,
    is_concept_locked_uri,
    load_staged_ontology_overlay,
    merge_attr_specs,
    merge_bindings,
    merge_ext_mappings,
    merge_rel_specs,
    staged_agg_to_summary,
    to_attr_spec,
    to_binding_spec,
)


def _locked_concept_hub_names(project_service: ProjectService, project_id: str) -> set[str]:
    locks = active_evolution_locks_for_project(project_service, project_id)
    locked: set[str] = set()
    for lk in locks:
        for hub_name in lk.locked_hub_bks:
            locked.add(hub_name.lower())
            locked.add(hub_name.lower().removeprefix("hub_"))
    return locked


def get_ontology_glossary(project_service: ProjectService, project_id: str) -> OntologyGlossaryResp:
    """Return active pinned glossary + pending staged draft/patch for Stage 2 Holds tab."""
    clean_pid = validate_project_id_or_error(project_id)
    freshness = compute_freshness_envelope(project_service, clean_pid)
    active = get_active_glossary(project_service, clean_pid)
    draft = get_staged_glossary_draft(project_service, clean_pid)
    patch = get_staged_glossary_patch(project_service, clean_pid)

    pending_patch = (
        patch if patch is not None and patch.approval_status == "PENDING_STEWARD_APPROVAL" else None
    )
    pending_draft = (
        draft if draft is not None and draft.approval_status == "PENDING_STEWARD_APPROVAL" else None
    )

    draft_yaml: str | None = None
    draft_sha: str | None = None
    draft_kind: Literal["draft", "patch"] | None = None
    draft_approval_status: Literal["PENDING_STEWARD_APPROVAL", "APPROVED", "REJECTED"] | None = (
        None
    )
    patch_operations: list[GlossaryPatchOp] = []
    draft_merged_preview_yaml: str | None = None

    if pending_patch is not None:
        draft_yaml = yaml.safe_dump(pending_patch.model_dump(mode="json"), sort_keys=False)
        draft_sha = pending_patch.patch_sha256
        draft_kind = "patch"
        draft_approval_status = pending_patch.approval_status
        patch_operations = list(pending_patch.operations)
        if active is not None:
            try:
                base_loaded = load_glossary(glossary_text=active.yaml_text)
                patched_doc = apply_glossary_patch_ops(
                    base_loaded.document, pending_patch.operations
                )
                draft_merged_preview_yaml = dump_glossary_yaml(patched_doc)
            except (OpenDVError, ValueError):
                draft_merged_preview_yaml = None
    elif pending_draft is not None:
        draft_yaml = pending_draft.draft_glossary_yaml
        draft_sha = pending_draft.draft_sha256
        draft_kind = "draft"
        draft_approval_status = pending_draft.approval_status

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
        draft_kind=draft_kind,
        draft_approval_status=draft_approval_status,
        patch_operations=patch_operations,
        draft_merged_preview_yaml=draft_merged_preview_yaml,
    )


def get_ontology_accountability(
    project_service: ProjectService,
    project_id: str,
    *,
    wave_id: str | None = None,
) -> ColumnAccountabilityResp:
    """Delegate Stage 2 column accountability projection to _visibility_accountability."""
    return _get_ontology_accountability(project_service, project_id, wave_id=wave_id)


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


def _committed_rels_for_uri(
    raw_ont: Mapping[str, Any] | None, concept_uri: str
) -> list[ConceptRelSpec]:
    rels: list[ConceptRelSpec] = []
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
        rels.append(
            ConceptRelSpec(
                relationship_uri=str(rel.get("relationship_uri") or ""),
                relationship_name=str(rel.get("relationship_name") or ""),
                source_concept_uri=src_u,
                target_concept_uri=dst_u,
                cardinality=str(rel.get("cardinality") or "MANY_TO_ONE"),
                target_link=str(rel.get("target_link") or ""),
                direction=direction,
            )
        )
    return rels


def _merge_committed_parts(
    raw: Mapping[str, Any],
    agg: StagedConceptAggregate | None,
    rel_cands: Sequence[str] = (),
) -> tuple[
    list[ConceptAttrSpec],
    list[TableBindingSpec],
    list[DocumentCitationRef],
    list[ExternalMapping],
    list[ExternalMcpEvidenceRef],
    list[str],
    str,
    list[str],
]:
    def _maps(key: str) -> list[Mapping[str, Any]]:
        return [x for x in (raw.get(key) or ()) if isinstance(x, Mapping)]

    c_attrs = [to_attr_spec(a, origin="committed") for a in _maps("attributes")]
    if agg and agg.attr_patches:
        c_attrs = [
            a.apply_patch(agg.attr_patches[a.name]) if a.name in agg.attr_patches else a
            for a in c_attrs
        ]
    attrs = merge_attr_specs(c_attrs, agg.attributes if agg else ())
    bindings = merge_bindings(
        [to_binding_spec(tb) for tb in _maps("table_bindings")],
        agg.table_bindings if agg else (),
    )
    citations = dedupe_models(
        [DocumentCitationRef.model_validate(c) for c in _maps("source_citations")],
        agg.source_citations if agg else [],
    )
    ext_maps = merge_ext_mappings(
        [ExternalMapping.model_validate(m) for m in _maps("external_mappings")],
        agg.external_mappings if agg else (),
    )
    mcp_ev = dedupe_models(
        [ExternalMcpEvidenceRef.model_validate(e) for e in _maps("mcp_evidence")],
        agg.mcp_evidence if agg else [],
    )
    syns = [str(s) for s in (raw.get("synonyms") or ())]
    if agg:
        append_unique_str(syns, agg.synonyms)
    desc = (
        agg.description
        if agg is not None and agg.description_overridden
        else str(raw.get("description") or raw.get("rationale") or "")
    )
    cids = list(dict.fromkeys([*(agg.candidate_ids if agg else ()), *rel_cands]))
    return attrs, bindings, citations, ext_maps, mcp_ev, syns, desc, cids


def _raw_to_concept_summary(
    raw: Mapping[str, Any],
    *,
    layer: Literal["committed", "staged"],
    rel_count: int,
    locked_hubs: set[str],
    agg: StagedConceptAggregate | None = None,
    raw_ont: Mapping[str, Any] | None = None,
    rel_cands: Sequence[str] = (),
    staged_rels: Sequence[ConceptRelSpec] = (),
) -> OntologyConceptSummary:
    uri = str(raw.get("concept_uri") or "")
    name = str(raw.get("concept_name") or uri)
    attrs, binds, cits, exts, _, _, _, cids = _merge_committed_parts(raw, agg, rel_cands)
    eff_rel_count = (
        len(merge_rel_specs(_committed_rels_for_uri(raw_ont, uri), staged_rels))
        if (agg is not None or staged_rels)
        else rel_count
    )
    has_staged = bool(cids or agg is not None or staged_rels)
    tier = (
        map_confidence_tier(raw.get("grounding_path") or raw.get("status"))
        if layer == "staged"
        else None
    )
    gp = (agg.grounding_path if agg else None) or (str(raw.get("grounding_path") or "") or None)
    return OntologyConceptSummary(
        concept_uri=uri,
        concept_name=name,
        cluster=derive_concept_cluster(raw),
        layer=layer,
        grounding_source=derive_grounding_source_from_parts(exts, gp),
        source_origin=derive_source_origin(binds, cits),
        confidence_tier=tier,
        key_tier=str(raw.get("key_authority_tier") or "TIER_2_ENTERPRISE_SOR"),
        bkcc=str(raw["bkcc_default"]) if raw.get("bkcc_default") else None,
        attr_count=len(attrs),
        rel_count=eff_rel_count,
        binding_count=len(binds) + len(cits),
        is_locked=is_concept_locked_uri(name, uri, locked_hubs),
        has_staged_updates=has_staged,
        candidate_ids=cids,
    )


def list_ontology_concepts(
    project_service: ProjectService,
    project_id: str,
    *,
    layer: Literal["committed", "staged", "all"] = "committed",
    q: str | None = None,
    cluster: str | None = None,
    source_origin: str | None = None,
    grounding: str | None = None,
    tier: str | None = None,
    locked: bool | None = None,
    limit: int = 50,
    offset: int = 0,
) -> OntologyConceptsPageResp:
    """List paginated committed Graph-A concepts, staged candidates, or both."""
    clean_pid = validate_project_id_or_error(project_id)
    eff_limit, eff_offset = validate_page_bounds(limit, offset)
    freshness = compute_freshness_envelope(project_service, clean_pid)
    locked_hubs = _locked_concept_hub_names(project_service, clean_pid)
    _, raw_ont = load_active_ontology_raw(project_service, clean_pid)
    rel_counts = _concept_rel_counts(raw_ont)
    committed_raws = [
        r for r in ((raw_ont or {}).get("concepts") or ()) if isinstance(r, Mapping)
    ]
    committed_names = {
        str(r.get("concept_uri") or ""): str(r.get("concept_name") or "")
        for r in committed_raws
        if r.get("concept_uri")
    }
    ns = str((raw_ont or {}).get("domain_namespace") or "domain")
    overlay = (
        load_staged_ontology_overlay(
            project_service, clean_pid, domain_namespace=ns, committed_names=committed_names
        )
        if layer in ("staged", "all")
        else None
    )

    entries: list[OntologyConceptSummary] = []
    seen_uris: set[str] = set()
    if layer in ("committed", "all"):
        for raw in committed_raws:
            uri = str(raw.get("concept_uri") or "")
            seen_uris.add(uri)
            agg = overlay.by_uri.get(uri) if overlay else None
            s_rels = overlay.rels_by_uri.get(uri, []) if overlay else []
            r_cands = overlay.rel_cands_by_uri.get(uri, []) if overlay else []
            entries.append(
                _raw_to_concept_summary(
                    raw,
                    layer="committed",
                    rel_count=rel_counts.get(uri, 0),
                    locked_hubs=locked_hubs,
                    agg=agg if layer == "all" else None,
                    raw_ont=raw_ont if layer == "all" else None,
                    rel_cands=r_cands if layer == "all" else (),
                    staged_rels=s_rels if layer == "all" else (),
                )
            )
    if layer in ("staged", "all") and overlay is not None:
        for uri, agg in overlay.by_uri.items():
            if uri in seen_uris:
                continue
            seen_uris.add(uri)
            entries.append(
                staged_agg_to_summary(
                    agg,
                    rel_count=len(overlay.rels_by_uri.get(uri, ())),
                    extra_candidate_ids=overlay.rel_cands_by_uri.get(uri, ()),
                    locked_hubs=locked_hubs,
                )
            )

    facets: dict[str, dict[str, int]] = {
        "cluster": {}, "source_origin": {}, "grounding_source": {}, "confidence_tier": {},
    }

    def _bump(bucket: str, val: str | None) -> None:
        if val:
            facets[bucket][val] = facets[bucket].get(val, 0) + 1

    q_clean = (q or "").strip().lower()
    filtered: list[OntologyConceptSummary] = []
    for item in entries:
        _bump("cluster", item.cluster)
        _bump("source_origin", item.source_origin)
        _bump("grounding_source", item.grounding_source)
        _bump("confidence_tier", item.confidence_tier)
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
    committed_names: dict[str, str] = {}
    for raw in (raw_ont or {}).get("concepts") or ():
        if isinstance(raw, dict):
            u = str(raw.get("concept_uri") or "")
            if u:
                committed_names[u] = str(raw.get("concept_name") or "")
            if u == concept_uri:
                target_raw = raw

    ns = str((raw_ont or {}).get("domain_namespace") or "domain")
    overlay = load_staged_ontology_overlay(
        project_service, clean_pid, domain_namespace=ns, committed_names=committed_names
    )
    resolved_uri = overlay.resolve_uri(concept_uri)
    agg = overlay.by_uri.get(resolved_uri) or overlay.by_uri.get(concept_uri)
    if target_raw is None and agg is None:
        raise OpenDVError(
            f"Concept '{concept_uri}' not found in project '{clean_pid}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )

    eff_uri = concept_uri if target_raw is not None else (agg.concept_uri if agg else resolved_uri)
    staged_rels = overlay.rels_by_uri.get(eff_uri) or overlay.rels_by_uri.get(concept_uri) or []
    rel_cands = (
        overlay.rel_cands_by_uri.get(eff_uri) or overlay.rel_cands_by_uri.get(concept_uri) or []
    )
    rel_ops = overlay.rel_ops_by_uri.get(eff_uri) or overlay.rel_ops_by_uri.get(concept_uri) or []
    rels = merge_rel_specs(_committed_rels_for_uri(raw_ont, eff_uri), staged_rels)
    neighbors = sorted(
        {
            other
            for r in rels
            for other in (
                r.target_concept_uri if r.direction == "outgoing" else r.source_concept_uri,
            )
            if other and other != eff_uri
        }
    )

    if target_raw is not None:
        attrs, bindings, citations, ext_maps, mcp_ev, syns, desc, cids = _merge_committed_parts(
            target_raw, agg, rel_cands
        )
        s_ops = [*(agg.staged_ops if agg else ()), *rel_ops]
        has_staged = bool(cids or s_ops or agg is not None)
        summary = _raw_to_concept_summary(
            target_raw,
            layer="committed",
            rel_count=len(rels),
            locked_hubs=locked_hubs,
            agg=agg,
            raw_ont=raw_ont,
            rel_cands=rel_cands,
            staged_rels=staged_rels,
        )
        yaml_concept = dict(target_raw)
        yaml_concept.update(
            {
                "description": desc,
                "synonyms": syns,
                "attributes": [a.model_dump(mode="json") for a in attrs],
                "table_bindings": [b.model_dump(mode="json") for b in bindings],
                "source_citations": [c.model_dump(mode="json") for c in citations],
            }
        )
    else:
        assert agg is not None
        attrs, bindings = list(agg.attributes), list(agg.table_bindings)
        citations, ext_maps = list(agg.source_citations), list(agg.external_mappings)
        mcp_ev, syns, desc = list(agg.mcp_evidence), list(agg.synonyms), agg.description
        cids = list(dict.fromkeys([*agg.candidate_ids, *rel_cands]))
        s_ops = [*agg.staged_ops, *rel_ops]
        has_staged = True
        summary = staged_agg_to_summary(
            agg, rel_count=len(rels), extra_candidate_ids=rel_cands, locked_hubs=locked_hubs
        )
        yaml_concept = {
            "concept_uri": agg.concept_uri,
            "concept_name": agg.concept_name,
            "description": desc,
            "key_authority_tier": agg.key_authority_tier,
            "bkcc_default": agg.bkcc_default,
            "synonyms": syns,
            "attributes": [a.model_dump(mode="json") for a in attrs],
            "table_bindings": [b.model_dump(mode="json") for b in bindings],
            "source_citations": [c.model_dump(mode="json") for c in citations],
            "external_mappings": [m.model_dump(mode="json") for m in ext_maps],
        }

    scoped_yaml = yaml.safe_dump(
        {"concept": yaml_concept, "relationships": [r.model_dump(mode="json") for r in rels]},
        sort_keys=False,
    )
    return OntologyConceptDetailResp(
        freshness=freshness,
        summary=summary,
        description=desc,
        synonyms=syns,
        attributes=attrs,
        relationships=rels,
        table_bindings=bindings,
        document_citations=citations,
        neighbor_uris=neighbors,
        scoped_yaml=scoped_yaml,
        has_staged_updates=has_staged,
        candidate_ids=cids,
        staged_ops=s_ops,
        grounding_path=agg.grounding_path if agg else None,
        bm25_score=agg.bm25_score if agg else None,
        external_mappings=ext_maps,
        mcp_evidence=mcp_ev,
    )

"""Layer 4 Stage-2 Visibility Read Models (Glossary, Paginated Concepts, Concept Detail)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Literal

import yaml

from opendv.grounding.providers.glossary.loader import load_glossary
from opendv.models.diagnostics import DocumentCitationRef, ExternalMcpEvidenceRef
from opendv.models.enrichment import EnrichmentRiskTier
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding_ext import GlossaryPatchOp
from opendv.models.ontology import ExternalMapping
from opendv.models.project_spi import ArtifactKind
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
from opendv.service.workflows._staged_merge import active_payloads, dedupe_models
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
from opendv.service.workflows._visibility_ontology_enums import (
    build_staged_enum_detail,
    staged_enum_to_summary,
)
from opendv.service.workflows._visibility_ontology_enums import (
    committed_rels_for_uri as _committed_rels_for_uri,
)
from opendv.service.workflows._visibility_ontology_enums import (
    concept_rel_counts as _concept_rel_counts,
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


def _doc_cits(raw: Any) -> list[DocumentCitationRef]:
    return [DocumentCitationRef.model_validate(c) for c in (raw or ()) if isinstance(c, Mapping)]


def _cand_risk_map(project_service: ProjectService, project_id: str) -> dict[str, str]:
    return {
        str(p.get("candidate_id") or ""): str(p.get("risk_tier") or "")
        for p in active_payloads(project_service, project_id, ArtifactKind.STAGED_CANDIDATE)
    }


def _with_staged_risk(
    s: OntologyConceptSummary, cand_rt: Mapping[str, str]
) -> OntologyConceptSummary:
    rt: EnrichmentRiskTier = (
        "HIGH_STRUCTURAL"
        if any(cand_rt.get(cid) == "HIGH_STRUCTURAL" for cid in s.candidate_ids)
        else "LOW_DESCRIPTIVE"
    )
    return s.model_copy(update={"risk_tier": rt})


def _locked_concept_hub_names(project_service: ProjectService, project_id: str) -> set[str]:
    return {
        s
        for lk in active_evolution_locks_for_project(project_service, project_id)
        for h in lk.locked_hub_bks
        for s in (h.lower(), h.lower().removeprefix("hub_"))
    }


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
    *,
    wave_id: str | None = None,
) -> ColumnAccountabilityResp:
    """Delegate Stage 2 column accountability projection to _visibility_accountability."""
    return _get_ontology_accountability(project_service, project_id, wave_id=wave_id)


def _merge_committed_parts(
    raw: Mapping[str, Any], agg: StagedConceptAggregate | None, rel_cands: Sequence[str] = ()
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

    c_attrs = [
        to_attr_spec(a, origin="committed").model_copy(
            update={
                "synonyms": [str(s) for s in (a.get("synonyms") or ()) if s],
                "source_citations": _doc_cits(a.get("source_citations")),
            }
        )
        for a in _maps("attributes")
    ]
    if agg and agg.attr_patches:
        c_attrs = [
            a.apply_patch(agg.attr_patches[a.name]) if a.name in agg.attr_patches else a
            for a in c_attrs
        ]
    attrs = merge_attr_specs(c_attrs, agg.attributes if agg else ())
    bindings = merge_bindings(
        [to_binding_spec(tb) for tb in _maps("table_bindings")], agg.table_bindings if agg else ()
    )
    citations = dedupe_models(
        _doc_cits(raw.get("source_citations")), agg.source_citations if agg else []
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
    return attrs, bindings, citations, ext_maps, mcp_ev, syns, desc, list(
        dict.fromkeys([*(agg.candidate_ids if agg else ()), *rel_cands])
    )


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
    gp = (agg.grounding_path if agg else None) or (str(raw.get("grounding_path") or "") or None)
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
        grounding_source=derive_grounding_source_from_parts(exts, gp),
        source_origin=derive_source_origin(binds, cits),
        confidence_tier=(
            map_confidence_tier(raw.get("grounding_path") or raw.get("status"))
            if layer == "staged"
            else None
        ),
        key_tier=str(raw.get("key_authority_tier") or "TIER_2_ENTERPRISE_SOR"),
        bkcc=str(raw["bkcc_default"]) if raw.get("bkcc_default") else None,
        attr_count=len(attrs),
        rel_count=eff_rel_count,
        binding_count=len(binds) + len(cits),
        is_locked=is_concept_locked_uri(name, uri, locked_hubs),
        has_staged_updates=bool(cids or agg is not None or staged_rels),
        candidate_ids=cids,
        review_flags=list(agg.review_flags) if agg else [],
        pending_confirmation_count=len(agg.tentative_items) if agg else 0,
        risk_tier=risk_tier,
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
    committed_raws = [r for r in ((raw_ont or {}).get("concepts") or ()) if isinstance(r, Mapping)]
    committed_names = {
        u: str(r.get("concept_name") or "")
        for r in committed_raws
        if (u := str(r.get("concept_uri") or ""))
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
        is_all = layer == "all"
        for raw in committed_raws:
            uri = str(raw.get("concept_uri") or "")
            seen_uris.add(uri)
            entries.append(
                _raw_to_concept_summary(
                    raw,
                    layer="committed",
                    rel_count=rel_counts.get(uri, 0),
                    locked_hubs=locked_hubs,
                    agg=overlay.by_uri.get(uri) if is_all and overlay else None,
                    raw_ont=raw_ont if is_all else None,
                    rel_cands=overlay.rel_cands_by_uri.get(uri, []) if is_all and overlay else (),
                    staged_rels=overlay.rels_by_uri.get(uri, []) if is_all and overlay else (),
                )
            )
    if layer in ("staged", "all") and overlay is not None:
        cand_rt = _cand_risk_map(project_service, clean_pid)
        for uri, agg in overlay.by_uri.items():
            if uri in seen_uris:
                continue
            seen_uris.add(uri)
            entries.append(
                _with_staged_risk(
                    staged_agg_to_summary(
                        agg,
                        rel_count=len(overlay.rels_by_uri.get(uri, ())),
                        extra_candidate_ids=overlay.rel_cands_by_uri.get(uri, ()),
                        locked_hubs=locked_hubs,
                    ),
                    cand_rt,
                )
            )
        for e_uri, e_agg in overlay.enums_by_uri.items():
            if e_uri not in seen_uris:
                seen_uris.add(e_uri)
                entries.append(_with_staged_risk(staged_enum_to_summary(e_agg), cand_rt))

    facets: dict[str, dict[str, int]] = {
        k: {} for k in ("cluster", "source_origin", "grounding_source", "confidence_tier")
    }
    q_clean = (q or "").strip().lower()
    filtered: list[OntologyConceptSummary] = []
    for item in entries:
        for b in facets:
            if (val := getattr(item, b)):
                facets[b][val] = facets[b].get(val, 0) + 1
        if (
            (cluster and item.cluster.lower() != cluster.strip().lower())
            or (source_origin and item.source_origin != source_origin)
            or (grounding and item.grounding_source != grounding)
            or (tier and (item.confidence_tier or "").upper() != tier.strip().upper())
            or (locked is not None and item.is_locked != locked)
            or (
                q_clean
                and q_clean not in f"{item.concept_name} {item.concept_uri} {item.cluster}".lower()
            )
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

    concepts_raw = [r for r in (raw_ont or {}).get("concepts") or () if isinstance(r, dict)]
    committed_names = {
        u: str(r.get("concept_name") or "")
        for r in concepts_raw
        if (u := str(r.get("concept_uri") or ""))
    }
    target_raw = next(
        (r for r in concepts_raw if str(r.get("concept_uri") or "") == concept_uri), None
    )

    ns = str((raw_ont or {}).get("domain_namespace") or "domain")
    overlay = load_staged_ontology_overlay(
        project_service, clean_pid, domain_namespace=ns, committed_names=committed_names
    )
    resolved_uri = overlay.resolve_uri(concept_uri)
    agg = overlay.by_uri.get(resolved_uri) or overlay.by_uri.get(concept_uri)
    if target_raw is None and agg is None:
        if (enum_agg := overlay.enums_by_uri.get(concept_uri)) is not None:
            return build_staged_enum_detail(enum_agg, freshness)
        raise OpenDVError(
            f"Concept '{concept_uri}' not found in project '{clean_pid}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )

    eff_uri = concept_uri if target_raw is not None else (agg.concept_uri if agg else resolved_uri)

    def _ov(m: Mapping[str, list[Any]]) -> list[Any]:
        return m.get(eff_uri) or m.get(concept_uri) or []

    staged_rels, rel_cands, rel_ops = (
        _ov(overlay.rels_by_uri),
        _ov(overlay.rel_cands_by_uri),
        _ov(overlay.rel_ops_by_uri),
    )
    raw_rel_cits = {
        (r.get("relationship_uri"), r.get("source_concept_uri"), r.get("target_concept_uri")): (
            _doc_cits(r.get("source_citations"))
        )
        for r in ((raw_ont or {}).get("relationships") or ())
        if isinstance(r, Mapping)
    }
    rels = [
        r.model_copy(update={"source_citations": cits})
        if not r.source_citations
        and (
            cits := raw_rel_cits.get(
                (r.relationship_uri, r.source_concept_uri, r.target_concept_uri)
            )
        )
        else r
        for r in merge_rel_specs(_committed_rels_for_uri(raw_ont, eff_uri), staged_rels)
    ]
    neighbors = sorted(
        {
            o
            for r in rels
            if (o := r.target_concept_uri if r.direction == "outgoing" else r.source_concept_uri)
            and o != eff_uri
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
        yaml_concept: dict[str, Any] = dict(target_raw)
    else:
        assert agg is not None
        attrs, bindings = list(agg.attributes), list(agg.table_bindings)
        citations, ext_maps = list(agg.source_citations), list(agg.external_mappings)
        mcp_ev, syns, desc = list(agg.mcp_evidence), list(agg.synonyms), agg.description
        cids = list(dict.fromkeys([*agg.candidate_ids, *rel_cands]))
        s_ops, has_staged = [*agg.staged_ops, *rel_ops], True
        summary = _with_staged_risk(
            staged_agg_to_summary(
                agg, rel_count=len(rels), extra_candidate_ids=rel_cands, locked_hubs=locked_hubs
            ),
            _cand_risk_map(project_service, clean_pid),
        )
        yaml_concept = {
            "concept_uri": agg.concept_uri,
            "concept_name": agg.concept_name,
            "key_authority_tier": agg.key_authority_tier,
            "bkcc_default": agg.bkcc_default,
            "external_mappings": [m.model_dump(mode="json") for m in ext_maps],
        }
    yaml_concept.update(
        {
            "description": desc,
            "synonyms": syns,
            "attributes": [a.model_dump(mode="json") for a in attrs],
            "table_bindings": [b.model_dump(mode="json") for b in bindings],
            "source_citations": [c.model_dump(mode="json") for c in citations],
        }
    )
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
        review_flags=list(agg.review_flags) if agg else [],
        tentative_items=list(agg.tentative_items) if agg else [],
    )

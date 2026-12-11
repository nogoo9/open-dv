"""Track A3/A4 staged enumeration indexing, tentative segregation, and committed rel helpers."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

import yaml

from opendv.models.diagnostics import DocumentCitationRef
from opendv.models.ontology import ExternalMapping
from opendv.models.ontology_deltas import AddEnumeration, AddEnumerationCode
from opendv.models.project import StagedCandidateSpec
from opendv.models.project_spi import ArtifactKind
from opendv.models.wire_dtos_visibility import (
    ConceptRelSpec,
    FreshnessEnvelope,
    OntologyConceptDetailResp,
    OntologyConceptSummary,
    OntologyGroundingSource,
    TableBindingSpec,
    TentativeConceptItem,
)
from opendv.project.core.service import ProjectService
from opendv.service.workflows._staged_merge import active_payloads
from opendv.service.workflows._visibility_freshness import (
    derive_concept_cluster,
    derive_source_origin,
    map_confidence_tier,
)

GroundingPath = Literal["PATH_A1", "PATH_A2", "PATH_B1", "PATH_B2"]
_PATH_RANK: dict[str, int] = {"PATH_A1": 4, "PATH_A2": 3, "PATH_B1": 2, "PATH_B2": 1}


@dataclass
class StagedEnumAggregate:
    """Aggregated active staged AddEnumeration and AddEnumerationCode candidate state."""

    enum_uri: str
    enumeration_name: str
    description: str = ""
    target_reference_table: str = ""
    codes: dict[str, str] = field(default_factory=dict)
    source_table_bindings: list[TableBindingSpec] = field(default_factory=list)
    candidate_ids: list[str] = field(default_factory=list)
    staged_ops: list[dict[str, Any]] = field(default_factory=list)
    grounding_path: GroundingPath | None = None
    status: str = "QUARANTINED"


def staged_op_semantic_key(dumped: Mapping[str, Any]) -> str:
    """Return canonical semantic identity key so re-staged ops overwrite prior variants."""
    ot = str(dumped.get("op_type") or "")
    cu = str(dumped.get("concept_uri") or "")
    if ot == "AddAttribute":
        attr = dumped.get("attribute") or {}
        return f"AddAttribute:{cu}:{attr.get('name', '')}"
    if ot == "AddTableBinding":
        b = dumped.get("binding") or {}
        return (
            f"AddTableBinding:{cu}:{b.get('table_id', '')}:{b.get('col_name', '')}:"
            f"{b.get('attribute_name') or ''}"
        )
    if ot == "AddEnumeration":
        en = dumped.get("enumeration") or {}
        return f"AddEnumeration:{en.get('enum_uri', '')}"
    if ot == "AddEnumerationCode":
        return f"AddEnumerationCode:{dumped.get('enum_uri', '')}:{dumped.get('code', '')}"
    if ot == "AddRelationship":
        rel = dumped.get("relationship") or {}
        return f"AddRelationship:{rel.get('relationship_uri', '')}"
    if ot in (
        "AddConcept",
        "SetConceptKeyAuthority",
        "SetConceptGovernanceTags",
        "SetDescription",
        "SetParentConcept",
    ):
        return f"{ot}:{cu}"
    return json.dumps(dumped, sort_keys=True, default=str)


def merge_staged_ops_deduped(
    existing: list[dict[str, Any]], incoming: Sequence[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Merge staged op dicts with latest-wins replacement per semantic op key."""
    out = list(existing)
    by_key = {staged_op_semantic_key(op): idx for idx, op in enumerate(out)}
    for op in incoming:
        key = staged_op_semantic_key(op)
        if key in by_key:
            out[by_key[key]] = op
        else:
            by_key[key] = len(out)
            out.append(op)
    return out


def _pick_path(cur: GroundingPath | None, nxt: GroundingPath | None) -> GroundingPath | None:
    if nxt is None:
        return cur
    return nxt if cur is None or _PATH_RANK.get(nxt, 0) > _PATH_RANK.get(cur, 0) else cur


def _append_cid(items: list[str], cid: str) -> None:
    if cid and cid not in items:
        items.append(cid)


def _merge_enum_bindings(agg: StagedEnumAggregate, raw_bindings: Sequence[Any]) -> None:
    seen = {
        (b.source_id, b.table_id, b.col_name, b.attribute_name) for b in agg.source_table_bindings
    }
    for rb in raw_bindings:
        col = str(getattr(rb, "col_name", "") or "")
        spec = TableBindingSpec(
            source_id=str(getattr(rb, "source_id", "") or ""),
            table_id=str(getattr(rb, "table_id", "") or ""),
            col_name=col,
            attribute_name=getattr(rb, "attribute_name", None),
            match_confidence="exact_column" if col else "table_level_inferred",
        )
        key = (spec.source_id, spec.table_id, spec.col_name, spec.attribute_name)
        if key not in seen:
            seen.add(key)
            agg.source_table_bindings.append(spec)


def index_staged_enumerations(
    active_cands: Sequence[StagedCandidateSpec],
) -> dict[str, StagedEnumAggregate]:
    """Index active non-tentative AddEnumeration and AddEnumerationCode candidates."""
    enums_by_uri: dict[str, StagedEnumAggregate] = {}
    for cand in active_cands:
        if cand.requires_confirmation:
            continue
        for op in cand.staged_ops:
            if not isinstance(op, AddEnumeration):
                continue
            en = op.enumeration
            agg = enums_by_uri.get(en.enum_uri)
            if agg is None:
                agg = StagedEnumAggregate(
                    enum_uri=en.enum_uri,
                    enumeration_name=en.enumeration_name,
                    description=en.description,
                    target_reference_table=en.target_reference_table,
                    codes=dict(en.codes),
                    status=cand.status,
                )
                enums_by_uri[en.enum_uri] = agg
            else:
                agg.codes = {**en.codes, **agg.codes}
            _merge_enum_bindings(agg, en.source_table_bindings)
            _append_cid(agg.candidate_ids, cand.candidate_id)
            agg.grounding_path = _pick_path(agg.grounding_path, cand.grounding_path)
            agg.staged_ops = merge_staged_ops_deduped(agg.staged_ops, [op.model_dump(mode="json")])

    for cand in active_cands:
        if cand.requires_confirmation:
            continue
        for op in cand.staged_ops:
            if not isinstance(op, AddEnumerationCode):
                continue
            agg = enums_by_uri.get(op.enum_uri)
            if agg is None:
                continue
            agg.codes[op.code] = op.description
            _append_cid(agg.candidate_ids, cand.candidate_id)
            agg.grounding_path = _pick_path(agg.grounding_path, cand.grounding_path)
            agg.staged_ops = merge_staged_ops_deduped(agg.staged_ops, [op.model_dump(mode="json")])
    return enums_by_uri


def staged_enum_to_summary(agg: StagedEnumAggregate) -> OntologyConceptSummary:
    """Build OntologyConceptSummary for a staged AddEnumeration aggregate."""
    raw_hint = {
        "concept_uri": agg.enum_uri,
        "table_bindings": [{"table_id": b.table_id} for b in agg.source_table_bindings],
    }
    return OntologyConceptSummary(
        concept_uri=agg.enum_uri,
        concept_name=agg.enumeration_name,
        item_kind="enumeration",
        code_count=len(agg.codes),
        cluster=derive_concept_cluster(raw_hint),
        layer="staged",
        grounding_source="glossary" if agg.grounding_path == "PATH_B1" else "inferred",
        source_origin=derive_source_origin(agg.source_table_bindings, []),
        confidence_tier=map_confidence_tier(agg.grounding_path or agg.status),
        key_tier="TIER_3_LOCAL_SCOPED",
        bkcc=None,
        attr_count=0,
        rel_count=0,
        binding_count=len(agg.source_table_bindings),
        is_locked=False,
        has_staged_updates=True,
        candidate_ids=list(agg.candidate_ids),
        review_flags=[],
        pending_confirmation_count=0,
    )


def build_staged_enum_detail(
    agg: StagedEnumAggregate, freshness: FreshnessEnvelope
) -> OntologyConceptDetailResp:
    """Build OntologyConceptDetailResp for a staged AddEnumeration aggregate."""
    summary = staged_enum_to_summary(agg)
    scoped_yaml = yaml.safe_dump(
        {
            "enumeration": {
                "enum_uri": agg.enum_uri,
                "enumeration_name": agg.enumeration_name,
                "target_reference_table": agg.target_reference_table,
                "description": agg.description,
                "codes": dict(agg.codes),
                "source_table_bindings": [
                    b.model_dump(mode="json") for b in agg.source_table_bindings
                ],
            }
        },
        sort_keys=False,
    )
    return OntologyConceptDetailResp(
        freshness=freshness,
        summary=summary,
        item_kind="enumeration",
        code_count=len(agg.codes),
        description=agg.description,
        synonyms=[],
        attributes=[],
        relationships=[],
        table_bindings=list(agg.source_table_bindings),
        document_citations=[],
        neighbor_uris=[],
        scoped_yaml=scoped_yaml,
        has_staged_updates=True,
        candidate_ids=list(agg.candidate_ids),
        staged_ops=list(agg.staged_ops),
        grounding_path=agg.grounding_path,
        bm25_score=None,
        external_mappings=[],
        mcp_evidence=[],
        review_flags=[],
        tentative_items=[],
    )


def attach_tentative_candidate(agg: Any, cand: StagedCandidateSpec) -> None:
    """Attach a requires_confirmation tentative candidate to agg.tentative_items only."""
    if not cand.requires_confirmation or cand.tentative_match is None:
        return
    if any(item.candidate_id == cand.candidate_id for item in agg.tentative_items):
        return
    agg.tentative_items.append(
        TentativeConceptItem(
            candidate_id=cand.candidate_id,
            ops=[op.model_dump(mode="json") for op in cand.staged_ops],
            match=cand.tentative_match,
        )
    )


def concept_rel_counts(raw_ont: Mapping[str, Any] | None) -> dict[str, int]:
    """Count committed incoming/outgoing relationships per concept URI."""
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


def committed_rels_for_uri(
    raw_ont: Mapping[str, Any] | None, concept_uri: str
) -> list[ConceptRelSpec]:
    """Extract committed ConceptRelSpec edges touching concept_uri."""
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


def derive_grounding_source_from_parts(
    external_mappings: Sequence[ExternalMapping | Mapping[str, Any]],
    grounding_path: str | None,
) -> OntologyGroundingSource:
    """Derive OntologyGroundingSource from external mappings and optional grounding_path."""
    has_fibo = has_glossary = False
    for m in external_mappings:
        pack_id = str(
            m.get("reference_pack_id") if isinstance(m, Mapping) else m.reference_pack_id
        )
        std_uri = str(m.get("standard_uri") if isinstance(m, Mapping) else m.standard_uri)
        if "glossary" in pack_id.lower():
            has_glossary = True
        elif std_uri:
            has_fibo = True
    if has_fibo and has_glossary:
        return "mixed"
    if has_fibo:
        return "fibo"
    if has_glossary:
        return "glossary"
    gp = (grounding_path or "").upper()
    if gp == "PATH_A1":
        return "fibo"
    return "glossary" if gp in ("PATH_A2", "PATH_B1") else "inferred"


def is_concept_locked_uri(name: str, uri: str, locked_hubs: set[str]) -> bool:
    """Return True if concept name or URI suffix matches an active evolution-locked hub."""
    slug = name.strip().lower().replace(" ", "_")
    return (
        slug in locked_hubs
        or f"hub_{slug}" in locked_hubs
        or uri.split(":")[-1].strip().lower() in locked_hubs
    )


def doc_cits_list(raw: Any) -> list[DocumentCitationRef]:
    """Parse raw citation list dictionaries into validated DocumentCitationRefs."""
    return [DocumentCitationRef.model_validate(c) for c in (raw or ()) if isinstance(c, Mapping)]


def cand_risk_map(project_service: ProjectService, project_id: str) -> dict[str, str]:
    """Return active STAGED_CANDIDATE risk_tier mapping keyed by candidate_id."""
    return {
        str(p.get("candidate_id") or ""): str(p.get("risk_tier") or "")
        for p in active_payloads(project_service, project_id, ArtifactKind.STAGED_CANDIDATE)
    }


__all__ = [
    "StagedEnumAggregate",
    "attach_tentative_candidate",
    "build_staged_enum_detail",
    "cand_risk_map",
    "committed_rels_for_uri",
    "concept_rel_counts",
    "derive_grounding_source_from_parts",
    "doc_cits_list",
    "index_staged_enumerations",
    "is_concept_locked_uri",
    "merge_staged_ops_deduped",
    "staged_enum_to_summary",
    "staged_op_semantic_key",
]

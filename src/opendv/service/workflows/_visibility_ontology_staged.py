"""Layer 4 staged-candidate aggregation and merge helpers for Stage 2 visibility."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from opendv.models.diagnostics import DocumentCitationRef, ExternalMcpEvidenceRef
from opendv.models.ontology import ExternalMapping
from opendv.models.ontology_deltas import AddConcept, OntologyDelta
from opendv.models.project import StagedCandidateSpec
from opendv.models.project_spi import ArtifactKind
from opendv.models.vault_ir import format_portable_logical_type
from opendv.models.wire_dtos_visibility import (
    ConceptAttrSpec,
    ConceptRelSpec,
    OntologyConceptSummary,
    OntologyGroundingSource,
    TableBindingSpec,
)
from opendv.project.core.service import ProjectService
from opendv.service._mcp_ports import list_all_project_artifacts
from opendv.service.workflows._ontology_deltas import extract_attr_metadata_patch
from opendv.service.workflows._staged_merge import dedupe_models, safe_staged_uri
from opendv.service.workflows._visibility_freshness import (
    derive_concept_cluster,
    derive_source_origin,
    map_confidence_tier,
)

GroundingPath = Literal["PATH_A1", "PATH_A2", "PATH_B1", "PATH_B2"]

_ATTR_SPEC_PATCH_KEYS: frozenset[str] = frozenset(
    {"logical_type", "sql_type_hint", "nullable", "is_business_key", "is_pii", "description"}
)
_PATH_RANK: dict[str, int] = {"PATH_A1": 4, "PATH_A2": 3, "PATH_B1": 2, "PATH_B2": 1}
_SKIP_CONCEPT_OPS: frozenset[str] = frozenset(
    {"AddRelationship", "AddEnumeration", "AddEnumerationCode"}
)


@dataclass
class StagedConceptAggregate:
    """Aggregated active non-promoted, non-dismissed staged candidates for one concept URI."""

    concept_uri: str
    concept_name: str
    description: str = ""
    description_overridden: bool = False
    key_authority_tier: str = "TIER_2_ENTERPRISE_SOR"
    bkcc_default: str | None = None
    governance_tags: list[str] = field(default_factory=list)
    governance_constraints: dict[str, Any] = field(default_factory=dict)
    synonyms: list[str] = field(default_factory=list)
    attributes: list[ConceptAttrSpec] = field(default_factory=list)
    attr_patches: dict[str, dict[str, Any]] = field(default_factory=dict)
    table_bindings: list[TableBindingSpec] = field(default_factory=list)
    source_citations: list[DocumentCitationRef] = field(default_factory=list)
    external_mappings: list[ExternalMapping] = field(default_factory=list)
    mcp_evidence: list[ExternalMcpEvidenceRef] = field(default_factory=list)
    candidate_ids: list[str] = field(default_factory=list)
    staged_ops: list[dict[str, Any]] = field(default_factory=list)
    grounding_path: GroundingPath | None = None
    bm25_score: float | None = None
    status: str = "QUARANTINED"


@dataclass
class StagedOntologyOverlay:
    """Project-wide staged concept aggregates and staged relationships indexed by URI."""

    by_uri: dict[str, StagedConceptAggregate] = field(default_factory=dict)
    raw_to_canon: dict[str, str] = field(default_factory=dict)
    rels_by_uri: dict[str, list[ConceptRelSpec]] = field(default_factory=dict)
    rel_cands_by_uri: dict[str, list[str]] = field(default_factory=dict)
    rel_ops_by_uri: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    def resolve_uri(self, concept_uri: str) -> str:
        return self.raw_to_canon.get(concept_uri, concept_uri)


def _parse_bm25_score(raw: str | None) -> float | None:
    if raw is None or not str(raw).strip():
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _pick_grounding_path(
    cur: GroundingPath | None, nxt: GroundingPath | None
) -> GroundingPath | None:
    if nxt is None:
        return cur
    return nxt if cur is None or _PATH_RANK.get(nxt, 0) > _PATH_RANK.get(cur, 0) else cur


def append_unique_str(items: list[str], extra: Sequence[str]) -> None:
    """Append non-empty strings to items in place while preserving order."""
    seen = set(items)
    for val in extra:
        if val and val not in seen:
            seen.add(val)
            items.append(val)


def merge_attr_specs(
    existing: Sequence[ConceptAttrSpec], extra: Sequence[ConceptAttrSpec]
) -> list[ConceptAttrSpec]:
    """Merge ConceptAttrSpec lists by attribute name without duplicates."""
    seen = {a.name for a in existing}
    out = list(existing)
    for attr in extra:
        if attr.name not in seen:
            seen.add(attr.name)
            out.append(attr)
    return out


def to_attr_spec(raw: Any, *, origin: Literal["committed", "staged"]) -> ConceptAttrSpec:
    """Convert raw dict or ConceptAttribute model into ConceptAttrSpec."""
    g = raw.get if isinstance(raw, Mapping) else lambda k, d=None: getattr(raw, k, d)
    hint, desc = g("sql_type_hint"), g("description")
    return ConceptAttrSpec(
        name=str(g("name") or ""),
        logical_type=format_portable_logical_type(g("logical_type")),
        sql_type_hint=str(hint) if hint else None,
        nullable=bool(True if g("nullable") is None else g("nullable")),
        is_business_key=bool(g("is_business_key", False)),
        is_pii=bool(g("is_pii", False)),
        description=str(desc) if desc is not None else None,
        origin=origin,
    )


def to_binding_spec(raw: Any) -> TableBindingSpec:
    """Convert raw dict or ConceptTableBinding into TableBindingSpec."""
    g = raw.get if isinstance(raw, Mapping) else lambda k, d=None: getattr(raw, k, d)
    col = str(g("col_name") or "")
    attr_n = g("attribute_name")
    return TableBindingSpec(
        source_id=str(g("source_id") or ""),
        table_id=str(g("table_id") or ""),
        col_name=col,
        attribute_name=str(attr_n) if attr_n else None,
        match_confidence="exact_column" if col else "table_level_inferred",
    )


def merge_bindings(
    existing: Sequence[TableBindingSpec], extra: Sequence[TableBindingSpec]
) -> list[TableBindingSpec]:
    """Merge TableBindingSpec lists preserving (source_id, table_id, col_name, attribute_name)."""
    seen = {(b.source_id, b.table_id, b.col_name, b.attribute_name) for b in existing}
    out = list(existing)
    for b in extra:
        key = (b.source_id, b.table_id, b.col_name, b.attribute_name)
        if key not in seen:
            seen.add(key)
            out.append(b)
    return out


def merge_ext_mappings(
    existing: Sequence[ExternalMapping], extra: Sequence[ExternalMapping]
) -> list[ExternalMapping]:
    """Merge ExternalMapping lists keyed by standard_uri."""
    by_std = {m.standard_uri: idx for idx, m in enumerate(existing)}
    out = list(existing)
    for m in extra:
        if m.standard_uri in by_std:
            out[by_std[m.standard_uri]] = m
        else:
            by_std[m.standard_uri] = len(out)
            out.append(m)
    return out


def merge_rel_specs(
    committed: Sequence[ConceptRelSpec], staged: Sequence[ConceptRelSpec]
) -> list[ConceptRelSpec]:
    """Merge committed and staged relationships without duplicating edges."""
    seen = {
        (r.relationship_uri, r.source_concept_uri, r.target_concept_uri, r.direction)
        for r in committed
    }
    out = list(committed)
    for r in staged:
        rk = (r.relationship_uri, r.source_concept_uri, r.target_concept_uri, r.direction)
        if rk not in seen:
            seen.add(rk)
            out.append(r)
    return out


def _attach_candidate_meta(agg: StagedConceptAggregate, cand: StagedCandidateSpec) -> None:
    append_unique_str(agg.candidate_ids, [cand.candidate_id])
    agg.grounding_path = _pick_grounding_path(agg.grounding_path, cand.grounding_path)
    score = _parse_bm25_score(cand.bm25_score)
    if score is not None and (agg.bm25_score is None or score > agg.bm25_score):
        agg.bm25_score = score
    append_unique_str(agg.synonyms, cand.synonyms)
    agg.table_bindings = merge_bindings(
        agg.table_bindings, [to_binding_spec(b) for b in cand.table_bindings]
    )
    agg.source_citations = dedupe_models(agg.source_citations, list(cand.source_citations))
    agg.external_mappings = merge_ext_mappings(agg.external_mappings, cand.external_mappings)
    agg.mcp_evidence = dedupe_models(agg.mcp_evidence, list(cand.mcp_evidence))
    seen_ops = {str(o) for o in agg.staged_ops}
    for op in cand.staged_ops:
        dumped = op.model_dump(mode="json")
        key = str(dumped)
        if key not in seen_ops:
            seen_ops.add(key)
            agg.staged_ops.append(dumped)


def _fold_op_onto_agg(agg: StagedConceptAggregate, op: OntologyDelta) -> None:
    if op.op_type == "AddAttribute":
        agg.attributes = merge_attr_specs(
            agg.attributes, [to_attr_spec(op.attribute, origin="staged")]
        )
    elif op.op_type == "UpdateAttributeMetadata":
        raw_patch = extract_attr_metadata_patch(op)
        patch = {k: v for k, v in raw_patch.items() if k in _ATTR_SPEC_PATCH_KEYS}
        if patch:
            if "logical_type" in patch:
                patch["logical_type"] = format_portable_logical_type(patch["logical_type"])
            agg.attr_patches.setdefault(op.attribute_name, {}).update(patch)
            agg.attributes = [
                a.apply_patch(patch) if a.name == op.attribute_name else a
                for a in agg.attributes
            ]
    elif op.op_type == "AddTableBinding":
        agg.table_bindings = merge_bindings(agg.table_bindings, [to_binding_spec(op.binding)])
    elif op.op_type == "SetDescription":
        if op.description.strip():
            agg.description = op.description
            agg.description_overridden = True
    elif op.op_type == "SetConceptGovernanceTags":
        append_unique_str(agg.governance_tags, op.governance_tags)
        for k, v in op.governance_constraints.items():
            prev = agg.governance_constraints.get(k)
            if isinstance(prev, list) or isinstance(v, list):
                p_list = prev if isinstance(prev, list) else ([prev] if prev is not None else [])
                v_list = v if isinstance(v, list) else [v]
                agg.governance_constraints[k] = list(dict.fromkeys([*p_list, *v_list]))
            elif k not in agg.governance_constraints:
                agg.governance_constraints[k] = v
    elif op.op_type == "AddSourceCitation":
        agg.source_citations = dedupe_models(agg.source_citations, [op.citation])
    elif op.op_type == "AddSynonym":
        append_unique_str(agg.synonyms, [op.synonym])
    elif op.op_type == "AddExternalMapping":
        agg.external_mappings = merge_ext_mappings(agg.external_mappings, [op.mapping])
    elif op.op_type == "AddMcpEvidence":
        agg.mcp_evidence = dedupe_models(agg.mcp_evidence, [op.evidence])
    elif op.op_type == "SetConceptKeyAuthority":
        agg.key_authority_tier = op.key_authority_tier
        agg.bkcc_default = op.bkcc_default


def _resolve_cand_uri(
    raw_uri: str,
    *,
    domain_namespace: str,
    candidate_id: str,
    raw_to_canon: dict[str, str],
    committed_names: Mapping[str, str],
) -> str:
    if raw_uri in raw_to_canon:
        return raw_to_canon[raw_uri]
    canon = (
        raw_uri
        if raw_uri in committed_names
        else safe_staged_uri(raw_uri, domain_namespace, candidate_id)
    )
    raw_to_canon[raw_uri] = canon
    return canon


def load_staged_ontology_overlay(
    project_service: ProjectService,
    project_id: str,
    *,
    domain_namespace: str,
    committed_names: Mapping[str, str],
) -> StagedOntologyOverlay:
    """Aggregate active non-promoted, non-dismissed STAGED_CANDIDATE rows by concept_uri."""
    overlay = StagedOntologyOverlay()
    active_cands: list[StagedCandidateSpec] = []
    for env in list_all_project_artifacts(
        project_service,
        project_id,
        kind=ArtifactKind.STAGED_CANDIDATE,
        is_active_only=True,
        include_payload=True,
    ):
        if not isinstance(env.payload, dict):
            continue
        cand = StagedCandidateSpec.model_validate(env.payload)
        if cand.status not in ("PROMOTED", "DISMISSED"):
            active_cands.append(cand)

    def _get_or_init(
        cand: StagedCandidateSpec, add_op: AddConcept | None
    ) -> StagedConceptAggregate:
        canon = _resolve_cand_uri(
            cand.concept_uri,
            domain_namespace=domain_namespace,
            candidate_id=cand.candidate_id,
            raw_to_canon=overlay.raw_to_canon,
            committed_names=committed_names,
        )
        agg = overlay.by_uri.get(canon)
        c_name = (
            add_op.concept_name
            if add_op is not None
            else (cand.concept_name if cand.concept_name != cand.op_type else canon)
        )
        if agg is None:
            desc = (
                add_op.description
                if add_op is not None and add_op.description
                else (cand.rationale or "")
            )
            agg = StagedConceptAggregate(
                concept_uri=canon,
                concept_name=committed_names.get(canon) or c_name,
                description=desc,
                description_overridden=bool(add_op is not None and add_op.description.strip()),
                key_authority_tier=(
                    add_op.key_authority_tier if add_op else "TIER_2_ENTERPRISE_SOR"
                ),
                bkcc_default=add_op.bkcc_default if add_op else None,
                status=cand.status,
            )
            overlay.by_uri[canon] = agg
        elif c_name != canon and agg.concept_name in (agg.concept_uri, cand.op_type):
            agg.concept_name = c_name
        return agg

    # Pass 1: AddConcept and legacy bare candidates first so canonical URIs/names lead.
    seen_cands: set[str] = set()
    for cand in active_cands:
        add_op = next((o for o in cand.staged_ops if isinstance(o, AddConcept)), None)
        if (cand.op_type in _SKIP_CONCEPT_OPS and add_op is None) or (
            add_op is None and cand.staged_ops
        ):
            continue
        seen_cands.add(cand.candidate_id)
        agg = _get_or_init(cand, add_op)
        if add_op is not None:
            append_unique_str(agg.synonyms, add_op.synonyms)
            append_unique_str(agg.governance_tags, add_op.governance_tags)
            for k, v in add_op.governance_constraints.items():
                agg.governance_constraints.setdefault(k, v)
            agg.attributes = merge_attr_specs(
                agg.attributes, [to_attr_spec(a, origin="staged") for a in add_op.attributes]
            )
            agg.table_bindings = merge_bindings(
                agg.table_bindings, [to_binding_spec(b) for b in add_op.table_bindings]
            )
            agg.source_citations = dedupe_models(
                agg.source_citations, list(add_op.source_citations)
            )
            agg.external_mappings = merge_ext_mappings(
                agg.external_mappings, add_op.external_mappings
            )
            agg.mcp_evidence = dedupe_models(agg.mcp_evidence, list(add_op.mcp_evidence))
        _attach_candidate_meta(agg, cand)

    # Pass 2: Fold follow-on concept delta ops onto staged or committed-overlay aggregates.
    for cand in active_cands:
        add_op = next((o for o in cand.staged_ops if isinstance(o, AddConcept)), None)
        if cand.op_type in _SKIP_CONCEPT_OPS and add_op is None:
            continue
        if cand.candidate_id not in seen_cands:
            agg = _get_or_init(cand, None)
            _attach_candidate_meta(agg, cand)
        for op in cand.staged_ops:
            if op.op_type in ("AddConcept", *_SKIP_CONCEPT_OPS):
                continue
            op_uri = str(getattr(op, "concept_uri", None) or cand.concept_uri)
            target_canon = _resolve_cand_uri(
                op_uri,
                domain_namespace=domain_namespace,
                candidate_id=cand.candidate_id,
                raw_to_canon=overlay.raw_to_canon,
                committed_names=committed_names,
            )
            if (target_agg := overlay.by_uri.get(target_canon)) is not None:
                _fold_op_onto_agg(target_agg, op)

    # Pass 3: Index staged AddRelationship ops against source/target concept URIs.
    seen_rel_keys: dict[str, set[tuple[str, str, str, str]]] = {}
    for cand in active_cands:
        for op in cand.staged_ops:
            if op.op_type != "AddRelationship":
                continue
            rel = op.relationship
            src_u = overlay.resolve_uri(rel.source_concept_uri)
            dst_u = overlay.resolve_uri(rel.target_concept_uri)
            dumped_op = op.model_dump(mode="json")
            dir_pairs: tuple[tuple[str, Literal["outgoing", "incoming"]], ...] = (
                (src_u, "outgoing"),
                (dst_u, "incoming"),
            )
            for u, direction in dir_pairs:
                if not u:
                    continue
                rk = (rel.relationship_uri, src_u, dst_u, direction)
                if rk not in seen_rel_keys.setdefault(u, set()):
                    seen_rel_keys[u].add(rk)
                    overlay.rels_by_uri.setdefault(u, []).append(
                        ConceptRelSpec(
                            relationship_uri=rel.relationship_uri,
                            relationship_name=rel.relationship_name,
                            source_concept_uri=src_u,
                            target_concept_uri=dst_u,
                            cardinality=rel.cardinality,
                            target_link=rel.target_link,
                            direction=direction,
                        )
                    )
                append_unique_str(overlay.rel_cands_by_uri.setdefault(u, []), [cand.candidate_id])
                overlay.rel_ops_by_uri.setdefault(u, []).append(dumped_op)
    return overlay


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


def staged_agg_to_summary(
    agg: StagedConceptAggregate,
    *,
    rel_count: int,
    extra_candidate_ids: Sequence[str],
    locked_hubs: set[str],
) -> OntologyConceptSummary:
    """Build OntologyConceptSummary for a staged concept aggregate."""
    cids = list(dict.fromkeys([*agg.candidate_ids, *extra_candidate_ids]))
    raw_hint = {
        "concept_uri": agg.concept_uri,
        "table_bindings": [{"table_id": b.table_id} for b in agg.table_bindings],
    }
    return OntologyConceptSummary(
        concept_uri=agg.concept_uri,
        concept_name=agg.concept_name,
        cluster=derive_concept_cluster(raw_hint),
        layer="staged",
        grounding_source=derive_grounding_source_from_parts(
            agg.external_mappings, agg.grounding_path
        ),
        source_origin=derive_source_origin(agg.table_bindings, agg.source_citations),
        confidence_tier=map_confidence_tier(agg.grounding_path or agg.status),
        key_tier=agg.key_authority_tier,
        bkcc=agg.bkcc_default,
        attr_count=len(agg.attributes),
        rel_count=rel_count,
        binding_count=len(agg.table_bindings) + len(agg.source_citations),
        is_locked=is_concept_locked_uri(agg.concept_name, agg.concept_uri, locked_hubs),
        has_staged_updates=True,
        candidate_ids=cids,
    )


__all__ = [
    "StagedConceptAggregate",
    "StagedOntologyOverlay",
    "append_unique_str",
    "derive_grounding_source_from_parts",
    "is_concept_locked_uri",
    "load_staged_ontology_overlay",
    "merge_attr_specs",
    "merge_bindings",
    "merge_ext_mappings",
    "merge_rel_specs",
    "staged_agg_to_summary",
    "to_attr_spec",
    "to_binding_spec",
]

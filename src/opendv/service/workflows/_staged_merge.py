"""Staged-candidate overlay merge shared by ontology export and project knowledge sources."""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Mapping, Sequence

from pydantic import BaseModel

from opendv.models.events import GroundingReceipt
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptAttribute,
    ExternalMapping,
    GraphAOntology,
    OntologyEnumeration,
    OntologyRelationship,
)
from opendv.models.ontology_deltas import AddConcept, OntologyDelta
from opendv.models.project import StagedCandidateSpec
from opendv.models.project_spi import ArtifactKind
from opendv.project.core.service import ProjectService
from opendv.service._mcp_ports import list_all_project_artifacts
from opendv.service.workflows._ontology_deltas import extract_attr_metadata_patch

_RFC3987_IRI_RE = re.compile(
    r"\A[A-Za-z][A-Za-z0-9+.-]*:[^\s<>\"{}|\\^`\x00-\x1f\x7f-\x9f]+\Z"
)


def safe_staged_uri(raw_uri: str, namespace: str, candidate_id: str) -> str:
    """Validate an IRI or fall back to a project-scoped URN for a staged candidate."""
    cleaned = raw_uri.strip()
    if cleaned and _RFC3987_IRI_RE.match(cleaned):
        parts = urllib.parse.urlsplit(cleaned)
        if parts.scheme.lower() not in ("http", "https") or parts.netloc:
            return cleaned
    return f"urn:{namespace}:{urllib.parse.quote(candidate_id, safe='')}"


def dedupe_models[M: BaseModel](existing: list[M], extra: list[M]) -> list[M]:
    """Deduplicate Pydantic model lists preserving original order."""
    seen = {x.model_dump_json() for x in existing}
    merged = list(existing)
    for item in extra:
        key = item.model_dump_json()
        if key not in seen:
            seen.add(key)
            merged.append(item)
    return merged


def active_payloads(
    project_service: ProjectService, project_id: str, kind: ArtifactKind
) -> list[dict[str, object]]:
    return [
        art.payload
        for art in list_all_project_artifacts(
            project_service,
            project_id,
            kind=kind,
            is_active_only=True,
            include_payload=True,
        )
        if art.payload is not None
    ]


def sanitize_export_mappings(
    mappings: list[ExternalMapping],
    rcpts_by_id: dict[str, GroundingReceipt] | None,
) -> list[ExternalMapping]:
    if rcpts_by_id is None:
        return list(mappings)
    out: list[ExternalMapping] = []
    for m in mappings:
        if m.grounding_receipt_id is None:
            out.append(m)
            continue
        r = rcpts_by_id.get(m.grounding_receipt_id)
        valid = (
            r is not None
            and r.provenance == "server_verified"
            and r.mapping_type in {"skos:exactMatch", "skos:closeMatch"}
            and (r.standard_uri, r.reference_pack_id, r.reference_pack_sha256, r.confidence)
            == (m.standard_uri, m.reference_pack_id, m.reference_pack_sha256, m.confidence)
        )
        out.append(m if valid else m.model_copy(update={"grounding_receipt_id": None}))
    return out


def _merge_attributes(
    existing: Sequence[ConceptAttribute],
    extra: Sequence[ConceptAttribute],
) -> list[ConceptAttribute]:
    seen = {a.name for a in existing}
    merged = list(existing)
    for attr in extra:
        if attr.name not in seen:
            seen.add(attr.name)
            merged.append(attr)
    return merged


def merge_governance_fields(
    cur_tags: Sequence[str],
    cur_constraints: Mapping[str, str | list[str]],
    extra_tags: Sequence[str],
    extra_constraints: Mapping[str, str | list[str]],
) -> tuple[list[str], dict[str, str | list[str]]]:
    """Merge governance tags and constraints preserving ordered uniqueness."""
    merged_tags = list(dict.fromkeys([*cur_tags, *extra_tags]))
    merged_constraints: dict[str, str | list[str]] = {
        k: (list(v) if isinstance(v, list) else v) for k, v in cur_constraints.items()
    }
    for k, v in extra_constraints.items():
        if k not in merged_constraints:
            merged_constraints[k] = list(v) if isinstance(v, list) else v
            continue
        prev_v = merged_constraints[k]
        if isinstance(prev_v, list) or isinstance(v, list):
            p_list = prev_v if isinstance(prev_v, list) else [prev_v]
            v_list = v if isinstance(v, list) else [v]
            merged_constraints[k] = list(dict.fromkeys([*p_list, *v_list]))
    return merged_tags, merged_constraints


def _merge_governance(
    cur: CanonicalBusinessConcept,
    extra_tags: Sequence[str],
    extra_constraints: dict[str, str | list[str]],
) -> tuple[list[str], dict[str, str | list[str]]]:
    return merge_governance_fields(
        cur.governance_tags, cur.governance_constraints, extra_tags, extra_constraints
    )


def _resolve_concept_idx(
    raw_uri: str,
    namespace: str,
    candidate_id: str,
    by_uri: dict[str, int],
) -> int | None:
    if raw_uri in by_uri:
        return by_uri[raw_uri]
    return by_uri.get(safe_staged_uri(raw_uri, namespace, candidate_id))


def _fold_non_concept_op(
    op: OntologyDelta,
    *,
    namespace: str,
    candidate_id: str,
    concepts: list[CanonicalBusinessConcept],
    by_uri: dict[str, int],
    rels: list[OntologyRelationship],
    rel_by_key: dict[tuple[str, str, str], int],
    enums: list[OntologyEnumeration],
    enum_by_uri: dict[str, int],
) -> None:
    if op.op_type == "AddRelationship":
        rel = op.relationship
        key = (rel.relationship_uri, rel.source_concept_uri, rel.target_concept_uri)
        if key in rel_by_key:
            r_idx = rel_by_key[key]
            cur_rel = rels[r_idx]
            rels[r_idx] = cur_rel.model_copy(
                update={
                    "source_col_names": list(
                        dict.fromkeys([*cur_rel.source_col_names, *rel.source_col_names])
                    ),
                    "target_col_names": list(
                        dict.fromkeys([*cur_rel.target_col_names, *rel.target_col_names])
                    ),
                    "source_anchor_col_names": list(
                        dict.fromkeys(
                            [*cur_rel.source_anchor_col_names, *rel.source_anchor_col_names]
                        )
                    ),
                    "link_attributes": _merge_attributes(
                        cur_rel.link_attributes, rel.link_attributes
                    ),
                }
            )
        else:
            rel_by_key[key] = len(rels)
            rels.append(rel)
        return

    if op.op_type == "AddEnumeration":
        en = op.enumeration
        if en.enum_uri in enum_by_uri:
            e_idx = enum_by_uri[en.enum_uri]
            cur_e = enums[e_idx]
            enums[e_idx] = cur_e.model_copy(
                update={
                    "codes": {**en.codes, **cur_e.codes},
                    "source_table_bindings": dedupe_models(
                        cur_e.source_table_bindings, en.source_table_bindings
                    ),
                }
            )
        else:
            enum_by_uri[en.enum_uri] = len(enums)
            enums.append(en)
        return

    if op.op_type == "AddEnumerationCode":
        if op.enum_uri in enum_by_uri:
            e_idx = enum_by_uri[op.enum_uri]
            cur_e = enums[e_idx]
            enums[e_idx] = cur_e.model_copy(
                update={"codes": {**cur_e.codes, op.code: op.description}}
            )
        return

    raw_uri = getattr(op, "concept_uri", None)
    if not isinstance(raw_uri, str):
        return
    idx = _resolve_concept_idx(raw_uri, namespace, candidate_id, by_uri)
    if idx is None:
        return
    cur = concepts[idx]

    if op.op_type == "AddAttribute":
        concepts[idx] = cur.model_copy(
            update={"attributes": _merge_attributes(cur.attributes, [op.attribute])}
        )
    elif op.op_type == "AddTableBinding":
        concepts[idx] = cur.model_copy(
            update={"table_bindings": dedupe_models(cur.table_bindings, [op.binding])}
        )
    elif op.op_type == "UpdateAttributeMetadata":
        updated_attrs: list[ConceptAttribute] = []
        changed = False
        for attr in cur.attributes:
            if attr.name == op.attribute_name:
                patch = extract_attr_metadata_patch(op)
                if patch:
                    updated_attrs.append(attr.model_copy(update=patch))
                    changed = True
                else:
                    updated_attrs.append(attr)
            else:
                updated_attrs.append(attr)
        if changed:
            concepts[idx] = cur.model_copy(update={"attributes": updated_attrs})
    elif op.op_type == "SetDescription":
        if op.description.strip():
            concepts[idx] = cur.model_copy(update={"description": op.description})
    elif op.op_type == "SetConceptGovernanceTags":
        tags, constraints = _merge_governance(cur, op.governance_tags, op.governance_constraints)
        concepts[idx] = cur.model_copy(
            update={"governance_tags": tags, "governance_constraints": constraints}
        )
    elif op.op_type == "AddSourceCitation":
        concepts[idx] = cur.model_copy(
            update={"source_citations": dedupe_models(cur.source_citations, [op.citation])}
        )
    elif op.op_type == "AddSynonym":
        if op.synonym and op.synonym not in cur.synonyms:
            concepts[idx] = cur.model_copy(update={"synonyms": [*cur.synonyms, op.synonym]})
    elif op.op_type == "AddExternalMapping":
        by_std = {m.standard_uri: i for i, m in enumerate(cur.external_mappings)}
        new_maps = list(cur.external_mappings)
        if op.mapping.standard_uri in by_std:
            new_maps[by_std[op.mapping.standard_uri]] = op.mapping
        else:
            new_maps.append(op.mapping)
        concepts[idx] = cur.model_copy(update={"external_mappings": new_maps})
    elif op.op_type == "AddMcpEvidence":
        concepts[idx] = cur.model_copy(
            update={"mcp_evidence": dedupe_models(cur.mcp_evidence, [op.evidence])}
        )
    elif op.op_type == "SetConceptKeyAuthority":
        concepts[idx] = cur.model_copy(
            update={
                "key_authority_tier": op.key_authority_tier,
                "bkcc_default": op.bkcc_default,
            }
        )
    elif op.op_type == "AddKeyAuthorityPattern":
        concepts[idx] = cur.model_copy(
            update={
                "key_authority_patterns": dedupe_models(cur.key_authority_patterns, [op.pattern])
            }
        )
    elif op.op_type == "SetParentConcept":
        concepts[idx] = cur.model_copy(update={"parent_concept_uri": op.parent_concept_uri})


def merge_staged_candidates(
    project_service: ProjectService,
    project_id: str,
    ont: GraphAOntology,
    *,
    run_id: str | None = None,
) -> GraphAOntology:
    """Fold active non-promoted, non-dismissed staged candidates onto GraphAOntology."""
    revs = active_payloads(project_service, project_id, ArtifactKind.STAGED_CANDIDATE)
    if not revs:
        return ont
    rcpts_by_id: dict[str, GroundingReceipt] | None = None
    if run_id is None:
        rcpts_by_id = {
            r.receipt_id: r
            for raw in active_payloads(project_service, project_id, ArtifactKind.GROUNDING_RECEIPT)
            if (r := GroundingReceipt.model_validate(raw))
        }
    active_cands: list[StagedCandidateSpec] = []
    for raw_p in revs:
        cand = StagedCandidateSpec.model_validate(raw_p)
        if cand.status in ("PROMOTED", "DISMISSED") or cand.requires_confirmation:
            continue
        if run_id is not None and cand.run_id != run_id:
            continue
        active_cands.append(cand)
    if not active_cands:
        return ont

    concepts = list(ont.concepts)
    by_uri = {c.concept_uri: idx for idx, c in enumerate(concepts)}
    rels = list(ont.relationships)
    rel_by_key = {
        (r.relationship_uri, r.source_concept_uri, r.target_concept_uri): idx
        for idx, r in enumerate(rels)
    }
    enums = list(ont.enumerations)
    enum_by_uri = {e.enum_uri: idx for idx, e in enumerate(enums)}

    for cand in active_cands:
        add_op = next((o for o in cand.staged_ops if isinstance(o, AddConcept)), None)
        if cand.op_type != "AddConcept" and add_op is None:
            continue
        uri = safe_staged_uri(cand.concept_uri, ont.domain_namespace, cand.candidate_id)
        ext_maps = sanitize_export_mappings(cand.external_mappings, rcpts_by_id)
        add_attrs = list(add_op.attributes) if add_op is not None else []
        add_tags = list(add_op.governance_tags) if add_op is not None else []
        add_constraints = dict(add_op.governance_constraints) if add_op is not None else {}
        if uri in by_uri:
            idx = by_uri[uri]
            cur = concepts[idx]
            syns = list(cur.synonyms)
            for s in (cand.concept_name, *cand.synonyms):
                if s and s != cur.concept_name and s not in syns:
                    syns.append(s)
            tags, constraints = _merge_governance(cur, add_tags, add_constraints)
            concepts[idx] = cur.model_copy(
                update={
                    "synonyms": syns,
                    "attributes": _merge_attributes(cur.attributes, add_attrs),
                    "governance_tags": tags,
                    "governance_constraints": constraints,
                    "external_mappings": dedupe_models(cur.external_mappings, ext_maps),
                    "table_bindings": dedupe_models(cur.table_bindings, cand.table_bindings),
                    "source_citations": dedupe_models(cur.source_citations, cand.source_citations),
                    "mcp_evidence": dedupe_models(cur.mcp_evidence, cand.mcp_evidence),
                }
            )
        else:
            by_uri[uri] = len(concepts)
            desc = (
                (add_op.description if add_op is not None and add_op.description else None)
                or cand.rationale
                or f"Staged ({cand.status}, {cand.grounding_path})"
            )
            concepts.append(
                CanonicalBusinessConcept(
                    concept_uri=uri,
                    concept_name=cand.concept_name,
                    description=desc,
                    parent_concept_uri=(
                        add_op.parent_concept_uri if add_op is not None else None
                    ),
                    key_authority_tier=(
                        add_op.key_authority_tier
                        if add_op is not None
                        else "TIER_2_ENTERPRISE_SOR"
                    ),
                    key_authority_patterns=(
                        list(add_op.key_authority_patterns) if add_op is not None else []
                    ),
                    bkcc_default=add_op.bkcc_default if add_op is not None else None,
                    governance_tags=list(
                        dict.fromkeys([f"staged:{cand.status.lower()}", *add_tags])
                    ),
                    governance_constraints=add_constraints,
                    attributes=add_attrs,
                    synonyms=list(cand.synonyms),
                    external_mappings=ext_maps,
                    table_bindings=list(cand.table_bindings),
                    source_citations=list(cand.source_citations),
                    mcp_evidence=list(cand.mcp_evidence),
                )
            )

    for cand in active_cands:
        for op in cand.staged_ops:
            if op.op_type == "AddConcept":
                continue
            _fold_non_concept_op(
                op,
                namespace=ont.domain_namespace,
                candidate_id=cand.candidate_id,
                concepts=concepts,
                by_uri=by_uri,
                rels=rels,
                rel_by_key=rel_by_key,
                enums=enums,
                enum_by_uri=enum_by_uri,
            )

    return ont.model_copy(
        update={"concepts": concepts, "relationships": rels, "enumerations": enums}
    )


fold_non_concept_op = _fold_non_concept_op


__all__ = [
    "active_payloads",
    "dedupe_models",
    "fold_non_concept_op",
    "merge_governance_fields",
    "merge_staged_candidates",
    "safe_staged_uri",
    "sanitize_export_mappings",
]

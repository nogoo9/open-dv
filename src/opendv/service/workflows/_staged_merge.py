"""Staged-candidate overlay merge shared by ontology export and project knowledge sources."""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Collection, Mapping, Sequence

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
from opendv.service.workflows._ontology_grounding import (
    extract_attr_scalar_patch,
    is_auto_generated_description,
)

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


def dedupe_models[M: BaseModel](existing: Sequence[M], extra: Sequence[M]) -> list[M]:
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


def _uniq_str(*seqs: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(s for seq in seqs for s in seq if s))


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


def _resolve_concept_uri(
    raw_uri: str,
    namespace: str,
    candidate_id: str,
    concepts: dict[str, CanonicalBusinessConcept],
) -> str | None:
    if raw_uri in concepts:
        return raw_uri
    alt = safe_staged_uri(raw_uri, namespace, candidate_id)
    return alt if alt in concepts else None


def _strip_donor_claims(
    concepts: dict[str, CanonicalBusinessConcept],
    donor_uris: Collection[str],
    *,
    claiming_uri: str,
    table_id: str,
    col_names: Collection[str],
) -> None:
    if not col_names:
        return
    cols = set(col_names)
    for d_uri in donor_uris:
        if d_uri == claiming_uri or d_uri not in concepts:
            continue
        dc = concepts[d_uri]
        new_bindings = [
            b
            for b in dc.table_bindings
            if not (b.table_id == table_id and b.col_name in cols)
        ]
        drop_cols = cols - {b.col_name for b in new_bindings}
        new_attrs = [a for a in dc.attributes if a.name not in drop_cols]
        if len(new_bindings) != len(dc.table_bindings) or len(new_attrs) != len(dc.attributes):
            concepts[d_uri] = dc.model_copy(
                update={"table_bindings": new_bindings, "attributes": new_attrs}
            )


def _apply_pass1_add_concept(
    cand: StagedCandidateSpec,
    op: AddConcept,
    *,
    ns: str,
    concepts: dict[str, CanonicalBusinessConcept],
    base_uris: set[str],
    donor_uris: set[str],
    rcpts_by_id: dict[str, GroundingReceipt] | None,
) -> None:
    uri = safe_staged_uri(op.concept_uri, ns, cand.candidate_id)
    ext_maps = sanitize_export_mappings(
        dedupe_models(op.external_mappings, cand.external_mappings), rcpts_by_id
    )
    tbs = dedupe_models(op.table_bindings, cand.table_bindings)
    cits = dedupe_models(op.source_citations, cand.source_citations)
    mcps = dedupe_models(op.mcp_evidence, cand.mcp_evidence)
    if uri in concepts:
        cur = concepts[uri]
        syns = _uniq_str(
            cur.synonyms,
            [
                s
                for s in (op.concept_name, cand.concept_name, *op.synonyms, *cand.synonyms)
                if s != cur.concept_name
            ],
        )
        tags, constraints = merge_governance_fields(
            cur.governance_tags,
            cur.governance_constraints,
            op.governance_tags,
            op.governance_constraints,
        )
        concepts[uri] = cur.model_copy(
            update={
                "synonyms": syns,
                "attributes": _merge_attributes(cur.attributes, op.attributes),
                "governance_tags": tags,
                "governance_constraints": constraints,
                "external_mappings": dedupe_models(cur.external_mappings, ext_maps),
                "table_bindings": dedupe_models(cur.table_bindings, tbs),
                "source_citations": dedupe_models(cur.source_citations, cits),
                "mcp_evidence": dedupe_models(cur.mcp_evidence, mcps),
            }
        )
    else:
        concepts[uri] = CanonicalBusinessConcept(
            concept_uri=uri,
            concept_name=op.concept_name or cand.concept_name,
            description=op.description
            or cand.rationale
            or f"Staged ({cand.status}, {cand.grounding_path})",
            parent_concept_uri=op.parent_concept_uri,
            key_authority_tier=op.key_authority_tier,
            key_authority_patterns=list(op.key_authority_patterns),
            bkcc_default=op.bkcc_default,
            governance_tags=list(op.governance_tags) or [f"staged:{cand.status.lower()}"],
            governance_constraints=dict(op.governance_constraints),
            attributes=list(op.attributes),
            synonyms=_uniq_str(op.synonyms, cand.synonyms),
            external_mappings=ext_maps,
            table_bindings=tbs,
            source_citations=cits,
            mcp_evidence=mcps,
        )
        if cand.origin == "grounded_projection" and uri not in base_uris:
            donor_uris.add(uri)


def _strip_pass1_donor_claims(
    cand: StagedCandidateSpec,
    op: AddConcept,
    *,
    namespace: str,
    concepts: dict[str, CanonicalBusinessConcept],
    donor_uris: set[str],
) -> None:
    tbs = dedupe_models(op.table_bindings, cand.table_bindings)
    if cand.origin != "grounded_projection" and tbs and donor_uris:
        uri = safe_staged_uri(op.concept_uri, namespace, cand.candidate_id)
        by_tbl: dict[str, set[str]] = {}
        for tb in tbs:
            by_tbl.setdefault(tb.table_id, set()).add(tb.col_name)
        for tbl_id, cols in by_tbl.items():
            _strip_donor_claims(
                concepts, donor_uris, claiming_uri=uri, table_id=tbl_id, col_names=cols
            )


def _apply_pass2_op(
    cand: StagedCandidateSpec,
    op: OntologyDelta,
    *,
    namespace: str,
    concepts: dict[str, CanonicalBusinessConcept],
    enums: dict[str, OntologyEnumeration],
) -> None:
    if op.op_type == "AddAttribute":
        c_uri = _resolve_concept_uri(op.concept_uri, namespace, cand.candidate_id, concepts)
        if c_uri is None:
            return
        c = concepts[c_uri]
        if any(a.name == op.attribute.name for a in c.attributes):
            return
        concepts[c_uri] = c.model_copy(update={"attributes": [*c.attributes, op.attribute]})
    elif op.op_type == "AddEnumeration":
        en = op.enumeration
        if en.enum_uri in enums:
            cur_e = enums[en.enum_uri]
            enums[en.enum_uri] = cur_e.model_copy(
                update={
                    "codes": {**en.codes, **cur_e.codes},
                    "source_table_bindings": dedupe_models(
                        cur_e.source_table_bindings, en.source_table_bindings
                    ),
                }
            )
        else:
            enums[en.enum_uri] = en


def _apply_pass3_op(
    cand: StagedCandidateSpec,
    op: OntologyDelta,
    *,
    namespace: str,
    concepts: dict[str, CanonicalBusinessConcept],
    rels: dict[str, OntologyRelationship],
    enums: dict[str, OntologyEnumeration],
    donor_uris: set[str],
    rcpts_by_id: dict[str, GroundingReceipt] | None,
) -> None:
    if op.op_type == "AddRelationship":
        rel = op.relationship
        if rel.relationship_uri in rels:
            cr = rels[rel.relationship_uri]
            rels[rel.relationship_uri] = cr.model_copy(
                update={
                    "source_col_names": _uniq_str(cr.source_col_names, rel.source_col_names),
                    "target_col_names": _uniq_str(cr.target_col_names, rel.target_col_names),
                    "source_anchor_col_names": _uniq_str(
                        cr.source_anchor_col_names, rel.source_anchor_col_names
                    ),
                    "link_attributes": _merge_attributes(cr.link_attributes, rel.link_attributes),
                }
            )
        else:
            rels[rel.relationship_uri] = rel
        if rel.source_concept_uri in donor_uris and rel.source_table_id:
            anchors = set(rel.source_anchor_col_names) | (
                {rel.source_anchor_col_name} if rel.source_anchor_col_name else set()
            )
            fk_cols = set(rel.source_col_names) | (
                {rel.source_col_name} if rel.source_col_name else set()
            )
            if (split := fk_cols - anchors) and rel.target_concept_uri != rel.source_concept_uri:
                _strip_donor_claims(
                    concepts,
                    [rel.source_concept_uri],
                    claiming_uri=rel.target_concept_uri,
                    table_id=rel.source_table_id,
                    col_names=split,
                )
        return
    if op.op_type == "UpdateRelationshipMetadata":
        if (rel_cur := rels.get(op.relationship_uri)) is None:
            return
        patch: dict[str, object] = {
            f: v
            for f in (
                "standard_property_uri",
                "role_uri",
                "played_by_uri",
                "description",
                "grain_semantics",
            )
            if (v := getattr(op, f)) is not None
        }
        if op.source_citations_add:
            patch["source_citations"] = dedupe_models(
                rel_cur.source_citations, list(op.source_citations_add)
            )
        if patch:
            rels[op.relationship_uri] = rel_cur.model_copy(update=patch)
        return
    if op.op_type == "AddEnumerationCode":
        if (en := enums.get(op.enum_uri)) is not None:
            enums[op.enum_uri] = en.model_copy(
                update={"codes": {**en.codes, op.code: op.description}}
            )
        return
    if op.op_type == "AddSourceCitation":
        if op.relationship_uri is not None:
            if (r_cur := rels.get(op.relationship_uri)) is not None:
                rels[op.relationship_uri] = r_cur.model_copy(
                    update={
                        "source_citations": dedupe_models(r_cur.source_citations, [op.citation])
                    }
                )
            return
        if op.enum_uri is not None:
            if (e_cur := enums.get(op.enum_uri)) is not None:
                enums[op.enum_uri] = e_cur.model_copy(
                    update={
                        "source_citations": dedupe_models(e_cur.source_citations, [op.citation])
                    }
                )
            return
        c_uri = _resolve_concept_uri(op.concept_uri or "", namespace, cand.candidate_id, concepts)
        if c_uri is None:
            return
        c = concepts[c_uri]
        if op.attribute_name is not None:
            new_attrs = [
                a.model_copy(
                    update={"source_citations": dedupe_models(a.source_citations, [op.citation])}
                )
                if a.name == op.attribute_name
                else a
                for a in c.attributes
            ]
            concepts[c_uri] = c.model_copy(update={"attributes": new_attrs})
        else:
            concepts[c_uri] = c.model_copy(
                update={"source_citations": dedupe_models(c.source_citations, [op.citation])}
            )
        return

    raw_uri = getattr(op, "concept_uri", None)
    if not isinstance(raw_uri, str):
        return
    c_uri = _resolve_concept_uri(raw_uri, namespace, cand.candidate_id, concepts)
    if c_uri is None:
        return
    c = concepts[c_uri]
    if op.op_type == "AddSynonym" and op.synonym and op.synonym not in c.synonyms:
        concepts[c_uri] = c.model_copy(update={"synonyms": [*c.synonyms, op.synonym]})
    elif op.op_type == "AddExternalMapping":
        san = sanitize_export_mappings([op.mapping], rcpts_by_id)
        rest = [m for m in c.external_mappings if m.standard_uri != san[0].standard_uri]
        concepts[c_uri] = c.model_copy(update={"external_mappings": [*rest, san[0]]})
    elif op.op_type == "SetParentConcept" and c.parent_concept_uri is None:
        concepts[c_uri] = c.model_copy(update={"parent_concept_uri": op.parent_concept_uri})
    elif (
        op.op_type == "SetDescription"
        and op.description.strip()
        and is_auto_generated_description(c.concept_name, c.description)
    ):
        concepts[c_uri] = c.model_copy(update={"description": op.description})
    elif op.op_type == "SetConceptKeyAuthority":
        concepts[c_uri] = c.model_copy(
            update={"key_authority_tier": op.key_authority_tier, "bkcc_default": op.bkcc_default}
        )
    elif op.op_type == "SetConceptGovernanceTags":
        tags, constraints = merge_governance_fields(
            c.governance_tags,
            c.governance_constraints,
            op.governance_tags,
            op.governance_constraints,
        )
        concepts[c_uri] = c.model_copy(
            update={"governance_tags": tags, "governance_constraints": constraints}
        )
    elif op.op_type == "AddTableBinding":
        concepts[c_uri] = c.model_copy(
            update={"table_bindings": dedupe_models(c.table_bindings, [op.binding])}
        )
        if cand.origin != "grounded_projection":
            _strip_donor_claims(
                concepts,
                donor_uris,
                claiming_uri=c_uri,
                table_id=op.binding.table_id,
                col_names=[op.binding.col_name],
            )
    elif op.op_type == "AddMcpEvidence":
        concepts[c_uri] = c.model_copy(
            update={"mcp_evidence": dedupe_models(c.mcp_evidence, [op.evidence])}
        )
    elif op.op_type == "AddKeyAuthorityPattern":
        concepts[c_uri] = c.model_copy(
            update={"key_authority_patterns": dedupe_models(c.key_authority_patterns, [op.pattern])}
        )
    elif op.op_type == "UpdateAttributeMetadata":
        new_attrs = []
        for a in c.attributes:
            if a.name != op.attribute_name:
                new_attrs.append(a)
                continue
            apatch: dict[str, object] = extract_attr_scalar_patch(op)
            if op.description is not None and is_auto_generated_description(
                a.name, a.description or ""
            ):
                apatch["description"] = op.description
            if op.synonyms_add:
                apatch["synonyms"] = _uniq_str(a.synonyms, op.synonyms_add)
            if op.source_citations_add:
                apatch["source_citations"] = dedupe_models(
                    a.source_citations, list(op.source_citations_add)
                )
            new_attrs.append(a.model_copy(update=apatch) if apatch else a)
        concepts[c_uri] = c.model_copy(update={"attributes": new_attrs})


def merge_staged_candidates(
    project_service: ProjectService,
    project_id: str,
    ont: GraphAOntology,
    *,
    run_id: str | None = None,
) -> GraphAOntology:
    """Fold active non-promoted, non-dismissed staged candidates in 3 topological passes."""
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
    pairs: list[tuple[StagedCandidateSpec, OntologyDelta]] = []
    for raw_p in revs:
        cand = StagedCandidateSpec.model_validate(raw_p)
        if cand.status in ("PROMOTED", "DISMISSED") or (
            cand.requires_confirmation and cand.tentative_match is not None
        ):
            continue
        if run_id is not None and cand.run_id != run_id:
            continue
        if cand.staged_ops:
            for op in cand.staged_ops:
                pairs.append((cand, op))
        elif cand.op_type == "AddConcept":
            pairs.append(
                (
                    cand,
                    AddConcept(
                        concept_uri=cand.concept_uri,
                        concept_name=cand.concept_name,
                        description=cand.rationale or "",
                        synonyms=list(cand.synonyms),
                        external_mappings=list(cand.external_mappings),
                        table_bindings=list(cand.table_bindings),
                        source_citations=list(cand.source_citations),
                        mcp_evidence=list(cand.mcp_evidence),
                    ),
                )
            )

    if not pairs:
        return ont

    concepts = {c.concept_uri: c for c in ont.concepts}
    base_uris = set(concepts)
    donor_uris: set[str] = set()
    rels = {r.relationship_uri: r for r in ont.relationships}
    enums = {e.enum_uri: e for e in ont.enumerations}

    for cand, op in pairs:
        if isinstance(op, AddConcept):
            _apply_pass1_add_concept(
                cand,
                op,
                ns=ont.domain_namespace,
                concepts=concepts,
                base_uris=base_uris,
                donor_uris=donor_uris,
                rcpts_by_id=rcpts_by_id,
            )
    for cand, op in pairs:
        if isinstance(op, AddConcept):
            _strip_pass1_donor_claims(
                cand, op, namespace=ont.domain_namespace, concepts=concepts, donor_uris=donor_uris
            )
    for cand, op in pairs:
        if op.op_type in ("AddAttribute", "AddEnumeration"):
            _apply_pass2_op(
                cand, op, namespace=ont.domain_namespace, concepts=concepts, enums=enums
            )
    for cand, op in pairs:
        if op.op_type not in ("AddConcept", "AddAttribute", "AddEnumeration"):
            _apply_pass3_op(
                cand,
                op,
                namespace=ont.domain_namespace,
                concepts=concepts,
                rels=rels,
                enums=enums,
                donor_uris=donor_uris,
                rcpts_by_id=rcpts_by_id,
            )

    return ont.model_copy(
        update={
            "concepts": list(concepts.values()),
            "relationships": list(rels.values()),
            "enumerations": list(enums.values()),
        }
    )


__all__ = [
    "active_payloads",
    "dedupe_models",
    "merge_governance_fields",
    "merge_staged_candidates",
    "safe_staged_uri",
    "sanitize_export_mappings",
]

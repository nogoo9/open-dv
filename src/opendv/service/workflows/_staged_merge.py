"""Staged-candidate overlay merge shared by ontology export and project knowledge sources."""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Collection

from pydantic import BaseModel

from opendv.models.events import GroundingReceipt
from opendv.models.ontology import (
    CanonicalBusinessConcept,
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
    namespace: str,
    concepts: dict[str, CanonicalBusinessConcept],
    base_uris: set[str],
    donor_uris: set[str],
    rcpts_by_id: dict[str, GroundingReceipt] | None,
) -> None:
    uri = safe_staged_uri(op.concept_uri, namespace, cand.candidate_id)
    ext_maps = sanitize_export_mappings(list(op.external_mappings), rcpts_by_id)
    if uri in concepts:
        cur = concepts[uri]
        syns = list(cur.synonyms)
        for s in (op.concept_name, *op.synonyms):
            if s and s != cur.concept_name and s not in syns:
                syns.append(s)
        existing_attr_names = {a.name for a in cur.attributes}
        extra_attrs = [a for a in op.attributes if a.name not in existing_attr_names]
        concepts[uri] = cur.model_copy(
            update={
                "synonyms": syns,
                "attributes": [*cur.attributes, *extra_attrs],
                "external_mappings": dedupe_models(cur.external_mappings, ext_maps),
                "table_bindings": dedupe_models(cur.table_bindings, list(op.table_bindings)),
                "source_citations": dedupe_models(cur.source_citations, list(op.source_citations)),
                "mcp_evidence": dedupe_models(cur.mcp_evidence, list(op.mcp_evidence)),
            }
        )
    else:
        concepts[uri] = CanonicalBusinessConcept(
            concept_uri=uri,
            concept_name=op.concept_name,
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
            synonyms=list(op.synonyms),
            external_mappings=ext_maps,
            table_bindings=list(op.table_bindings),
            source_citations=list(op.source_citations),
            mcp_evidence=list(op.mcp_evidence),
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
    if cand.origin != "grounded_projection" and op.table_bindings and donor_uris:
        uri = safe_staged_uri(op.concept_uri, namespace, cand.candidate_id)
        by_tbl: dict[str, set[str]] = {}
        for tb in op.table_bindings:
            by_tbl.setdefault(tb.table_id, set()).add(tb.col_name)
        for tbl_id, cols in by_tbl.items():
            _strip_donor_claims(
                concepts, donor_uris, claiming_uri=uri, table_id=tbl_id, col_names=cols
            )


def _apply_pass2_op(
    op: OntologyDelta,
    *,
    concepts: dict[str, CanonicalBusinessConcept],
    enums: dict[str, OntologyEnumeration],
) -> None:
    if op.op_type == "AddAttribute":
        c = concepts.get(op.concept_uri)
        if c is None or any(a.name == op.attribute.name for a in c.attributes):
            return
        concepts[op.concept_uri] = c.model_copy(
            update={"attributes": [*c.attributes, op.attribute]}
        )
    elif op.op_type == "AddEnumeration":
        enums[op.enumeration.enum_uri] = op.enumeration


def _apply_pass3_op(
    cand: StagedCandidateSpec,
    op: OntologyDelta,
    *,
    concepts: dict[str, CanonicalBusinessConcept],
    rels: dict[str, OntologyRelationship],
    enums: dict[str, OntologyEnumeration],
    donor_uris: set[str],
    rcpts_by_id: dict[str, GroundingReceipt] | None,
) -> None:
    if op.op_type == "AddRelationship":
        rel = op.relationship
        rels[rel.relationship_uri] = rel
        if rel.source_concept_uri in donor_uris and rel.source_table_id:
            anchors = set(rel.source_anchor_col_names)
            if rel.source_anchor_col_name:
                anchors.add(rel.source_anchor_col_name)
            fk_cols = set(rel.source_col_names)
            if rel.source_col_name:
                fk_cols.add(rel.source_col_name)
            split_cols = fk_cols - anchors
            if split_cols and rel.target_concept_uri != rel.source_concept_uri:
                _strip_donor_claims(
                    concepts,
                    [rel.source_concept_uri],
                    claiming_uri=rel.target_concept_uri,
                    table_id=rel.source_table_id,
                    col_names=split_cols,
                )
        return
    if op.op_type == "UpdateRelationshipMetadata":
        rel_cur = rels.get(op.relationship_uri)
        if rel_cur is None:
            return
        patch: dict[str, object] = {
            f: getattr(op, f)
            for f in (
                "standard_property_uri",
                "role_uri",
                "played_by_uri",
                "description",
                "grain_semantics",
            )
            if getattr(op, f) is not None
        }
        if op.source_citations_add:
            patch["source_citations"] = dedupe_models(
                rel_cur.source_citations, list(op.source_citations_add)
            )
        if patch:
            rels[op.relationship_uri] = rel_cur.model_copy(update=patch)
        return
    if op.op_type == "AddEnumerationCode":
        en = enums.get(op.enum_uri)
        if en is not None:
            enums[op.enum_uri] = en.model_copy(
                update={"codes": {**en.codes, op.code: op.description}}
            )
        return
    if op.op_type == "AddSourceCitation":
        if op.relationship_uri is not None:
            r_cur = rels.get(op.relationship_uri)
            if r_cur is not None:
                rels[op.relationship_uri] = r_cur.model_copy(
                    update={
                        "source_citations": dedupe_models(r_cur.source_citations, [op.citation])
                    }
                )
            return
        if op.enum_uri is not None:
            e_cur = enums.get(op.enum_uri)
            if e_cur is not None:
                enums[op.enum_uri] = e_cur.model_copy(
                    update={
                        "source_citations": dedupe_models(e_cur.source_citations, [op.citation])
                    }
                )
            return
        c = concepts.get(op.concept_uri or "")
        if c is None:
            return
        if op.attribute_name is not None:
            new_attrs = [
                a.model_copy(
                    update={"source_citations": dedupe_models(a.source_citations, [op.citation])}
                )
                if a.name == op.attribute_name
                else a
                for a in c.attributes
            ]
            concepts[c.concept_uri] = c.model_copy(update={"attributes": new_attrs})
        else:
            concepts[c.concept_uri] = c.model_copy(
                update={"source_citations": dedupe_models(c.source_citations, [op.citation])}
            )
        return

    c_uri = getattr(op, "concept_uri", None)
    if not isinstance(c_uri, str) or c_uri not in concepts:
        return
    c = concepts[c_uri]
    if op.op_type == "AddSynonym" and op.synonym not in c.synonyms:
        concepts[c_uri] = c.model_copy(update={"synonyms": [*c.synonyms, op.synonym]})
    elif op.op_type == "AddExternalMapping":
        san = sanitize_export_mappings([op.mapping], rcpts_by_id)
        rest = [m for m in c.external_mappings if m.standard_uri != san[0].standard_uri]
        concepts[c_uri] = c.model_copy(update={"external_mappings": [*rest, san[0]]})
    elif op.op_type == "SetParentConcept" and c.parent_concept_uri is None:
        concepts[c_uri] = c.model_copy(update={"parent_concept_uri": op.parent_concept_uri})
    elif op.op_type == "SetDescription" and is_auto_generated_description(
        c.concept_name, c.description
    ):
        concepts[c_uri] = c.model_copy(update={"description": op.description})
    elif op.op_type == "SetConceptKeyAuthority":
        concepts[c_uri] = c.model_copy(
            update={"key_authority_tier": op.key_authority_tier, "bkcc_default": op.bkcc_default}
        )
    elif op.op_type == "SetConceptGovernanceTags":
        tags = list(dict.fromkeys([*c.governance_tags, *op.governance_tags]))
        concepts[c_uri] = c.model_copy(
            update={
                "governance_tags": tags,
                "governance_constraints": {**c.governance_constraints, **op.governance_constraints},
            }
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
            update={"key_authority_patterns": [*c.key_authority_patterns, op.pattern]}
        )
    elif op.op_type == "UpdateAttributeMetadata":
        new_attrs = []
        for a in c.attributes:
            if a.name != op.attribute_name:
                new_attrs.append(a)
                continue
            apatch: dict[str, object] = extract_attr_scalar_patch(op)
            if op.description is not None and is_auto_generated_description(
                a.name, a.description
            ):
                apatch["description"] = op.description
            if op.synonyms_add:
                apatch["synonyms"] = list(
                    dict.fromkeys([*a.synonyms, *(s for s in op.synonyms_add if s)])
                )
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
    """Fold non-promoted staged candidates onto GraphAOntology in 3 topological passes."""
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
        if cand.status == "PROMOTED":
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
                namespace=ont.domain_namespace,
                concepts=concepts,
                base_uris=base_uris,
                donor_uris=donor_uris,
                rcpts_by_id=rcpts_by_id,
            )
    for cand, op in pairs:
        if isinstance(op, AddConcept):
            _strip_pass1_donor_claims(
                cand,
                op,
                namespace=ont.domain_namespace,
                concepts=concepts,
                donor_uris=donor_uris,
            )
    for _cand, op in pairs:
        if op.op_type in ("AddAttribute", "AddEnumeration"):
            _apply_pass2_op(op, concepts=concepts, enums=enums)
    for cand, op in pairs:
        if op.op_type not in ("AddConcept", "AddAttribute", "AddEnumeration"):
            _apply_pass3_op(
                cand,
                op,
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
    "merge_staged_candidates",
    "safe_staged_uri",
    "sanitize_export_mappings",
]

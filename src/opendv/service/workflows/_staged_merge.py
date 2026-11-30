"""Staged-candidate overlay merge shared by ontology export and project knowledge sources."""

from __future__ import annotations

import re
import urllib.parse

from pydantic import BaseModel

from opendv.models.events import GroundingReceipt
from opendv.models.ontology import CanonicalBusinessConcept, ExternalMapping, GraphAOntology
from opendv.models.project import StagedCandidateSpec
from opendv.models.project_spi import ArtifactKind
from opendv.project.core.service import ProjectService
from opendv.service._mcp_ports import list_all_project_artifacts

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


def merge_staged_candidates(
    project_service: ProjectService,
    project_id: str,
    ont: GraphAOntology,
    *,
    run_id: str | None = None,
) -> GraphAOntology:
    """Fold non-promoted AddConcept staged candidates onto GraphAOntology."""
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
    concepts = list(ont.concepts)
    by_uri = {c.concept_uri: idx for idx, c in enumerate(concepts)}
    for raw_p in revs:
        cand = StagedCandidateSpec.model_validate(raw_p)
        if cand.status == "PROMOTED" or cand.op_type != "AddConcept":
            continue
        if run_id is not None and cand.run_id != run_id:
            continue
        uri = safe_staged_uri(cand.concept_uri, ont.domain_namespace, cand.candidate_id)
        ext_maps = sanitize_export_mappings(cand.external_mappings, rcpts_by_id)
        if uri in by_uri:
            idx = by_uri[uri]
            cur = concepts[idx]
            syns = list(cur.synonyms)
            for s in (cand.concept_name, *cand.synonyms):
                if s and s != cur.concept_name and s not in syns:
                    syns.append(s)
            concepts[idx] = cur.model_copy(
                update={
                    "synonyms": syns,
                    "external_mappings": dedupe_models(cur.external_mappings, ext_maps),
                    "table_bindings": dedupe_models(cur.table_bindings, cand.table_bindings),
                    "source_citations": dedupe_models(cur.source_citations, cand.source_citations),
                    "mcp_evidence": dedupe_models(cur.mcp_evidence, cand.mcp_evidence),
                }
            )
        else:
            by_uri[uri] = len(concepts)
            concepts.append(
                CanonicalBusinessConcept(
                    concept_uri=uri,
                    concept_name=cand.concept_name,
                    description=cand.rationale or f"Staged ({cand.status}, {cand.grounding_path})",
                    key_authority_tier="TIER_2_ENTERPRISE_SOR",
                    governance_tags=[f"staged:{cand.status.lower()}"],
                    synonyms=list(cand.synonyms),
                    external_mappings=ext_maps,
                    table_bindings=list(cand.table_bindings),
                    source_citations=list(cand.source_citations),
                    mcp_evidence=list(cand.mcp_evidence),
                )
            )
    return ont.model_copy(update={"concepts": concepts})


__all__ = [
    "active_payloads",
    "dedupe_models",
    "merge_staged_candidates",
    "safe_staged_uri",
    "sanitize_export_mappings",
]

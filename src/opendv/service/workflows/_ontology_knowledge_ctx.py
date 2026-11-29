"""Project-scoped knowledge context builders, staged merging, and SPI query adapter (Layer-4)."""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Mapping, Sequence
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import Any, Final, Literal

from pydantic import BaseModel

from opendv.grounding.kernel import CompositeKnowledgeSource, OverlayKnowledgeSource
from opendv.grounding.providers.fibo.knowledge_source import FiboKnowledgeSource
from opendv.grounding.providers.fibo.loader import FiboReferenceOntologyLoader
from opendv.grounding.providers.glossary.knowledge_source import GlossaryKnowledgeSource
from opendv.grounding.spi import KnowledgeSource
from opendv.models.events import GroundingReceipt
from opendv.models.grounding import GroundingResponse, TableAnchorCandidate
from opendv.models.grounding_spi import KnowledgeSourceMetadata
from opendv.models.ontology import CanonicalBusinessConcept, ExternalMapping, GraphAOntology
from opendv.models.project import (
    ConceptMemorySpec,
    DiscoveryMode,
    ProjectGlossarySpec,
    StagedCandidateSpec,
)
from opendv.models.wire_dtos_discovery import FiboMatchSpec, FiboQueryReq, FiboQueryResp
from opendv.service._mcp_ports import ProjectStatePort
from opendv.service._state_records import get_latest_project_glossary_row
from opendv.service.workflows._ontology_grounding import GROUNDING_MIN_CONFIDENCE

_RFC3987_IRI_RE = re.compile(
    r"\A[A-Za-z][A-Za-z0-9+.-]*:[^\s<>\"{}|\\^`\x00-\x1f\x7f-\x9f]+\Z"
)
_FOUR_PLACES: Final[Decimal] = Decimal("0.0001")


def _safe_staged_uri(raw_uri: str, namespace: str, candidate_id: str) -> str:
    cleaned = raw_uri.strip()
    if cleaned and _RFC3987_IRI_RE.match(cleaned):
        parts = urllib.parse.urlsplit(cleaned)
        if parts.scheme.lower() not in ("http", "https") or parts.netloc:
            return cleaned
    return f"urn:{namespace}:{urllib.parse.quote(candidate_id, safe='')}"


def _dedupe_models[M: BaseModel](existing: list[M], extra: list[M]) -> list[M]:
    seen = {x.model_dump_json() for x in existing}
    merged = list(existing)
    for item in extra:
        key = item.model_dump_json()
        if key not in seen:
            seen.add(key)
            merged.append(item)
    return merged


def _rev_payload(row: Mapping[str, Any]) -> Any:
    return row.get("payload", row.get("payload_json"))


def _sanitize_export_mappings(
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


def _merge_staged_candidates(
    state_manager: ProjectStatePort,
    project_id: str,
    ont: GraphAOntology,
    *,
    run_id: str | None = None,
) -> GraphAOntology:
    """Fold non-promoted AddConcept staged candidates onto GraphAOntology."""
    revs = state_manager.list_revisions(project_id, rev_kind="staged_candidate")
    if not revs:
        return ont
    rcpts_by_id: dict[str, GroundingReceipt] | None = None
    if run_id is None:
        rcpts_by_id = {
            r.receipt_id: r
            for row in state_manager.list_events_or_receipts(
                project_id, record_kind="grounding_receipt"
            )
            if (r := GroundingReceipt.model_validate(_rev_payload(row)))
        }
    concepts = list(ont.concepts)
    by_uri = {c.concept_uri: idx for idx, c in enumerate(concepts)}
    for row in revs:
        raw_p = _rev_payload(row)
        cand = (
            raw_p
            if isinstance(raw_p, StagedCandidateSpec)
            else StagedCandidateSpec.model_validate(raw_p)
        )
        if cand.status == "PROMOTED" or cand.op_type != "AddConcept":
            continue
        if run_id is not None and cand.run_id != run_id:
            continue
        uri = _safe_staged_uri(cand.concept_uri, ont.domain_namespace, cand.candidate_id)
        ext_maps = _sanitize_export_mappings(cand.external_mappings, rcpts_by_id)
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
                    "external_mappings": _dedupe_models(cur.external_mappings, ext_maps),
                    "table_bindings": _dedupe_models(cur.table_bindings, cand.table_bindings),
                    "source_citations": _dedupe_models(cur.source_citations, cand.source_citations),
                    "mcp_evidence": _dedupe_models(cur.mcp_evidence, cand.mcp_evidence),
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


def load_latest_project_glossary(
    state_store: ProjectStatePort,
    project_id: str,
) -> ProjectGlossarySpec | None:
    """Return latest persisted ProjectGlossarySpec from SQLite or ProjectStatePort."""
    db_path = getattr(state_store, "db_path", None)
    if isinstance(db_path, Path):
        return get_latest_project_glossary_row(db_path, project_id)
    revs = state_store.list_revisions(project_id, rev_kind="project_glossary")
    if not revs:
        return None
    latest = max(revs, key=lambda r: str(r.get("rev_key", "")))
    raw_p = _rev_payload(latest)
    return (
        raw_p
        if isinstance(raw_p, ProjectGlossarySpec)
        else ProjectGlossarySpec.model_validate(raw_p)
    )


def _load_committed_ontology(
    state_store: ProjectStatePort,
    project_id: str,
    active_rev_id: str | None,
) -> GraphAOntology | None:
    if active_rev_id is None:
        return None
    revs = state_store.list_revisions(project_id, rev_kind="ontology_version")
    if not revs:
        return None
    row = next(
        (r for r in revs if str(r.get("revision_id")) == active_rev_id),
        revs[-1],
    )
    raw_p = _rev_payload(row)
    return raw_p if isinstance(raw_p, GraphAOntology) else GraphAOntology.model_validate(raw_p)


def build_in_run_ontology(
    state_manager: ProjectStatePort,
    project_id: str,
    *,
    run_id: str | None = None,
) -> GraphAOntology | None:
    """Build in-run GraphAOntology combining active revision + active-run staged candidates."""
    proj = state_manager.get_project(project_id)
    committed = _load_committed_ontology(state_manager, project_id, proj.active_ontology_rev_id)
    base_ont = committed or GraphAOntology(
        ontology_version="0.0.0",
        domain_namespace=proj.domain_namespace,
    )
    merged = _merge_staged_candidates(state_manager, project_id, base_ont, run_id=run_id)
    if (
        proj.active_ontology_rev_id is None
        and not merged.concepts
        and not merged.relationships
        and not merged.enumerations
    ):
        return None
    return merged


def build_reference_knowledge_source(
    state_store: ProjectStatePort,
    project_id: str,
    *,
    knowledge_source: Literal["fibo", "glossary"] = "fibo",
    fibo_pack_path: Path | str | None = None,
    fibo_pack_bytes: bytes | None = None,
    fibo_loader: FiboReferenceOntologyLoader | None = None,
    glossary_path: Path | str | None = None,
    glossary_bytes: bytes | None = None,
) -> KnowledgeSource:
    """Build reference KnowledgeSource honoring explicit overrides ahead of project glossary."""
    proj_gloss = load_latest_project_glossary(state_store, project_id)
    gloss_src: KnowledgeSource | None = (
        GlossaryKnowledgeSource(glossary_text=proj_gloss.glossary_yaml)
        if proj_gloss is not None and proj_gloss.active
        else None
    )

    if knowledge_source == "glossary":
        if glossary_bytes is not None:
            return GlossaryKnowledgeSource(glossary_bytes=glossary_bytes)
        if glossary_path is not None:
            return GlossaryKnowledgeSource(glossary_path=glossary_path)
        return gloss_src if gloss_src is not None else GlossaryKnowledgeSource()

    fibo_src: KnowledgeSource = (
        FiboKnowledgeSource(pack_bytes=fibo_pack_bytes)
        if fibo_pack_bytes is not None
        else (
            FiboKnowledgeSource(pack_path=fibo_pack_path)
            if fibo_pack_path is not None
            else FiboKnowledgeSource(loader=fibo_loader)
        )
    )
    return CompositeKnowledgeSource([gloss_src, fibo_src]) if gloss_src is not None else fibo_src


def build_project_knowledge_source(
    state_store: ProjectStatePort,
    project_id: str,
    *,
    run_id: str | None = None,
    base_source: KnowledgeSource | None = None,
    knowledge_source: Literal["fibo", "glossary"] = "fibo",
    fibo_pack_path: Path | str | None = None,
    fibo_pack_bytes: bytes | None = None,
    fibo_loader: FiboReferenceOntologyLoader | None = None,
    glossary_path: Path | str | None = None,
    glossary_bytes: bytes | None = None,
    discovery_mode: DiscoveryMode | None = None,
    steward_answers: Mapping[str, str] | Sequence[str] | None = None,
) -> KnowledgeSource:
    """Construct project-aware OverlayKnowledgeSource over active reference/glossary layers."""
    proj = state_store.get_project(project_id)
    mode = discovery_mode or proj.settings_snapshot.discovery_mode
    resolved_base = (
        base_source
        if base_source is not None
        else build_reference_knowledge_source(
            state_store,
            project_id,
            knowledge_source=knowledge_source,
            fibo_pack_path=fibo_pack_path,
            fibo_pack_bytes=fibo_pack_bytes,
            fibo_loader=fibo_loader,
            glossary_path=glossary_path,
            glossary_bytes=glossary_bytes,
        )
    )
    committed = _load_committed_ontology(state_store, project_id, proj.active_ontology_rev_id)

    in_run: GraphAOntology | None = None
    if run_id is not None or state_store.list_revisions(project_id, rev_kind="staged_candidate"):
        empty_ont = GraphAOntology(
            ontology_version=committed.ontology_version if committed else "0.0.0",
            domain_namespace=proj.domain_namespace,
        )
        staged_only = _merge_staged_candidates(state_store, project_id, empty_ont, run_id=run_id)
        if staged_only.concepts:
            in_run = staged_only

    memories = [
        raw_p
        if isinstance(raw_p := _rev_payload(r), ConceptMemorySpec)
        else ConceptMemorySpec.model_validate(raw_p)
        for r in state_store.list_revisions(project_id, rev_kind="concept_memory")
    ]
    return OverlayKnowledgeSource(
        resolved_base,
        ontology=committed,
        in_run_ontology=in_run,
        concept_memory=memories,
        steward_answers=steward_answers,
        discovery_mode=mode,
    )


def resolve_pack_metadata_for_uri(
    uri: str,
    knowledge_source: KnowledgeSource,
) -> KnowledgeSourceMetadata | None:
    """Resolve authoritative KnowledgeSourceMetadata owning uri across composite/overlay layers."""
    resolver = getattr(knowledge_source, "resolve_entry_source", None)
    if callable(resolver):
        resolved = resolver(uri)
        if isinstance(resolved, KnowledgeSourceMetadata):
            return resolved
    if knowledge_source.get_item(uri) is not None:
        return knowledge_source.metadata
    return None


def resolve_mapping_pack_meta(
    entry_id: str,
    receipt: GroundingReceipt | None,
    source: KnowledgeSource | None,
    *,
    fallback_id: str,
    fallback_sha256: str,
) -> tuple[str, str]:
    """Resolve child (reference_pack_id, reference_pack_sha256) for a URI or receipt."""
    if receipt is not None:
        return receipt.reference_pack_id, receipt.reference_pack_sha256
    if source is not None:
        meta = resolve_pack_metadata_for_uri(entry_id, source)
        if meta is not None and meta.origin_kind == "reference_standard":
            return meta.source_id, meta.sha256
    return fallback_id, fallback_sha256


def build_anchor_external_mapping(
    a: TableAnchorCandidate,
    tid: str,
    rcpts: Mapping[str, GroundingReceipt],
    src: KnowledgeSource | None,
    resp: GroundingResponse,
) -> ExternalMapping | None:
    """Validate optional table-anchor receipt and build child-stamped ExternalMapping."""
    qc, rid = a.to_quantized_confidence(), a.grounding_receipt_id
    r = rcpts.get(rid) if rid is not None else None
    if rid is not None and not (
        r
        and r.provenance == "server_verified"
        and r.target_kind == "table_anchor"
        and r.table_id == tid
        and r.standard_uri == a.entry_id
        and r.confidence == qc
        and r.mapping_type in {"skos:exactMatch", "skos:closeMatch"}
    ):
        return None
    pid, psha = resolve_mapping_pack_meta(
        a.entry_id,
        r,
        src,
        fallback_id=resp.knowledge_source_id,
        fallback_sha256=resp.knowledge_source_sha256,
    )
    return ExternalMapping(
        standard_uri=a.entry_id,
        reference_pack_id=pid,
        reference_pack_sha256=psha,
        mapping_type=a.suggested_predicate,  # type: ignore[arg-type]
        confidence=qc,
        grounding_receipt_id=rid,
    )


class KnowledgeSourceQueryAdapter:
    """Adapter exposing any KnowledgeSource through the Bm25MatcherPort.query protocol."""

    def __init__(
        self,
        source: KnowledgeSource,
        *,
        grounding_cutoff: Decimal = GROUNDING_MIN_CONFIDENCE,
    ) -> None:
        self._source = source
        self._grounding_cutoff = grounding_cutoff

    def query(self, req: FiboQueryReq) -> FiboQueryResp:
        """Query the wrapped KnowledgeSource and project hits to FiboQueryResp DTOs."""
        hits = self._source.recall_by_text(
            req.query,
            entry_kinds={"class", "glossary_term"},
            top_k=req.top_k,
        )
        q_lower = req.query.strip().lower()
        specs: list[FiboMatchSpec] = []
        for hit in hits:
            item = self._source.get_item(hit.entry_id)
            ancestors = self._source.get_ancestors(hit.entry_id, max_depth=1)
            parent_uri = (
                item.parent_ids[0]
                if item is not None and item.parent_ids
                else (ancestors[0] if ancestors else None)
            )
            exact = hit.label.strip().lower() == q_lower or (
                item is not None and any(a.strip().lower() == q_lower for a in item.aliases)
            )
            norm_score = hit.raw_score.quantize(_FOUR_PLACES, rounding=ROUND_HALF_EVEN)
            suggested: Literal["PATH_A1", "PATH_A2"] = (
                "PATH_A1" if norm_score >= self._grounding_cutoff and exact else "PATH_A2"
            )
            score_str = f"{norm_score:.4f}"
            specs.append(
                FiboMatchSpec(
                    concept_uri=hit.entry_id,
                    label=hit.label,
                    parent_uri=parent_uri,
                    normalized_score=score_str,
                    raw_bm25=score_str,
                    suggested_path=suggested,
                    definition=item.definition if item is not None else "",
                )
            )
        return FiboQueryResp(matches=specs)


__all__ = [
    "KnowledgeSourceQueryAdapter",
    "_dedupe_models",
    "_merge_staged_candidates",
    "_safe_staged_uri",
    "build_anchor_external_mapping",
    "build_in_run_ontology",
    "build_project_knowledge_source",
    "build_reference_knowledge_source",
    "load_latest_project_glossary",
    "resolve_mapping_pack_meta",
    "resolve_pack_metadata_for_uri",
]

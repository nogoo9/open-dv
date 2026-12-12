"""Project-scoped knowledge context builders, staged merging, and SPI query adapter (Layer-4)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import Final, Literal

from opendv.grounding.kernel import CompositeKnowledgeSource, OverlayKnowledgeSource
from opendv.grounding.providers.fibo.knowledge_source import FiboKnowledgeSource
from opendv.grounding.providers.fibo.loader import FiboReferenceOntologyLoader
from opendv.grounding.providers.glossary.knowledge_source import GlossaryKnowledgeSource
from opendv.grounding.providers.pack.knowledge_source import ReferencePackKnowledgeSource
from opendv.grounding.spi import KnowledgeSource
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import GroundingReceipt
from opendv.models.grounding import GroundingResponse, TableAnchorCandidate
from opendv.models.grounding_ext import PinnedGlossaryRevision
from opendv.models.grounding_spi import KnowledgeSourceMetadata
from opendv.models.ontology import ExternalMapping, GraphAOntology
from opendv.models.project import (
    ConceptMemorySpec,
    DiscoveryMode,
)
from opendv.models.project_spi import ArtifactKind
from opendv.models.wire_dtos_discovery import FiboMatchSpec, FiboQueryReq, FiboQueryResp
from opendv.project.core.service import ProjectService
from opendv.service._project_glossary import get_active_glossary
from opendv.service.reference_pack_ops import resolve_reference_pack_loader
from opendv.service.workflows._ontology_grounding import GROUNDING_MIN_CONFIDENCE
from opendv.service.workflows._staged_merge import (
    active_payloads,
    merge_staged_candidates,
)
from opendv.service.workflows._staged_merge import dedupe_models as _dedupe_models
from opendv.service.workflows._staged_merge import safe_staged_uri as _safe_staged_uri

_FOUR_PLACES: Final[Decimal] = Decimal("0.0001")


def load_latest_pinned_glossary(
    project_service: ProjectService,
    project_id: str,
) -> PinnedGlossaryRevision | None:
    """Return latest active PinnedGlossaryRevision via ProjectService, or None."""
    return get_active_glossary(project_service, project_id)


def _glossary_source_from_state(
    project_service: ProjectService,
    project_id: str,
    *,
    allow_unverified_as_draft: bool = True,
) -> KnowledgeSource | None:
    """Resolve active glossary source from unified `core.project_glossary`."""
    pinned = load_latest_pinned_glossary(project_service, project_id)
    if pinned is None:
        return None
    if pinned.provenance == "imported_unverified" and not allow_unverified_as_draft:
        raise OpenDVError(
            "Imported glossary revision must be confirmed via glossary --action confirm.",
            error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
        )
    is_unverified = pinned.provenance == "imported_unverified"
    return GlossaryKnowledgeSource(
        glossary_text=pinned.yaml_text,
        source_id="glossary",
        version=pinned.rev_key,
        approval_state="draft_glossary" if is_unverified else "approved",
        origin_kind="draft_glossary" if is_unverified else "reference_standard",
    )


def _load_committed_ontology(
    project_service: ProjectService,
    project_id: str,
    active_rev_id: str | None,
) -> GraphAOntology | None:
    if active_rev_id is None:
        return None
    env = project_service.get_artifact(project_id, revision_id=active_rev_id)
    return GraphAOntology.model_validate(env.payload) if env.payload is not None else None


def build_in_run_ontology(
    project_service: ProjectService,
    project_id: str,
    *,
    run_id: str | None = None,
) -> GraphAOntology | None:
    """Build in-run GraphAOntology combining active revision + active-run staged candidates."""
    view = project_service.get_project_view(project_id)
    committed = _load_committed_ontology(project_service, project_id, view.active_ontology_rev_id)
    base_ont = committed or GraphAOntology(
        ontology_version="0.0.0",
        domain_namespace=view.domain_namespace,
    )
    merged = merge_staged_candidates(project_service, project_id, base_ont, run_id=run_id)
    if (
        view.active_ontology_rev_id is None
        and not merged.concepts
        and not merged.relationships
        and not merged.enumerations
    ):
        return None
    return merged


def build_reference_knowledge_source(
    project_service: ProjectService,
    project_id: str,
    *,
    knowledge_source: Literal["fibo", "glossary", "auto"] = "auto",
    fibo_pack_path: Path | str | None = None,
    fibo_pack_bytes: bytes | None = None,
    fibo_loader: FiboReferenceOntologyLoader | None = None,
    reference_pack_id: str | None = None,
    reference_pack_path: Path | str | None = None,
    reference_pack_bytes: bytes | None = None,
    state_dir: Path | str | None = None,
    glossary_path: Path | str | None = None,
    glossary_bytes: bytes | None = None,
    allow_unverified_as_draft: bool = True,
) -> KnowledgeSource:
    """Build reference KnowledgeSource (`pinned_glossary` > `project_glossary`, mode-aware)."""
    snap = project_service.get_project_view(project_id).settings_snapshot
    domain_mode = snap.domain_mode
    gloss_src: KnowledgeSource | None = (
        GlossaryKnowledgeSource(glossary_bytes=glossary_bytes)
        if glossary_bytes is not None
        else (
            GlossaryKnowledgeSource(glossary_path=glossary_path)
            if glossary_path is not None
            else _glossary_source_from_state(
                project_service,
                project_id,
                allow_unverified_as_draft=allow_unverified_as_draft,
            )
        )
    )

    if knowledge_source == "glossary" or domain_mode in ("arbitrary", "glossary"):
        return gloss_src if gloss_src is not None else GlossaryKnowledgeSource.empty()

    eff_pack_id = reference_pack_id or snap.reference_pack_id or "fibo-core"
    if (
        eff_pack_id == "fibo-core"
        and reference_pack_path is None
        and reference_pack_bytes is None
    ):
        ref_src: KnowledgeSource = (
            FiboKnowledgeSource(pack_bytes=fibo_pack_bytes)
            if fibo_pack_bytes is not None
            else (
                FiboKnowledgeSource(pack_path=fibo_pack_path)
                if fibo_pack_path is not None
                else FiboKnowledgeSource(loader=fibo_loader)
            )
        )
    else:
        eff_path = reference_pack_path if reference_pack_path is not None else fibo_pack_path
        eff_bytes = reference_pack_bytes if reference_pack_bytes is not None else fibo_pack_bytes
        ref_loader = resolve_reference_pack_loader(
            eff_pack_id,
            pack_path=eff_path,
            pack_bytes=eff_bytes,
            state_dir=state_dir,
        )
        ref_src = ReferencePackKnowledgeSource(loader=ref_loader)
    return CompositeKnowledgeSource([gloss_src, ref_src]) if gloss_src is not None else ref_src


def build_project_knowledge_source(
    project_service: ProjectService,
    project_id: str,
    *,
    run_id: str | None = None,
    base_source: KnowledgeSource | None = None,
    knowledge_source: Literal["fibo", "glossary", "auto"] = "auto",
    fibo_pack_path: Path | str | None = None,
    fibo_pack_bytes: bytes | None = None,
    fibo_loader: FiboReferenceOntologyLoader | None = None,
    reference_pack_id: str | None = None,
    reference_pack_path: Path | str | None = None,
    reference_pack_bytes: bytes | None = None,
    state_dir: Path | str | None = None,
    glossary_path: Path | str | None = None,
    glossary_bytes: bytes | None = None,
    discovery_mode: DiscoveryMode | None = None,
    steward_answers: Mapping[str, str] | Sequence[str] | None = None,
) -> KnowledgeSource:
    """Construct project-aware OverlayKnowledgeSource over active reference/glossary layers."""
    view = project_service.get_project_view(project_id)
    mode = discovery_mode or view.settings_snapshot.discovery_mode
    resolved_base = (
        base_source
        if base_source is not None
        else build_reference_knowledge_source(
            project_service,
            project_id,
            knowledge_source=knowledge_source,
            fibo_pack_path=fibo_pack_path,
            fibo_pack_bytes=fibo_pack_bytes,
            fibo_loader=fibo_loader,
            reference_pack_id=reference_pack_id,
            reference_pack_path=reference_pack_path,
            reference_pack_bytes=reference_pack_bytes,
            state_dir=state_dir,
            glossary_path=glossary_path,
            glossary_bytes=glossary_bytes,
        )
    )
    committed = _load_committed_ontology(project_service, project_id, view.active_ontology_rev_id)

    in_run: GraphAOntology | None = None
    has_staged = bool(active_payloads(project_service, project_id, ArtifactKind.STAGED_CANDIDATE))
    if run_id is not None or has_staged:
        empty_ont = GraphAOntology(
            ontology_version=committed.ontology_version if committed else "0.0.0",
            domain_namespace=view.domain_namespace,
        )
        staged_only = merge_staged_candidates(
            project_service, project_id, empty_ont, run_id=run_id
        )
        if staged_only.concepts:
            in_run = staged_only

    memories = [
        ConceptMemorySpec.model_validate(raw_p)
        for raw_p in active_payloads(project_service, project_id, ArtifactKind.CONCEPT_MEMORY)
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
    "_safe_staged_uri",
    "build_anchor_external_mapping",
    "build_in_run_ontology",
    "build_project_knowledge_source",
    "build_reference_knowledge_source",
    "merge_staged_candidates",
    "resolve_mapping_pack_meta",
    "resolve_pack_metadata_for_uri",
]

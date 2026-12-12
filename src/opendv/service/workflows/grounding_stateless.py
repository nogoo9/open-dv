"""Stateless column and document grounding helpers (zero `.opendv/` directory creation)."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path

from opendv.agents import AgentHarnessPort
from opendv.grounding.providers.fibo.acronyms import FINANCIAL_ACRONYMS
from opendv.grounding.providers.fibo.knowledge_source import FiboKnowledgeSource
from opendv.grounding.providers.fibo.loader import (
    FiboPackQueryAdapter,
    FiboReferenceOntologyLoader,
)
from opendv.grounding.providers.glossary.knowledge_source import GlossaryKnowledgeSource
from opendv.grounding.spi import KnowledgeSource
from opendv.grounding.unstructured import UnstructuredGroundingEngine
from opendv.models.document_ir import ParsedDocumentIR
from opendv.models.enrichment import (
    EnrichmentDeltaBatch,
    EnrichmentProjectionResult,
    EnrichmentRetrievalMetrics,
    RetrievedDocumentBlock,
    StewardControlLevel,
    StructuredEnrichmentPacket,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding import (
    DocumentGroundingResult,
    GroundingExecutionMode,
    GroundingPolicy,
    GroundingResponse,
    OntologyGroundReq,
)
from opendv.models.grounding_spi import DocumentGroundingInput
from opendv.models.ontology import GraphAOntology
from opendv.models.pii_tokenizer import REDACTED_LEAK_RE, find_pii_spans, strip_pii_spans
from opendv.models.policy import STEP4_DEFAULT_BUDGET
from opendv.models.project import EvolutionLockSpec, OntologyWaiverSpec
from opendv.models.sources import DocumentMap
from opendv.models.wire_dtos_vault import ProfileBundle
from opendv.service.os_platform import resolve_user_state_dir
from opendv.service.parsing_svc import (
    ParsingService,
    _summarize_document_map,
    resolve_local_source_blob,
)
from opendv.service.readiness import HarnessReadinessService
from opendv.service.secrets import KeyringSecretStore
from opendv.service.settings_store import SettingsStore
from opendv.service.workflows._doc_enrichment import (
    EnrichmentDocInput,
    retrieve_trimmed_enrichment_packets,
    stateless_doc_id,
)
from opendv.service.workflows._doc_enrichment_verify import verify_and_classify_enrichment_deltas
from opendv.service.workflows._grounding_orchestrator import ground_columns_orchestrated
from opendv.service.workflows._grounding_projection import (
    GroundingProjectionResult,
    project_grounding_to_deltas,
)
from opendv.service.workflows._modeling_stateless_docs import _unresolved_doc_candidate_path
from opendv.service.workflows._ontology_deltas import compile_and_apply_deltas
from opendv.service.workflows._ontology_rescore import (
    ConceptMatcher,
    ResponseBackedMatcher,
    resolve_stateless_matcher,
)
from opendv.service.workflows._run_adapters import resolve_harness


def project_stateless_ontology(
    response: GroundingResponse | None,
    profile_bundle: ProfileBundle,
    *,
    existing_ontology: GraphAOntology | None,
    raw_glossary_bytes: bytes | None,
    has_glossary: bool = False,
    fibo_pack_path: Path | None,
    doc_paths: Sequence[str | Path],
    approved_scan_pages: Mapping[str, Collection[int]] | None,
    enrichment_deltas: EnrichmentDeltaBatch | None,
    steward_control: StewardControlLevel,
    evolution_locks: Sequence[EvolutionLockSpec],
    ontology_waivers: Sequence[OntologyWaiverSpec] = (),
) -> tuple[GraphAOntology, GroundingProjectionResult]:
    """Execute Mode-1 stateless ontology projection with optional Gate V4 enrichment deltas."""
    if enrichment_deltas is not None and not doc_paths:
        raise OpenDVError(
            "enrichment_deltas requires non-empty doc_paths.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    base_ont = existing_ontology or GraphAOntology(
        ontology_version="0.0.0",
        domain_namespace="opendv",
    )
    matcher = resolve_stateless_matcher(
        response,
        glossary_bytes=raw_glossary_bytes,
        has_glossary=has_glossary,
        fibo_pack_path=fibo_pack_path,
    )
    if response is not None:
        table_profiles = [t for p in profile_bundle.profiles for t in p.tables]
        overlaps = profile_bundle.pk_containment_overlaps or [
            ov for p in profile_bundle.profiles for ov in p.pk_containment_overlaps
        ]
        table_id_map: dict[str, str] = {}
        for t in table_profiles:
            table_id_map[t.table_id] = t.table_id
            table_id_map.setdefault(t.table_name, t.table_id)
        proj_res = project_grounding_to_deltas(
            response,
            table_profiles=table_profiles,
            existing_ontology=base_ont,
            table_id_map=table_id_map,
            receipts_by_id={},
            evolution_locks=evolution_locks,
            containment_overlaps=overlaps,
            catalog_metadata=profile_bundle.catalog_metadata,
        )
        updated_ont = compile_and_apply_deltas(
            base_ont,
            proj_res.suggested_deltas,
            actor="agent",
            locks=evolution_locks,
            matcher=matcher,
            profiles=profile_bundle.profiles,
        )
    else:
        proj_res = GroundingProjectionResult()
        updated_ont = base_ont

    if enrichment_deltas is not None:
        updated_ont, enr_proj = apply_stateless_enrichment_deltas(
            updated_ont,
            profile_bundle,
            doc_paths=doc_paths,
            approved_scan_pages=approved_scan_pages,
            enrichment_deltas=enrichment_deltas,
            steward_control=steward_control,
            evolution_locks=evolution_locks,
            matcher=matcher,
            ontology_waivers=ontology_waivers,
        )
        proj_res = proj_res.model_copy(update={"enrichment_projection": enr_proj})
    return updated_ont, proj_res


def build_grounding_knowledge_source(
    req: OntologyGroundReq,
    *,
    fibo_pack_bytes: bytes | None = None,
    glossary_bytes: bytes | None = None,
    default_loader: FiboReferenceOntologyLoader | None = None,
) -> KnowledgeSource:
    """Build base KnowledgeSource (YAML glossary or FIBO Pack v2) for OntologyGroundReq."""
    if req.knowledge_source == "glossary":
        if glossary_bytes is None and req.glossary_path == "<preloaded>":
            raise OpenDVError(
                "Missing preloaded glossary bytes.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        return (
            GlossaryKnowledgeSource(glossary_bytes=glossary_bytes)
            if glossary_bytes is not None
            else GlossaryKnowledgeSource(glossary_path=req.glossary_path)
        )
    if fibo_pack_bytes is not None:
        return FiboKnowledgeSource(pack_bytes=fibo_pack_bytes)
    if req.fibo_pack is not None:
        return FiboKnowledgeSource(pack_path=req.fibo_pack)
    return FiboKnowledgeSource(loader=default_loader)


def build_doc_only_grounding_response(
    source: KnowledgeSource,
    policy: GroundingPolicy,
    documents: list[DocumentGroundingResult],
) -> GroundingResponse:
    """Build deterministic/symbolic GroundingResponse when no structured tables exist."""
    src_meta = source.metadata
    mode_used: GroundingExecutionMode = (
        "deterministic_only"
        if policy.mode == "deterministic_only"
        else "symbolic_only"
    )
    return GroundingResponse(
        knowledge_source_id=src_meta.source_id,
        knowledge_source_version=src_meta.version,
        knowledge_source_sha256=src_meta.sha256,
        engine_version="2.0.0",
        mode_used=mode_used,
        skip_reason=policy.skip_reason,
        tables=[],
        documents=documents,
    )


def _resolve_and_parse_doc(
    idx: int,
    raw_doc: str | Path,
    approved_scan_pages: Mapping[str, Collection[int]] | None,
    *,
    workspace_root: Path | None = None,
    summarize_dmap: bool = False,
) -> tuple[str, str, str, ParsedDocumentIR, list[int], str | None]:
    raw_str = os.fspath(raw_doc)
    roots: list[Path] | None = None
    if not os.environ.get("OPENDV_WORKSPACE_ROOTS", "").strip():
        cand = _unresolved_doc_candidate_path(raw_str, workspace_root)
        if cand is not None:
            roots = [Path(os.path.realpath(str(cand.parent)))]
    with resolve_local_source_blob(
        raw_doc, workspace_root=workspace_root, allowed_roots=roots
    ) as blob:
        psvc = ParsingService(workspace_root=workspace_root, allowed_roots=roots)
        doc_name = blob.filename_hint or Path(raw_str).name or f"doc-{idx}"
        doc_id = stateless_doc_id(blob)
        legacy_id = f"doc-{idx}-{hashlib.sha256(raw_str.encode('utf-8')).hexdigest()[:8]}"
        approved = (
            sorted(
                {
                    int(p)
                    for key in (doc_id, doc_name, legacy_id, raw_str)
                    for p in approved_scan_pages.get(key, ())
                }
            )
            if approved_scan_pages is not None
            else []
        )
        ir = psvc.parse_document(blob, sink_class="LOCAL_HUMAN_IO", redaction="off")
        note: str | None = None
        if summarize_dmap:
            proj = psvc.export_ir(
                ir,
                target="document_map",
                sink_class="MODEL_EGRESS",
                redaction="on",
                doc_id=doc_id,
                filename=doc_name,
                approved_scan_pages=approved,
            )
            assert isinstance(proj, dict)
            dmap = DocumentMap.model_validate(proj["document_map"])
            note = _summarize_document_map(dmap, max_chars=1500)
        return doc_id, doc_name, blob.binary_sha256, ir, approved, note


def parse_stateless_enrichment_docs(
    doc_paths: Sequence[str | Path],
    approved_scan_pages: Mapping[str, Collection[int]] | None,
) -> tuple[list[EnrichmentDocInput], dict[str, ParsedDocumentIR], dict[str, tuple[int, ...]]]:
    """Parse stateless document paths into EnrichmentDocInput entries and scan maps."""
    entries: list[EnrichmentDocInput] = []
    parsed_docs: dict[str, ParsedDocumentIR] = {}
    approved_by_id: dict[str, tuple[int, ...]] = {}
    for idx, raw_doc in enumerate(doc_paths):
        doc_id, fname, sha256, ir, approved, _ = _resolve_and_parse_doc(
            idx, raw_doc, approved_scan_pages
        )
        app_tuple = tuple(approved)
        entries.append(
            EnrichmentDocInput(
                doc_id=doc_id,
                filename=fname,
                binary_sha256=sha256,
                parsed_ir=ir,
                approved_scan_pages=app_tuple,
            )
        )
        parsed_docs[doc_id] = ir
        approved_by_id[doc_id] = app_tuple
    return entries, parsed_docs, approved_by_id


def build_stateless_enrichment_packets(
    profile_bundle: ProfileBundle,
    response: GroundingResponse,
    *,
    doc_paths: Sequence[str | Path],
    approved_scan_pages: Mapping[str, Collection[int]] | None,
    source: KnowledgeSource,
    extra_query_terms: Sequence[str] = (),
    cross_cutting_out: list[RetrievedDocumentBlock] | None = None,
) -> tuple[list[StructuredEnrichmentPacket], EnrichmentRetrievalMetrics]:
    """Build structured-anchored enrichment packets and retrieval metrics for Mode 1."""
    doc_entries, _, _ = parse_stateless_enrichment_docs(doc_paths, approved_scan_pages)
    overlaps = profile_bundle.pk_containment_overlaps or [
        ov for p in profile_bundle.profiles for ov in p.pk_containment_overlaps
    ]
    clean_terms = [
        cleaned
        for raw in extra_query_terms
        if (cleaned := strip_pii_spans(raw, strip_placeholders=True).strip())
        and not REDACTED_LEAK_RE.search(cleaned)
        and not find_pii_spans(cleaned, include_redacted_leaks=True)
    ]
    pkts, metrics, _ = retrieve_trimmed_enrichment_packets(
        doc_entries,
        source_profiles=profile_bundle.profiles,
        catalog_metadata=profile_bundle.catalog_metadata,
        containment_overlaps=overlaps,
        grounding_response=response,
        existing_ontology=None,
        active_glossary_labels=(
            frozenset(source.vocabulary_terms())
            if isinstance(source, GlossaryKnowledgeSource)
            else frozenset()
        ),
        cross_cutting_out=cross_cutting_out,
        domain_expansions=(FINANCIAL_ACRONYMS if isinstance(source, FiboKnowledgeSource) else None),
        extra_query_terms=clean_terms,
        extra_expand_fn=source.expand_query_terms,
    )
    return pkts, metrics


def apply_stateless_enrichment_deltas(
    updated_ont: GraphAOntology,
    profile_bundle: ProfileBundle,
    *,
    doc_paths: Sequence[str | Path],
    approved_scan_pages: Mapping[str, Collection[int]] | None,
    enrichment_deltas: EnrichmentDeltaBatch,
    steward_control: StewardControlLevel,
    evolution_locks: Sequence[EvolutionLockSpec],
    matcher: ConceptMatcher | FiboPackQueryAdapter,
    ontology_waivers: Sequence[OntologyWaiverSpec] = (),
) -> tuple[GraphAOntology, EnrichmentProjectionResult]:
    """Verify enrichment deltas via Gate V4/Gate 3 and apply eligible ops onto GraphAOntology."""
    _, parsed_docs, app_by_id = parse_stateless_enrichment_docs(doc_paths, approved_scan_pages)
    table_profiles = [t for p in profile_bundle.profiles for t in p.tables]
    overlaps = profile_bundle.pk_containment_overlaps or [
        ov for p in profile_bundle.profiles for ov in p.pk_containment_overlaps
    ]
    enr_proj = verify_and_classify_enrichment_deltas(
        enrichment_deltas,
        existing_ontology=updated_ont,
        parsed_docs=parsed_docs,
        approved_scan_pages=app_by_id,
        evolution_locks=evolution_locks,
        steward_control=steward_control,
        actor="agent",
        table_profiles=table_profiles,
        ontology_waivers=ontology_waivers,
        profiles=profile_bundle.profiles,
        containment_overlaps=overlaps,
    )
    to_apply = list(enr_proj.auto_staged_deltas)
    if steward_control == "off":
        to_apply.extend(enr_proj.steward_review_deltas)
    if to_apply:
        updated_ont = compile_and_apply_deltas(
            updated_ont,
            to_apply,
            actor="agent",
            locks=evolution_locks,
            matcher=matcher,
            profiles=profile_bundle.profiles,
        )
    return updated_ont, enr_proj


async def ground_ontology_stateless(
    req: OntologyGroundReq,
    *,
    fibo_pack_bytes: bytes | None = None,
    glossary_bytes: bytes | None = None,
    default_loader: FiboReferenceOntologyLoader | None = None,
    workspace_root: Path | str | None = None,
    state_dir: Path | str | None = None,
    injected_harness: AgentHarnessPort | None = None,
    readiness_service: HarnessReadinessService | None = None,
    settings_store: SettingsStore | None = None,
    secret_store: KeyringSecretStore | None = None,
) -> GroundingResponse:
    """Execute standalone column/document grounding statelessly without ProjectStateManager."""
    if req.request is None and not req.doc_paths:
        raise OpenDVError(
            "Stateless ontology grounding requires a request payload or doc_paths.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )

    doc_inputs: list[DocumentGroundingInput] = []
    doc_notes: list[str] = []
    if req.doc_paths:
        ws_path = Path(workspace_root) if workspace_root is not None else None
        for idx, raw_doc in enumerate(req.doc_paths):
            doc_id, doc_name, _, ir, approved, note = _resolve_and_parse_doc(
                idx,
                raw_doc,
                req.approved_scan_pages,
                workspace_root=ws_path,
                summarize_dmap=(req.request is not None and len(doc_notes) < 5),
            )
            doc_inputs.append(
                DocumentGroundingInput(
                    doc_id=doc_id,
                    filename=doc_name,
                    parsed_ir=ir,
                    approved_scan_pages=approved,
                )
            )
            if note is not None:
                doc_notes.append(note)

    ground_req = req.request
    if ground_req is not None and doc_notes:
        remaining = max(0, 20 - len(ground_req.global_steward_notes))
        if remaining > 0:
            ground_req = ground_req.model_copy(
                update={
                    "global_steward_notes": [
                        *ground_req.global_steward_notes,
                        *doc_notes[:remaining],
                    ]
                }
            )

    source = build_grounding_knowledge_source(
        req,
        fibo_pack_bytes=fibo_pack_bytes,
        glossary_bytes=glossary_bytes,
        default_loader=default_loader,
    )
    eff_policy = req.policy or (
        ground_req.policy if ground_req is not None else GroundingPolicy()
    )
    doc_results = (
        UnstructuredGroundingEngine(source).ground(
            doc_inputs,
            max_choices=eff_policy.max_choices,
        )
        if doc_inputs
        else []
    )

    if ground_req is None or not ground_req.tables:
        return build_doc_only_grounding_response(source, eff_policy, doc_results)

    harness: AgentHarnessPort | None = None
    if ground_req.policy.mode != "deterministic_only":
        eff_state_dir = resolve_user_state_dir(state_dir)
        eff_settings_store = (
            settings_store
            if settings_store is not None
            else SettingsStore(user_state_dir=eff_state_dir)
        )
        ws_settings = eff_settings_store.load_settings()
        eff_secret_store = (
            secret_store
            if secret_store is not None
            else KeyringSecretStore(
                (
                    Path(workspace_root).resolve()
                    if workspace_root is not None
                    else Path.cwd().resolve()
                ),
                state_dir=eff_state_dir,
                settings_store=eff_settings_store,
            )
        )
        harness = resolve_harness(
            ws_settings,
            eff_secret_store,
            injected_harness=injected_harness,
            readiness_service=readiness_service,
        )

    tbl_resp = await ground_columns_orchestrated(
        ground_req, source=source, harness=harness, budget=STEP4_DEFAULT_BUDGET
    )
    return tbl_resp.model_copy(update={"documents": doc_results})


__all__ = [
    "ResponseBackedMatcher",
    "apply_stateless_enrichment_deltas",
    "build_doc_only_grounding_response",
    "build_grounding_knowledge_source",
    "build_stateless_enrichment_packets",
    "ground_ontology_stateless",
    "parse_stateless_enrichment_docs",
    "project_stateless_ontology",
    "resolve_stateless_matcher",
]

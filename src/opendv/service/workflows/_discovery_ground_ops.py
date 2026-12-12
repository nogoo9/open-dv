"""DiscoveryService glossary bootstrap and ground_ontology input-resolution helpers."""

from __future__ import annotations

from pathlib import Path

from pydantic import ValidationError

from opendv.agents import AgentHarnessPort
from opendv.grounding.kernel.overlay import OverlayKnowledgeSource
from opendv.grounding.providers.fibo.knowledge_source import FiboKnowledgeSource
from opendv.grounding.providers.fibo.loader import FiboPackQueryAdapter
from opendv.grounding.providers.glossary.knowledge_source import GlossaryKnowledgeSource
from opendv.grounding.providers.glossary.loader import load_glossary
from opendv.grounding.providers.pack import (
    BUNDLED_REFERENCE_PACK_IDS,
    ReferencePackKnowledgeSource,
)
from opendv.grounding.spi import KnowledgeSource
from opendv.grounding.unstructured import UnstructuredGroundingEngine
from opendv.models._project_staging import REFERENCE_PACK_ID_RE
from opendv.models.document_ir import DOC_SOURCE_KINDS, SourceBlob
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding import (
    DocumentGroundingResult,
    GroundingPolicy,
    GroundingRequest,
    OntologyGroundReq,
)
from opendv.models.grounding_ext import (
    GlossaryDraftBundle,
    GlossaryPatchProposal,
    PinnedGlossaryRevision,
)
from opendv.models.grounding_spi import DocumentGroundingInput
from opendv.models.ontology import GraphAOntology
from opendv.models.policy import STEP4_DEFAULT_BUDGET
from opendv.models.sources import DocumentMap
from opendv.models.wire_dtos_discovery import GlossaryBootstrapReq
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._glossary_store import get_active_glossary
from opendv.service._mcp_grounding_helpers import (
    load_active_concept_memories,
    load_project_grounding_inputs,
)
from opendv.service._mcp_ports import load_source_profiles_for_wave
from opendv.service.parsing_svc import ParsingService, _summarize_document_map
from opendv.service.readiness import HarnessReadinessService
from opendv.service.reference_pack_ops import resolve_reference_pack_loader
from opendv.service.secrets import KeyringSecretStore
from opendv.service.settings_store import SettingsStore
from opendv.service.workflows._discovery_wave_ops import (
    expected_attachment_sha256,
    load_doc_map_for_source,
    load_matched_ocr_receipts,
)
from opendv.service.workflows._glossary_bootstrap import bootstrap_glossary_phase_a
from opendv.service.workflows._glossary_packets import build_bootstrap_packets
from opendv.service.workflows._ocr_hydration import (
    hydrate_parsed_ir_with_ocr,
    select_latest_ocr_receipts,
)
from opendv.service.workflows._ontology_knowledge_ctx import build_reference_knowledge_source
from opendv.service.workflows._run_adapters import coalesce_snapshot_budget, resolve_harness
from opendv.service.workflows._source_docs import resolve_doc_source_with_digest
from opendv.sources.grounding_adapter import source_profiles_to_grounding_request


def _glossary_source_from_pinned(pin: PinnedGlossaryRevision) -> GlossaryKnowledgeSource:
    return GlossaryKnowledgeSource(
        glossary_text=pin.yaml_text,
        source_id="glossary",
        version=pin.rev_key,
        approval_state=(
            "draft_glossary" if pin.provenance == "imported_unverified" else "approved"
        ),
    )


async def bootstrap_project_glossary(
    *,
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    secrets: KeyringSecretStore,
    readiness_service: HarnessReadinessService | None,
    injected_harness: AgentHarnessPort | None,
    project_id: str,
    req: GlossaryBootstrapReq | None = None,
) -> GlossaryDraftBundle | GlossaryPatchProposal:
    """Run Phase-A cluster-sharded glossary bootstrap or Wave-2 additive patch drafting."""
    mode = req.mode if req is not None else "cold_start"
    (
        view,
        profiles,
        table_profiles,
        _fp_map,
        _id_map,
        catalog_metadata,
        overlaps,
        _diag,
        _shards,
    ) = load_project_grounding_inputs(
        project_service, project_id, runtime_store=runtime_store, secret_store=secrets
    )
    pinned = (
        get_active_glossary(project_service, project_id)
        if mode == "additive_patch"
        else None
    )
    if mode == "additive_patch" and pinned is None:
        raise OpenDVError(
            f"Cannot bootstrap additive_patch without a pinned glossary in '{project_id}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    labels: frozenset[str] = frozenset()
    term_ids: list[str] = []
    if pinned is not None:
        loaded = load_glossary(glossary_text=pinned.yaml_text)
        labels = frozenset(s.label for s in loaded.document.terms.values() if s.label)
        term_ids = sorted(loaded.document.terms)
    packets = build_bootstrap_packets(
        table_profiles,
        catalog_metadata=catalog_metadata,
        containment_overlaps=overlaps,
        existing_glossary_labels=labels,
        existing_glossary_term_ids=term_ids,
        mode=mode,
    )
    harness = resolve_harness(
        view.settings_snapshot,
        secrets,
        injected_harness=injected_harness,
        readiness_service=readiness_service,
    )
    return await bootstrap_glossary_phase_a(
        project_service,
        project_id,
        harness=harness,
        packets=packets,
        table_profiles=table_profiles,
        source_profiles=profiles,
        catalog_metadata=catalog_metadata,
        containment_overlaps=overlaps,
        pinned_glossary=pinned,
        mode=mode,
        budget=coalesce_snapshot_budget(STEP4_DEFAULT_BUDGET, view.settings_snapshot),
        phase_a_budget_fraction=1.0,
        model_overrides=view.settings_snapshot.model_overrides,
    )


def _resolve_req_reference_pack_source(
    ref_pack: str,
    *,
    state_dir: Path,
    matcher: FiboPackQueryAdapter,
) -> KnowledgeSource:
    clean_ref = ref_pack.strip()
    if not clean_ref:
        raise OpenDVError(
            "reference_pack must be non-blank.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    is_pack_id = clean_ref in BUNDLED_REFERENCE_PACK_IDS or (
        bool(REFERENCE_PACK_ID_RE.fullmatch(clean_ref))
        and ".." not in clean_ref
        and not clean_ref.lower().endswith(".json")
        and not Path(clean_ref).is_file()
    )
    if is_pack_id:
        if clean_ref == "fibo-core":
            packs_idx = state_dir / "packs" / "fibo-core" / "packs_index.json"
            if not packs_idx.is_file():
                return FiboKnowledgeSource(loader=matcher.loader)
        loader = resolve_reference_pack_loader(clean_ref, state_dir=state_dir)
        return ReferencePackKnowledgeSource(loader=loader)
    loader = resolve_reference_pack_loader("custom", pack_path=clean_ref, state_dir=state_dir)
    return ReferencePackKnowledgeSource(loader=loader)


def resolve_ground_ontology_inputs(
    *,
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    settings: SettingsStore,
    matcher: FiboPackQueryAdapter,
    secrets: KeyringSecretStore,
    readiness_service: HarnessReadinessService | None,
    injected_harness: AgentHarnessPort | None,
    req: OntologyGroundReq,
    fibo_pack_bytes: bytes | None = None,
    glossary_bytes: bytes | None = None,
) -> tuple[GroundingRequest, KnowledgeSource, AgentHarnessPort | None]:
    """Resolve GroundingRequest, active KnowledgeSource (+overlay), and optional harness."""
    view = None
    if req.request is not None:
        ground_req = req.request
    else:
        assert req.project_id is not None
        _pre_view, _pre_profiles = load_source_profiles_for_wave(project_service, req.project_id)
        try:
            source_profiles_to_grounding_request(
                _pre_profiles,
                project_state=None,
                policy=req.policy,
                max_tables=1000,
                max_columns=20000,
            )
        except ValidationError as exc:
            raise OpenDVError(
                str(exc),
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            ) from exc
        (
            view,
            profiles,
            _table_profiles,
            _fp_map,
            _id_map,
            catalog_metadata,
            overlaps,
            _diag,
            _shards,
        ) = load_project_grounding_inputs(
            project_service, req.project_id, runtime_store=runtime_store, secret_store=secrets
        )
        try:
            ground_req = source_profiles_to_grounding_request(
                profiles,
                project_state=None,
                policy=req.policy,
                catalog_metadata=catalog_metadata,
                containment_overlaps=overlaps,
                max_tables=1000,
                max_columns=20000,
            )
        except ValidationError as exc:
            raise OpenDVError(
                str(exc),
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            ) from exc

    pinned_row = (
        get_active_glossary(project_service, req.project_id)
        if req.project_id is not None
        else None
    )
    base_source: KnowledgeSource
    if req.knowledge_source == "glossary":
        if glossary_bytes is None and req.glossary_path == "<preloaded>":
            raise OpenDVError(
                "Missing preloaded glossary bytes.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        if glossary_bytes is not None:
            base_source = GlossaryKnowledgeSource(glossary_bytes=glossary_bytes)
        elif req.glossary_path is not None:
            base_source = GlossaryKnowledgeSource(glossary_path=req.glossary_path)
        elif pinned_row is not None:
            base_source = _glossary_source_from_pinned(pinned_row)
        else:
            raise OpenDVError(
                "No glossary provided or pinned for project.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )
    elif fibo_pack_bytes is not None:
        base_source = FiboKnowledgeSource(pack_bytes=fibo_pack_bytes)
    elif req.fibo_pack is not None:
        base_source = FiboKnowledgeSource(pack_path=req.fibo_pack)
    elif req.reference_pack is not None:
        base_source = _resolve_req_reference_pack_source(
            req.reference_pack,
            state_dir=settings.state_dir,
            matcher=matcher,
        )
    elif req.knowledge_source == "auto" and glossary_bytes is not None:
        base_source = GlossaryKnowledgeSource(glossary_bytes=glossary_bytes)
    elif req.knowledge_source == "auto" and req.glossary_path is not None:
        base_source = GlossaryKnowledgeSource(glossary_path=req.glossary_path)
    elif (
        req.knowledge_source == "auto"
        and view is not None
        and req.project_id is not None
        and view.settings_snapshot.domain_mode == "glossary"
        and pinned_row is None
    ):
        raise OpenDVError(
            f"Project '{req.project_id}' requires a pinned glossary.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    elif req.project_id is not None:
        base_source = build_reference_knowledge_source(
            project_service,
            req.project_id,
            knowledge_source=req.knowledge_source,
            fibo_loader=matcher.loader,
            state_dir=settings.state_dir,
        )
    else:
        base_source = FiboKnowledgeSource(loader=matcher.loader)

    source: KnowledgeSource = base_source
    if view is not None and req.project_id is not None:
        existing_ont = (
            GraphAOntology.model_validate(
                project_service.get_artifact(
                    req.project_id, revision_id=view.active_ontology_rev_id
                ).payload
            )
            if view.active_ontology_rev_id is not None
            else None
        )
        concept_memory = load_active_concept_memories(project_service, req.project_id)
        source = OverlayKnowledgeSource(
            base_source,
            ontology=existing_ont,
            concept_memory=concept_memory,
            discovery_mode=view.settings_snapshot.discovery_mode,
        )

    harness = (
        None
        if ground_req.policy.mode == "deterministic_only"
        else resolve_harness(
            view.settings_snapshot if view is not None else settings.load_settings(),
            secrets,
            injected_harness=injected_harness,
            readiness_service=readiness_service,
        )
    )
    return ground_req, source, harness


def prepare_project_grounding(
    *,
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    settings: SettingsStore,
    matcher: FiboPackQueryAdapter,
    secrets: KeyringSecretStore,
    readiness_service: HarnessReadinessService | None,
    injected_harness: AgentHarnessPort | None,
    workspace_root: Path,
    parsing: ParsingService,
    req: OntologyGroundReq,
    fibo_pack_bytes: bytes | None,
    glossary_bytes: bytes | None,
) -> tuple[
    GroundingRequest | None,
    KnowledgeSource,
    AgentHarnessPort | None,
    list[DocumentGroundingResult],
    GroundingPolicy,
]:
    """Resolve structured + unstructured inputs and ground documents for a project."""
    assert req.project_id is not None
    view, profiles = load_source_profiles_for_wave(project_service, req.project_id)
    ground_req, source, harness = resolve_ground_ontology_inputs(
        project_service=project_service,
        runtime_store=runtime_store,
        settings=settings,
        matcher=matcher,
        secrets=secrets,
        readiness_service=readiness_service,
        injected_harness=injected_harness,
        req=req,
        fibo_pack_bytes=fibo_pack_bytes,
        glossary_bytes=glossary_bytes,
    )

    doc_inputs: list[DocumentGroundingInput] = []
    doc_notes: list[str] = []
    for src in view.sources:
        if src.kind not in DOC_SOURCE_KINDS:
            continue
        dmap: DocumentMap | None = None
        dmap_rev_id: str | None = None
        try:
            dmap, dmap_rev_id = load_doc_map_for_source(project_service, view, src)
        except OpenDVError as exc:
            if exc.error_code != ErrorCode.RESOURCE_NOT_FOUND:
                raise
        approved = [
            int(p)
            for p in (src.approved_scan_pages or (dmap.approved_scan_pages if dmap else []))
        ]
        did = dmap.doc_id if dmap is not None else src.source_id
        fname = dmap.filename if dmap is not None else Path(src.uri_or_filename).name
        disk_path: Path | None = None
        raw_bytes: bytes | None = None
        binary_sha: str | None = None
        if src.status != "METADATA_ONLY_BINARY_ABSENT":
            disk_path, raw_bytes, binary_sha = resolve_doc_source_with_digest(
                project_service, workspace_root, req.project_id, src
            )
        if disk_path is None and raw_bytes is None:
            doc_inputs.append(
                DocumentGroundingInput(
                    doc_id=did,
                    filename=fname,
                    parsed_ir=None,
                    approved_scan_pages=approved,
                    metadata_only_binary_absent=True,
                )
            )
        else:
            blob_ctx = (
                SourceBlob.from_path(disk_path)
                if disk_path is not None
                else SourceBlob.from_bytes(raw_bytes or b"", filename_hint=fname)
            )
            with blob_ctx as blob:
                ir = parsing.parse_document(
                    blob, sink_class="LOCAL_HUMAN_IO", redaction="off"
                )
            att_sha = binary_sha or expected_attachment_sha256(
                project_service, view, src.source_id
            )
            matched = load_matched_ocr_receipts(
                project_service,
                req.project_id,
                source_id=src.source_id,
                dmap=dmap,
                dmap_rev_id=dmap_rev_id,
                expected_binary_sha256=att_sha,
            )
            rcpts_by_page = select_latest_ocr_receipts(matched)
            if rcpts_by_page:
                ir = hydrate_parsed_ir_with_ocr(ir, rcpts_by_page)
            doc_inputs.append(
                DocumentGroundingInput(
                    doc_id=did,
                    filename=fname,
                    parsed_ir=ir,
                    approved_scan_pages=approved,
                    metadata_only_binary_absent=False,
                )
            )
        if dmap is not None and len(doc_notes) < 5:
            doc_notes.append(_summarize_document_map(dmap, max_chars=1500))

    eff_policy = req.policy or GroundingPolicy()
    doc_results = (
        UnstructuredGroundingEngine(source).ground(
            doc_inputs, max_choices=eff_policy.max_choices
        )
        if doc_inputs
        else []
    )
    if not any(p.tables for p in profiles):
        return None, source, None, doc_results, eff_policy

    if doc_notes:
        merged_notes = list(dict.fromkeys([*ground_req.global_steward_notes, *doc_notes[:20]]))
        ground_req = ground_req.model_copy(update={"global_steward_notes": merged_notes})
    return ground_req, source, harness, doc_results, eff_policy


__all__ = [
    "bootstrap_project_glossary",
    "prepare_project_grounding",
    "resolve_ground_ontology_inputs",
]

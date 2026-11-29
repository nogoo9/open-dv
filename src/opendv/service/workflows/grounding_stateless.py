"""Stateless column and document grounding helpers (zero `.opendv/` directory creation)."""

from __future__ import annotations

import hashlib
from pathlib import Path

from opendv.agents import AgentHarnessPort
from opendv.grounding.providers.fibo.knowledge_source import FiboKnowledgeSource
from opendv.grounding.providers.fibo.loader import FiboReferenceOntologyLoader
from opendv.grounding.providers.glossary.knowledge_source import GlossaryKnowledgeSource
from opendv.grounding.spi import KnowledgeSource
from opendv.grounding.unstructured import UnstructuredGroundingEngine
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding import (
    DocumentGroundingResult,
    GroundingExecutionMode,
    GroundingPolicy,
    GroundingResponse,
    OntologyGroundReq,
)
from opendv.models.grounding_spi import DocumentGroundingInput
from opendv.models.policy import STEP4_DEFAULT_BUDGET
from opendv.models.sources import DocumentMap
from opendv.service.os_platform import resolve_user_state_dir
from opendv.service.parsing_svc import ParsingService, _summarize_document_map
from opendv.service.readiness import HarnessReadinessService
from opendv.service.secrets import KeyringSecretStore
from opendv.service.settings_store import SettingsStore
from opendv.service.workflows._grounding_orchestrator import ground_columns_orchestrated
from opendv.service.workflows._run_adapters import resolve_harness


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
        psvc = ParsingService(allowed_roots=None)
        for idx, raw_doc in enumerate(req.doc_paths):
            doc_name = Path(raw_doc).name or f"doc-{idx}"
            doc_id = f"doc-{idx}-{hashlib.sha256(raw_doc.encode('utf-8')).hexdigest()[:8]}"
            ir = psvc.parse_document(raw_doc, sink_class="LOCAL_HUMAN_IO", redaction="off")
            doc_inputs.append(
                DocumentGroundingInput(doc_id=doc_id, filename=doc_name, parsed_ir=ir)
            )
            if req.request is not None and len(doc_notes) < 5:
                proj = psvc.export_ir(
                    ir,
                    target="document_map",
                    sink_class="MODEL_EGRESS",
                    redaction="on",
                    doc_id=doc_id,
                    filename=doc_name,
                )
                assert isinstance(proj, dict)
                dmap = DocumentMap.model_validate(proj["document_map"])
                doc_notes.append(_summarize_document_map(dmap, max_chars=1500))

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
    "build_doc_only_grounding_response",
    "build_grounding_knowledge_source",
    "ground_ontology_stateless",
]

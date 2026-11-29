"""Unified Steps 2-5 Discovery & Ontology workflow facade."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

import yaml
from pydantic import ValidationError

from opendv.agents import AgentHarnessPort
from opendv.grounding.providers.fibo.loader import FiboPackQueryAdapter
from opendv.grounding.unstructured import UnstructuredGroundingEngine
from opendv.models.document_ir import DOC_SOURCE_KINDS, SourceBlob
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding import (
    FiboProjectDriftReport,
    FiboSyncReq,
    FiboSyncResp,
    GroundingPolicy,
    GroundingResponse,
    OntologyGroundReq,
)
from opendv.models.grounding_spi import DocumentGroundingInput
from opendv.models.ontology import GraphAOntology
from opendv.models.policy import STEP4_DEFAULT_BUDGET
from opendv.models.sources import (
    ConnectorAdapterSpec,
    DocumentMap,
    PageTextView,
    SourceProfile,
    SourceSummary,
    TableIndexEntry,
    TablePreviewPage,
)
from opendv.models.wire_dtos_discovery import (
    CitationResolveReq,
    CitationSpanResp,
    FiboQueryReq,
    FiboQueryResp,
    HoldAnswersReq,
    OntologyBundleResp,
    OntologyCommitReq,
    OntologyConstructReq,
    OntologyRevisionResp,
    OntologyValidateReq,
    OntologyValidationResp,
    RunControlReq,
    RunStateResp,
    ScanApprovalReq,
    SourceAttachReq,
    SourceInspectReq,
    SourceReattachReq,
)
from opendv.service.citations import resolve_citation
from opendv.service.fibo_pack_ops import check_project_drift, install_fibo_pack
from opendv.service.parsing_svc import ParsingService, _summarize_document_map
from opendv.service.readiness import HarnessReadinessService
from opendv.service.secrets import KeyringSecretStore
from opendv.service.settings_store import SettingsStore
from opendv.service.state_store import ProjectStateManager
from opendv.service.turtle_writer import export_ontology_turtle
from opendv.service.workflows._discovery_ontology import DiscoveryOntologyHelper
from opendv.service.workflows._discovery_run import DiscoveryRunHelper
from opendv.service.workflows._discovery_sources import (
    DiscoverySourcesHelper,
    list_adapters,
)
from opendv.service.workflows._grounding_orchestrator import ground_columns_orchestrated
from opendv.service.workflows._ontology_knowledge_ctx import (
    KnowledgeSourceQueryAdapter,
    _merge_staged_candidates,
    build_project_knowledge_source,
    build_reference_knowledge_source,
)
from opendv.service.workflows._receipt_verification import resolve_document_map
from opendv.service.workflows._run_adapters import load_latest_run_state, resolve_harness
from opendv.service.workflows._source_docs import (
    load_doc_pages_for_record,
    resolve_readable_source_path,
)
from opendv.service.workflows.grounding_stateless import (
    build_doc_only_grounding_response,
    ground_ontology_stateless,
)
from opendv.sources.grounding_adapter import source_profiles_to_grounding_request


class DiscoveryService:
    """Facade combining Steps 2-3 Sources/Docs and Steps 4-5 Ontology Discovery/Commit."""

    def __init__(
        self,
        *,
        state_manager: ProjectStateManager,
        settings_store: SettingsStore,
        secret_store: KeyringSecretStore,
        workspace_root: Path,
        matcher: FiboPackQueryAdapter | None = None,
        injected_harness: AgentHarnessPort | None = None,
        readiness_service: HarnessReadinessService | None = None,
        state_dir: Path | None = None,
        parsing_service: ParsingService | None = None,
    ) -> None:
        self._state = state_manager
        self._settings = settings_store
        self._secrets = secret_store
        self._injected_harness = injected_harness
        self._readiness_service = readiness_service
        self._state_dir = state_dir
        self._matcher = matcher or FiboPackQueryAdapter()
        self._workspace_root = workspace_root
        self._parsing = parsing_service or ParsingService(workspace_root=workspace_root)
        self._sources = DiscoverySourcesHelper(
            state_manager, secret_store, workspace_root, parsing_service=self._parsing
        )
        self._ontology = DiscoveryOntologyHelper(
            state_manager, self._matcher, workspace_root, parsing_service=self._parsing
        )
        self._runs = DiscoveryRunHelper(
            state_manager=state_manager,
            settings_store=settings_store,
            secret_store=secret_store,
            matcher=self._matcher,
            workspace_root=workspace_root,
            injected_harness=injected_harness,
            readiness_service=readiness_service,
            parsing_service=self._parsing,
        )

    def list_adapters(self) -> list[ConnectorAdapterSpec]:
        return list_adapters()

    def inspect_source(self, req: SourceInspectReq) -> SourceProfile:
        return self._sources.inspect_source(req)

    def attach_source(self, project_id: str, req: SourceAttachReq) -> SourceSummary:
        return self._sources.attach_source(project_id, req)

    def upload_source(
        self,
        project_id: str,
        *,
        filename: str,
        content: bytes,
        kind: str | None = None,
    ) -> SourceSummary:
        return self._sources.upload_source(
            project_id, filename=filename, content=content, kind=kind
        )

    def list_sources(self, project_id: str) -> list[SourceSummary]:
        return self._sources.list_sources(project_id)

    def reattach_source(
        self, project_id: str, source_id: str, req: SourceReattachReq
    ) -> SourceSummary:
        return self._sources.reattach_source(project_id, source_id, req)

    def detach_source(self, project_id: str, source_id: str) -> None:
        self._sources.detach_source(project_id, source_id)

    def list_tables_index(self, project_id: str) -> list[TableIndexEntry]:
        return self._sources.list_tables_index(project_id)

    def preview_table(
        self,
        project_id: str,
        source_id: str,
        table_id: str,
        *,
        offset: int = 0,
        limit: int = 50,
    ) -> TablePreviewPage:
        return self._sources.preview_table(
            project_id, source_id, table_id, offset=offset, limit=limit
        )

    def preview_table_by_id(
        self,
        project_id: str,
        table_id: str,
        *,
        offset: int = 0,
        limit: int = 50,
        source_id: str | None = None,
    ) -> TablePreviewPage:
        return self._sources.preview_table_by_id(
            project_id, table_id, offset=offset, limit=limit, source_id=source_id
        )

    def list_document_maps(self, project_id: str) -> list[DocumentMap]:
        return self._sources.list_document_maps(project_id)

    def get_document_map(self, project_id: str, source_id: str) -> DocumentMap:
        return self._sources.get_document_map(project_id, source_id)

    def get_document_pages(
        self,
        project_id: str,
        source_id: str,
        *,
        page_start: int = 1,
        page_end: int | None = None,
    ) -> list[PageTextView]:
        return self._sources.get_document_pages(
            project_id, source_id, page_start=page_start, page_end=page_end
        )

    def approve_scan_pages(
        self, project_id: str, source_id: str, req: ScanApprovalReq
    ) -> DocumentMap:
        return self._sources.approve_scan_pages(project_id, source_id, req)

    async def start_ontology_construction(
        self,
        project_id: str,
        req: OntologyConstructReq,
        *,
        run_id: str | None = None,
    ) -> RunStateResp:
        return await self._runs.start_construction(project_id, req, run_id=run_id)

    def get_ontology_run(self, project_id: str, run_id: str) -> RunStateResp:
        """Return latest RunStateResp for a Step 4 ontology discovery run."""
        state = load_latest_run_state(self._state, project_id, run_id)
        if state.step != "step4":
            raise OpenDVError(
                f"Step 4 run '{run_id}' not found in project '{project_id}'.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        return state

    async def answer_ontology_hold(
        self, project_id: str, run_id: str, req: HoldAnswersReq
    ) -> RunStateResp:
        return await self._runs.answer_hold(project_id, run_id, req)

    def control_ontology_run(
        self, project_id: str, run_id: str, req: RunControlReq
    ) -> RunStateResp:
        return self._runs.control_run(project_id, run_id, req)

    def get_ontology_bundle(self, project_id: str) -> OntologyBundleResp:
        return self._ontology.get_ontology_bundle(project_id)

    def validate_ontology(
        self, project_id: str, req: OntologyValidateReq
    ) -> OntologyValidationResp:
        return self._ontology.validate_ontology(project_id, req)

    def commit_ontology(
        self, project_id: str, req: OntologyCommitReq
    ) -> OntologyRevisionResp:
        return self._ontology.commit_ontology(project_id, req)

    def fibo_qa(
        self,
        req: FiboQueryReq,
        *,
        project_id: str | None = None,
    ) -> FiboQueryResp:
        """Query bundled offline FIBO (plus active project glossary when scoped)."""
        effective_req = req
        if project_id is not None:
            proj = self._state.get_project(project_id)
            if req.domain_namespace is None:
                effective_req = req.model_copy(
                    update={"domain_namespace": proj.domain_namespace}
                )
            ref_source = build_reference_knowledge_source(
                self._state, project_id, fibo_loader=self._matcher.loader
            )
            return KnowledgeSourceQueryAdapter(ref_source).query(effective_req)
        return self._matcher.query(effective_req)

    def resolve_citation_span(
        self, project_id: str, req: CitationResolveReq
    ) -> CitationSpanResp:
        """Resolve a verbatim citation quote span against an attached project document."""
        for src in self._state.list_sources(project_id):
            rec = self._state.get_source_record(project_id, src.source_id)
            if rec["document_map"] is None:
                continue
            dmap = DocumentMap.model_validate(rec["document_map"])
            if req.doc_id not in (src.source_id, dmap.doc_id):
                continue
            meta_only = str(rec["status"]) == "METADATA_ONLY_BINARY_ABSENT"
            page_map = (
                None
                if meta_only
                else load_doc_pages_for_record(
                    self._state,
                    self._workspace_root,
                    project_id,
                    src.source_id,
                    rec,
                    dmap,
                    parsing_service=self._parsing,
                )
            )
            return resolve_citation(
                req,
                parsed_pages=page_map,
                metadata_only_binary_absent=meta_only,
                document_map=dmap,
            )
        raise OpenDVError(
            f"Document '{req.doc_id}' not found in project '{project_id}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )

    def export_ontology(
        self,
        project_id: str,
        *,
        fmt: Literal["yaml", "json", "ttl"] = "yaml",
        include_staged: bool = False,
    ) -> tuple[str, str]:
        """Serialize the active GraphAOntology as YAML, JSON, or Turtle (RDF)."""
        proj = self._state.get_project(project_id)
        if proj.active_ontology_rev_id is None:
            ont = GraphAOntology(ontology_version="0.0.0", domain_namespace=proj.domain_namespace)
        else:
            rev = self._state.get_revision(project_id, proj.active_ontology_rev_id)
            ont = GraphAOntology.model_validate(rev["payload"])
        if include_staged:
            ont = _merge_staged_candidates(self._state, project_id, ont)
        if fmt == "yaml":
            text = yaml.safe_dump(ont.model_dump(mode="json"), sort_keys=False)
            return text, "application/yaml"
        if fmt == "json":
            return json.dumps(ont.model_dump(mode="json"), indent=2), "application/json"
        if fmt == "ttl":
            return export_ontology_turtle(ont)
        raise OpenDVError(
            f"Unsupported ontology export format '{fmt}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )

    async def ground_ontology(
        self,
        req: OntologyGroundReq,
        *,
        fibo_pack_bytes: bytes | None = None,
        glossary_bytes: bytes | None = None,
    ) -> GroundingResponse:
        """Run standalone or project-backed column/document grounding via Layer-4."""
        if req.project_id is None:
            return await ground_ontology_stateless(
                req,
                fibo_pack_bytes=fibo_pack_bytes,
                glossary_bytes=glossary_bytes,
                default_loader=self._matcher.loader,
                workspace_root=self._workspace_root,
                state_dir=self._state_dir,
                injected_harness=self._injected_harness,
                readiness_service=self._readiness_service,
                settings_store=self._settings,
                secret_store=self._secrets,
            )

        proj = self._state.get_project(req.project_id)
        if req.knowledge_source == "glossary" and glossary_bytes is None and (
            req.glossary_path == "<preloaded>"
        ):
            raise OpenDVError(
                "Missing preloaded glossary bytes.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        gloss_path = None if req.glossary_path == "<preloaded>" else req.glossary_path
        source = build_project_knowledge_source(
            self._state,
            req.project_id,
            knowledge_source=req.knowledge_source,
            fibo_pack_path=req.fibo_pack,
            fibo_pack_bytes=fibo_pack_bytes,
            fibo_loader=self._matcher.loader,
            glossary_path=gloss_path,
            glossary_bytes=glossary_bytes,
            discovery_mode=proj.settings_snapshot.discovery_mode,
        )

        profiles: list[SourceProfile] = []
        doc_inputs: list[DocumentGroundingInput] = []
        doc_notes: list[str] = []
        for s in self._state.list_sources(req.project_id):
            rec = self._state.get_source_record(req.project_id, s.source_id)
            if (prof_raw := rec.get("profile")) is not None:
                profiles.append(SourceProfile.model_validate(prof_raw))
            if str(rec.get("kind")) in DOC_SOURCE_KINDS or rec.get("document_map") is not None:
                dmap = resolve_document_map(rec)
                disk_path = (
                    None
                    if str(rec.get("status")) == "METADATA_ONLY_BINARY_ABSENT"
                    else resolve_readable_source_path(
                        self._state, self._workspace_root, req.project_id, rec
                    )
                )
                approved = [
                    int(p)
                    for p in (
                        rec.get("approved_scan_pages")
                        or (dmap.approved_scan_pages if dmap is not None else [])
                    )
                ]
                did = dmap.doc_id if dmap is not None else s.source_id
                fname = (
                    dmap.filename
                    if dmap is not None
                    else Path(str(rec.get("uri_or_filename") or s.source_id)).name
                )
                if disk_path is None:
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
                    ir = self._parsing.parse_document(
                        SourceBlob.from_path(disk_path),
                        sink_class="LOCAL_HUMAN_IO",
                        redaction="off",
                    )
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
                doc_inputs,
                max_choices=eff_policy.max_choices,
            )
            if doc_inputs
            else []
        )
        if not any(p.tables for p in profiles):
            return build_doc_only_grounding_response(source, eff_policy, doc_results)

        try:
            ground_req = source_profiles_to_grounding_request(
                profiles,
                project_state=proj,
                global_steward_notes=doc_notes[:20],
                policy=req.policy,
                max_tables=50,
                max_columns=500,
            )
        except ValidationError as exc:
            raise OpenDVError(
                str(exc),
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            ) from exc

        harness = (
            None
            if ground_req.policy.mode == "deterministic_only"
            else resolve_harness(
                proj.settings_snapshot,
                self._secrets,
                injected_harness=self._injected_harness,
                readiness_service=self._readiness_service,
            )
        )
        tbl_resp = await ground_columns_orchestrated(
            ground_req, source=source, harness=harness, budget=STEP4_DEFAULT_BUDGET
        )
        return tbl_resp.model_copy(update={"documents": doc_results})

    def run_fibo_sync(self, req: FiboSyncReq) -> FiboSyncResp:
        """Install/verify FIBO Pack v2 locally and optionally check/repin a project."""
        pack_file = req.pack_file.strip() if req.pack_file is not None else None
        if req.pack_file is not None and not pack_file:
            raise OpenDVError(
                "pack_file cannot be blank.", error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT
            )
        check_pid = req.check_project_id.strip() if req.check_project_id is not None else None
        if req.check_project_id is not None and not check_pid:
            raise OpenDVError(
                "check_project_id cannot be blank.", error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT
            )
        if not pack_file and not check_pid:
            raise OpenDVError(
                "Specify at least one of pack_file or check_project_id.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        if req.apply_repin and not check_pid:
            raise OpenDVError(
                "apply_repin requires check_project_id.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )

        installed: FiboSyncResp | None = None
        if pack_file is not None:
            installed = install_fibo_pack(pack_file, tag=req.tag, state_dir=self._state_dir)

        drift: FiboProjectDriftReport | None = None
        if check_pid is not None:
            drift = check_project_drift(
                self._state,
                check_pid,
                pack_file=pack_file,
                tag=req.tag,
                state_dir=self._state_dir,
                apply_repin=req.apply_repin,
            )

        return FiboSyncResp(
            installed_pack_path=installed.installed_pack_path if installed else None,
            pack_sha256=(
                installed.pack_sha256
                if installed
                else (drift.pack_sha256_new if drift else None)
            ),
            upstream_tag=installed.upstream_tag if installed else req.tag,
            drift_report=drift,
        )

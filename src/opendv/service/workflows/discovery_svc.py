"""Unified Steps 2-5 Discovery & Ontology workflow facade."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import TYPE_CHECKING, Literal, overload

import yaml

from opendv.agents import AgentHarnessPort
from opendv.grounding.providers.fibo.loader import FiboPackQueryAdapter
from opendv.grounding.spi import KnowledgeSource
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding import (
    DocumentGroundingResult,
    FiboProjectDriftReport,
    FiboSyncReq,
    FiboSyncResp,
    GroundingPolicy,
    GroundingRequest,
    GroundingResponse,
    OntologyGroundReq,
)
from opendv.models.grounding_ext import (
    GlossaryDraftBundle,
    GlossaryPatchProposal,
    PinnedGlossaryRevision,
)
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
    GlossaryApproveReq,
    GlossaryBootstrapReq,
    GlossaryConfirmReq,
    GlossaryRejectReq,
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
from opendv.models.wire_dtos_visibility import TableIndexPageResp
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service.citations import resolve_citation
from opendv.service.fibo_pack_ops import check_project_drift, install_fibo_pack
from opendv.service.parsing_svc import ParsingService
from opendv.service.readiness import HarnessReadinessService
from opendv.service.secrets import KeyringSecretStore
from opendv.service.settings_store import SettingsStore
from opendv.service.turtle_writer import export_ontology_turtle
from opendv.service.workflows._discovery_ground_ops import (
    bootstrap_project_glossary,
    prepare_project_grounding,
)
from opendv.service.workflows._discovery_ontology import DiscoveryOntologyHelper
from opendv.service.workflows._discovery_run import DiscoveryRunHelper
from opendv.service.workflows._discovery_sources import (
    DiscoverySourcesHelper,
    list_adapters,
)
from opendv.service.workflows._discovery_wave_ops import (
    load_active_ontology_from_service,
    load_doc_map_for_source,
)
from opendv.service.workflows._glossary_approval import (
    approve_glossary as _approve_glossary_impl,
)
from opendv.service.workflows._glossary_approval import (
    confirm_imported_glossary as _confirm_glossary_impl,
)
from opendv.service.workflows._glossary_approval import (
    reject_glossary as _reject_glossary_impl,
)
from opendv.service.workflows._grounding_orchestrator import ground_columns_orchestrated
from opendv.service.workflows._ontology_knowledge_ctx import (
    KnowledgeSourceQueryAdapter,
    build_reference_knowledge_source,
)
from opendv.service.workflows._run_adapters import load_latest_run_state
from opendv.service.workflows._source_doc_pages import load_doc_ir_and_ocr_receipts
from opendv.service.workflows._staged_merge import merge_staged_candidates
from opendv.service.workflows._vault_conformance import load_project_conformance_for_grounding
from opendv.service.workflows.grounding_stateless import (
    build_doc_only_grounding_response,
    ground_ontology_stateless,
)

if TYPE_CHECKING:
    from opendv.service.workflows._stage1_queue import Stage1JobManager


class DiscoveryService:
    """Facade combining Steps 2-3 Sources/Docs and Steps 4-5 Ontology Discovery/Commit."""

    def __init__(
        self,
        *,
        project_service: ProjectService,
        runtime_store: RuntimeCoordinationStore,
        settings_store: SettingsStore,
        secret_store: KeyringSecretStore,
        workspace_root: Path,
        matcher: FiboPackQueryAdapter | None = None,
        injected_harness: AgentHarnessPort | None = None,
        readiness_service: HarnessReadinessService | None = None,
        state_dir: Path | None = None,
        parsing_service: ParsingService | None = None,
        stage1_queue: Stage1JobManager | None = None,
    ) -> None:
        self._project = project_service
        self._runtime = runtime_store
        self._settings = settings_store
        self._secrets = secret_store
        self._injected_harness = injected_harness
        self._readiness_service = readiness_service
        self._state_dir = state_dir
        self._matcher = matcher or FiboPackQueryAdapter()
        self._workspace_root = workspace_root
        self._parsing = parsing_service or ParsingService(workspace_root=workspace_root)
        self._sources = DiscoverySourcesHelper(
            project_service,
            runtime_store,
            secret_store,
            workspace_root,
            parsing_service=self._parsing,
            stage1_queue=stage1_queue,
        )
        self._ontology = DiscoveryOntologyHelper(
            project_service,
            self._matcher,
            workspace_root,
            runtime_store=runtime_store,
            parsing_service=self._parsing,
        )
        self._runs = DiscoveryRunHelper(
            project_service=project_service,
            runtime_store=runtime_store,
            settings_store=settings_store,
            secret_store=secret_store,
            matcher=self._matcher,
            workspace_root=workspace_root,
            injected_harness=injected_harness,
            readiness_service=readiness_service,
            parsing_service=self._parsing,
            stage1_queue=stage1_queue,
        )

    def list_adapters(self) -> list[ConnectorAdapterSpec]:
        return list_adapters()

    def inspect_source(self, req: SourceInspectReq) -> SourceProfile:
        return self._sources.inspect_source(req)

    def attach_source(
        self, project_id: str, req: SourceAttachReq, *, wave_id: str | None = None
    ) -> SourceSummary:
        return self._sources.attach_source(project_id, req, wave_id=wave_id)

    def upload_source(
        self,
        project_id: str,
        *,
        filename: str,
        content: bytes,
        kind: str | None = None,
        wave_id: str | None = None,
        include_catalog_comments: bool = True,
    ) -> SourceSummary:
        return self._sources.upload_source(
            project_id,
            filename=filename,
            content=content,
            kind=kind,
            wave_id=wave_id,
            include_catalog_comments=include_catalog_comments,
        )

    def list_sources(self, project_id: str) -> list[SourceSummary]:
        return self._sources.list_sources(project_id)

    def reattach_source(
        self,
        project_id: str,
        source_id: str,
        req: SourceReattachReq,
        *,
        wave_id: str | None = None,
    ) -> SourceSummary:
        return self._sources.reattach_source(project_id, source_id, req, wave_id=wave_id)

    def detach_source(self, project_id: str, source_id: str) -> None:
        self._sources.detach_source(project_id, source_id)

    @overload
    def list_tables_index(
        self, project_id: str, *, wave_id: str | None = None
    ) -> list[TableIndexEntry]: ...

    @overload
    def list_tables_index(
        self,
        project_id: str,
        *,
        wave_id: str | None = None,
        q: str | None = None,
        source_id: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[TableIndexEntry] | TableIndexPageResp: ...

    def list_tables_index(
        self,
        project_id: str,
        *,
        wave_id: str | None = None,
        q: str | None = None,
        source_id: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[TableIndexEntry] | TableIndexPageResp:
        return self._sources.list_tables_index(
            project_id,
            wave_id=wave_id,
            q=q,
            source_id=source_id,
            limit=limit,
            offset=offset,
        )

    def preview_table(
        self,
        project_id: str,
        source_id: str,
        table_id: str,
        *,
        offset: int = 0,
        limit: int = 50,
        wave_id: str | None = None,
    ) -> TablePreviewPage:
        return self._sources.preview_table(
            project_id, source_id, table_id, offset=offset, limit=limit, wave_id=wave_id
        )

    def preview_table_by_id(
        self,
        project_id: str,
        table_id: str,
        *,
        offset: int = 0,
        limit: int = 50,
        source_id: str | None = None,
        wave_id: str | None = None,
    ) -> TablePreviewPage:
        return self._sources.preview_table_by_id(
            project_id,
            table_id,
            offset=offset,
            limit=limit,
            source_id=source_id,
            wave_id=wave_id,
        )

    def list_document_maps(
        self, project_id: str, *, wave_id: str | None = None
    ) -> list[DocumentMap]:
        return self._sources.list_document_maps(project_id, wave_id=wave_id)

    def get_document_map(
        self, project_id: str, source_id: str, *, wave_id: str | None = None
    ) -> DocumentMap:
        return self._sources.get_document_map(project_id, source_id, wave_id=wave_id)

    def get_document_pages(
        self,
        project_id: str,
        source_id: str,
        *,
        page_start: int = 1,
        page_end: int | None = None,
        wave_id: str | None = None,
        skip_unapproved: bool = False,
    ) -> list[PageTextView]:
        return self._sources.get_document_pages(
            project_id,
            source_id,
            page_start=page_start,
            page_end=page_end,
            wave_id=wave_id,
            skip_unapproved=skip_unapproved,
        )

    def approve_scan_pages(
        self,
        project_id: str,
        source_id: str,
        req: ScanApprovalReq,
        *,
        wave_id: str | None = None,
    ) -> DocumentMap:
        return self._sources.approve_scan_pages(project_id, source_id, req, wave_id=wave_id)

    async def start_ontology_construction(
        self,
        project_id: str,
        req: OntologyConstructReq,
        *,
        run_id: str | None = None,
        wave_id: str | None = None,
    ) -> RunStateResp:
        return await self._runs.start_construction(project_id, req, run_id=run_id, wave_id=wave_id)

    def get_ontology_run(self, project_id: str, run_id: str) -> RunStateResp:
        """Return latest RunStateResp for a Step 4 ontology discovery run."""
        self._project.get_project_view(project_id)
        state = load_latest_run_state(self._runtime, project_id, run_id)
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
        self,
        project_id: str,
        req: OntologyValidateReq,
        *,
        wave_id: str | None = None,
    ) -> OntologyValidationResp:
        return self._ontology.validate_ontology(project_id, req, wave_id=wave_id)

    def commit_ontology(
        self,
        project_id: str,
        req: OntologyCommitReq,
        *,
        wave_id: str | None = None,
    ) -> OntologyRevisionResp:
        return self._ontology.commit_ontology(project_id, req, wave_id=wave_id)

    def fibo_qa(
        self,
        req: FiboQueryReq,
        *,
        project_id: str | None = None,
    ) -> FiboQueryResp:
        """Query bundled offline FIBO (plus active project glossary when scoped)."""
        effective_req = req
        if project_id is not None:
            view = self._project.get_project_view(project_id)
            if req.domain_namespace is None:
                effective_req = req.model_copy(update={"domain_namespace": view.domain_namespace})
            ref_source = build_reference_knowledge_source(
                self._project, project_id, fibo_loader=self._matcher.loader
            )
            return KnowledgeSourceQueryAdapter(ref_source).query(effective_req)
        return self._matcher.query(effective_req)

    def resolve_citation_span(
        self,
        project_id: str,
        req: CitationResolveReq,
        *,
        wave_id: str | None = None,
    ) -> CitationSpanResp:
        """Resolve a verbatim citation quote span against an attached project document."""
        view = self._project.get_project_view(project_id)
        for src in view.sources:
            try:
                dmap, dmap_rev_id = load_doc_map_for_source(
                    self._project, view, src, wave_id=wave_id
                )
            except OpenDVError as exc:
                if exc.error_code == ErrorCode.RESOURCE_NOT_FOUND:
                    continue
                raise
            if req.doc_id not in (src.source_id, dmap.doc_id):
                continue
            page_map, parsed_ir, ocr_receipts, meta_only = load_doc_ir_and_ocr_receipts(
                self._project,
                self._workspace_root,
                view,
                src,
                dmap,
                dmap_rev_id,
                parsing_service=self._parsing,
                wave_id=wave_id,
            )
            eff_req = req.model_copy(update={"allow_newline_snap": True}) if req.block_id else req
            return resolve_citation(
                eff_req,
                parsed_pages=page_map,
                parsed_ir=parsed_ir,
                ocr_receipts=ocr_receipts,
                metadata_only_binary_absent=meta_only,
                document_map=dmap,
                approved_scan_pages=dmap.approved_scan_pages,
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
        _, _, ont = load_active_ontology_from_service(self._project, project_id)
        if include_staged:
            ont = merge_staged_candidates(self._project, project_id, ont)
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

    async def resume_glossary_approved_run(self, project_id: str, run_id: str) -> RunStateResp:
        return await self._runs.resume_glossary_approved_run(project_id, run_id)

    async def bootstrap_glossary(
        self,
        project_id: str,
        req: GlossaryBootstrapReq | None = None,
    ) -> GlossaryDraftBundle | GlossaryPatchProposal:
        """Run Phase-A cluster-sharded glossary bootstrap or Wave-2 additive patch drafting."""
        return await bootstrap_project_glossary(
            project_service=self._project,
            runtime_store=self._runtime,
            secrets=self._secrets,
            readiness_service=self._readiness_service,
            injected_harness=self._injected_harness,
            project_id=project_id,
            req=req,
        )

    def approve_glossary(
        self, project_id: str, req: GlossaryApproveReq
    ) -> tuple[PinnedGlossaryRevision, str | None]:
        return _approve_glossary_impl(self._project, self._runtime, project_id, req)

    def reject_glossary(
        self, project_id: str, req: GlossaryRejectReq
    ) -> GlossaryDraftBundle | GlossaryPatchProposal:
        return _reject_glossary_impl(self._project, project_id, req)

    def confirm_imported_glossary(
        self, project_id: str, req: GlossaryConfirmReq
    ) -> PinnedGlossaryRevision:
        return _confirm_glossary_impl(self._project, project_id, req)

    def _prepare_project_grounding(
        self,
        req: OntologyGroundReq,
        *,
        fibo_pack_bytes: bytes | None,
        glossary_bytes: bytes | None,
    ) -> tuple[
        GroundingRequest | None,
        KnowledgeSource,
        AgentHarnessPort | None,
        list[DocumentGroundingResult],
        GroundingPolicy,
    ]:
        return prepare_project_grounding(
            project_service=self._project,
            runtime_store=self._runtime,
            settings=self._settings,
            matcher=self._matcher,
            secrets=self._secrets,
            readiness_service=self._readiness_service,
            injected_harness=self._injected_harness,
            workspace_root=self._workspace_root,
            parsing=self._parsing,
            req=req,
            fibo_pack_bytes=fibo_pack_bytes,
            glossary_bytes=glossary_bytes,
        )

    async def ground_ontology(
        self,
        req: OntologyGroundReq,
        *,
        fibo_pack_bytes: bytes | None = None,
        glossary_bytes: bytes | None = None,
    ) -> GroundingResponse:
        """Run standalone or project-backed column/document grounding via Layer-4 orchestrator."""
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

        ground_req, source, harness, doc_results, eff_policy = await asyncio.to_thread(
            self._prepare_project_grounding,
            req,
            fibo_pack_bytes=fibo_pack_bytes,
            glossary_bytes=glossary_bytes,
        )
        if ground_req is None:
            return build_doc_only_grounding_response(source, eff_policy, doc_results)
        assert req.project_id is not None
        conf_pack, mounted, ports = await asyncio.to_thread(
            load_project_conformance_for_grounding, self._project, req.project_id
        )
        tbl_resp = await ground_columns_orchestrated(
            ground_req, source=source, harness=harness, budget=STEP4_DEFAULT_BUDGET,
            conformance_pack=conf_pack, mounted_contracts=mounted, logical_ports=ports,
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
                self._project,
                check_pid,
                pack_file=pack_file,
                tag=req.tag,
                state_dir=self._state_dir,
                apply_repin=req.apply_repin,
            )

        return FiboSyncResp(
            installed_pack_path=installed.installed_pack_path if installed else None,
            pack_sha256=(
                installed.pack_sha256 if installed else (drift.pack_sha256_new if drift else None)
            ),
            upstream_tag=installed.upstream_tag if installed else req.tag,
            drift_report=drift,
        )

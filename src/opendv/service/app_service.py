"""Unified OpenDVService facade orchestrating all 7 V2 Data Vault lifecycle steps."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from opendv import __version__
from opendv.agents import AgentHarnessPort
from opendv.grounding.providers.fibo.loader import FiboPackQueryAdapter
from opendv.models.diagnostics import AntiPatternJustification
from opendv.models.events import ExternalMcpReceipt, RunEventLogPage, RunStep
from opendv.models.grounding import (
    FiboSyncReq,
    FiboSyncResp,
    GroundingResponse,
    OntologyGroundReq,
)
from opendv.models.project import (
    DbtSqlDialect,
    HarnessProvider,
    ProjectSettingsPatchReq,
    ProjectSettingsSnapshot,
    ProjectState,
    TargetManifest,
    WorkspaceSettings,
)
from opendv.models.sources import (
    ConnectorAdapterSpec,
    DocumentMap,
    ExternalMcpServerSpec,
    PageTextView,
    SourceProfile,
    SourceSummary,
    TableIndexEntry,
    TablePreviewPage,
)
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.wire_dtos_discovery import (
    AgentPackDetail,
    AgentPackSummary,
    CitationResolveReq,
    CitationSpanResp,
    FiboQueryReq,
    FiboQueryResp,
    HealthResp,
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
    SecretSummary,
    SourceAttachReq,
    SourceInspectReq,
    SourceReattachReq,
)
from opendv.models.wire_dtos_readiness import (
    DoctorResponse,
    ProviderReadinessRecord,
    ReadinessResponse,
)
from opendv.models.wire_dtos_vault import (
    ArtifactFileSpec,
    AttemptSnapshotSpec,
    GuidedRunView,
    HorizonActionReq,
    MigrationApplyResp,
    SqlQueryReq,
    SqlQueryResult,
    StorageCompileReq,
    StorageTargetReq,
    TargetBundleResp,
    VaultBuildReq,
    VaultStatusResp,
    VaultVerifyResp,
    WaiverSubmitReq,
)
from opendv.project import ProjectService, SqliteProjectStore, SqliteRuntimeStore
from opendv.service._app_service_glossary import _AppServiceGlossaryMixin
from opendv.service._project_facade import _ProjectFacadeMixin
from opendv.service.harness_svc import HarnessService
from opendv.service.os_platform import (
    local_host_id,
    resolve_opendv_home,
    resolve_user_state_dir,
)
from opendv.service.parsing_svc import ParsingService
from opendv.service.readiness import HarnessReadinessService
from opendv.service.secrets import KeyringSecretStore
from opendv.service.settings_store import SettingsStore
from opendv.service.settings_svc import SettingsService
from opendv.service.workflows._run_adapters import (
    list_external_mcp_receipts,
    list_project_runs,
    load_latest_run_state,
    tail_run_logs,
)
from opendv.service.workflows.discovery_svc import DiscoveryService
from opendv.service.workflows.storage_svc import StorageService
from opendv.service.workflows.vault_svc import VaultService


class OpenDVService(_ProjectFacadeMixin, _AppServiceGlossaryMixin):
    """Headless application service unifying Steps 1-7 over ProjectService and RuntimeStore."""

    def __init__(
        self,
        workspace_root: Path | str,
        state_dir: Path | None = None,
        harness: AgentHarnessPort | None = None,
        *,
        keyring_backend: Any | None = None,
        allow_headless_fallback: bool = True,
        readiness_service: HarnessReadinessService | None = None,
    ) -> None:
        self.raw_workspace_root: Path = Path(workspace_root)
        self.workspace_root: Path = self.raw_workspace_root.resolve()
        self.state_dir: Path = resolve_user_state_dir(state_dir)
        self.opendv_home: Path = resolve_opendv_home(self.workspace_root)
        self.host_id: str = local_host_id(state_dir=self.state_dir)
        self.injected_harness: AgentHarnessPort | None = harness

        self.settings_store = SettingsStore(user_state_dir=self.state_dir)
        self.secret_store = KeyringSecretStore(
            self.workspace_root,
            state_dir=self.state_dir,
            settings_store=self.settings_store,
            keyring_backend=keyring_backend,
            allow_headless_fallback=allow_headless_fallback,
        )
        self.project_store = SqliteProjectStore(self.opendv_home)
        self.runtime_store = SqliteRuntimeStore(self.opendv_home, host_id=self.host_id)
        self.project_service = ProjectService(
            self.project_store,
            self.runtime_store,
            opendv_home=self.opendv_home,
            user_state_dir=self.state_dir,
            host_id=self.host_id,
        )
        self.matcher = FiboPackQueryAdapter()
        self.harnesses = HarnessService(
            self.workspace_root,
            self.settings_store,
            self.secret_store,
            readiness_service=readiness_service,
            project_service=self.project_service,
            runtime_store=self.runtime_store,
        )
        self._readiness = self.harnesses.readiness
        self.settings = SettingsService(
            self.workspace_root,
            self.settings_store,
            self.secret_store,
            project_service=self.project_service,
            runtime_store=self.runtime_store,
            on_secret_changed=self.harnesses.clear_for_secret,
            on_secret_policy_changed=self.harnesses.clear_all,
        )

        self.parsing = ParsingService(workspace_root=self.workspace_root)
        self.discovery = DiscoveryService(
            project_service=self.project_service,
            runtime_store=self.runtime_store,
            settings_store=self.settings_store,
            secret_store=self.secret_store,
            workspace_root=self.workspace_root,
            matcher=self.matcher,
            injected_harness=self.injected_harness,
            readiness_service=self._readiness,
            state_dir=self.state_dir,
            parsing_service=self.parsing,
        )
        self.vault = VaultService(
            project_service=self.project_service,
            runtime_store=self.runtime_store,
            secret_store=self.secret_store,
            workspace_root=self.workspace_root,
            injected_harness=self.injected_harness,
            settings_store=self.settings_store,
            readiness_service=self._readiness,
            parsing_service=self.parsing,
        )
        self.storage = StorageService(
            project_service=self.project_service,
            runtime_store=self.runtime_store,
            workspace_root=self.workspace_root,
        )

    # ------------------------------------------------------------------
    # System, Settings, Secrets, MCP Servers, Agent Packs, & Telemetry
    # ------------------------------------------------------------------

    def get_health(self) -> HealthResp:
        return HealthResp(status="ok", version=__version__)

    def get_settings(self) -> WorkspaceSettings:
        return self.settings.get_settings()

    def update_settings(self, settings: WorkspaceSettings) -> WorkspaceSettings:
        return self.settings.update_settings(settings)

    def list_secrets(
        self, keys: Sequence[str] = (), *, include_stored: bool = True
    ) -> list[SecretSummary]:
        return self.settings.list_secrets(keys, include_stored=include_stored)

    def set_secret(self, key: str, value: str) -> SecretSummary:
        return self.settings.set_secret(key, value)

    def delete_secret(self, key: str) -> None:
        self.settings.delete_secret(key)

    def list_mcp_servers(self) -> list[ExternalMcpServerSpec]:
        return self.settings.list_mcp_servers()

    def save_mcp_servers(
        self, servers: Sequence[ExternalMcpServerSpec]
    ) -> list[ExternalMcpServerSpec]:
        return self.settings.save_mcp_servers(servers)

    def upsert_mcp_server(self, spec: ExternalMcpServerSpec) -> ExternalMcpServerSpec:
        return self.settings.upsert_mcp_server(spec)

    def delete_mcp_server(self, server_id: str) -> None:
        self.settings.delete_mcp_server(server_id)

    def list_agent_packs(self) -> list[AgentPackSummary]:
        return self.harnesses.list_packs()

    def get_agent_pack(self, agent_id: str) -> AgentPackDetail:
        return self.harnesses.get_pack(agent_id)

    def get_agent_readiness(self) -> ReadinessResponse:
        return self.harnesses.get_readiness()

    async def test_agent_readiness(self, provider: HarnessProvider) -> ProviderReadinessRecord:
        return await self.harnesses.test_readiness(provider)

    def run_doctor(
        self, *, check_agents: bool = False, check_mcp: bool = False
    ) -> DoctorResponse:
        return self.harnesses.run_doctor(check_agents=check_agents, check_mcp=check_mcp)

    def update_project_settings(
        self, project_id: str, req: ProjectSettingsPatchReq | ProjectSettingsSnapshot
    ) -> ProjectState:
        return self.settings.update_project_settings(project_id, req)

    def revoke_trusted_workspace(self, workspace_root: Path | str) -> WorkspaceSettings:
        return self.settings.revoke_trusted_workspace(workspace_root)

    def list_runs(
        self, project_id: str, *, step: RunStep | None = None
    ) -> list[RunStateResp]:
        return list_project_runs(
            self.runtime_store, project_id, step=step, project_service=self.project_service
        )

    def get_run(self, project_id: str, run_id: str) -> RunStateResp:
        self.project_service.get_project_view(project_id)
        return load_latest_run_state(self.runtime_store, project_id, run_id)

    def get_run_logs(
        self,
        project_id: str,
        run_id: str,
        *,
        since_seq: int = 0,
        limit: int | None = None,
    ) -> RunEventLogPage:
        """Tail RunStreamEvent log records for run_id."""
        return tail_run_logs(
            self.runtime_store,
            project_id,
            run_id,
            since_seq=since_seq,
            limit=limit,
            project_service=self.project_service,
        )

    def trust_workspace_path(self, path: Path | str | None = None) -> WorkspaceSettings:
        return self.settings.trust_workspace_path(path)

    # ------------------------------------------------------------------
    # Steps 2-5: Sources, Documents, Scans, Discovery, Validate, Commit
    # ------------------------------------------------------------------

    def list_source_adapters(self) -> list[ConnectorAdapterSpec]:
        return self.discovery.list_adapters()

    def inspect_source(self, req: SourceInspectReq) -> SourceProfile:
        return self.discovery.inspect_source(req)

    def attach_source(self, project_id: str, req: SourceAttachReq) -> SourceSummary:
        return self.discovery.attach_source(project_id, req)

    def upload_source(
        self,
        project_id: str,
        *,
        filename: str,
        content: bytes,
        kind: str | None = None,
        wave_id: str | None = None,
    ) -> SourceSummary:
        return self.discovery.upload_source(
            project_id, filename=filename, content=content, kind=kind, wave_id=wave_id
        )

    def list_sources(self, project_id: str) -> list[SourceSummary]:
        return self.discovery.list_sources(project_id)

    def reattach_source(
        self, project_id: str, source_id: str, req: SourceReattachReq
    ) -> SourceSummary:
        return self.discovery.reattach_source(project_id, source_id, req)

    def detach_source(self, project_id: str, source_id: str) -> None:
        self.discovery.detach_source(project_id, source_id)

    def list_tables_index(self, project_id: str) -> list[TableIndexEntry]:
        return self.discovery.list_tables_index(project_id)

    def preview_table(
        self,
        project_id: str,
        source_id: str,
        table_id: str,
        *,
        offset: int = 0,
        limit: int = 50,
    ) -> TablePreviewPage:
        return self.discovery.preview_table(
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
        return self.discovery.preview_table_by_id(
            project_id, table_id, offset=offset, limit=limit, source_id=source_id
        )

    def list_document_maps(self, project_id: str) -> list[DocumentMap]:
        return self.discovery.list_document_maps(project_id)

    def get_document_map(self, project_id: str, source_id: str) -> DocumentMap:
        return self.discovery.get_document_map(project_id, source_id)

    def get_document_pages(
        self,
        project_id: str,
        source_id: str,
        *,
        page_start: int = 1,
        page_end: int | None = None,
    ) -> list[PageTextView]:
        return self.discovery.get_document_pages(
            project_id, source_id, page_start=page_start, page_end=page_end
        )

    def approve_scan_pages(
        self, project_id: str, source_id: str, req: ScanApprovalReq
    ) -> DocumentMap:
        return self.discovery.approve_scan_pages(project_id, source_id, req)

    async def start_ontology_construction(
        self,
        project_id: str,
        req: OntologyConstructReq,
        *,
        run_id: str | None = None,
    ) -> RunStateResp:
        return await self.discovery.start_ontology_construction(project_id, req, run_id=run_id)

    def get_ontology_run(self, project_id: str, run_id: str) -> RunStateResp:
        return self.discovery.get_ontology_run(project_id, run_id)

    async def answer_ontology_hold(
        self, project_id: str, run_id: str, req: HoldAnswersReq
    ) -> RunStateResp:
        return await self.discovery.answer_ontology_hold(project_id, run_id, req)

    def control_ontology_run(
        self, project_id: str, run_id: str, req: RunControlReq
    ) -> RunStateResp:
        return self.discovery.control_ontology_run(project_id, run_id, req)

    def get_ontology_bundle(self, project_id: str) -> OntologyBundleResp:
        return self.discovery.get_ontology_bundle(project_id)

    def validate_ontology(
        self, project_id: str, req: OntologyValidateReq
    ) -> OntologyValidationResp:
        return self.discovery.validate_ontology(project_id, req)

    def commit_ontology(
        self, project_id: str, req: OntologyCommitReq
    ) -> OntologyRevisionResp:
        return self.discovery.commit_ontology(project_id, req)

    def fibo_qa(
        self, req: FiboQueryReq, *, project_id: str | None = None
    ) -> FiboQueryResp:
        return self.discovery.fibo_qa(req, project_id=project_id)

    def resolve_citation_span(
        self, project_id: str, req: CitationResolveReq
    ) -> CitationSpanResp:
        return self.discovery.resolve_citation_span(project_id, req)

    def export_ontology(
        self,
        project_id: str,
        *,
        fmt: Literal["yaml", "json", "ttl"] = "yaml",
        include_staged: bool = False,
    ) -> tuple[str, str]:
        return self.discovery.export_ontology(project_id, fmt=fmt, include_staged=include_staged)

    async def ground_ontology(
        self,
        req: OntologyGroundReq,
        *,
        fibo_pack_bytes: bytes | None = None,
        glossary_bytes: bytes | None = None,
    ) -> GroundingResponse:
        return await self.discovery.ground_ontology(
            req, fibo_pack_bytes=fibo_pack_bytes, glossary_bytes=glossary_bytes
        )

    def run_fibo_sync(self, req: FiboSyncReq) -> FiboSyncResp:
        return self.discovery.run_fibo_sync(req)

    # ------------------------------------------------------------------
    # Step 6: Vault Synthesis, CEGAR, Horizon Critic, Waivers, & Guided UX
    # ------------------------------------------------------------------

    async def build_vault(
        self,
        project_id: str,
        req: VaultBuildReq,
        *,
        run_id: str | None = None,
        wave_id: str | None = None,
        seal: bool | None = None,
    ) -> RunStateResp:
        return await self.vault.build_vault(
            project_id, req, run_id=run_id, wave_id=wave_id, seal=seal
        )

    def get_vault_run(self, project_id: str, run_id: str) -> RunStateResp:
        return self.vault.get_vault_run(project_id, run_id)

    def get_vault_status(
        self,
        project_id: str,
        *,
        run_id: str | None = None,
        holds_only: bool = False,
    ) -> VaultStatusResp:
        return self.vault.get_vault_status(project_id, run_id=run_id, holds_only=holds_only)

    def list_vault_attempts(self, project_id: str, run_id: str) -> list[AttemptSnapshotSpec]:
        return self.vault.list_vault_attempts(project_id, run_id)

    async def send_vault_control(
        self,
        project_id: str,
        run_id: str,
        req: RunControlReq,
        *,
        wave_id: str | None = None,
    ) -> RunStateResp:
        return await self.vault.send_vault_control(project_id, run_id, req, wave_id=wave_id)

    async def submit_vault_decisions(
        self,
        project_id: str,
        run_id: str,
        req: HoldAnswersReq,
        *,
        wave_id: str | None = None,
    ) -> RunStateResp:
        return await self.vault.submit_vault_decisions(project_id, run_id, req, wave_id=wave_id)

    async def submit_horizon_steering(
        self,
        project_id: str,
        run_id: str,
        req: HorizonActionReq,
        *,
        wave_id: str | None = None,
    ) -> RunStateResp:
        return await self.vault.submit_horizon_steering(project_id, run_id, req, wave_id=wave_id)

    def submit_vault_waiver(
        self,
        project_id: str,
        req: WaiverSubmitReq,
        *,
        wave_id: str | None = None,
    ) -> AntiPatternJustification:
        return self.vault.submit_vault_waiver(project_id, req, wave_id=wave_id)

    def apply_vault_waivers(
        self,
        project_id: str,
        waivers: Sequence[WaiverSubmitReq],
        *,
        wave_id: str | None = None,
    ) -> VaultVerifyResp:
        return self.vault.apply_vault_waivers(project_id, waivers, wave_id=wave_id)

    def get_guided_view(self, project_id: str, run_id: str | None = None) -> GuidedRunView:
        return self.vault.get_guided_view(project_id, run_id=run_id)

    def get_vault_ir(
        self, project_id: str, *, wave_id: str | None = None
    ) -> CertifiedVaultIR:
        return self.vault.get_vault_ir(project_id, wave_id=wave_id)

    def verify_vault(
        self, project_id: str, *, wave_id: str | None = None
    ) -> VaultVerifyResp:
        return self.vault.verify_vault(project_id, wave_id=wave_id)

    # ------------------------------------------------------------------
    # Step 7: Storage Compile, Migrate, Regenerate, Receipts, & Query
    # ------------------------------------------------------------------

    def list_targets(self, project_id: str) -> list[dict[str, Any]]:
        return self.storage.list_targets(project_id)

    def list_target_manifests(self, project_id: str) -> list[TargetManifest]:
        return self.storage.list_target_manifests(project_id)

    def upsert_target_config(
        self, project_id: str, target_id: str, config: dict[str, Any]
    ) -> dict[str, Any]:
        return self.storage.upsert_target_config(project_id, target_id, config)

    def list_storage_receipts(self, project_id: str) -> list[dict[str, Any]]:
        return self.storage.list_receipts(project_id)

    def list_external_mcp_receipts(self, project_id: str) -> list[ExternalMcpReceipt]:
        return list_external_mcp_receipts(self.project_service, project_id)

    def compile_target(
        self,
        project_id: str,
        req: StorageCompileReq,
        *,
        wave_id: str | None = None,
    ) -> TargetBundleResp | list[TargetBundleResp]:
        return self.storage.compile_target(project_id, req, wave_id=wave_id)

    def compile_all_targets(
        self,
        project_id: str,
        *,
        dbt_sql_dialect: DbtSqlDialect = "duckdb",
        verify_runtime: bool = False,
        wave_id: str | None = None,
    ) -> list[TargetBundleResp]:
        return self.storage.compile_all_targets(
            project_id,
            dbt_sql_dialect=dbt_sql_dialect,
            verify_runtime=verify_runtime,
            wave_id=wave_id,
        )

    def migrate_target(
        self,
        project_id: str,
        req: StorageTargetReq,
        *,
        wave_id: str | None = None,
        seal: bool = False,
    ) -> MigrationApplyResp:
        return self.storage.migrate_target(project_id, req, wave_id=wave_id, seal=seal)

    def regenerate_target(
        self,
        project_id: str,
        req: StorageTargetReq,
        *,
        wave_id: str | None = None,
    ) -> MigrationApplyResp:
        return self.storage.regenerate_target(project_id, req, wave_id=wave_id)

    def query_target(
        self, project_id: str, req: SqlQueryReq
    ) -> SqlQueryResult:
        return self.storage.query_target(project_id, req)

    def list_target_files(self, project_id: str, target_id: str) -> list[ArtifactFileSpec]:
        return self.storage.list_target_files(project_id, target_id)

    def read_target_file(self, project_id: str, target_id: str, relpath: str) -> tuple[bytes, str]:
        return self.storage.read_target_file(project_id, target_id, relpath)

    def export_target_bundle(
        self, project_id: str, target_id: str, output_path: Path | None = None
    ) -> Path:
        return self.storage.export_target_bundle(project_id, target_id, output_path)

    def copy_target_artifacts(
        self, project_id: str, target_id: str, output_dir: Path
    ) -> list[ArtifactFileSpec]:
        return self.storage.copy_target_artifacts(project_id, target_id, output_dir)


__all__ = ["OpenDVService"]

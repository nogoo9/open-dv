"""Workspace Visibility Read-Model & Sample-Proof Mixin for OpenDVService."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Literal
from weakref import WeakKeyDictionary

from opendv.models.modeling_decisions import (
    ModelingDecisionCreateReq,
    ModelingDecisionPatchReq,
    ModelingDecisionsListResp,
    ModelingDecisionStatus,
    ProjectModelingDecision,
)
from opendv.models.wire_dtos_vault import VaultRunPreviewResp
from opendv.models.wire_dtos_visibility import (
    ColumnAccountabilityResp,
    OntologyAccountabilityPreviewReq,
    OntologyConceptDetailResp,
    OntologyConceptsPageResp,
    OntologyGlossaryResp,
    SampleProofReq,
    SampleProofResp,
    VaultEntitiesPageResp,
    VaultEntityDetailResp,
    VaultLineageResp,
    VaultScorecardResp,
    VaultZoneId,
)
from opendv.service.workflows._visibility_accountability import (
    get_ontology_accountability,
    preview_ontology_accountability,
)
from opendv.service.workflows._visibility_lineage import get_vault_lineage
from opendv.service.workflows._visibility_ontology import (
    get_ontology_concept_detail,
    get_ontology_glossary,
    list_ontology_concepts,
)
from opendv.service.workflows._visibility_proof import run_sample_proof
from opendv.service.workflows._visibility_scorecard import get_vault_scorecard
from opendv.service.workflows._visibility_vault import (
    get_vault_entity_detail,
    list_vault_entities,
)

if TYPE_CHECKING:
    from opendv.grounding.providers.fibo.loader import FiboPackQueryAdapter
    from opendv.project import ProjectService
    from opendv.project.spi import RuntimeCoordinationStore
    from opendv.service.secrets import KeyringSecretStore
    from opendv.service.workflows.vault_svc import VaultService


class _AppServiceVisibilityMixin:
    """11 additive Stage 2/3 read-model, preview & DuckDB sample-proof methods."""

    project_service: ProjectService
    runtime_store: RuntimeCoordinationStore
    secret_store: KeyringSecretStore
    matcher: FiboPackQueryAdapter
    vault: VaultService
    _sample_proof_semaphores: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]

    def get_ontology_glossary(self, project_id: str) -> OntologyGlossaryResp:
        return get_ontology_glossary(self.project_service, project_id)

    def get_ontology_accountability(
        self,
        project_id: str,
        *,
        wave_id: str | None = None,
        table_id: str | None = None,
        status: str | None = None,
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
        max_inline_bytes: int | None = None,
    ) -> ColumnAccountabilityResp:
        return get_ontology_accountability(
            self.project_service,
            project_id,
            wave_id=wave_id,
            table_id=table_id,
            status=status,
            search=search,
            limit=limit,
            offset=offset,
            max_inline_bytes=max_inline_bytes,
        )

    def preview_ontology_accountability(
        self,
        project_id: str,
        req: OntologyAccountabilityPreviewReq,
        *,
        wave_id: str | None = None,
        table_id: str | None = None,
        status: str | None = None,
        search: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
        max_inline_bytes: int | None = None,
    ) -> ColumnAccountabilityResp:
        return preview_ontology_accountability(
            self.project_service,
            project_id,
            req,
            fibo_loader=self.matcher.loader,
            wave_id=wave_id,
            table_id=table_id,
            status=status,
            search=search,
            limit=limit,
            offset=offset,
            max_inline_bytes=max_inline_bytes,
        )

    def list_ontology_concepts(
        self,
        project_id: str,
        *,
        layer: Literal["committed", "staged", "all"] = "committed",
        q: str | None = None,
        cluster: str | None = None,
        source_origin: str | None = None,
        grounding: str | None = None,
        tier: str | None = None,
        locked: bool | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> OntologyConceptsPageResp:
        return list_ontology_concepts(
            self.project_service,
            project_id,
            limit=limit,
            offset=offset,
            layer=layer,
            locked=locked,
            tier=tier,
            grounding=grounding,
            source_origin=source_origin,
            cluster=cluster,
            q=q,
        )

    def get_ontology_concept_detail(
        self, project_id: str, concept_uri: str
    ) -> OntologyConceptDetailResp:
        return get_ontology_concept_detail(self.project_service, project_id, concept_uri)

    def list_vault_entities(
        self,
        project_id: str,
        *,
        wave_id: str | None = None,
        zone: str | None = None,
        role: str | None = None,
        cluster: str | None = None,
        q: str | None = None,
        wave_only: bool = False,
        lod_center: str | None = None,
        lod_hops: int = 1,
        limit: int = 50,
        offset: int = 0,
    ) -> VaultEntitiesPageResp:
        return list_vault_entities(
            self.project_service,
            project_id,
            limit=limit,
            offset=offset,
            wave_only=wave_only,
            lod_center=lod_center,
            lod_hops=lod_hops,
            wave_id=wave_id,
            q=q,
            cluster=cluster,
            role=role,
            zone=zone,
        )

    def get_vault_entity_detail(
        self,
        project_id: str,
        entity_name: str,
        *,
        dialect: str = "duckdb",
        wave_id: str | None = None,
    ) -> VaultEntityDetailResp:
        return get_vault_entity_detail(
            self.project_service,
            project_id,
            entity_name,
            dialect=dialect,
            wave_id=wave_id,
        )

    def get_vault_lineage(
        self,
        project_id: str,
        *,
        focus_entity: str | None = None,
        q: str | None = None,
        zone: str | None = None,
        cluster: str | None = None,
        limit: int = 50,
        offset: int = 0,
        wave_id: str | None = None,
    ) -> VaultLineageResp:
        return get_vault_lineage(
            self.project_service,
            project_id,
            limit=limit,
            offset=offset,
            wave_id=wave_id,
            cluster=cluster,
            zone=zone,
            q=q,
            focus_entity=focus_entity,
        )

    def get_vault_scorecard(
        self,
        project_id: str,
        *,
        wave_id: str | None = None,
        status: str | None = None,
        gate: str | None = None,
        q: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> VaultScorecardResp:
        return get_vault_scorecard(
            self.project_service,
            self.runtime_store,
            project_id,
            limit=limit,
            offset=offset,
            wave_id=wave_id,
            q=q,
            gate=gate,
            status=status,
        )

    async def run_sample_proof(self, project_id: str, req: SampleProofReq) -> SampleProofResp:
        return await run_sample_proof(
            self.project_service,
            self.runtime_store,
            self.secret_store,
            project_id,
            req,
            semaphore_holder=self._sample_proof_semaphores,
        )

    def get_vault_run_preview(
        self,
        project_id: str,
        run_id: str,
        *,
        zone: VaultZoneId | str | None = None,
        q: str | None = None,
        limit: int = 50,
        offset: int = 0,
        focus_entity: str | None = None,
        max_inline_bytes: int | None = None,
    ) -> VaultRunPreviewResp:
        return self.vault.get_vault_run_preview(
            project_id,
            run_id,
            zone=zone,
            q=q,
            limit=limit,
            offset=offset,
            focus_entity=focus_entity,
            max_inline_bytes=max_inline_bytes,
        )

    def list_modeling_decisions(
        self,
        project_id: str,
        *,
        status: ModelingDecisionStatus | None = None,
        wave_id: str | None = None,
    ) -> ModelingDecisionsListResp:
        return self.vault.list_modeling_decisions(project_id, status=status, wave_id=wave_id)

    def create_modeling_decision(
        self, project_id: str, req: ModelingDecisionCreateReq
    ) -> ProjectModelingDecision:
        return self.vault.create_modeling_decision(project_id, req)

    def patch_modeling_decision(
        self, project_id: str, decision_id: str, req: ModelingDecisionPatchReq
    ) -> ProjectModelingDecision:
        return self.vault.patch_modeling_decision(project_id, decision_id, req)

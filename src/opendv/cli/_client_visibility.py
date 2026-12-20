"""Dual-mode (in-process & HTTP) CLI client mixin for Stage 2-3 visibility routes."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote

from pydantic import BaseModel

from opendv.cli._client_workflows import esc_non_blank, proj_route
from opendv.models import (
    OntologyConceptDetailResp,
    OntologyConceptsPageResp,
    OntologyGlossaryResp,
    SampleProofReq,
    SampleProofResp,
    TableIndexPageResp,
    VaultEntitiesPageResp,
    VaultEntityDetailResp,
    VaultLineageResp,
    VaultScorecardResp,
    VaultZoneId,
)
from opendv.models._project_staging import HorizonAssumptionSpec
from opendv.models.modeling_decisions import (
    ModelingDecisionCreateReq,
    ModelingDecisionPatchReq,
    ModelingDecisionsListResp,
    ModelingDecisionStatus,
    ProjectModelingDecision,
)
from opendv.models.wire_dtos_vault import HorizonActionReq, VaultRunPreviewResp
from opendv.models.wire_dtos_visibility import ColumnAccountabilityResp

if TYPE_CHECKING:
    import httpx

    from opendv.service import OpenDVService


def _clean_params(raw: dict[str, Any]) -> dict[str, str | int | float | bool | None]:
    return {k: v for k, v in raw.items() if v is not None}


class CliVisibilityMixin:
    """Client operations for ontology/vault visibility read models and sample-proof."""

    if TYPE_CHECKING:

        @property
        def is_remote(self) -> bool: ...

        def service(self) -> OpenDVService: ...

        def _http(
            self,
            method: str,
            path: str,
            *,
            json_body: Any = None,
            params: httpx.QueryParams | dict[str, str | int | float | bool | None] | None = None,
            files: dict[str, Any] | None = None,
            data: dict[str, Any] | None = None,
            headers: dict[str, str] | None = None,
        ) -> httpx.Response: ...

        def _call[MT: BaseModel](
            self,
            local_fn: Callable[[OpenDVService], MT],
            model_cls: type[MT],
            method: str,
            path: str,
            **kw: Any,
        ) -> MT: ...

    def list_tables_index_page(
        self, project_id: str, **filters: Any
    ) -> TableIndexPageResp:
        params = _clean_params(filters)
        if self.is_remote:
            return TableIndexPageResp.model_validate(
                self._http(
                    "GET", proj_route(project_id, "/evidence/tables/index"), params=params
                ).json()
            )
        res = self.service().list_tables_index(project_id, **filters)
        assert isinstance(res, TableIndexPageResp)
        return res

    def get_ontology_glossary(self, project_id: str) -> OntologyGlossaryResp:
        return self._call(
            lambda s: s.get_ontology_glossary(project_id),
            OntologyGlossaryResp,
            "GET",
            proj_route(project_id, "/ontology/glossary"),
        )

    def get_ontology_accountability(
        self, project_id: str, **filters: Any
    ) -> ColumnAccountabilityResp:
        params = _clean_params(filters)
        return self._call(
            lambda s: s.get_ontology_accountability(project_id, **filters),
            ColumnAccountabilityResp,
            "GET",
            proj_route(project_id, "/ontology/accountability"),
            params=params or None,
        )

    def list_ontology_concepts(
        self,
        project_id: str,
        *,
        layer: Literal["committed", "staged", "all"] = "committed",
        **filters: Any,
    ) -> OntologyConceptsPageResp:
        params = _clean_params({"layer": layer, **filters})
        return self._call(
            lambda s: s.list_ontology_concepts(project_id, layer=layer, **filters),
            OntologyConceptsPageResp,
            "GET",
            proj_route(project_id, "/ontology/concepts"),
            params=params,
        )

    def get_ontology_concept_detail(
        self, project_id: str, concept_uri: str
    ) -> OntologyConceptDetailResp:
        esc_uri = quote(concept_uri.strip(), safe="")
        return self._call(
            lambda s: s.get_ontology_concept_detail(project_id, concept_uri),
            OntologyConceptDetailResp,
            "GET",
            proj_route(project_id, f"/ontology/concepts/{esc_uri}"),
        )

    def list_vault_entities(
        self, project_id: str, **filters: Any
    ) -> VaultEntitiesPageResp:
        params = _clean_params(filters)
        return self._call(
            lambda s: s.list_vault_entities(project_id, **filters),
            VaultEntitiesPageResp,
            "GET",
            proj_route(project_id, "/vault/entities"),
            params=params,
        )

    def get_vault_entity_detail(
        self,
        project_id: str,
        entity_name: str,
        *,
        dialect: str = "duckdb",
        wave_id: str | None = None,
    ) -> VaultEntityDetailResp:
        params = _clean_params({"dialect": dialect, "wave_id": wave_id})
        esc_name = esc_non_blank(entity_name, "entity_name")
        return self._call(
            lambda s: s.get_vault_entity_detail(
                project_id, entity_name, dialect=dialect, wave_id=wave_id
            ),
            VaultEntityDetailResp,
            "GET",
            proj_route(project_id, f"/vault/entities/{esc_name}"),
            params=params,
        )

    def get_vault_lineage(self, project_id: str, **filters: Any) -> VaultLineageResp:
        params = _clean_params(filters)
        return self._call(
            lambda s: s.get_vault_lineage(project_id, **filters),
            VaultLineageResp,
            "GET",
            proj_route(project_id, "/vault/lineage"),
            params=params,
        )

    def get_vault_scorecard(self, project_id: str, **filters: Any) -> VaultScorecardResp:
        params = _clean_params(filters)
        return self._call(
            lambda s: s.get_vault_scorecard(project_id, **filters),
            VaultScorecardResp,
            "GET",
            proj_route(project_id, "/vault/scorecard"),
            params=params,
        )

    def run_sample_proof(self, project_id: str, req: SampleProofReq) -> SampleProofResp:
        if self.is_remote:
            return SampleProofResp.model_validate(
                self._http(
                    "POST",
                    proj_route(project_id, "/vault/sample-proof"),
                    json_body=req.model_dump(mode="json"),
                ).json()
            )
        return asyncio.run(self.service().run_sample_proof(project_id, req))

    def get_vault_run_preview(
        self,
        project_id: str,
        run_id: str,
        *,
        zone: VaultZoneId | None = None,
        q: str | None = None,
        limit: int = 50,
        offset: int = 0,
        focus_entity: str | None = None,
        max_inline_bytes: int | None = None,
    ) -> VaultRunPreviewResp:
        esc_rid = esc_non_blank(run_id, "run_id")
        params = _clean_params(
            {
                "zone": zone,
                "q": q,
                "limit": limit,
                "offset": offset,
                "focus_entity": focus_entity,
                "max_inline_bytes": max_inline_bytes,
            }
        )
        return self._call(
            lambda s: s.get_vault_run_preview(
                project_id,
                run_id,
                zone=zone,
                q=q,
                limit=limit,
                offset=offset,
                focus_entity=focus_entity,
                max_inline_bytes=max_inline_bytes,
            ),
            VaultRunPreviewResp,
            "GET",
            proj_route(project_id, f"/runs/{esc_rid}/preview"),
            params=params,
        )

    def list_modeling_decisions(
        self,
        project_id: str,
        *,
        status: ModelingDecisionStatus | None = None,
        wave_id: str | None = None,
    ) -> ModelingDecisionsListResp:
        """List project modeling decisions with optional status and wave filters."""
        params = _clean_params({"status": status, "wave_id": wave_id})
        return self._call(
            lambda s: s.list_modeling_decisions(
                project_id, status=status, wave_id=wave_id
            ),
            ModelingDecisionsListResp,
            "GET",
            proj_route(project_id, "/decisions"),
            params=params or None,
        )

    def create_modeling_decision(
        self,
        project_id: str,
        payload: ModelingDecisionCreateReq,
    ) -> ProjectModelingDecision:
        """Create a durable manual Steward modeling decision on the project."""
        return self._call(
            lambda s: s.create_modeling_decision(project_id, payload),
            ProjectModelingDecision,
            "POST",
            proj_route(project_id, "/decisions"),
            json_body=payload.model_dump(mode="json"),
        )

    def patch_modeling_decision(
        self,
        project_id: str,
        decision_id: str,
        payload: ModelingDecisionPatchReq,
    ) -> ProjectModelingDecision:
        """Revise or revoke an active project modeling decision."""
        esc_did = esc_non_blank(decision_id, "decision_id")
        return self._call(
            lambda s: s.patch_modeling_decision(project_id, decision_id, payload),
            ProjectModelingDecision,
            "PATCH",
            proj_route(project_id, f"/decisions/{esc_did}"),
            json_body=payload.model_dump(mode="json"),
        )

    def submit_horizon_ratification(
        self,
        project_id: str,
        req: HorizonActionReq,
    ) -> HorizonAssumptionSpec:
        """Persist project-scoped Steward acceptance of a Horizon assumption."""
        return self._call(
            lambda s: s.ratify_horizon_assumption(project_id, req),
            HorizonAssumptionSpec,
            "POST",
            proj_route(project_id, "/vault/horizon/ratify"),
            json_body=req.model_dump(mode="json"),
        )

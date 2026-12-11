"""Additive API routes for Stage 2-3 visibility lenses and DuckDB Sample-Row Proof."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request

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
    VaultFragilityResp,
    VaultLineageResp,
    VaultScorecardResp,
)

from ._route_helpers import get_service

router = APIRouter()


@router.get(
    "/projects/{project_id}/ontology/glossary",
    response_model=OntologyGlossaryResp,
)
def get_ontology_glossary(request: Request, project_id: str) -> OntologyGlossaryResp:
    return get_service(request).get_ontology_glossary(project_id)


@router.get(
    "/projects/{project_id}/ontology/accountability",
    response_model=ColumnAccountabilityResp,
)
def get_ontology_accountability(
    request: Request,
    project_id: str,
    wave_id: str | None = Query(default=None),
) -> ColumnAccountabilityResp:
    return get_service(request).get_ontology_accountability(project_id, wave_id=wave_id)


@router.post(
    "/projects/{project_id}/ontology/accountability",
    response_model=ColumnAccountabilityResp,
)
def preview_ontology_accountability(
    request: Request,
    project_id: str,
    body: OntologyAccountabilityPreviewReq,
    wave_id: str | None = Query(default=None),
) -> ColumnAccountabilityResp:
    return get_service(request).preview_ontology_accountability(
        project_id, body, wave_id=wave_id
    )


@router.get(
    "/projects/{project_id}/ontology/concepts",
    response_model=OntologyConceptsPageResp,
)
def list_ontology_concepts(
    request: Request,
    project_id: str,
    layer: Literal["committed", "staged", "all"] = Query(default="committed"),
    q: str | None = Query(default=None),
    cluster: str | None = Query(default=None),
    source_origin: Literal["structured", "unstructured", "mixed"] | None = Query(default=None),
    grounding: Literal["fibo", "glossary", "inferred", "mixed"] | None = Query(default=None),
    tier: str | None = Query(default=None),
    locked: bool | None = Query(default=None),
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> OntologyConceptsPageResp:
    return get_service(request).list_ontology_concepts(
        project_id,
        layer=layer,
        q=q,
        cluster=cluster,
        source_origin=source_origin,
        grounding=grounding,
        tier=tier,
        locked=locked,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/projects/{project_id}/ontology/concepts/{concept_uri:path}",
    response_model=OntologyConceptDetailResp,
)
def get_ontology_concept_detail(
    request: Request, project_id: str, concept_uri: str
) -> OntologyConceptDetailResp:
    return get_service(request).get_ontology_concept_detail(project_id, concept_uri)


@router.get(
    "/projects/{project_id}/vault/entities",
    response_model=VaultEntitiesPageResp,
)
def list_vault_entities(
    request: Request,
    project_id: str,
    wave_id: str | None = Query(default=None),
    zone: Literal["Z0", "Z1", "Z2", "Z3", "Z4"] | None = Query(default=None),
    role: str | None = Query(default=None),
    cluster: str | None = Query(default=None),
    q: str | None = Query(default=None),
    wave_only: bool = Query(default=False),
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> VaultEntitiesPageResp:
    return get_service(request).list_vault_entities(
        project_id,
        wave_id=wave_id,
        zone=zone,
        role=role,
        cluster=cluster,
        q=q,
        wave_only=wave_only,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/projects/{project_id}/vault/entities/{entity_name}",
    response_model=VaultEntityDetailResp,
)
def get_vault_entity_detail(
    request: Request,
    project_id: str,
    entity_name: str,
    dialect: str = Query(default="duckdb"),
    wave_id: str | None = Query(default=None),
) -> VaultEntityDetailResp:
    return get_service(request).get_vault_entity_detail(
        project_id, entity_name, dialect=dialect, wave_id=wave_id
    )


@router.get(
    "/projects/{project_id}/vault/lineage",
    response_model=VaultLineageResp,
)
def get_vault_lineage(
    request: Request,
    project_id: str,
    focus_entity: str | None = Query(default=None),
    q: str | None = Query(default=None),
    zone: Literal["Z0", "Z1", "Z2", "Z3", "Z4"] | None = Query(default=None),
    cluster: str | None = Query(default=None),
    wave_id: str | None = Query(default=None),
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> VaultLineageResp:
    return get_service(request).get_vault_lineage(
        project_id,
        focus_entity=focus_entity,
        q=q,
        zone=zone,
        cluster=cluster,
        limit=limit,
        offset=offset,
        wave_id=wave_id,
    )


@router.get(
    "/projects/{project_id}/vault/scorecard",
    response_model=VaultScorecardResp,
)
def get_vault_scorecard(
    request: Request,
    project_id: str,
    wave_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    gate: str | None = Query(default=None),
    q: str | None = Query(default=None),
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> VaultScorecardResp:
    return get_service(request).get_vault_scorecard(
        project_id,
        wave_id=wave_id,
        status=status,
        gate=gate,
        q=q,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/projects/{project_id}/vault/fragility",
    response_model=VaultFragilityResp,
)
def get_vault_fragility(
    request: Request,
    project_id: str,
    wave_id: str | None = Query(default=None),
    category: str | None = Query(default=None),
    entity: str | None = Query(default=None),
    q: str | None = Query(default=None),
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> VaultFragilityResp:
    return get_service(request).get_vault_fragility(
        project_id,
        wave_id=wave_id,
        category=category,
        entity=entity,
        q=q,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/projects/{project_id}/vault/sample-proof",
    response_model=SampleProofResp,
)
async def run_sample_proof(
    request: Request, project_id: str, body: SampleProofReq
) -> SampleProofResp:
    return await get_service(request).run_sample_proof(project_id, body)

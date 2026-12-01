"""Proposal-time validation guards in coord_propose_ontology_delta."""

from __future__ import annotations

from pathlib import Path

import pytest

from opendv.models import (
    AddAttribute,
    AddConcept,
    CanonicalBusinessConcept,
    ClientAdditiveOp,
    ConceptAttribute,
    ErrorCode,
    GraphAOntology,
    OpenDVError,
    ProjectSettingsSnapshot,
    RevisionMetadata,
    UpdateAttributeMetadata,
)
from opendv.models import ProjectInitReq, sha256_jcs
from opendv.models.project_spi import ArtifactKind, ArtifactWriteOp, ProjectChangeSet
from opendv.service._mcp_tools import BrokerToolContext, coord_propose_ontology_delta
from opendv.service.app_service import OpenDVService

_URI = "urn:opendv:ehr:Patient"


def _attr(name: str) -> ConceptAttribute:
    return ConceptAttribute(
        name=name,
        logical_type="UTF8_STRING",
        sql_type_hint="VARCHAR",
        nullable=True,
        is_business_key=False,
        is_pii=False,
    )


def _setup_ctx(tmp_path: Path, *, with_committed_attr: bool = False) -> BrokerToolContext:
    svc = OpenDVService(tmp_path / "ws")
    svc.init_project(ProjectInitReq(project_id="proj-guard", domain_namespace="ehr"))
    concepts = [
        CanonicalBusinessConcept(
            concept_uri=_URI,
            concept_name="Patient",
            description="Patient entity.",
            key_authority_tier="TIER_3_LOCAL_SCOPED",
            attributes=[_attr("committed_col")] if with_committed_attr else [],
        )
    ]
    ont_payload = GraphAOntology(
        ontology_version="0.1.0", domain_namespace="ehr", concepts=concepts
    ).model_dump(mode="json")
    view = svc.project_service.get_project_view("proj-guard")
    svc.project_service.commit_changeset(
        ProjectChangeSet(
            project_id="proj-guard",
            required_lease_epoch=0,
            expected_revisions={f"{ArtifactKind.ONTOLOGY.value}:default": view.active_ontology_rev_id},
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="ont-0",
                    kind=ArtifactKind.ONTOLOGY,
                    key="default",
                    wave_id=view.open_wave_id or "wave-1",
                    parent_rev_id=view.active_ontology_rev_id,
                    payload=ont_payload,
                    content_sha256=sha256_jcs(ont_payload),
                    metadata=RevisionMetadata(actor="human", reason="init"),
                )
            ],
        )
    )
    return BrokerToolContext(
        project_id="proj-guard",
        run_id="run4-guard",
        project_service=svc.project_service,
        runtime_store=svc.runtime_store,
    )


def test_update_attribute_metadata_rejects_unknown_attribute(tmp_path: Path) -> None:
    """UpdateAttributeMetadata on a non-existent attribute fails at proposal time."""
    ctx = _setup_ctx(tmp_path)
    with pytest.raises(OpenDVError) as exc:
        coord_propose_ontology_delta(
            ctx,
            [
                ClientAdditiveOp(
                    op=UpdateAttributeMetadata(
                        concept_uri=_URI,
                        attribute_name="ssn",
                        is_pii=True,
                    )
                )
            ],
        )
    assert exc.value.error_code == ErrorCode.RESOURCE_NOT_FOUND
    assert "AddAttribute" in exc.value.detail


def test_update_attribute_metadata_accepts_committed_staged_and_same_batch(tmp_path: Path) -> None:
    """UpdateAttributeMetadata succeeds when attr is committed, previously staged, or in batch."""
    ctx = _setup_ctx(tmp_path, with_committed_attr=True)

    # 1. Committed attribute
    res1 = coord_propose_ontology_delta(
        ctx,
        [
            ClientAdditiveOp(
                op=UpdateAttributeMetadata(
                    concept_uri=_URI, attribute_name="committed_col", is_pii=True
                )
            )
        ],
    )
    assert res1.staged_count == 1

    # 2. Previously staged attribute via AddAttribute + later UpdateAttributeMetadata
    res2 = coord_propose_ontology_delta(
        ctx,
        [ClientAdditiveOp(op=AddAttribute(concept_uri=_URI, attribute=_attr("prior_staged")))],
    )
    assert res2.staged_count == 1
    res3 = coord_propose_ontology_delta(
        ctx,
        [
            ClientAdditiveOp(
                op=UpdateAttributeMetadata(
                    concept_uri=_URI, attribute_name="prior_staged", is_pii=True
                )
            )
        ],
    )
    assert res3.staged_count == 1

    # 3. Same-batch AddConcept / AddAttribute even if UpdateAttributeMetadata appears before AddAttribute
    res4 = coord_propose_ontology_delta(
        ctx,
        [
            ClientAdditiveOp(
                op=UpdateAttributeMetadata(
                    concept_uri="urn:opendv:ehr:Visit", attribute_name="batch_attr", is_pii=False
                )
            ),
            ClientAdditiveOp(
                op=AddConcept(
                    concept_uri="urn:opendv:ehr:Visit",
                    concept_name="Visit",
                    attributes=[_attr("batch_attr")],
                )
            ),
        ],
    )
    assert res4.staged_count == 2

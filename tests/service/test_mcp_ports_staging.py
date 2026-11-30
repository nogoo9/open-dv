"""Regression tests for M3-2 batch candidate staging and corrupt project lease recovery."""

from __future__ import annotations

from pathlib import Path

import pytest

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.ontology_deltas import AddConcept
from opendv.models.project import RevisionMetadata, StagedCandidateSpec
from opendv.models.project_spi import ArtifactKind
from opendv.models.wire_dtos_discovery import ClientAdditiveOp, ProjectInitReq
from opendv.service._mcp_ports import list_all_project_artifacts, stage_candidate_writes
from opendv.service._mcp_tools import coord_propose_ontology_delta
from opendv.service.app_service import OpenDVService
from opendv.service.mcp_broker import JobMcpBroker
from opendv.service.workflows._harness_factory import acquire_project_job_lease


def _make_service(tmp_path: Path) -> OpenDVService:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return OpenDVService(workspace_root=ws, state_dir=tmp_path / "state")


def test_coord_propose_ontology_delta_same_batch_duplicate_ops(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="proj-dup", domain_namespace="finance"))
        broker = JobMcpBroker(
            project_id="proj-dup",
            run_id="run-dup-1",
            project_service=svc.project_service,
            runtime_store=svc.runtime_store,
        )
        op_fresh = ClientAdditiveOp(
            op=AddConcept(
                concept_uri="urn:opendv:test:invoice",
                concept_name="Invoice",
                description="Commercial invoice.",
            )
        )

        resp = coord_propose_ontology_delta(broker.context, [op_fresh, op_fresh, op_fresh])
        assert resp.staged_count == 3
        assert len(resp.candidate_ids) == 3
        assert len(set(resp.candidate_ids)) == 1

        all_revs = list_all_project_artifacts(
            svc.project_service,
            "proj-dup",
            kind=ArtifactKind.STAGED_CANDIDATE,
            is_active_only=False,
        )
        assert len(all_revs) == 3
        assert [r.is_active for r in all_revs] == [False, False, True]
        assert all_revs[0].parent_rev_id is None
        assert all_revs[1].parent_rev_id == all_revs[0].revision_id
        assert all_revs[2].parent_rev_id == all_revs[1].revision_id

        # Subsequent call re-stages cleanly against the active revision
        resp2 = coord_propose_ontology_delta(broker.context, [op_fresh])
        assert resp2.staged_count == 1
        all_revs_after = list_all_project_artifacts(
            svc.project_service,
            "proj-dup",
            kind=ArtifactKind.STAGED_CANDIDATE,
            is_active_only=False,
        )
        assert len(all_revs_after) == 4
        assert all_revs_after[-1].is_active is True
        assert all_revs_after[-1].parent_rev_id == all_revs[2].revision_id
    finally:
        svc.close()


def test_stage_candidate_writes_rejects_same_batch_cross_key_conflict(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="proj-conflict", domain_namespace="finance"))
        spec1 = StagedCandidateSpec(
            candidate_id="CAND-a",
            concept_name="Alpha",
            concept_uri="urn:opendv:test:alpha",
            grounding_path="PATH_B2",
            status="QUARANTINED",
        )
        spec2 = StagedCandidateSpec(
            candidate_id="CAND-b",
            concept_name="Beta",
            concept_uri="urn:opendv:test:beta",
            grounding_path="PATH_B2",
            status="QUARANTINED",
        )
        meta = RevisionMetadata(actor="agent", reason="AddConcept")
        with pytest.raises(OpenDVError) as exc_info:
            stage_candidate_writes(
                svc.project_service,
                "proj-conflict",
                run_id="run-1",
                wave_id="wave-1",
                staged_records=[
                    ("rev-shared", "CAND-a", spec1, meta),
                    ("rev-shared", "CAND-b", spec2, meta),
                ],
            )
        assert exc_info.value.error_code == ErrorCode.REVISION_CONFLICT
    finally:
        svc.close()


def test_service_facade_force_release_and_delete_corrupt_project(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="proj-corrupt", domain_namespace="finance"))
        lease = acquire_project_job_lease(
            svc.project_service,
            "proj-corrupt",
            "run-corrupt",
            harness_provider="gemini",
            step="step6",
        )
        db_path = svc.project_service._projects_root / "proj-corrupt" / "project.sqlite"
        for ext in ("-wal", "-shm"):
            Path(f"{db_path}{ext}").unlink(missing_ok=True)
        db_path.write_bytes(b"NOT_A_VALID_SQLITE_DATABASE")

        assert len(svc.list_leases("proj-corrupt")) == 1
        rel = svc.force_release_lease(
            "proj-corrupt", lease_key=lease.lease_key, reason="recover"
        )
        assert rel.released is True
        assert rel.audit_revision_id is None
        assert rel.lease_fence_epoch == 0
        assert svc.list_leases("proj-corrupt") == []

        svc.delete_project("proj-corrupt", allow_corrupt=True)
        assert svc.list_projects() == []
    finally:
        svc.close()

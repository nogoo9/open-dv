"""Phase-4 FastAPI REST route parity tests for approved_scan_pages and steward_control."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from opendv.api.server import create_app
from opendv.models import ErrorCode, ProjectInitReq, SourceAttachReq
from opendv.models.ontology_deltas import AddConcept
from opendv.service.app_service import OpenDVService
from opendv.service.workflows._discovery_run import Step4CoordinatorOutput
from tests.helpers import DeterministicMockHarness, InMemoryKeyringBackend, MockTurnScript

REPO_ROOT = Path(__file__).resolve().parents[2]
BENCHMARK_PDF = REPO_ROOT / "data" / "public_am" / "am_custody_and_voting_guide.pdf"


def _make_svc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, harness: Any = None
) -> OpenDVService:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OPENDV_HOME", str(ws / ".opendv"))
    monkeypatch.setenv("LOCALAPPDATA", str(state_dir))
    monkeypatch.setenv("XDG_DATA_HOME", str(state_dir))
    monkeypatch.setenv("OPENDV_WORKSPACE_ROOTS", str(ws))
    return OpenDVService(
        ws,
        state_dir=state_dir / "opendv",
        harness=harness,
        keyring_backend=InMemoryKeyringBackend(),
    )


def test_api_post_ontology_ground_forwards_approved_scan_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POST /api/v1/ontology/ground forwards HttpOntologyGroundReq.approved_scan_pages into OntologyGroundReq."""
    svc = _make_svc(tmp_path, monkeypatch)
    pdf_copy = svc.workspace_root / BENCHMARK_PDF.name
    pdf_copy.write_bytes(BENCHMARK_PDF.read_bytes())
    app = create_app(service=svc)

    with TestClient(app) as client:
        r_unapproved = client.post(
            "/api/v1/ontology/ground",
            json={
                "doc_paths": [BENCHMARK_PDF.name],
                "approved_scan_pages": {},
            },
        )
        assert r_unapproved.status_code == 200, r_unapproved.text
        doc_unapp = r_unapproved.json()["documents"][0]
        assert doc_unapp["readiness_status"] == "PARTIAL_SCAN_UNAPPROVED"
        assert 4 in doc_unapp["unapproved_scan_pages"]

        r_approved = client.post(
            "/api/v1/ontology/ground",
            json={
                "doc_paths": [BENCHMARK_PDF.name],
                "approved_scan_pages": {BENCHMARK_PDF.name: [4]},
            },
        )
        assert r_approved.status_code == 200, r_approved.text
        doc_app = r_approved.json()["documents"][0]
        assert doc_app["readiness_status"] == "READY"
        assert doc_app["unapproved_scan_pages"] == []


def test_api_post_ontology_construct_forwards_steward_control(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POST /api/v1/projects/{id}/ontology/construct enforces steward_control across all/structural/off."""
    high_structural_op = AddConcept(
        concept_uri="urn:ibor:PortfolioSleeve",
        concept_name="PortfolioSleeve",
        description="Portfolio sleeve entity proposed during discovery.",
        key_authority_tier="TIER_2_ENTERPRISE_SOR",
    )
    harness = DeterministicMockHarness(
        selector=lambda _req: MockTurnScript(
            structured_output=Step4CoordinatorOutput(
                proposed_ops=[high_structural_op.model_dump(mode="json")],
                clarification_questions=[],
                staged_candidate_ids=[],
                summary="Done.",
            )
        )
    )
    svc = _make_svc(tmp_path, monkeypatch, harness=harness)
    csv_path = svc.workspace_root / "accounts.csv"
    csv_path.write_text(
        "account_id,account_name,status\nACC1,Alpha,OPEN\nACC2,Beta,CLOSED\n",
        encoding="utf-8",
    )

    for pid in ("api-sc", "api-sc-all"):
        svc.init_project(ProjectInitReq(project_id=pid, domain_namespace="ibor"))
        svc.attach_source(pid, SourceAttachReq(kind="csv", uri_or_filename=str(csv_path)))

    app = create_app(service=svc)

    with TestClient(app) as client:
        def _wait_run(pid: str, run_id: str, expected_status: str) -> dict[str, Any]:
            for _ in range(100):
                st = client.get(f"/api/v1/projects/{pid}/ontology/runs/{run_id}").json()
                if st["status"] in ("COMPLETED", "FAILED", "HOLD_CHECKPOINTED", "UNCERTIFIED_DRAFT"):
                    assert st["status"] == expected_status, st
                    return dict(st)
                time.sleep(0.05)
            raise AssertionError(f"Timed out waiting for run {run_id}")

        # Default omitted -> "structural" completes in one pass
        r_def = client.post("/api/v1/projects/api-sc/ontology/construct", json={})
        assert r_def.status_code == 202, r_def.text
        _wait_run("api-sc", r_def.json()["run_id"], "COMPLETED")

        for level in ("structural", "off"):
            resp = client.post(
                "/api/v1/projects/api-sc/ontology/construct",
                json={"steward_control": level},
            )
            assert resp.status_code == 202, resp.text
            _wait_run("api-sc", resp.json()["run_id"], "COMPLETED")

        # steward_control="all" holds mid-run on HIGH_STRUCTURAL AddConcept and records steward_control="all"
        r_all = client.post(
            "/api/v1/projects/api-sc-all/ontology/construct",
            json={"steward_control": "all"},
        )
        assert r_all.status_code == 202, r_all.text
        all_run_id = r_all.json()["run_id"]
        _wait_run("api-sc-all", all_run_id, "HOLD_CHECKPOINTED")
        ckpts = svc.runtime_store.list_run_states("api-sc-all", "run_checkpoint", run_id=all_run_id)
        assert ckpts and json.loads(ckpts[-1].payload_json)["resume_payload"]["steward_control"] == "all"

        # Invalid value fails validation with SYNTAX_INVALID_ARGUMENT
        r_bad = client.post(
            "/api/v1/projects/api-sc/ontology/construct",
            json={"steward_control": "bogus"},
        )
        assert r_bad.status_code == 400
        assert r_bad.json()["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value

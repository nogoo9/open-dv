"""Phase-4 FastAPI REST route parity tests for approved_scan_pages and steward_control."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from opendv.api.server import create_app
from opendv.models import ErrorCode, OntologyGroundReq, ProjectInitReq, SourceAttachReq
from opendv.models.wire_dtos_discovery import OntologyConstructReq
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

    captured_reqs: list[OntologyGroundReq] = []
    orig_ground = svc.ground_ontology

    async def _wrapped_ground(
        req: OntologyGroundReq,
        *,
        fibo_pack_bytes: bytes | None = None,
        glossary_bytes: bytes | None = None,
    ) -> Any:
        captured_reqs.append(req)
        return await orig_ground(req, fibo_pack_bytes=fibo_pack_bytes, glossary_bytes=glossary_bytes)

    monkeypatch.setattr(svc, "ground_ontology", _wrapped_ground)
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
        assert captured_reqs[-1].approved_scan_pages == {}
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
        assert captured_reqs[-1].approved_scan_pages == {BENCHMARK_PDF.name: [4]}
        doc_app = r_approved.json()["documents"][0]
        assert doc_app["readiness_status"] == "READY"
        assert doc_app["unapproved_scan_pages"] == []


def test_api_post_ontology_construct_forwards_steward_control(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POST /api/v1/projects/{id}/ontology/construct forwards OntologyConstructReq.steward_control."""
    harness = DeterministicMockHarness(
        selector=lambda _req: MockTurnScript(
            structured_output=Step4CoordinatorOutput(
                proposed_ops=[],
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

    svc.init_project(ProjectInitReq(project_id="api-sc", domain_namespace="ibor"))
    svc.attach_source("api-sc", SourceAttachReq(kind="csv", uri_or_filename=str(csv_path)))

    captured_reqs: list[OntologyConstructReq] = []
    orig_start = svc.start_ontology_construction

    async def _wrapped_start(
        project_id: str,
        req: OntologyConstructReq | None = None,
        *,
        run_id: str | None = None,
    ) -> Any:
        assert req is not None
        captured_reqs.append(req)
        return await orig_start(project_id, req, run_id=run_id)

    monkeypatch.setattr(svc, "start_ontology_construction", _wrapped_start)
    app = create_app(service=svc)

    with TestClient(app) as client:
        # Default omitted -> "structural"
        r_def = client.post("/api/v1/projects/api-sc/ontology/construct", json={})
        assert r_def.status_code == 202, r_def.text
        assert captured_reqs[-1].steward_control == "structural"

        # Wait via run polling so lease releases and verify COMPLETED (never mask FAILED)
        def _wait_run(run_id: str) -> None:
            for _ in range(100):
                st = client.get(f"/api/v1/projects/api-sc/ontology/runs/{run_id}").json()
                if st["status"] in ("COMPLETED", "FAILED", "HOLD_CHECKPOINTED", "UNCERTIFIED_DRAFT"):
                    assert st["status"] == "COMPLETED", st
                    return
                time.sleep(0.05)
            raise AssertionError(f"Timed out waiting for run {run_id}")

        _wait_run(r_def.json()["run_id"])

        for level in ("structural", "all", "off"):
            resp = client.post(
                "/api/v1/projects/api-sc/ontology/construct",
                json={"steward_control": level},
            )
            assert resp.status_code == 202, resp.text
            assert captured_reqs[-1].steward_control == level
            _wait_run(resp.json()["run_id"])

        # Invalid value fails validation with SYNTAX_INVALID_ARGUMENT
        r_bad = client.post(
            "/api/v1/projects/api-sc/ontology/construct",
            json={"steward_control": "bogus"},
        )
        assert r_bad.status_code == 400
        assert r_bad.json()["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value

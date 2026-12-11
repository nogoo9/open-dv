"""Phase-5 REST API tests for HttpOntologyGroundReq, sidecar_paths, and /glossary/* routes."""

from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from opendv.agents import AgentTurnRequest, AgentTurnResult
from opendv.agents.ports import RunEventSink, ScoutToolDispatcher
from opendv.api.server import create_app
from opendv.models import (
    ColumnProfile,
    ConnectorConfigPayload,
    ErrorCode,
    GroundingRequest,
    OntologyGroundReq,
    ProjectInitReq,
    SourceAttachReq,
    SourceProfile,
    TableProfile,
)
from opendv.models.grounding import ColumnEvidence, GroundingPolicy, TableEvidence
from opendv.models.grounding_packets import BootstrapDraftOutput, BootstrapTermItem
from opendv.models.grounding_spi import TableRerankResult
from opendv.service._glossary_store import get_staged_glossary_draft
from opendv.service.app_service import OpenDVService
from opendv.service.workflows._discovery_source_ops import commit_source_mutation


class _FakeGlossaryHarness:
    """Minimal AgentHarnessPort supporting Phase-A bootstrap and Phase-B Step-4 completion."""

    provider_name = "agy"

    def __init__(self, *, fail_bootstrap: bool = False) -> None:
        self.fail_bootstrap = fail_bootstrap

    async def probe_readiness(self) -> Any:
        return None

    async def run_turn(
        self,
        request: AgentTurnRequest,
        *,
        event_sink: RunEventSink | None = None,
        scout_dispatcher: ScoutToolDispatcher | None = None,
    ) -> AgentTurnResult:
        _ = (event_sink, scout_dispatcher)
        if request.agent_id == "glossary-bootstrapper":
            if self.fail_bootstrap:
                raise RuntimeError("budget paused")
            out = BootstrapDraftOutput(
                terms=[
                    BootstrapTermItem(
                        term_id="widget",
                        label="Widget",
                        definition="Manufactured widget entity.",
                        kind="entity",
                        aliases=["widget_id", "widgets"],
                    ),
                    BootstrapTermItem(
                        term_id="widget_code",
                        label="Widget Code",
                        definition="Business code identifying a widget.",
                        kind="identifier",
                        identifies="widget",
                        aliases=["widget_code"],
                    ),
                ]
            )
            return AgentTurnResult(
                agent_id=request.agent_id,
                provider="agy",
                model_id="fake-model",
                text_output=out.model_dump_json(),
                structured_output=out.model_dump(mode="json"),
                turns_used=1,
            )
        if request.agent_id == "grounding-reranker" or request.output_schema is TableRerankResult:
            assignments: list[dict[str, Any]] = []
            json_lines = [ln for ln in request.prompt.splitlines() if ln.strip().startswith("{")]
            if json_lines:
                payload = json.loads(json_lines[0])
                for col_item in payload.get("columns", []):
                    assignments.append(
                        {
                            "column_name": col_item["column_name"],
                            "table_id": col_item.get("table_id") or "t",
                            "signature_id": col_item.get("signature_id"),
                            "selected_index": None,
                            "abstain": True,
                            "confidence": 0.0,
                            "rationale": "Deterministic rerank abstain in mock",
                        }
                    )
            rerank_out = TableRerankResult.model_validate({"assignments": assignments})
            return AgentTurnResult(
                agent_id=request.agent_id,
                provider="agy",
                model_id="fake-model",
                text_output=rerank_out.model_dump_json(),
                structured_output=rerank_out.model_dump(mode="json"),
                turns_used=1,
            )
        return AgentTurnResult(
            agent_id=request.agent_id,
            provider="agy",
            model_id="fake-model",
            text_output="{}",
            structured_output={
                "proposed_ops": [],
                "clarification_questions": [],
                "staged_candidate_ids": [],
                "summary": "Phase B complete",
            },
            turns_used=1,
        )


def _make_svc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: Any = None) -> OpenDVService:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    local_app = tmp_path / "localapp"
    local_app.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OPENDV_HOME", str(ws / ".opendv"))
    monkeypatch.setenv("LOCALAPPDATA", str(local_app))
    monkeypatch.setenv("XDG_DATA_HOME", str(local_app))
    monkeypatch.setenv("OPENDV_WORKSPACE_ROOTS", str(ws))
    return OpenDVService(ws, state_dir=local_app / "opendv", harness=harness)


def _sample_ground_req(num_tables: int = 1, cols_per_table: int = 1) -> GroundingRequest:
    tables: list[TableEvidence] = []
    for t_idx in range(num_tables):
        cols = [
            ColumnEvidence(
                column_name=f"col_{c_idx}" if not (t_idx == 0 and c_idx == 0) else "cusip",
                data_type="VARCHAR",
                is_pk=c_idx == 0,
            )
            for c_idx in range(cols_per_table)
        ]
        tables.append(TableEvidence(table_id=f"t_{t_idx}", table_name=f"tbl_{t_idx}", columns=cols))
    return GroundingRequest(
        tables=tables,
        policy=GroundingPolicy(mode="deterministic_only", skip_reason="http_bounds_test"),
    )


def _sample_table_profile(tid: str, tname: str, col_names: list[str]) -> TableProfile:
    return TableProfile(
        table_id=tid,
        table_name=tname,
        row_count_est=10,
        columns=[
            ColumnProfile(
                col_name=c,
                sql_type="VARCHAR",
                nullable=False,
                is_pk=i == 0,
                pk_ord=1 if i == 0 else None,
                null_ratio=0.0,
                distinct_count_est=10,
                sample_values=["A", "B"],
            )
            for i, c in enumerate(col_names)
        ],
    )


@pytest.mark.asyncio
async def test_http_ground_enforces_50_tables_500_cols_while_local_allows_51(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = _make_svc(tmp_path, monkeypatch)
    app = create_app(service=svc)
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as ac:
        # 51 tables on body.request -> 400 SYNTAX_INVALID_ARGUMENT
        r_51_req = await ac.post(
            "/api/v1/ontology/ground",
            json={"request": _sample_ground_req(num_tables=51, cols_per_table=1).model_dump(mode="json")},
        )
        assert r_51_req.status_code == 400
        assert r_51_req.json()["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value

        # 501 columns across 2 tables on body.request -> 400 SYNTAX_INVALID_ARGUMENT
        r_501_req = await ac.post(
            "/api/v1/ontology/ground",
            json={"request": _sample_ground_req(num_tables=2, cols_per_table=251).model_dump(mode="json")},
        )
        assert r_501_req.status_code == 400
        assert r_501_req.json()["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value

    # Project with 51 tables: local service succeeds, HTTP route rejects 400
    proj = svc.init_project(ProjectInitReq(project_id="http-51", domain_namespace="am"))
    commit_source_mutation(
        svc.project_service,
        project_id=proj.project_id,
        source_id="src_51",
        kind="csv",
        uri_or_filename="mem://51.csv",
        binary_sha256="a" * 64,
        cfg=ConnectorConfigPayload(
            adapter_id="csv", display_name="csv", uri_or_path="mem://51.csv", options={}
        ),
        status="READY_OFFLINE",
        profile=SourceProfile(
            source_id="src_51",
            schema_fingerprint="b" * 64,
            table_count=51,
            tables=[_sample_table_profile(f"t_{i}", f"tbl_{i}", ["cusip"]) for i in range(51)],
        ),
        doc_map=None,
        tables_index=[],
        approved_scan_pages=[],
        req_wave_id=None,
        reason="test_setup_51",
    )
    local_ok = await svc.ground_ontology(
        OntologyGroundReq(
            project_id=proj.project_id,
            policy=GroundingPolicy(mode="deterministic_only", skip_reason="local_51_ok"),
        )
    )
    assert len(local_ok.tables) == 51

    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as ac:
        r_51_proj = await ac.post(
            "/api/v1/ontology/ground",
            json={
                "project_id": proj.project_id,
                "policy": {"mode": "deterministic_only", "skip_reason": "http_51_reject"},
            },
        )
        assert r_51_proj.status_code == 400
        assert r_51_proj.json()["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value

        # Project with 2 tables and 501 total columns -> 400
        svc.init_project(ProjectInitReq(project_id="http-501", domain_namespace="am"))
        commit_source_mutation(
            svc.project_service,
            project_id="http-501",
            source_id="src_501",
            kind="csv",
            uri_or_filename="mem://501.csv",
            binary_sha256="c" * 64,
            cfg=ConnectorConfigPayload(
                adapter_id="csv", display_name="csv", uri_or_path="mem://501.csv", options={}
            ),
            status="READY_OFFLINE",
            profile=SourceProfile(
                source_id="src_501",
                schema_fingerprint="d" * 64,
                table_count=2,
                tables=[
                    _sample_table_profile(f"tc_{i}", f"tblc_{i}", [f"col_{j}" for j in range(251)])
                    for i in range(2)
                ],
            ),
            doc_map=None,
            tables_index=[],
            approved_scan_pages=[],
            req_wave_id=None,
            reason="test_setup_501",
        )
        r_501_proj = await ac.post(
            "/api/v1/ontology/ground",
            json={"project_id": "http-501"},
        )
        assert r_501_proj.status_code == 400
        assert r_501_proj.json()["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value


@pytest.mark.asyncio
async def test_attach_source_enforces_workspace_path_on_sidecar_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = _make_svc(tmp_path, monkeypatch)
    monkeypatch.delenv("OPENDV_WORKSPACE_ROOTS", raising=False)
    svc.init_project(ProjectInitReq(project_id="sidecar-sec", domain_namespace="am"))
    app = create_app(service=svc)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://example.test") as ac:
        resp = await ac.post(
            "/api/v1/projects/sidecar-sec/sources",
            json={
                "kind": "databricks_uc",
                "uri_or_filename": "uc://cat.sch",
                "sidecar_paths": ["/etc/passwd"],
            },
            headers={"host": "api.example.test"},
        )
        assert resp.status_code == 403
        assert resp.json()["error_code"] == ErrorCode.LOOPBACK_ORIGIN_FORBIDDEN.value


@pytest.mark.asyncio
async def test_glossary_rest_routes_lifecycle_guards_and_async_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = _FakeGlossaryHarness()
    svc = _make_svc(tmp_path, monkeypatch, harness=harness)
    app = create_app(service=svc)
    transport = httpx.ASGITransport(app=app)

    svc.init_project(
        ProjectInitReq(project_id="g-rest", domain_namespace="mfg", domain_mode="arbitrary")
    )
    (svc.workspace_root / "widgets.csv").write_text(
        "widget_id,widget_code\n1,W-1\n", encoding="utf-8"
    )
    svc.attach_source(
        "g-rest",
        SourceAttachReq(kind="csv", uri_or_filename="widgets.csv"),
    )

    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as ac:
        # 1. Active lease blocks /glossary/bootstrap -> 409 PROJECT_JOB_ACTIVE
        svc.runtime_store.claim_lease(
            "g-rest",
            lease_key="active_job_lease:g-rest",
            lease_kind="active_job_lease",
            target_id=None,
            holder_run_id="run4-busy",
            holder_pid=os.getpid(),
            process_start_ts=0,
            host_id="local-test",
            ttl_seconds=300,
        )
        r_busy = await ac.post(
            "/api/v1/projects/g-rest/ontology/glossary/bootstrap",
            json={"mode": "cold_start"},
        )
        assert r_busy.status_code == 409
        assert r_busy.json()["error_code"] == ErrorCode.PROJECT_JOB_ACTIVE.value
        svc.runtime_store.release_lease(
            "g-rest", lease_key="active_job_lease:g-rest", holder_run_id="run4-busy"
        )

        # 2. Bootstrap cold_start -> 200 GlossaryDraftBundle
        r_boot = await ac.post(
            "/api/v1/projects/g-rest/ontology/glossary/bootstrap",
            json={"mode": "cold_start"},
        )
        assert r_boot.status_code == 200
        draft = r_boot.json()
        draft_sha = draft["draft_sha256"]

        # 3. Approve > 8 MiB draft_yaml -> 400 SYNTAX_INVALID_ARGUMENT
        oversized = "version: 1\nterms:\n  t:\n    label: T\n    definition: " + ("x" * (8 * 1024 * 1024 + 64))
        r_big = await ac.post(
            "/api/v1/projects/g-rest/ontology/glossary/approve",
            json={
                "draft_yaml": oversized,
                "expected_draft_sha256": draft_sha,
                "approved_by": "steward",
            },
        )
        assert r_big.status_code == 400
        assert r_big.json()["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value

        # 4. If-Match mismatch / empty / weak-empty / wildcard on reject & approve -> 409 REVISION_CONFLICT
        for bad_etag in ['"deadbeef"', 'W/""', 'w/""', '""', "   ", '"*"', "*"]:
            r_ifm_rej = await ac.post(
                "/api/v1/projects/g-rest/ontology/glossary/reject",
                json={"expected_draft_sha256": draft_sha, "feedback": "Needs more terms."},
                headers={"If-Match": bad_etag},
            )
            assert r_ifm_rej.status_code == 409
            assert r_ifm_rej.json()["error_code"] == ErrorCode.REVISION_CONFLICT.value

            r_ifm_app = await ac.post(
                "/api/v1/projects/g-rest/ontology/glossary/approve",
                json={"expected_draft_sha256": draft_sha, "approved_by": "steward"},
                headers={"If-Match": bad_etag},
            )
            assert r_ifm_app.status_code == 409
            assert r_ifm_app.json()["error_code"] == ErrorCode.REVISION_CONFLICT.value

        # 5. Valid reject -> 200 REJECTED
        r_rej = await ac.post(
            "/api/v1/projects/g-rest/ontology/glossary/reject",
            json={"expected_draft_sha256": draft_sha, "feedback": "Please refine widget code."},
            headers={"If-Match": f'"{draft_sha}"'},
        )
        assert r_rej.status_code == 200
        assert r_rej.json()["approval_status"] == "REJECTED"

        # 6. Idle approve (no paused run) -> 200 with resumed_run_id=None
        r_app_idle = await ac.post(
            "/api/v1/projects/g-rest/ontology/glossary/approve",
            json={"expected_draft_sha256": draft_sha, "approved_by": "steward"},
            headers={"If-Match": draft_sha},
        )
        assert r_app_idle.status_code == 200
        app_idle_json = r_app_idle.json()
        assert app_idle_json["resumed_run_id"] is None
        assert app_idle_json["pinned_revision"]["rev_key"] == "v0001"
        v1_sha = app_idle_json["pinned_revision"]["glossary_sha256"]

        # 7. Wave-2 additive_patch bootstrap -> 200 GlossaryPatchProposal
        r_patch = await ac.post(
            "/api/v1/projects/g-rest/ontology/glossary/bootstrap",
            json={"mode": "additive_patch"},
        )
        assert r_patch.status_code == 200
        patch_json = r_patch.json()
        assert "patch_sha256" in patch_json

        # 8. Start Step-4 construct on fresh arbitrary project -> HOLD_CHECKPOINTED (glossary_approval)
        svc.init_project(
            ProjectInitReq(project_id="g-resume", domain_namespace="mfg", domain_mode="arbitrary")
        )
        svc.attach_source(
            "g-resume",
            SourceAttachReq(kind="csv", uri_or_filename="widgets.csv"),
        )
        r_c = await ac.post("/api/v1/projects/g-resume/ontology/construct", json={})
        assert r_c.status_code == 202
        rid = r_c.json()["run_id"]
        for _ in range(50):
            st = (await ac.get(f"/api/v1/projects/g-resume/ontology/runs/{rid}")).json()
            if st["status"] == "HOLD_CHECKPOINTED":
                break
            await asyncio.sleep(0.05)
        assert st["status"] == "HOLD_CHECKPOINTED"
        assert st["phase"] == "glossary_approval"

        staged_draft = get_staged_glossary_draft(svc.project_service, "g-resume")
        assert staged_draft is not None
        hold_draft_sha = staged_draft.draft_sha256

        # Approve while paused -> 202 with resumed_run_id, background Phase B completes!
        r_app_resume = await ac.post(
            "/api/v1/projects/g-resume/ontology/glossary/approve",
            json={"expected_draft_sha256": hold_draft_sha, "approved_by": "steward"},
            headers={"If-Match": hold_draft_sha},
        )
        assert r_app_resume.status_code == 202
        res_json = r_app_resume.json()
        assert res_json["resumed_run_id"] == rid
        for _ in range(50):
            st2 = (await ac.get(f"/api/v1/projects/g-resume/ontology/runs/{rid}")).json()
            if st2["status"] in ("COMPLETED", "FAILED", "HOLD_CHECKPOINTED", "UNCERTIFIED_DRAFT"):
                break
            await asyncio.sleep(0.05)
        assert st2["status"] == "COMPLETED"

        # 9. Confirm imported_unverified after bundle export + import -> v0002
        bun = await ac.get("/api/v1/projects/g-rest/bundle?mode=core_project_state")
        assert bun.status_code == 200
        imp = await ac.post(
            "/api/v1/projects/import",
            files={"file": ("g-rest.opendv.zip", bun.content, "application/zip")},
            data={"conflict": "rename"},
        )
        assert imp.status_code == 200
        for bad_etag in ['"deadbeef"', 'W/""', '""', "   ", '"*"', "*"]:
            r_ifm_conf = await ac.post(
                "/api/v1/projects/g-rest-copy/ontology/glossary/confirm",
                json={"expected_glossary_sha256": v1_sha, "confirmed_by": "local_lead"},
                headers={"If-Match": bad_etag},
            )
            assert r_ifm_conf.status_code == 409
            assert r_ifm_conf.json()["error_code"] == ErrorCode.REVISION_CONFLICT.value

        r_conf = await ac.post(
            "/api/v1/projects/g-rest-copy/ontology/glossary/confirm",
            json={"expected_glossary_sha256": v1_sha, "confirmed_by": "local_lead"},
            headers={"If-Match": f'W/"{v1_sha}"'},
        )
        assert r_conf.status_code == 200
        conf_json = r_conf.json()
        assert conf_json["provenance"] == "local_steward_pinned"
        assert conf_json["rev_key"] == "v0002"
        assert conf_json["glossary_sha256"] == v1_sha

    # 10. 202 UNCERTIFIED_DRAFT when Phase-A pauses on budget (real DeterministicMockHarness fault)
    from tests.helpers import DeterministicMockHarness, MockFaultSpec

    pause_svc = _make_svc(
        tmp_path,
        monkeypatch,
        harness=DeterministicMockHarness(
            fault=MockFaultSpec(
                raise_error_code=ErrorCode.UNCERTIFIED_DRAFT,
                raise_message="Phase A paused at shard_0",
            )
        ),
    )
    pause_transport = httpx.ASGITransport(app=create_app(service=pause_svc))
    try:
        async with httpx.AsyncClient(transport=pause_transport, base_url="http://127.0.0.1") as ac:
            r_pause = await ac.post(
                "/api/v1/projects/g-rest/ontology/glossary/bootstrap",
                json={"mode": "cold_start"},
            )
            assert r_pause.status_code == 202
            assert r_pause.json()["error_code"] == ErrorCode.UNCERTIFIED_DRAFT.value
            assert json.loads(r_pause.text)["error_code"] == ErrorCode.UNCERTIFIED_DRAFT.value
    finally:
        pause_svc.close()

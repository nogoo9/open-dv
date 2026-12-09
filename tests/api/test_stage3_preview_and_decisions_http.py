"""Phase 2 & 3 Stage 3 Layer-3 HTTP status, RFC 9457 error_code, OpenAPI, and SSE tests."""

from __future__ import annotations

from collections.abc import Sequence
import sqlite3
from pathlib import Path
from typing import Any, Literal

import httpx
import pytest

from opendv.api.server import create_app
from opendv.models import ProjectInitReq, SourceAttachReq
from opendv.models.diagnostics import ClarificationQuestion, HorizonOptionSpec
from opendv.models.json_hasher import sha256_jcs
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptAttribute,
    ConceptTableBinding,
    GraphAOntology,
)
from opendv.models.project import RevisionMetadata
from opendv.models.project_spi import ArtifactKind, ArtifactWriteOp, ProjectChangeSet, ProjectHeadUpdate
from opendv.models.vault_ir import (
    BusinessKeyPart,
    ColumnTriageEntry,
    DraftField,
    DraftHubSpec,
    DraftSatelliteSpec,
    DraftSourceBinding,
    DraftVaultIR,
)
from opendv.models.wire_dtos_discovery import RunStateResp
from opendv.models.wire_dtos_vault import (
    DraftPreviewRecord,
    HorizonCriticVerdict,
    SemanticCriticVerdict,
    VaultRunPreviewResp,
)
from opendv.models.modeling_decisions import ModelingDecisionsListResp, ProjectModelingDecision
from opendv.service.app_service import OpenDVService
from opendv.service.workflows._run_telemetry import record_run_state
from tests.api._api_test_helpers import wait_run_via_sse
from tests.api.test_visibility_routes import _seed_project
from tests.helpers import DeterministicMockHarness, MockTurnScript


def _run_state(rid: str, *, step: Literal["step4", "step6"], phase: str, attempt: int = 1, tokens: int = 100) -> RunStateResp:
    return RunStateResp(
        run_id=rid,
        project_id="proj-vis",
        step=step,
        status="RUNNING",
        policy="balanced",
        phase=phase,
        attempt=attempt,
        budget_turns_used=attempt,
        budget_tokens_used=tokens,
    )


def _account_draft(sid: str, tid: str, *, pending: Sequence[ClarificationQuestion] = (), defective: bool = False) -> DraftVaultIR:
    triage = [ColumnTriageEntry(table_id=tid, col_name="acct_id", disposition="MODELED", target_ref="hub_account")]
    sats: list[DraftSatelliteSpec] = []
    if not defective:
        sats.append(
            DraftSatelliteSpec(
                sat_name="sat_account_core",
                sat_kind="STANDARD",
                parent_name="hub_account",
                source_bindings=[DraftSourceBinding(source_id=sid, table_id=tid, col_mappings={"acct_name": "acct_name"})],
                attributes=[DraftField(name="acct_name", logical_type="UTF8_STRING", nullable=False, is_pii=False)],
            )
        )
        triage.append(ColumnTriageEntry(table_id=tid, col_name="acct_name", disposition="MODELED", target_ref="sat_account_core"))
    return DraftVaultIR(
        project_id="proj-http-s3",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[
            DraftHubSpec(
                hub_name="hub_account",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[BusinessKeyPart(table_id=tid, col_name="acct_id", source_id=sid, key_tier="TIER_1_GLOBAL_STANDARD", bkcc_value="CORE")],
                source_bindings=[DraftSourceBinding(source_id=sid, table_id=tid, col_mappings={"acct_id": "acct_id"})],
            )
        ],
        satellites=sats,
        column_triage=triage,
        pending_clarifications=list(pending),
    )


def _seed_account_http_project(tmp_path: Path, harness: DeterministicMockHarness) -> tuple[OpenDVService, str, str]:
    ws = tmp_path / "ws_http_s3"
    ws.mkdir(parents=True, exist_ok=True)
    db_file = ws / "retail.db"
    with sqlite3.connect(db_file) as conn:
        conn.execute("CREATE TABLE accounts (acct_id TEXT PRIMARY KEY, acct_name TEXT)")
        conn.executemany("INSERT INTO accounts VALUES (?, ?)", [("A-1", "Alpha"), ("A-2", "Beta")])

    svc = OpenDVService(ws, state_dir=tmp_path / "state_http_s3", harness=harness)
    pid = "proj-http-s3"
    svc.init_project(ProjectInitReq(project_id=pid, domain_namespace="ibor"))
    src = svc.attach_source(pid, SourceAttachReq(kind="sqlite", uri_or_filename=str(db_file)))
    tid = svc.list_tables_index(pid)[0].table_id

    ont = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="ibor",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:ibor:Account",
                concept_name="Account",
                description="Account",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                attributes=[
                    ConceptAttribute(name="acct_id", logical_type="UTF8_STRING", sql_type_hint="VARCHAR", nullable=False, is_business_key=True, is_pii=False),
                    ConceptAttribute(name="acct_name", logical_type="UTF8_STRING", sql_type_hint="VARCHAR", nullable=False, is_business_key=False, is_pii=False),
                ],
                table_bindings=[
                    ConceptTableBinding(source_id=src.source_id, table_id=tid, col_name="acct_id"),
                    ConceptTableBinding(source_id=src.source_id, table_id=tid, col_name="acct_name"),
                ],
            )
        ],
    )
    ont_payload = ont.model_dump(mode="json")
    view = svc.project_service.get_project_view(pid)
    svc.project_service.commit_changeset(
        ProjectChangeSet(
            project_id=pid,
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="ont-http-1",
                    kind=ArtifactKind.ONTOLOGY,
                    key="default",
                    wave_id=view.open_wave_id,
                    content_sha256=sha256_jcs(ont_payload),
                    payload=ont_payload,
                    metadata=RevisionMetadata(actor="human", reason="seed http s3"),
                )
            ],
            project_updates=ProjectHeadUpdate(active_ontology_rev_id="ont-http-1"),
        )
    )
    return svc, src.source_id, tid


def test_p2_http_run_preview_lifecycle_and_filters(tmp_path: Path) -> None:
    """GET /runs/{rid}/preview enforces 404 RFC 9457 guards and 200 envelope + query param binding."""
    svc, client, _ = _seed_project(tmp_path)
    try:
        record_run_state(svc.runtime_store, "proj-vis", _run_state("run-step4", step="step4", phase="phase_b_discovery", attempt=0, tokens=0))
        record_run_state(svc.runtime_store, "proj-vis", _run_state("run-step6-pre", step="step6", phase="synthesis"))
        for rid in ("run-missing", "run-step4", "run-step6-pre"):
            r_404 = client.get(f"/api/v1/projects/proj-vis/runs/{rid}/preview")
            assert r_404.status_code == 404 and r_404.json()["error_code"] == "RESOURCE_NOT_FOUND"

        ir = svc.get_vault_ir("proj-vis")
        rec = DraftPreviewRecord(
            run_id="run-step6-pre", wave_number=1, attempt=1, max_attempts=3, energy_e=3,
            v1_v6_fail_count=1, v6b_fail_count=2, v7_score=None,
            certified_ir=ir.model_dump(mode="json"), updated_at="2026-01-01T00:00:00Z",
        )
        svc.runtime_store.upsert_draft_preview("proj-vis", "run-step6-pre", rec.model_dump_json(), updated_at=rec.updated_at)

        r_ok = client.get("/api/v1/projects/proj-vis/runs/run-step6-pre/preview")
        assert r_ok.status_code == 200
        parsed = VaultRunPreviewResp.model_validate(r_ok.json())
        assert parsed.is_preview is True and parsed.run_id == "run-step6-pre" and parsed.lineage.nodes and parsed.lineage.edges

        r_filt = client.get(
            "/api/v1/projects/proj-vis/runs/run-step6-pre/preview",
            params={"zone": "Z2", "q": "hub_customer", "limit": 1, "offset": 0, "focus_entity": "hub_customer"},
        )
        assert r_filt.status_code == 200
        filt_dto = VaultRunPreviewResp.model_validate(r_filt.json())
        assert [e.entity_name for e in filt_dto.entities] == ["hub_customer"] and filt_dto.page.limit == 1 and filt_dto.page.offset == 0

        r_paged = client.get("/api/v1/projects/proj-vis/runs/run-step6-pre/preview", params={"limit": 2, "offset": 1})
        assert r_paged.status_code == 200
        paged_dto = VaultRunPreviewResp.model_validate(r_paged.json())
        assert len(paged_dto.entities) <= 2 and paged_dto.page.offset == 1
    finally:
        svc.close()


def test_p2_openapi_includes_modeling_progress_and_preview_schemas(tmp_path: Path) -> None:
    """Verify /openapi.json registers ModelingProgressPayload (no status), preview, and decisions routes/DTOs."""
    svc, client, _ = _seed_project(tmp_path)
    try:
        r_spec = client.get("/openapi.json")
        assert r_spec.status_code == 200
        openapi = r_spec.json()
        schemas = openapi["components"]["schemas"]

        mp_props = schemas["ModelingProgressPayload"]["properties"]
        assert "status" not in mp_props and {"decision_overflow_dropped", "refresh_preview"}.issubset(mp_props)

        assert "get" in openapi["paths"]["/api/v1/projects/{project_id}/runs/{rid}/preview"]
        assert {"get", "post"}.issubset(openapi["paths"]["/api/v1/projects/{project_id}/decisions"])
        assert "patch" in openapi["paths"]["/api/v1/projects/{project_id}/decisions/{decision_id}"]
        for schema_name in (
            "ModelingProgressPayload", "VaultRunPreviewResp", "VaultPreviewLineage",
            "ProjectModelingDecision", "ModelingDecisionCreateReq", "ModelingDecisionPatchReq", "ModelingDecisionsListResp",
        ):
            assert schema_name in schemas
    finally:
        svc.close()


def test_p3_http_decisions_crud_validation_and_error_codes(tmp_path: Path) -> None:
    """Verify GET/POST/PATCH /decisions HTTP status codes, envelopes, and RFC 9457 error_code mappings."""
    svc, client, _ = _seed_project(tmp_path)
    try:
        r_empty = client.get("/api/v1/projects/proj-vis/decisions")
        assert r_empty.status_code == 200
        empty_dto = ModelingDecisionsListResp.model_validate(r_empty.json())
        assert empty_dto.items == [] and empty_dto.token_budget_cap == 1_500

        r_create = client.post(
            "/api/v1/projects/proj-vis/decisions",
            json={
                "title": "Customer key scope",
                "custom_direction": "Use cust_id for hub_customer across sources.",
                "rationale": "Master customer ID consistency.",
                "risk_category": "business_key",
                "scope_entities": ["hub_customer"],
            },
        )
        assert r_create.status_code == 201
        created = ProjectModelingDecision.model_validate(r_create.json())
        assert created.status == "ACTIVE" and created.origin == "manual_steward"

        r_rev = client.patch(
            f"/api/v1/projects/proj-vis/decisions/{created.decision_id}",
            json={"action": "revise", "custom_direction": "Use composite cust_id + bkcc for hub_customer.", "scope_entities": ["hub_customer"]},
        )
        assert r_rev.status_code == 200
        revised = ProjectModelingDecision.model_validate(r_rev.json())
        assert revised.decision_id != created.decision_id and revised.status == "ACTIVE"

        r_sup = client.get("/api/v1/projects/proj-vis/decisions?status=SUPERSEDED")
        assert r_sup.status_code == 200
        assert [d["decision_id"] for d in r_sup.json()["items"]] == [created.decision_id]
        assert r_sup.json()["items"][0]["superseded_by"] == revised.decision_id

        error_cases: list[tuple[str, str, dict[str, Any], int, str]] = [
            ("post", "/api/v1/projects/proj-vis/decisions", {"title": "Placeholder leak", "custom_direction": "Map [REDACTED_EMAIL] directly."}, 422, "REDACTED_PLACEHOLDER_LEAK"),
            ("post", "/api/v1/projects/proj-vis/decisions", {"title": "Raw PII leak", "custom_direction": "Send alerts to alice@example.com."}, 400, "SYNTAX_INVALID_ARGUMENT"),
            ("patch", f"/api/v1/projects/proj-vis/decisions/{created.decision_id}", {"action": "revoke"}, 409, "REVISION_CONFLICT"),
            ("patch", "/api/v1/projects/proj-vis/decisions/dec-not-found", {"action": "revoke"}, 404, "RESOURCE_NOT_FOUND"),
        ]
        for method, url, payload, exp_status, exp_code in error_cases:
            r_err = getattr(client, method)(url, json=payload)
            assert r_err.status_code == exp_status and r_err.json()["error_code"] == exp_code
    finally:
        svc.close()


@pytest.mark.asyncio
async def test_p3_http_batched_hold_decisions_sse_v6b_waiver_and_uncertified_horizon(tmp_path: Path) -> None:
    """Verify step6_hold batch POST /runs/{rid}/decisions, SSE framing, V6b waiver link, and UNCERTIFIED_DRAFT horizon steer."""
    q_opt = ClarificationQuestion(
        question_id="q-batch-opt", concept_name="Account", title="Confirm Account BK strategy",
        prompt="Choose shared vs source-scoped BK.", sample_rows=["A-1"], impact_if_locked="Locks hub_account BK.",
        recommended_answer="opt_shared", scope_entities=["hub_account"],
        options=[HorizonOptionSpec(option_id="opt_shared", label="Lock shared account_id", description="Use acct_id globally.", implications="Locks BK across waves.")],
    )
    q_txt = ClarificationQuestion(
        question_id="q-batch-txt", concept_name="Account", title="Confirm Account satellite granularity",
        prompt="Specify satellite split preference.", sample_rows=["Alpha"], impact_if_locked="Shapes sat_account_core.", scope_entities=["sat_account_core"],
    )
    state_flags = {"phase": "hold_once", "tid": "", "sid": ""}

    def _selector(req: object) -> MockTurnScript:
        aid = getattr(req, "agent_id", "")
        if aid == "ship-vault":
            if state_flags["phase"] == "hold_once":
                state_flags["phase"] = "clean"
                return MockTurnScript(structured_output=_account_draft(state_flags["sid"], state_flags["tid"], pending=[q_opt, q_txt]))
            return MockTurnScript(structured_output=_account_draft(state_flags["sid"], state_flags["tid"], defective=(state_flags["phase"] == "defective")))
        if aid == "dv-semantic-critic":
            return MockTurnScript(structured_output=SemanticCriticVerdict(score=96))
        return MockTurnScript(structured_output=HorizonCriticVerdict(score=93, classification="REASONABLY_STABLE"))

    harness = DeterministicMockHarness(selector=_selector)
    svc, sid, tid = _seed_account_http_project(tmp_path, harness)
    state_flags["sid"], state_flags["tid"] = sid, tid
    try:
        app = create_app(svc)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8420") as client:
            r_start = await client.post("/api/v1/projects/proj-http-s3/runs", json={"policy": "balanced"})
            assert r_start.status_code == 202
            rid = r_start.json()["run_id"]
            frames_1 = await wait_run_via_sse(client, f"/api/v1/projects/proj-http-s3/runs/{rid}/events")
            assert any(f.get("event") == "STAGE_UPDATE" for f in frames_1) and any(f.get("event") == "HOLD_CHECKPOINTED" for f in frames_1)

            r_st1 = await client.get(f"/api/v1/projects/proj-http-s3/runs/{rid}")
            assert r_st1.status_code == 200 and r_st1.json()["status"] == "HOLD_CHECKPOINTED"
            assert {q["question_id"] for q in r_st1.json()["pending_questions"]} == {"q-batch-opt", "q-batch-txt"}
            last_seq_1 = int(r_st1.json()["last_seq"])

            r_batch = await client.post(
                f"/api/v1/projects/proj-http-s3/runs/{rid}/decisions",
                json={"answers": {"q-batch-opt": "opt_shared", "q-batch-txt": "Keep standard satellite single-table layout"}},
            )
            assert r_batch.status_code == 202
            frames_2 = await wait_run_via_sse(client, f"/api/v1/projects/proj-http-s3/runs/{rid}/events?since_seq={last_seq_1}")
            assert any(f.get("event") == "STAGE_UPDATE" for f in frames_2) and any(f.get("event") == "RUN_COMPLETED" for f in frames_2)
            assert (await client.get(f"/api/v1/projects/proj-http-s3/runs/{rid}")).json()["status"] == "COMPLETED"

            r_decs = await client.get("/api/v1/projects/proj-http-s3/decisions?status=ACTIVE")
            assert r_decs.status_code == 200
            by_qid = {d["question_id"]: d for d in r_decs.json()["items"]}
            assert set(by_qid) == {"q-batch-opt", "q-batch-txt"}
            assert by_qid["q-batch-opt"]["origin"] == "synthesis_interrupt" and by_qid["q-batch-opt"]["selected_option_id"] == "opt_shared"
            assert by_qid["q-batch-txt"]["custom_direction"] == "Keep standard satellite single-table layout"

            linked_did = by_qid["q-batch-txt"]["decision_id"]
            r_waiv = await client.post(
                "/api/v1/projects/proj-http-s3/vault/waivers",
                json={"waiver_id": "WAIV-http-s3", "rule_id": "DV-AP-005", "entity_name": "sat_account_core", "rationale": "Steward confirmed single satellite.", "linked_decision_ids": [linked_did]},
            )
            assert r_waiv.status_code == 200
            waiv_body = r_waiv.json()
            assert waiv_body["linked_decision_ids"] == [linked_did]
            linked_row = next(d for d in (await client.get("/api/v1/projects/proj-http-s3/decisions")).json()["items"] if d["decision_id"] == linked_did)
            assert linked_row["linked_waiver_ids"] == [waiv_body["waiver_id"]]

            state_flags["phase"] = "defective"
            r_unc = await client.post("/api/v1/projects/proj-http-s3/runs", json={"policy": "balanced"})
            assert r_unc.status_code == 202
            rid_unc = r_unc.json()["run_id"]
            await wait_run_via_sse(client, f"/api/v1/projects/proj-http-s3/runs/{rid_unc}/events")
            r_unc_st = await client.get(f"/api/v1/projects/proj-http-s3/runs/{rid_unc}")
            assert r_unc_st.status_code == 200 and r_unc_st.json()["status"] == "UNCERTIFIED_DRAFT"

            state_flags["phase"] = "clean"
            r_hor = await client.post(f"/api/v1/projects/proj-http-s3/runs/{rid_unc}/horizon", json={"action": "steer", "notes": "Complete triage and certify"})
            assert r_hor.status_code == 202
            hor_frames = await wait_run_via_sse(client, f"/api/v1/projects/proj-http-s3/runs/{rid_unc}/events?since_seq={int(r_unc_st.json()['last_seq'])}")
            assert any(f.get("event") == "STAGE_UPDATE" for f in hor_frames) and any(f.get("event") == "RUN_COMPLETED" for f in hor_frames)
            assert (await client.get(f"/api/v1/projects/proj-http-s3/runs/{rid_unc}")).json()["status"] == "COMPLETED"
    finally:
        svc.close()

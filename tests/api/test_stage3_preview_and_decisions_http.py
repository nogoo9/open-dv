"""Phase 2 Stage 3 HTTP preview route and OpenAPI schema contract tests."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import httpx
import pytest

from opendv.api.server import create_app
from opendv.models import ProjectInitReq, SourceAttachReq
from opendv.models.diagnostics import ClarificationQuestion, HorizonOptionSpec
from opendv.models.json_hasher import sha256_jcs
from opendv.models.modeling_decisions import (
    ModelingDecisionsListResp,
    ProjectModelingDecision,
)
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptAttribute,
    ConceptTableBinding,
    GraphAOntology,
)
from opendv.models.project import RevisionMetadata
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    ProjectHeadUpdate,
)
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
from opendv.service.app_service import OpenDVService
from opendv.service.workflows._run_telemetry import record_run_state
from tests.api._api_test_helpers import wait_run_via_sse
from tests.api.test_visibility_routes import _seed_project
from tests.helpers import DeterministicMockHarness, MockTurnScript


def test_p2_http_run_preview_lifecycle_and_filters(tmp_path: Path) -> None:
    """GET /runs/{rid}/preview enforces 404 guards pre-L1 / unknown / step4 and 200 post-L1."""
    svc, client, _ = _seed_project(tmp_path)
    try:
        # 1. Unknown run_id -> 404 RESOURCE_NOT_FOUND
        r_unknown = client.get("/api/v1/projects/proj-vis/runs/run-missing/preview")
        assert r_unknown.status_code == 404
        assert r_unknown.json()["error_code"] == "RESOURCE_NOT_FOUND"

        # 2. Non-step6 (step4) run -> 404 RESOURCE_NOT_FOUND
        record_run_state(
            svc.runtime_store,
            "proj-vis",
            RunStateResp(
                run_id="run-step4",
                project_id="proj-vis",
                step="step4",
                status="RUNNING",
                policy="balanced",
                phase="phase_b_discovery",
                attempt=0,
                budget_turns_used=0,
                budget_tokens_used=0,
            ),
        )
        r_step4 = client.get("/api/v1/projects/proj-vis/runs/run-step4/preview")
        assert r_step4.status_code == 404
        assert r_step4.json()["error_code"] == "RESOURCE_NOT_FOUND"

        # 3. Step 6 run before Attempt 1 L1 -> 404 RESOURCE_NOT_FOUND
        record_run_state(
            svc.runtime_store,
            "proj-vis",
            RunStateResp(
                run_id="run-step6-pre",
                project_id="proj-vis",
                step="step6",
                status="RUNNING",
                policy="balanced",
                phase="synthesis",
                attempt=1,
                budget_turns_used=1,
                budget_tokens_used=100,
            ),
        )
        r_pre_l1 = client.get("/api/v1/projects/proj-vis/runs/run-step6-pre/preview")
        assert r_pre_l1.status_code == 404
        assert r_pre_l1.json()["error_code"] == "RESOURCE_NOT_FOUND"

        # 4. After Attempt 1 preview upsert -> 200 VaultRunPreviewResp + VaultPreviewLineage
        ir = svc.get_vault_ir("proj-vis")
        rec = DraftPreviewRecord(
            run_id="run-step6-pre",
            wave_number=1,
            attempt=1,
            max_attempts=3,
            energy_e=3,
            v1_v6_fail_count=1,
            v6b_fail_count=2,
            v7_score=None,
            certified_ir=ir.model_dump(mode="json"),
            updated_at="2026-01-01T00:00:00Z",
        )
        svc.runtime_store.upsert_draft_preview(
            "proj-vis",
            "run-step6-pre",
            rec.model_dump_json(),
            updated_at=rec.updated_at,
        )

        r_ok = client.get("/api/v1/projects/proj-vis/runs/run-step6-pre/preview")
        assert r_ok.status_code == 200
        parsed = VaultRunPreviewResp.model_validate(r_ok.json())
        assert parsed.is_preview is True
        assert parsed.run_id == "run-step6-pre"
        assert parsed.attempt == 1
        assert parsed.max_attempts == 3
        assert parsed.energy_e == 3
        assert parsed.v1_v6_fail_count == 1
        assert parsed.v6b_fail_count == 2
        assert parsed.v7_score is None
        assert parsed.lineage.focus_entity == "hub_customer"
        assert len(parsed.lineage.nodes) > 0
        assert len(parsed.lineage.edges) > 0
        assert sum(parsed.zone_counts.values()) == parsed.page.total

        # 5. Zone, search, focus_entity, and pagination query parameters
        r_filtered = client.get(
            "/api/v1/projects/proj-vis/runs/run-step6-pre/preview",
            params={
                "zone": "Z2",
                "q": "hub_customer",
                "limit": 1,
                "offset": 0,
                "focus_entity": "hub_customer",
            },
        )
        assert r_filtered.status_code == 200
        filt_dto = VaultRunPreviewResp.model_validate(r_filtered.json())
        assert [e.entity_name for e in filt_dto.entities] == ["hub_customer"]
        assert filt_dto.page.limit == 1
        assert filt_dto.page.offset == 0
        assert filt_dto.lineage.focus_entity == "hub_customer"

        r_paged = client.get(
            "/api/v1/projects/proj-vis/runs/run-step6-pre/preview",
            params={"limit": 2, "offset": 1},
        )
        assert r_paged.status_code == 200
        paged_dto = VaultRunPreviewResp.model_validate(r_paged.json())
        assert len(paged_dto.entities) <= 2
        assert paged_dto.page.offset == 1
    finally:
        svc.close()


def test_p2_openapi_includes_modeling_progress_and_preview_schemas(tmp_path: Path) -> None:
    """Verify /openapi.json registers ModelingProgressPayload (no status) and preview route/DTOs."""
    svc, client, _ = _seed_project(tmp_path)
    try:
        r_spec = client.get("/openapi.json")
        assert r_spec.status_code == 200
        openapi = r_spec.json()

        schemas = openapi["components"]["schemas"]
        assert "ModelingProgressPayload" in schemas
        assert "VaultRunPreviewResp" in schemas
        assert "VaultPreviewLineage" in schemas

        mp_props = schemas["ModelingProgressPayload"]["properties"]
        assert "status" not in mp_props
        assert "decision_overflow_dropped" in mp_props
        assert "refresh_preview" in mp_props

        preview_path = "/api/v1/projects/{project_id}/runs/{rid}/preview"
        assert preview_path in openapi["paths"]
        assert "get" in openapi["paths"][preview_path]
        decisions_path = "/api/v1/projects/{project_id}/decisions"
        decision_detail_path = "/api/v1/projects/{project_id}/decisions/{decision_id}"
        assert {"get", "post"}.issubset(openapi["paths"][decisions_path])
        assert "patch" in openapi["paths"][decision_detail_path]
        for schema_name in (
            "ProjectModelingDecision",
            "ModelingDecisionCreateReq",
            "ModelingDecisionPatchReq",
            "ModelingDecisionsListResp",
        ):
            assert schema_name in schemas
    finally:
        svc.close()


def test_p3_http_decisions_crud_validation_and_error_codes(tmp_path: Path) -> None:
    """Verify GET/POST/PATCH /decisions HTTP status codes and 422/404/409 error contracts."""
    svc, client, _ = _seed_project(tmp_path)
    try:
        # 1. Empty initial GET -> 200
        r_empty = client.get("/api/v1/projects/proj-vis/decisions")
        assert r_empty.status_code == 200
        parsed_empty = ModelingDecisionsListResp.model_validate(r_empty.json())
        assert parsed_empty.items == []
        assert parsed_empty.token_budget_cap == 1_500

        # 2. POST valid decision -> 201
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
        assert created.status == "ACTIVE"
        assert created.origin == "manual_steward"

        # 3. POST redacted placeholder leak -> 422 REDACTED_PLACEHOLDER_LEAK; raw PII -> 400
        r_leak = client.post(
            "/api/v1/projects/proj-vis/decisions",
            json={
                "title": "Placeholder leak",
                "custom_direction": "Map [REDACTED_EMAIL] directly to sat_customer_pii.",
            },
        )
        assert r_leak.status_code == 422
        assert r_leak.json()["error_code"] == "REDACTED_PLACEHOLDER_LEAK"

        r_pii = client.post(
            "/api/v1/projects/proj-vis/decisions",
            json={
                "title": "Raw PII leak",
                "custom_direction": "Send alerts to alice@example.com on mismatch.",
            },
        )
        assert r_pii.status_code == 400
        assert r_pii.json()["error_code"] == "SYNTAX_INVALID_ARGUMENT"

        # 4. PATCH revise -> 200 new ACTIVE + old SUPERSEDED; PATCH old -> 409; missing -> 404
        r_rev = client.patch(
            f"/api/v1/projects/proj-vis/decisions/{created.decision_id}",
            json={
                "action": "revise",
                "custom_direction": "Use composite cust_id + bkcc for hub_customer.",
                "scope_entities": ["hub_customer"],
            },
        )
        assert r_rev.status_code == 200
        revised = ProjectModelingDecision.model_validate(r_rev.json())
        assert revised.decision_id != created.decision_id
        assert revised.status == "ACTIVE"

        r_sup_list = client.get("/api/v1/projects/proj-vis/decisions?status=SUPERSEDED")
        assert r_sup_list.status_code == 200
        assert [d["decision_id"] for d in r_sup_list.json()["items"]] == [created.decision_id]
        assert r_sup_list.json()["items"][0]["superseded_by"] == revised.decision_id

        r_conflict = client.patch(
            f"/api/v1/projects/proj-vis/decisions/{created.decision_id}",
            json={"action": "revoke"},
        )
        assert r_conflict.status_code == 409
        assert r_conflict.json()["error_code"] == "REVISION_CONFLICT"

        r_missing = client.patch(
            "/api/v1/projects/proj-vis/decisions/dec-not-found",
            json={"action": "revoke"},
        )
        assert r_missing.status_code == 404
        assert r_missing.json()["error_code"] == "RESOURCE_NOT_FOUND"
    finally:
        svc.close()


@pytest.mark.asyncio
async def test_p3_http_batched_hold_decisions_sse_v6b_waiver_and_uncertified_horizon(
    tmp_path: Path,
) -> None:
    """Verify multi-card step6_hold batch POST /decisions, SSE STAGE_UPDATE, V6b linked_decision_ids, and UNCERTIFIED_DRAFT horizon steer."""
    ws = tmp_path / "ws_http_s3"
    ws.mkdir(parents=True, exist_ok=True)
    db_file = ws / "retail.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE accounts (acct_id TEXT PRIMARY KEY, acct_name TEXT)")
    conn.execute("INSERT INTO accounts VALUES ('A-1', 'Alpha')")
    conn.execute("INSERT INTO accounts VALUES ('A-2', 'Beta')")
    conn.commit()
    conn.close()

    # Probe source first using a temporary service or attach after init; build draft inside selector
    q_opt = ClarificationQuestion(
        question_id="q-batch-opt",
        concept_name="Account",
        title="Confirm Account BK strategy",
        prompt="Choose shared vs source-scoped BK for hub_account.",
        sample_rows=["A-1"],
        impact_if_locked="Locks hub_account BK.",
        recommended_answer="opt_shared",
        scope_entities=["hub_account"],
        options=[
            HorizonOptionSpec(
                option_id="opt_shared",
                label="Lock shared account_id",
                description="Use acct_id globally.",
                implications="Locks BK across waves.",
            )
        ],
    )
    q_txt = ClarificationQuestion(
        question_id="q-batch-txt",
        concept_name="Account",
        title="Confirm Account satellite granularity",
        prompt="Specify satellite split preference.",
        sample_rows=["Alpha"],
        impact_if_locked="Shapes sat_account_core.",
        scope_entities=["sat_account_core"],
    )

    state_flags = {"phase": "hold_once", "tid": "", "sid": ""}

    def _draft(pending: list[ClarificationQuestion] = ()) -> DraftVaultIR:  # type: ignore[assignment]
        sid, tid = state_flags["sid"], state_flags["tid"]
        return DraftVaultIR(
            project_id="proj-http-s3",
            ontology_version="1.0.0",
            wave_number=1,
            hubs=[
                DraftHubSpec(
                    hub_name="hub_account",
                    key_tier="TIER_1_GLOBAL_STANDARD",
                    business_keys=[
                        BusinessKeyPart(
                            table_id=tid,
                            col_name="acct_id",
                            source_id=sid,
                            key_tier="TIER_1_GLOBAL_STANDARD",
                            bkcc_value="CORE",
                        )
                    ],
                    source_bindings=[
                        DraftSourceBinding(
                            source_id=sid, table_id=tid, col_mappings={"acct_id": "acct_id"}
                        )
                    ],
                )
            ],
            satellites=[
                DraftSatelliteSpec(
                    sat_name="sat_account_core",
                    sat_kind="STANDARD",
                    parent_name="hub_account",
                    source_bindings=[
                        DraftSourceBinding(
                            source_id=sid, table_id=tid, col_mappings={"acct_name": "acct_name"}
                        )
                    ],
                    attributes=[
                        DraftField(
                            name="acct_name",
                            logical_type="UTF8_STRING",
                            nullable=False,
                            is_pii=False,
                        )
                    ],
                )
            ],
            column_triage=[
                ColumnTriageEntry(
                    table_id=tid, col_name="acct_id", disposition="MODELED", target_ref="hub_account"
                ),
                ColumnTriageEntry(
                    table_id=tid,
                    col_name="acct_name",
                    disposition="MODELED",
                    target_ref="sat_account_core",
                ),
            ],
            pending_clarifications=list(pending),
        )

    def _defective_draft() -> DraftVaultIR:
        d = _draft([])
        # Omit sat_account_core + acct_name triage -> V1 DV-STR-005 failure -> UNCERTIFIED_DRAFT on repeat cycle
        return d.model_copy(update={"satellites": [], "column_triage": d.column_triage[:1]})

    def _selector(req: object) -> MockTurnScript:
        aid = getattr(req, "agent_id", "")
        if aid == "ship-vault":
            if state_flags["phase"] == "hold_once":
                state_flags["phase"] = "clean"
                return MockTurnScript(structured_output=_draft([q_opt, q_txt]))
            if state_flags["phase"] == "defective":
                return MockTurnScript(structured_output=_defective_draft())
            return MockTurnScript(structured_output=_draft([]))
        if aid == "dv-semantic-critic":
            return MockTurnScript(structured_output=SemanticCriticVerdict(score=96))
        return MockTurnScript(
            structured_output=HorizonCriticVerdict(score=93, classification="REASONABLY_STABLE")
        )

    harness = DeterministicMockHarness(selector=_selector)
    svc = OpenDVService(ws, state_dir=tmp_path / "state_http_s3", harness=harness)
    try:
        svc.init_project(ProjectInitReq(project_id="proj-http-s3", domain_namespace="ibor"))
        src = svc.attach_source(
            "proj-http-s3", SourceAttachReq(kind="sqlite", uri_or_filename=str(db_file))
        )
        tid = svc.list_tables_index("proj-http-s3")[0].table_id
        state_flags["sid"] = src.source_id
        state_flags["tid"] = tid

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
                        ConceptAttribute(
                            name="acct_id",
                            logical_type="UTF8_STRING",
                            sql_type_hint="VARCHAR",
                            nullable=False,
                            is_business_key=True,
                            is_pii=False,
                        ),
                        ConceptAttribute(
                            name="acct_name",
                            logical_type="UTF8_STRING",
                            sql_type_hint="VARCHAR",
                            nullable=False,
                            is_business_key=False,
                            is_pii=False,
                        ),
                    ],
                    table_bindings=[
                        ConceptTableBinding(source_id=src.source_id, table_id=tid, col_name="acct_id"),
                        ConceptTableBinding(
                            source_id=src.source_id, table_id=tid, col_name="acct_name"
                        ),
                    ],
                )
            ],
        )
        ont_payload = ont.model_dump(mode="json")
        view = svc.project_service.get_project_view("proj-http-s3")
        svc.project_service.commit_changeset(
            ProjectChangeSet(
                project_id="proj-http-s3",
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

        app = create_app(svc)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8420",
        ) as client:
            # 1. Start balanced build -> streams STAGE_UPDATE + HOLD_CHECKPOINTED with 2 questions
            r_start = await client.post(
                "/api/v1/projects/proj-http-s3/runs", json={"policy": "balanced"}
            )
            assert r_start.status_code == 202
            rid = r_start.json()["run_id"]
            frames_1 = await wait_run_via_sse(
                client, f"/api/v1/projects/proj-http-s3/runs/{rid}/events"
            )
            stage_frames_1 = [f for f in frames_1 if f.get("event") == "STAGE_UPDATE"]
            assert stage_frames_1
            assert any(
                f.get("event") == "HOLD_CHECKPOINTED" for f in frames_1
            )
            r_st1 = await client.get(f"/api/v1/projects/proj-http-s3/runs/{rid}")
            assert r_st1.status_code == 200
            assert r_st1.json()["status"] == "HOLD_CHECKPOINTED"
            assert {q["question_id"] for q in r_st1.json()["pending_questions"]} == {
                "q-batch-opt",
                "q-batch-txt",
            }
            last_seq_1 = int(r_st1.json()["last_seq"])

            # 2. Multi-card step6_hold batch submit via POST /runs/{rid}/decisions -> persists 2 ACTIVE decisions
            r_batch = await client.post(
                f"/api/v1/projects/proj-http-s3/runs/{rid}/decisions",
                json={
                    "answers": {
                        "q-batch-opt": "opt_shared",
                        "q-batch-txt": "Keep standard satellite single-table layout",
                    }
                },
            )
            assert r_batch.status_code == 202
            frames_2 = await wait_run_via_sse(
                client, f"/api/v1/projects/proj-http-s3/runs/{rid}/events?since_seq={last_seq_1}"
            )
            assert any(f.get("event") == "STAGE_UPDATE" for f in frames_2)
            assert any(f.get("event") == "RUN_COMPLETED" for f in frames_2)
            r_st2 = await client.get(f"/api/v1/projects/proj-http-s3/runs/{rid}")
            assert r_st2.status_code == 200 and r_st2.json()["status"] == "COMPLETED"

            r_decs = await client.get("/api/v1/projects/proj-http-s3/decisions?status=ACTIVE")
            assert r_decs.status_code == 200
            dec_items = r_decs.json()["items"]
            by_qid = {d["question_id"]: d for d in dec_items}
            assert set(by_qid) == {"q-batch-opt", "q-batch-txt"}
            assert by_qid["q-batch-opt"]["origin"] == "synthesis_interrupt"
            assert by_qid["q-batch-opt"]["selected_option_id"] == "opt_shared"
            assert (
                by_qid["q-batch-txt"]["custom_direction"]
                == "Keep standard satellite single-table layout"
            )

            # 3. V6b waiver submit with linked_decision_ids records bi-directional linkage
            linked_did = by_qid["q-batch-txt"]["decision_id"]
            r_waiv = await client.post(
                "/api/v1/projects/proj-http-s3/vault/waivers",
                json={
                    "waiver_id": "WAIV-http-s3",
                    "rule_id": "DV-AP-005",
                    "entity_name": "sat_account_core",
                    "rationale": "Steward confirmed single satellite matches domain model.",
                    "linked_decision_ids": [linked_did],
                },
            )
            assert r_waiv.status_code == 200
            waiv_body = r_waiv.json()
            assert waiv_body["linked_decision_ids"] == [linked_did]
            r_decs_after_w = await client.get("/api/v1/projects/proj-http-s3/decisions")
            linked_row = next(
                d for d in r_decs_after_w.json()["items"] if d["decision_id"] == linked_did
            )
            assert linked_row["linked_waiver_ids"] == [waiv_body["waiver_id"]]

            # 4. UNCERTIFIED_DRAFT Horizon steering still works cleanly
            state_flags["phase"] = "defective"
            r_uncert_start = await client.post(
                "/api/v1/projects/proj-http-s3/runs", json={"policy": "balanced"}
            )
            assert r_uncert_start.status_code == 202
            rid_uncert = r_uncert_start.json()["run_id"]
            await wait_run_via_sse(
                client, f"/api/v1/projects/proj-http-s3/runs/{rid_uncert}/events"
            )
            r_uncert_st = await client.get(f"/api/v1/projects/proj-http-s3/runs/{rid_uncert}")
            assert r_uncert_st.status_code == 200
            assert r_uncert_st.json()["status"] == "UNCERTIFIED_DRAFT"
            uncert_seq = int(r_uncert_st.json()["last_seq"])

            state_flags["phase"] = "clean"
            r_hor = await client.post(
                f"/api/v1/projects/proj-http-s3/runs/{rid_uncert}/horizon",
                json={"action": "steer", "notes": "Complete triage and certify"},
            )
            assert r_hor.status_code == 202
            hor_frames = await wait_run_via_sse(
                client,
                f"/api/v1/projects/proj-http-s3/runs/{rid_uncert}/events?since_seq={uncert_seq}",
            )
            assert any(f.get("event") == "STAGE_UPDATE" for f in hor_frames)
            assert any(f.get("event") == "RUN_COMPLETED" for f in hor_frames)
            r_hor_st = await client.get(f"/api/v1/projects/proj-http-s3/runs/{rid_uncert}")
            assert r_hor_st.status_code == 200
            assert r_hor_st.json()["status"] == "COMPLETED"
    finally:
        svc.close()

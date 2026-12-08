"""Phase 2 Stage 3 HTTP preview route and OpenAPI schema contract tests."""

from __future__ import annotations

from pathlib import Path

from opendv.models.wire_dtos_discovery import RunStateResp
from opendv.models.wire_dtos_vault import DraftPreviewRecord, VaultRunPreviewResp
from opendv.service.workflows._run_telemetry import record_run_state
from tests.api.test_visibility_routes import _seed_project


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
    finally:
        svc.close()

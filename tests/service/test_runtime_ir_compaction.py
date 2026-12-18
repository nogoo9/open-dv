"""Tests for lightweight runtime IR snapshots, deduplicated blob fallback, and hydration."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opendv.api import create_app
from opendv.modeling._modeling_progress import serialize_draft_preview
from opendv.modeling.models import DVModelingResult
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import RunStreamEvent
from opendv.models.json_hasher import sha256_jcs
from opendv.models.project import ProjectSettingsSnapshot
from opendv.models.project_spi import ArtifactKind
from opendv.models.vault_ir import (
    BusinessKeyPart,
    DraftHubSpec,
    DraftSourceBinding,
    DraftVaultIR,
)
from opendv.models.vault_ir_certified import CertifiedHubSpec, CertifiedVaultIR
from opendv.models.wire_dtos_discovery import RunStateResp
from opendv.models.wire_dtos_vault import AttemptSnapshotSpec, DraftPreviewRecord
from opendv.project.stores.runtime_sqlite import SqliteRuntimeStore
from opendv.service.app_service import OpenDVService
from opendv.service.workflows._run_adapters import (
    ServiceRunCheckpointStore,
    ServiceRunEventSink,
)
from opendv.service.workflows._run_telemetry import (
    _resolve_artifact_kind,
    list_run_attempts,
    load_latest_run_state,
    record_run_state,
)
from opendv.service.workflows._runtime_ir_blobs import hydrate_draft_preview
from opendv.service.workflows._vault_requests import _build_draft_preview_callback
from opendv.service.workflows._vault_revisions import save_cegar_result
from opendv.service.workflows._vault_views import build_vault_run_preview


def _sample_draft(project_id: str) -> DraftVaultIR:
    return DraftVaultIR(
        project_id=project_id,
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[
            DraftHubSpec(
                hub_name="hub_customer",
                concept_uri="urn:opendv:Customer",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id="src-1:customers",
                        source_id="src-1",
                        col_name="customer_id",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="crm",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="src-1",
                        table_id="src-1:customers",
                        col_mappings={"customer_id": "customer_id"},
                    )
                ],
            )
        ],
    )


def _sample_cert(project_id: str) -> CertifiedVaultIR:
    return CertifiedVaultIR(
        project_id=project_id,
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[
            CertifiedHubSpec(
                hub_name="hub_customer",
                concept_uri="urn:opendv:Customer",
                key_tier="TIER_1_GLOBAL_STANDARD",
                is_planned_concept=True,
                business_keys=[
                    BusinessKeyPart(
                        table_id="src-1:customers",
                        source_id="src-1",
                        col_name="customer_id",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="crm",
                    )
                ],
            )
        ],
    )


def _run_state(project_id: str, run_id: str) -> RunStateResp:
    return RunStateResp(
        run_id=run_id,
        project_id=project_id,
        step="step6",
        status="RUNNING",
        policy="balanced",
        phase="gates",
        attempt=1,
        budget_turns_used=1,
        budget_tokens_used=100,
        last_seq=1,
    )


def test_attempt_snapshot_compaction_and_hydration_with_project_service(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    svc = OpenDVService(ws, state_dir=tmp_path / "state")
    pid, rid = "proj-compact", "run-compact-1"
    try:
        svc.project_service.init_project(pid, "general", ProjectSettingsSnapshot())
        record_run_state(svc.runtime_store, pid, _run_state(pid, rid))
        draft = _sample_draft(pid)
        draft_sha = sha256_jcs(draft.model_dump(mode="json"))
        ckpt = ServiceRunCheckpointStore(
            svc.runtime_store, pid, project_service=svc.project_service
        )
        ckpt.save_attempt_snapshot(
            rid, AttemptSnapshotSpec(attempt=1, ir_sha256="a" * 64, energy_e=3, draft_ir=draft)
        )
        ckpt.save_attempt_snapshot(
            rid, AttemptSnapshotSpec(attempt=2, ir_sha256="b" * 64, energy_e=0, draft_ir=draft)
        )

        # Raw runtime rows omit draft_ir and retain hash + summary metadata.
        raw_rows = svc.runtime_store.list_run_states(pid, "attempt_snapshot", run_id=rid)
        assert len(raw_rows) == 2
        compact_1 = AttemptSnapshotSpec.model_validate_json(raw_rows[0].payload_json)
        assert compact_1.draft_ir is None
        assert compact_1.ir_sha256 == "a" * 64
        assert compact_1.entity_counts["hubs"] == 1
        assert compact_1.summary_json["draft_ir_sha256"] == draft_sha

        # project.sqlite entity_blobs stores one deduplicated row and passes deep verify.
        db_path = svc.project_service.projects_root / pid / "project.sqlite"
        conn = sqlite3.connect(str(db_path))
        try:
            blob_count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM entity_blobs WHERE entity_sha256 = ?", (draft_sha,)
                ).fetchone()[0]
            )
            assert blob_count == 1
        finally:
            conn.close()
        assert svc.project_service.get_entity_blob(pid, draft_sha, deep_verify=True) is not None
        assert svc.project_service.verify_project(pid).ok

        # On-demand hydration restores draft_ir cleanly (both direct and via HTTP).
        compacted_only = list_run_attempts(
            svc.runtime_store, pid, rid, include_draft_ir=False
        )
        assert all(s.draft_ir is None for s in compacted_only)
        hydrated = list_run_attempts(
            svc.runtime_store, pid, rid, project_service=svc.project_service
        )
        assert [s.draft_ir for s in hydrated] == [draft, draft]

        client = TestClient(create_app(svc))
        resp = client.get(f"/api/v1/projects/{pid}/runs/{rid}/attempts")
        assert resp.status_code == 200
        body = [AttemptSnapshotSpec.model_validate(item) for item in resp.json()]
        assert [s.ir_sha256 for s in body] == ["a" * 64, "b" * 64]
        assert body[0].draft_ir == draft and body[0].entity_counts["hubs"] == 1

        # O(1) max_run_event_seq wiring + MCP kind aliases.
        sink = ServiceRunEventSink(svc.runtime_store, pid)
        sink.emit(
            RunStreamEvent(
                seq=1, run_id=rid, ts="2026-01-01T00:00:00Z",
                event_type="STAGE_UPDATE", step="step6", payload={},
            )
        )
        assert load_latest_run_state(svc.runtime_store, pid, rid).last_seq >= 1
        assert _resolve_artifact_kind("conformance_snapshot") == ArtifactKind.CONFORMANCE_SNAPSHOT
        assert _resolve_artifact_kind("mounted_contract") == ArtifactKind.MOUNTED_CONTRACT
    finally:
        svc.close()


def test_runtime_blob_fallback_deduplication_and_tamper_rejection(tmp_path: Path) -> None:
    rt = SqliteRuntimeStore(tmp_path / ".opendv")
    pid, rid = "proj-no-svc", "run-fb-1"
    record_run_state(rt, pid, _run_state(pid, rid))
    draft = _sample_draft(pid)
    draft_sha = sha256_jcs(draft.model_dump(mode="json"))

    ckpt = ServiceRunCheckpointStore(rt, pid)
    ckpt.save_attempt_snapshot(rid, AttemptSnapshotSpec(attempt=1, ir_sha256="c" * 64, draft_ir=draft))
    ckpt.save_attempt_snapshot(rid, AttemptSnapshotSpec(attempt=2, ir_sha256="d" * 64, draft_ir=draft))

    conn = sqlite3.connect(str(rt.db_path))
    try:
        blob_rows = int(
            conn.execute(
                "SELECT COUNT(*) FROM run_state_records "
                "WHERE project_id = ? AND run_id = ?",
                (pid, f"__ir_blob__:{draft_sha}"),
            ).fetchone()[0]
        )
        assert blob_rows == 1
    finally:
        conn.close()

    hydrated = list_run_attempts(rt, pid, rid)
    assert [s.draft_ir for s in hydrated] == [draft, draft]
    listed_states = rt.list_run_states(pid, "attempt_snapshot")
    assert all(not r.run_id.startswith("__ir_blob__:") for r in listed_states)

    # Preview fallback deduplication + tamper rejection.
    cert = _sample_cert(pid)
    preview_rec = serialize_draft_preview(
        run_id=rid, cert_ir=cert, wave_number=1, attempt=1, max_attempts=3
    )
    assert preview_rec.ir_sha256 is not None
    cb = _build_draft_preview_callback(rt, pid)
    cb(preview_rec)
    cb(preview_rec.model_copy(update={"attempt": 2}))

    raw_preview = rt.get_draft_preview(pid, rid)
    assert raw_preview is not None
    parsed_compact = DraftPreviewRecord.model_validate_json(raw_preview)
    assert parsed_compact.certified_ir is None
    assert parsed_compact.ir_sha256 == preview_rec.ir_sha256
    rehydrated_prev = hydrate_draft_preview(parsed_compact, rt, pid)
    assert rehydrated_prev.certified_ir == cert.model_dump(mode="json")

    conn = sqlite3.connect(str(rt.db_path))
    try:
        conn.execute(
            "UPDATE run_draft_previews SET payload_json = ? WHERE project_id = ? AND run_id = ?",
            ('{"tampered":true}', pid, f"__ir_blob__:{preview_rec.ir_sha256}"),
        )
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(OpenDVError) as exc_corrupt:
        hydrate_draft_preview(parsed_compact, rt, pid)
    assert exc_corrupt.value.error_code == ErrorCode.INTERNAL_SERVER_ERROR
    assert (exc_corrupt.value.context or {}).get("reason") == "runtime_ir_blob_corrupt"


def test_draft_preview_and_save_cegar_result_compaction(tmp_path: Path) -> None:
    ws = tmp_path / "ws2"
    ws.mkdir()
    svc = OpenDVService(ws, state_dir=tmp_path / "state2")
    pid, rid = "proj-prev-cmp", "run-prev-cmp"
    try:
        svc.project_service.init_project(pid, "general", ProjectSettingsSnapshot())
        record_run_state(svc.runtime_store, pid, _run_state(pid, rid))
        cert = _sample_cert(pid)
        draft = _sample_draft(pid)

        cb = _build_draft_preview_callback(
            svc.runtime_store, pid, project_service=svc.project_service
        )
        rec = serialize_draft_preview(
            run_id=rid, cert_ir=cert, wave_number=1, attempt=1, max_attempts=3, energy_e=2
        )
        cb(rec)
        raw_prev = svc.runtime_store.get_draft_preview(pid, rid)
        assert raw_prev is not None
        assert DraftPreviewRecord.model_validate_json(raw_prev).certified_ir is None

        preview = build_vault_run_preview(svc.project_service, svc.runtime_store, pid, rid)
        assert preview.is_preview is True
        assert any(e.entity_name == "hub_customer" for e in preview.entities)

        res = DVModelingResult(
            run_id=rid,
            status="CERTIFIED",
            next_action="READY_FOR_DOWNSTREAM",
            policy="balanced",
            wave_number=1,
            attempts_used=1,
            draft_ir=draft,
            certified_ir=cert,
            attempts=[AttemptSnapshotSpec(attempt=1, ir_sha256="e" * 64, draft_ir=draft)],
            preferences_sha256="0" * 64,
            modeling_guide_sha256="0" * 64,
        )
        save_cegar_result(
            svc.runtime_store, pid, rid, res, project_service=svc.project_service
        )
        cegar_rec = svc.runtime_store.get_run_state(pid, rid, "cegar_result")
        assert cegar_rec is not None
        loaded_res = DVModelingResult.model_validate_json(cegar_rec.payload_json)
        assert loaded_res.attempts[0].draft_ir is None
        assert loaded_res.attempts[0].entity_counts["hubs"] == 1
        assert svc.project_service.verify_project(pid).ok
    finally:
        svc.close()

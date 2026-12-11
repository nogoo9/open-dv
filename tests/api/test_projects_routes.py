"""API tests for M4 Step 21 project/wave/lease/verify routes, streaming, lifecycle, and M3 fixes."""

from __future__ import annotations

import asyncio
import io
import json
import sqlite3
import tempfile
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from opendv.api import create_app, export_openapi_schema
from opendv.api._tasks import RunTaskManager
from opendv.models import (
    ClarificationQuestion,
    ErrorCode,
    OntologyCommitReq,
    OpenDVError,
    ProjectInitReq,
    RevisionMetadata,
    SourceAttachReq,
    TargetManifest,
)
from opendv.models.json_hasher import sha256_jcs
from opendv.models.project_spi import ArtifactEnvelope, ArtifactKind
from opendv.models.wire_dtos_discovery import RunStateResp
from opendv.models.wire_dtos_vault import (
    HorizonCriticVerdict,
    SemanticCriticVerdict,
    VaultBuildReq,
)
from opendv.service.app_service import OpenDVService
from opendv.service.bundles.zip_guard import CHUNK_SIZE
from opendv.service.workflows._run_adapters import (
    acquire_project_job_lease,
    signal_run_preflight_ready,
)
from opendv.service.workflows._run_telemetry import record_run_state
from tests.api._api_test_helpers import (
    build_wave1_am_draft,
    build_wave1_commit_ops,
    build_wave2_am_draft,
    build_wave2_commit_ops,
    copy_public_am_wave1,
    copy_public_am_wave2,
    load_project_profiles,
    wait_run_via_sse,
)
from tests.helpers.archive_builder import ArchiveFixtureBuilder
from tests.helpers.mock_harness import DeterministicMockHarness, MockTurnScript


def _assert_problem(resp: httpx.Response, *, status: int, error_code: str) -> dict[str, Any]:
    assert resp.status_code == status
    assert resp.headers["content-type"].startswith("application/problem+json")
    body: dict[str, Any] = resp.json()
    assert body["status"] == status
    assert body["error_code"] == error_code
    return body


def _make_certified_svc(tmp_path: Path, project_id: str = "p-api-m4") -> OpenDVService:
    ws = tmp_path / "ws"
    copy_public_am_wave1(ws)

    def _sel(req: Any) -> MockTurnScript:
        if req.agent_id == "ship-vault":
            profs = load_project_profiles(svc, project_id)
            return MockTurnScript(structured_output=build_wave1_am_draft(project_id, "0.1.0", profs))
        if req.agent_id == "dv-semantic-critic":
            return MockTurnScript(
                structured_output=SemanticCriticVerdict(
                    score=95,
                    accepted_waiver_ids=["WAIV-AP004", "WAIV-AP004-NAV"],
                )
            )
        if req.agent_id == "dv-horizon-critic":
            return MockTurnScript(
                structured_output=HorizonCriticVerdict(score=93, classification="REASONABLY_STABLE")
            )
        return MockTurnScript(text_output="{}")

    svc = OpenDVService(ws, state_dir=tmp_path / "state", harness=DeterministicMockHarness(selector=_sel))
    proj = svc.init_project(ProjectInitReq(project_id=project_id, domain_namespace="asset_mgmt"))
    src_sql = svc.attach_source(
        project_id,
        SourceAttachReq(kind="sqlite", uri_or_filename="public_am/am_sec_treasury_ibor.sqlite"),
    )
    src_pq = svc.attach_source(
        project_id,
        SourceAttachReq(kind="parquet", uri_or_filename="public_am/am_esg_stewardship_proxy.parquet"),
    )
    src_md = svc.attach_source(
        project_id,
        SourceAttachReq(kind="markdown", uri_or_filename="public_am/am_stewardship_domain_notes.md"),
    )
    md_q = (
        svc.get_document_pages(project_id, src_md.source_id, page_start=1, page_end=1)[0]
        .masked_text.splitlines()[0]
        .strip()
    )
    svc.commit_ontology(
        project_id,
        OntologyCommitReq(
            operations=build_wave1_commit_ops(
                src_sql.source_id, src_pq.source_id, src_md.source_id, md_q
            ),  # type: ignore[arg-type]
            base_revision_id=proj.active_ontology_rev_id or "",
            rationale="Commit ontology for M4 API project routes test.",
        ),
    )
    return svc


@pytest.mark.asyncio
async def test_waves_seal_verify_and_vault_route_wave_scoping(tmp_path: Path) -> None:
    svc = _make_certified_svc(tmp_path)
    app = create_app(svc)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1:8420",
    ) as client:
        # 1. GET /waves and GET /waves/{wave_id} + 404 cases
        r_waves = await client.get("/api/v1/projects/p-api-m4/waves")
        assert r_waves.status_code == 200
        assert [w["wave_id"] for w in r_waves.json()] == ["wave-1"]

        r_w1 = await client.get("/api/v1/projects/p-api-m4/waves/wave-1")
        assert r_w1.status_code == 200
        assert r_w1.json()["wave"]["status"] == "OPEN"

        _assert_problem(
            await client.get("/api/v1/projects/p-api-m4/waves/wave-99"),
            status=404,
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
        _assert_problem(
            await client.get("/api/v1/projects/no-such/waves"),
            status=404,
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )

        # 2. Uncertified wave cannot be sealed -> 422 VERIFICATION_GATE_FAILED
        _assert_problem(
            await client.post("/api/v1/projects/p-api-m4/waves/wave-1/seal"),
            status=422,
            error_code=ErrorCode.VERIFICATION_GATE_FAILED,
        )

        # 3. VaultBuildReq(policy="fast", seal=True) fails upfront 422 BEFORE launching 202 task
        _assert_problem(
            await client.post(
                "/api/v1/projects/p-api-m4/runs",
                json={"policy": "fast", "seal": True},
            ),
            status=422,
            error_code=ErrorCode.VERIFICATION_GATE_FAILED,
        )
        assert (await client.get("/api/v1/projects/p-api-m4/runs?step=step6")).json() == []

        # 4. VaultBuildReq(policy="balanced", seal=True) completes and seals wave-1
        r_build = await client.post(
            "/api/v1/projects/p-api-m4/runs",
            json={"policy": "balanced", "wave_id": "wave-1", "seal": True},
        )
        assert r_build.status_code == 202
        rid = r_build.json()["run_id"]
        await wait_run_via_sse(client, f"/api/v1/projects/p-api-m4/runs/{rid}/events")

        r_proj = (await client.get("/api/v1/projects/p-api-m4")).json()
        assert r_proj["open_wave_id"] is None
        assert r_proj["latest_sealed_wave_id"] == "wave-1"

        # 5. Re-sealing or mutating sealed wave-1 -> 409 WAVE_SEALED
        _assert_problem(
            await client.post("/api/v1/projects/p-api-m4/waves/wave-1/seal"),
            status=409,
            error_code=ErrorCode.WAVE_SEALED,
        )
        _assert_problem(
            await client.post(
                "/api/v1/projects/p-api-m4/runs",
                json={"policy": "balanced", "wave_id": "wave-1"},
            ),
            status=409,
            error_code=ErrorCode.WAVE_SEALED,
        )

        # 6. Storage migrate without wave_id when no open wave -> 422 VERIFICATION_GATE_FAILED
        _assert_problem(
            await client.post(
                "/api/v1/projects/p-api-m4/storage/migrate",
                json={"target_id": "duckdb_local"},
            ),
            status=422,
            error_code=ErrorCode.VERIFICATION_GATE_FAILED,
        )

        # 7. Historical wave_id scoping on /vault/ir, /vault/verify, /storage/compile, /storage/migrate
        assert (
            await client.get("/api/v1/projects/p-api-m4/vault/ir?wave_id=wave-1")
        ).json()["wave_number"] == 1
        assert (
            await client.post("/api/v1/projects/p-api-m4/vault/verify?wave_id=wave-1")
        ).json()["passed"] is True
        r_comp = await client.post(
            "/api/v1/projects/p-api-m4/storage/compile",
            json={"target_id": "duckdb_local", "wave_id": "wave-1"},
        )
        assert r_comp.status_code == 200
        assert r_comp.json()["manifest"]["last_compiled_wave"] == 1

        r_mig = await client.post(
            "/api/v1/projects/p-api-m4/storage/migrate",
            json={"target_id": "duckdb_local", "wave_id": "wave-1"},
        )
        assert r_mig.status_code == 200 and r_mig.json()["verified"] is True

        # 8. POST /verify clean ok=True vs missing attachment ok=False
        r_ver = await client.post("/api/v1/projects/p-api-m4/verify")
        assert r_ver.status_code == 200
        assert r_ver.json()["ok"] is True
        assert r_ver.json()["integrity_ok"] is True

        # Delete a stored binary attachment to verify POST /verify flags ok=False
        att_dir = svc.opendv_home / "projects" / "p-api-m4" / "sources"
        for f in att_dir.rglob("*"):
            if f.is_file():
                f.unlink()
                break
        r_ver_bad = await client.post("/api/v1/projects/p-api-m4/verify")
        assert r_ver_bad.status_code == 200
        assert r_ver_bad.json()["ok"] is False
        assert r_ver_bad.json()["errors"]


@pytest.mark.asyncio
async def test_leases_corrupt_delete_streamed_bundle_and_doctor(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    svc = OpenDVService(ws, state_dir=tmp_path / "state")
    svc.init_project(ProjectInitReq(project_id="p-ops", domain_namespace="ibor"))

    # Attach > CHUNK_SIZE CSV so GET /bundle streams across multiple chunks
    big_csv = ws / "big.csv"
    big_csv.write_text(
        "id,payload\n" + "".join(f"{i},{'x' * 120}\n" for i in range(1500)),
        encoding="utf-8",
    )
    assert big_csv.stat().st_size > CHUNK_SIZE * 2
    svc.attach_source("p-ops", SourceAttachReq(kind="csv", uri_or_filename=str(big_csv)))

    app = create_app(svc)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1:8420",
    ) as client:
        # Streamed GET /bundle with Content-Disposition & Content-Length
        r_bundle = await client.get("/api/v1/projects/p-ops/bundle?mode=full_demo")
        assert r_bundle.status_code == 200
        assert "attachment; filename=" in r_bundle.headers["content-disposition"]
        assert int(r_bundle.headers["content-length"]) == len(r_bundle.content)
        with zipfile.ZipFile(io.BytesIO(r_bundle.content)) as zf:
            assert "manifest.json" in zf.namelist()
            assert "waves.json" in zf.namelist()

        # Active lease list + release (with audit) + absent lease (released=False)
        acquire_project_job_lease(svc.project_service, "p-ops", "run-lease-1", ttl_seconds=120)
        r_leases = await client.get("/api/v1/projects/p-ops/leases")
        assert r_leases.status_code == 200
        assert len(r_leases.json()) == 1
        lease_key = r_leases.json()[0]["lease_key"]

        r_rel = await client.delete(
            f"/api/v1/projects/p-ops/leases/{lease_key}?reason=operator-abort"
        )
        assert r_rel.status_code == 200
        assert r_rel.json()["released"] is True
        assert r_rel.json()["audit_revision_id"] is not None

        r_rel_absent = await client.delete(f"/api/v1/projects/p-ops/leases/{lease_key}")
        assert r_rel_absent.status_code == 200
        assert r_rel_absent.json()["released"] is False

        # Corrupt project.sqlite: leases still work; doctor surfaces degraded; delete requires ?allow_corrupt=true
        svc.init_project(ProjectInitReq(project_id="p-bad", domain_namespace="ibor"))
        acquire_project_job_lease(svc.project_service, "p-bad", "run-corrupt-1", ttl_seconds=120)
        (svc.opendv_home / "projects" / "p-bad" / "project.sqlite").write_bytes(b"NOT_SQLITE")

        r_bad_leases = await client.get("/api/v1/projects/p-bad/leases")
        assert r_bad_leases.status_code == 200 and len(r_bad_leases.json()) == 1
        bad_key = r_bad_leases.json()[0]["lease_key"]
        r_bad_rel = await client.delete(f"/api/v1/projects/p-bad/leases/{bad_key}?reason=unstick")
        assert r_bad_rel.status_code == 200 and r_bad_rel.json()["released"] is True

        r_doc = await client.get("/api/v1/system/doctor")
        assert r_doc.status_code == 200
        ps = r_doc.json()["project_store"]
        assert ps is not None
        assert ps["total_projects"] == 1
        assert len(ps["degraded_projects"]) == 1
        assert ps["degraded_projects"][0]["project_id"] == "p-bad"

        assert (await client.delete("/api/v1/projects/p-bad")).status_code == 500
        assert (await client.delete("/api/v1/projects/p-bad?allow_corrupt=true")).status_code == 204


def test_lifespan_closes_service_and_openapi_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    svc = OpenDVService(ws, state_dir=tmp_path / "state")
    assert svc.stage1_queue._shutting_down is False
    app = create_app(svc)
    with TestClient(app) as tc:
        assert tc.get("/api/v1/health").status_code == 200
    assert svc.stage1_queue._shutting_down is True

    created_dirs: list[str] = []
    orig_tempdir = tempfile.TemporaryDirectory

    class _TrackingTempDir(orig_tempdir):  # type: ignore[misc]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            created_dirs.append(self.name)

    monkeypatch.setattr(tempfile, "TemporaryDirectory", _TrackingTempDir)
    schema = export_openapi_schema()
    assert "paths" in schema
    assert len(created_dirs) == 1
    assert not Path(created_dirs[0]).exists()


def test_m3_caveat_corrupt_settings_json_and_rename_manifest_without_duckdb(
    tmp_path: Path,
) -> None:
    # Caveat 1: corrupt settings_snapshot_json in project.sqlite -> OpenDVError(INTERNAL_SERVER_ERROR)
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    svc = OpenDVService(ws, state_dir=tmp_path / "state")
    svc.init_project(ProjectInitReq(project_id="p-json-corrupt", domain_namespace="ibor"))
    db_path = svc.opendv_home / "projects" / "p-json-corrupt" / "project.sqlite"
    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE projects SET settings_snapshot_json = '{bad-json'")
        conn.commit()

    with pytest.raises(OpenDVError) as exc_info:
        svc.get_project("p-json-corrupt")
    assert exc_info.value.error_code == ErrorCode.INTERNAL_SERVER_ERROR
    assert (exc_info.value.context or {}).get("reason") == "SQLITE_CORRUPT"

    # Caveat 2: importer conflict="rename" with target_manifest.json and NO .duckdb file
    svc.init_project(ProjectInitReq(project_id="p-syn", domain_namespace="ibor"))
    tm = TargetManifest(
        target_id="duckdb_local",
        last_compiled_wave=1,
        last_materialized_wave=None,
        verification_tier="SYNTAX_AND_CONTRACT_CHECKED",
        certification_status="CERTIFIED",
        generated_files=["p-syn.duckdb", "ddl.sql"],
    )
    builder = ArchiveFixtureBuilder(ws / "archives")
    entries = builder._base_core_entries(
        project_id="p-syn",
        extra_entries={
            "targets/duckdb_local/target_manifest.json": (
                tm.model_dump_json(indent=2) + "\n"
            ).encode("utf-8"),
        },
    )
    bundle_zip = builder.build_valid_bundle(
        "synthetic-no-duckdb.opendv.zip",
        project_id="p-syn",
        mode="full_demo",
        entries=entries,
    )

    report = svc.import_bundle(bundle_zip, conflict="rename")
    assert report.project_id == "p-syn-copy"
    staged_tm_path = (
        svc.runtime_store.runtime_project_dir("p-syn-copy")
        / "targets"
        / "duckdb_local"
        / "target_manifest.json"
    )
    assert staged_tm_path.is_file()
    updated_tm = TargetManifest.model_validate_json(staged_tm_path.read_text(encoding="utf-8"))
    assert updated_tm.generated_files == ["p-syn-copy.duckdb", "ddl.sql"]

    # Also verify SHA-256 helper import stays unused-free via test sanity
    assert len(sha256_jcs({"ok": True})) == 64
    assert ArtifactKind.TARGET_MANIFEST.value == "core.target_manifest"


@pytest.mark.asyncio
async def test_import_oversized_json_numbers_and_verify_corrupt_payload_fail_closed(
    tmp_path: Path,
) -> None:
    from datetime import UTC, datetime

    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    svc = OpenDVService(ws, state_dir=tmp_path / "state")
    builder = ArchiveFixtureBuilder(ws / "archives")

    inf_env = ArtifactEnvelope(
        revision_id="rev-inf-http",
        kind=ArtifactKind.AUDIT_LOG,
        key="k-inf-http",
        content_sha256="0" * 64,
        payload={"x": 1},
        metadata=RevisionMetadata(actor="human", reason="test"),
        created_at=datetime.now(tz=UTC).isoformat(),
        is_active=False,
    )
    inf_env_bytes = (
        inf_env.model_dump_json()
        .replace('"payload":{"x":1}', '"payload":{"x":1e400}')
        .replace('"payload": {"x": 1}', '"payload": {"x": 1e400}')
        .encode("utf-8")
    )

    app = create_app(svc)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1:8420",
    ) as client:
        for tag, bad_bytes in (
            ("400_nines", b'{"x": ' + (b"9" * 400) + b"}\n"),
            ("1e400", inf_env_bytes),
        ):
            entries = builder._base_core_entries(
                extra_entries={"artifacts/concept_memory.json": bad_bytes}
            )
            zpath = builder.build_valid_bundle(f"http_bad_{tag}.opendv.zip", entries=entries)
            r_imp = await client.post(
                "/api/v1/projects/import",
                json={"bundle_path": str(zpath)},
            )
            _assert_problem(r_imp, status=422, error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION)

        # Corrupt payload_json in project.sqlite -> POST /verify returns ok=False (not 500)
        svc.init_project(ProjectInitReq(project_id="p-verify-bad-num", domain_namespace="ibor"))
        big_csv = ws / "sample.csv"
        big_csv.write_text("id,val\n1,a\n", encoding="utf-8")
        svc.attach_source("p-verify-bad-num", SourceAttachReq(kind="csv", uri_or_filename=str(big_csv)))
        db_path = svc.opendv_home / "projects" / "p-verify-bad-num" / "project.sqlite"
        with sqlite3.connect(db_path) as conn:
            row = conn.execute(
                "SELECT revision_id FROM artifacts WHERE payload_json IS NOT NULL LIMIT 1"
            ).fetchone()
            assert row is not None
            bad_rev_id = str(row[0])
            conn.execute(
                "UPDATE artifacts SET payload_json = ? WHERE revision_id = ?",
                ('{"x": ' + ("9" * 400) + "}", bad_rev_id),
            )
            conn.commit()

        r_ver = await client.post("/api/v1/projects/p-verify-bad-num/verify")
        assert r_ver.status_code == 200
        body = r_ver.json()
        assert body["ok"] is False
        assert any("JCS verification failed" in err for err in body["errors"])

        with pytest.raises(OpenDVError) as exc_art:
            svc.project_service.get_artifact("p-verify-bad-num", revision_id=bad_rev_id)
        assert exc_art.value.error_code == ErrorCode.INTERNAL_SERVER_ERROR
        assert (exc_art.value.context or {}).get("reason") == "SQLITE_CORRUPT"


@pytest.mark.asyncio
async def test_cross_wave_sealed_run_isolation_horizon_decisions_and_controls(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "ws"
    copy_public_am_wave1(ws)
    copy_public_am_wave2(ws)
    mode: dict[str, Any] = {"wave": 1, "hold": True}

    def _sel(req: Any) -> MockTurnScript:
        if req.agent_id == "ship-vault":
            profs = load_project_profiles(svc, "p-iso-w")
            if mode["wave"] == 1:
                draft = build_wave1_am_draft("p-iso-w", "0.1.0", profs)
                if mode["hold"]:
                    draft = draft.model_copy(
                        update={
                            "pending_clarifications": [
                                ClarificationQuestion(
                                    question_id="q-w1-hold",
                                    concept_name="Issuer",
                                    title="Confirm issuer key",
                                    prompt="Confirm CIK key?",
                                    sample_rows=["0001067983"],
                                    impact_if_locked="Locks CIK.",
                                    recommended_answer="Yes",
                                )
                            ]
                        }
                    )
                return MockTurnScript(structured_output=draft)
            return MockTurnScript(structured_output=build_wave2_am_draft("p-iso-w", "0.2.0", profs))
        if req.agent_id == "dv-semantic-critic":
            return MockTurnScript(
                structured_output=SemanticCriticVerdict(
                    score=95,
                    accepted_waiver_ids=["WAIV-AP004", "WAIV-AP004-NAV"],
                )
            )
        if req.agent_id == "dv-horizon-critic":
            return MockTurnScript(
                structured_output=HorizonCriticVerdict(score=93, classification="REASONABLY_STABLE")
            )
        return MockTurnScript(text_output="{}")

    svc = OpenDVService(
        ws,
        state_dir=tmp_path / "state",
        harness=DeterministicMockHarness(selector=_sel),
    )
    proj = svc.init_project(ProjectInitReq(project_id="p-iso-w", domain_namespace="asset_mgmt"))
    src_sql = svc.attach_source(
        "p-iso-w",
        SourceAttachReq(kind="sqlite", uri_or_filename="public_am/am_sec_treasury_ibor.sqlite"),
    )
    src_pq = svc.attach_source(
        "p-iso-w",
        SourceAttachReq(kind="parquet", uri_or_filename="public_am/am_esg_stewardship_proxy.parquet"),
    )
    src_md = svc.attach_source(
        "p-iso-w",
        SourceAttachReq(kind="markdown", uri_or_filename="public_am/am_stewardship_domain_notes.md"),
    )
    md_q = (
        svc.get_document_pages("p-iso-w", src_md.source_id, page_start=1, page_end=1)[0]
        .masked_text.splitlines()[0]
        .strip()
    )
    svc.commit_ontology(
        "p-iso-w",
        OntologyCommitReq(
            operations=build_wave1_commit_ops(
                src_sql.source_id, src_pq.source_id, src_md.source_id, md_q
            ),  # type: ignore[arg-type]
            base_revision_id=proj.active_ontology_rev_id or "",
            rationale="Commit W1 ontology for cross-wave isolation test.",
        ),
    )

    app = create_app(svc)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1:8420",
    ) as client:
        # 1. Create a HOLD_CHECKPOINTED run in Wave 1
        r_hold = await client.post("/api/v1/projects/p-iso-w/runs", json={"policy": "balanced"})
        assert r_hold.status_code == 202
        rid_w1_hold = r_hold.json()["run_id"]
        await wait_run_via_sse(client, f"/api/v1/projects/p-iso-w/runs/{rid_w1_hold}/events")
        assert (await client.get(f"/api/v1/projects/p-iso-w/runs/{rid_w1_hold}")).json()[
            "status"
        ] == "HOLD_CHECKPOINTED"

        # 2. Create a CERTIFIED_FAST run and a CERTIFIED balanced run in Wave 1, then seal Wave 1
        mode["hold"] = False
        r_fast = await client.post("/api/v1/projects/p-iso-w/runs", json={"policy": "fast"})
        assert r_fast.status_code == 202
        rid_w1_fast = r_fast.json()["run_id"]
        await wait_run_via_sse(client, f"/api/v1/projects/p-iso-w/runs/{rid_w1_fast}/events")

        r_done = await client.post("/api/v1/projects/p-iso-w/runs", json={"policy": "balanced"})
        assert r_done.status_code == 202
        rid_w1_done = r_done.json()["run_id"]
        await wait_run_via_sse(client, f"/api/v1/projects/p-iso-w/runs/{rid_w1_done}/events")
        assert (await client.post("/api/v1/projects/p-iso-w/waves/wave-1/seal")).status_code == 200

        # 3. Open Wave 2 and produce a Wave 2 Vault IR
        for w2_kind, w2_file in (
            ("parquet", "public_am/wave2_eu_custody_lei_and_drift.parquet"),
            ("csv", "public_am/wave2_bitemporal_nav_restatements.csv"),
            ("csv", "public_am/wave2_ambiguous_otc_collateral.csv"),
            ("csv", "public_am/prime_allocations_w2.csv"),
        ):
            assert (
                await client.post(
                    "/api/v1/projects/p-iso-w/sources",
                    json={"kind": w2_kind, "uri_or_filename": w2_file},
                )
            ).status_code == 200
        w2_srcs = (await client.get("/api/v1/projects/p-iso-w/sources")).json()
        p_now = svc.get_project("p-iso-w")
        svc.commit_ontology(
            "p-iso-w",
            OntologyCommitReq(
                operations=build_wave2_commit_ops(w2_srcs),  # type: ignore[arg-type]
                base_revision_id=p_now.active_ontology_rev_id or "",
                rationale="Commit W2 ontology for cross-wave isolation test.",
            ),
        )
        assert (
            await client.patch("/api/v1/projects/p-iso-w/settings", json={"real_row_proving": False})
        ).status_code == 200

        mode["wave"] = 2
        r_w2 = await client.post("/api/v1/projects/p-iso-w/runs", json={"policy": "balanced"})
        assert r_w2.status_code == 202
        rid_w2 = r_w2.json()["run_id"]
        await wait_run_via_sse(client, f"/api/v1/projects/p-iso-w/runs/{rid_w2}/events")

        w2_ir_before = svc.get_project("p-iso-w").active_vault_ir_rev_id
        assert w2_ir_before is not None and w2_ir_before.startswith("wave-2-")
        w2_detail_before = (await client.get("/api/v1/projects/p-iso-w/waves/wave-2")).json()["wave"]

        # 4. Out-of-order Wave 1 horizon (with explicit wave_id="wave-2"), decisions, and horizon-review control MUST fail 409 WAVE_SEALED
        r_ooo_hor = await client.post(
            f"/api/v1/projects/p-iso-w/runs/{rid_w1_done}/horizon",
            json={"action": "accept", "wave_id": "wave-2", "notes": "Cross-wave hijack"},
        )
        _assert_problem(r_ooo_hor, status=409, error_code=ErrorCode.WAVE_SEALED)

        r_ooo_dec = await client.post(
            f"/api/v1/projects/p-iso-w/runs/{rid_w1_hold}/decisions",
            json={"answers": {"q-w1-hold": "Yes"}},
        )
        _assert_problem(r_ooo_dec, status=409, error_code=ErrorCode.WAVE_SEALED)

        r_ooo_ctrl = await client.post(
            f"/api/v1/projects/p-iso-w/runs/{rid_w1_fast}/controls",
            json={"action": "horizon-review"},
        )
        _assert_problem(r_ooo_ctrl, status=409, error_code=ErrorCode.WAVE_SEALED)

        # Wave 2 state remains completely untouched
        assert svc.get_project("p-iso-w").active_vault_ir_rev_id == w2_ir_before
        assert (await client.get("/api/v1/projects/p-iso-w/waves/wave-2")).json()[
            "wave"
        ] == w2_detail_before
        assert (await client.get("/api/v1/projects/p-iso-w/vault/ir")).json()["wave_number"] == 2


@pytest.mark.asyncio
async def test_run_task_manager_shutdown_fails_running_task_and_releases_lease(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    svc = OpenDVService(ws, state_dir=tmp_path / "state")
    try:
        svc.init_project(ProjectInitReq(project_id="p-cancel-shut", domain_namespace="ibor"))
        tm = RunTaskManager()
        entered = asyncio.Event()
        gate_release = asyncio.Event()

        async def _supervised_coro(rid: str) -> RunStateResp:
            acquire_project_job_lease(svc.project_service, "p-cancel-shut", rid, ttl_seconds=60)
            running = RunStateResp(
                run_id=rid,
                project_id="p-cancel-shut",
                step="step6",
                status="RUNNING",
                policy="balanced",
                phase="cegar_synthesis",
                attempt=0,
                budget_turns_used=0,
                budget_tokens_used=0,
            )
            record_run_state(svc.runtime_store, "p-cancel-shut", running)
            signal_run_preflight_ready()
            entered.set()
            await gate_release.wait()
            return running

        launched = await tm.launch_run(
            svc, "p-cancel-shut", "run-shut-1", _supervised_coro, step="step6", policy="balanced"
        )
        assert launched.status == "RUNNING"
        await asyncio.wait_for(entered.wait(), timeout=5.0)
        assert len(svc.list_leases("p-cancel-shut")) == 1

        await tm.shutdown()

        assert svc.get_run("p-cancel-shut", "run-shut-1").status == "FAILED"
        assert svc.list_leases("p-cancel-shut") == []
        logs = svc.get_run_logs("p-cancel-shut", "run-shut-1")
        assert any(ev.event_type == "RUN_FAILED" for ev in logs.events)

        # Follow-up lease claim succeeds immediately (no lingering active_job_lease)
        followup = acquire_project_job_lease(
            svc.project_service, "p-cancel-shut", "run-shut-2", ttl_seconds=60
        )
        assert followup.holder_run_id == "run-shut-2"
        svc.project_service.release_job_lease(
            "p-cancel-shut", lease_key=followup.lease_key, holder_run_id="run-shut-2"
        )

        # Already-COMPLETED supervised run cancelled during trailing teardown stays COMPLETED
        done_entered = asyncio.Event()
        done_wait = asyncio.Event()

        async def _completed_then_blocked(rid: str) -> RunStateResp:
            completed = RunStateResp(
                run_id=rid,
                project_id="p-cancel-shut",
                step="step6",
                status="COMPLETED",
                policy="balanced",
                phase="done",
                attempt=1,
                budget_turns_used=1,
                budget_tokens_used=10,
            )
            record_run_state(
                svc.runtime_store,
                "p-cancel-shut",
                completed.model_copy(update={"status": "RUNNING", "phase": "starting"}),
            )
            signal_run_preflight_ready()
            record_run_state(svc.runtime_store, "p-cancel-shut", completed)
            done_entered.set()
            await done_wait.wait()
            return completed

        await tm.launch_run(
            svc,
            "p-cancel-shut",
            "run-shut-done",
            _completed_then_blocked,
            step="step6",
            policy="balanced",
        )
        await asyncio.wait_for(done_entered.wait(), timeout=5.0)
        await tm.shutdown()
        assert svc.get_run("p-cancel-shut", "run-shut-done").status == "COMPLETED"
    finally:
        svc.close()


@pytest.mark.asyncio
async def test_multipart_source_upload_and_reattach_wave_enforcement(tmp_path: Path) -> None:
    svc = _make_certified_svc(tmp_path, project_id="p-mp-wave")
    try:
        await svc.build_vault("p-mp-wave", VaultBuildReq(policy="balanced"), wave_id="wave-1", seal=True)
        # Open wave-2 via untargeted CSV upload, then target wave-1 vs wave-2 via multipart HTTP
        app = create_app(svc)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8420",
        ) as client:
            r_open = await client.post(
                "/api/v1/projects/p-mp-wave/sources/upload",
                files={"file": ("w2_seed.csv", b"id,val\n1,init\n", "text/csv")},
                data={"kind": "csv"},
            )
            assert r_open.status_code == 200
            w2_sid = r_open.json()["source_id"]
            assert svc.get_project("p-mp-wave").open_wave_id == "wave-2"
            sources_before = svc.list_sources("p-mp-wave")
            w2_before = (await client.get("/api/v1/projects/p-mp-wave/waves/wave-2")).json()["wave"]

            # 1. Multipart upload targeting SEALED wave-1 -> 409 WAVE_SEALED
            r_up_sealed = await client.post(
                "/api/v1/projects/p-mp-wave/sources/upload",
                files={"file": ("blocked.csv", b"id,val\n9,x\n", "text/csv")},
                data={"kind": "csv", "wave_id": "wave-1"},
            )
            _assert_problem(r_up_sealed, status=409, error_code=ErrorCode.WAVE_SEALED)
            assert svc.list_sources("p-mp-wave") == sources_before
            assert (await client.get("/api/v1/projects/p-mp-wave/waves/wave-2")).json()["wave"] == w2_before

            # 2. Multipart reattach targeting SEALED wave-1 -> 409 WAVE_SEALED
            r_re_sealed = await client.patch(
                f"/api/v1/projects/p-mp-wave/sources/{w2_sid}",
                files={"file": ("w2_seed.csv", b"id,val\n1,hijack\n", "text/csv")},
                data={"wave_id": "wave-1"},
            )
            _assert_problem(r_re_sealed, status=409, error_code=ErrorCode.WAVE_SEALED)
            assert svc.list_sources("p-mp-wave") == sources_before
            assert (await client.get("/api/v1/projects/p-mp-wave/waves/wave-2")).json()["wave"] == w2_before

            # 3. Multipart reattach with file part named wave_id -> 400 SYNTAX_INVALID_ARGUMENT
            r_re_bad_wave = await client.patch(
                f"/api/v1/projects/p-mp-wave/sources/{w2_sid}",
                files={
                    "file": ("w2_seed.csv", b"id,val\n1,bad\n", "text/csv"),
                    "wave_id": ("wave.txt", b"wave-1", "text/plain"),
                },
            )
            _assert_problem(r_re_bad_wave, status=400, error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT)

            # 4. Explicit OPEN wave_id="wave-2" succeeds on both multipart upload and multipart reattach
            r_up_open = await client.post(
                "/api/v1/projects/p-mp-wave/sources/upload",
                files={"file": ("w2_extra.csv", b"id,val\n2,open_ok\n", "text/csv")},
                data={"kind": "csv", "wave_id": "wave-2"},
            )
            assert r_up_open.status_code == 200
            extra_sid = r_up_open.json()["source_id"]

            r_re_open = await client.patch(
                f"/api/v1/projects/p-mp-wave/sources/{extra_sid}",
                files={"file": ("w2_extra.csv", b"id,val\n2,reattached_ok\n", "text/csv")},
                data={"wave_id": "wave-2"},
            )
            assert r_re_open.status_code == 200
            preview = await client.get(
                f"/api/v1/projects/p-mp-wave/evidence/tables/{extra_sid}:w2_extra"
            )
            assert preview.status_code == 200
            assert [[str(x) for x in row] for row in preview.json()["rows"]] == [["2", "reattached_ok"]]
    finally:
        svc.close()


@pytest.mark.asyncio
async def test_multipart_vs_json_blank_wave_id_parity_and_no_auto_open(tmp_path: Path) -> None:
    """GAP-R8-2: Multipart upload/reattach never coerce explicit blank wave_id to None."""
    svc = _make_certified_svc(tmp_path, project_id="p-blank-wave")
    try:
        csv_open = svc.workspace_root / "seed_open.csv"
        csv_open.write_text("id,val\n1,a\n", encoding="utf-8")
        svc.init_project(ProjectInitReq(project_id="p-blank-open", domain_namespace="asset_mgmt"))
        open_src = svc.attach_source(
            "p-blank-open",
            SourceAttachReq(kind="csv", uri_or_filename=str(csv_open)),
        )

        await svc.build_vault(
            "p-blank-wave", VaultBuildReq(policy="balanced"), wave_id="wave-1", seal=True
        )
        assert svc.get_project("p-blank-wave").open_wave_id is None
        sealed_sources = svc.list_sources("p-blank-wave")
        target_sid = sealed_sources[0].source_id

        app = create_app(svc)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8420",
        ) as client:
            for blank in ("", "   "):
                # Open project: JSON and multipart upload/reattach both reject explicit blank wave_id
                r_open_json = await client.post(
                    "/api/v1/projects/p-blank-open/sources",
                    json={"kind": "csv", "uri_or_filename": str(csv_open), "wave_id": blank},
                )
                _assert_problem(r_open_json, status=404, error_code=ErrorCode.RESOURCE_NOT_FOUND)

                r_open_mp = await client.post(
                    "/api/v1/projects/p-blank-open/sources/upload",
                    files={"file": ("extra.csv", b"id,val\n2,b\n", "text/csv")},
                    data={"kind": "csv", "wave_id": blank},
                )
                _assert_problem(r_open_mp, status=404, error_code=ErrorCode.RESOURCE_NOT_FOUND)

                r_open_re_json = await client.patch(
                    f"/api/v1/projects/p-blank-open/sources/{open_src.source_id}",
                    json={"uri_or_filename": str(csv_open), "wave_id": blank},
                )
                _assert_problem(r_open_re_json, status=404, error_code=ErrorCode.RESOURCE_NOT_FOUND)

                r_open_re_mp = await client.patch(
                    f"/api/v1/projects/p-blank-open/sources/{open_src.source_id}",
                    files={"file": ("seed_open.csv", b"id,val\n1,b\n", "text/csv")},
                    data={"wave_id": blank},
                )
                _assert_problem(r_open_re_mp, status=404, error_code=ErrorCode.RESOURCE_NOT_FOUND)

                # Sealed project: explicit blank wave_id must reject 404 and NEVER auto-open wave-2
                r_sealed_json = await client.post(
                    "/api/v1/projects/p-blank-wave/sources",
                    json={"kind": "csv", "uri_or_filename": str(csv_open), "wave_id": blank},
                )
                _assert_problem(r_sealed_json, status=404, error_code=ErrorCode.RESOURCE_NOT_FOUND)

                r_sealed_mp = await client.post(
                    "/api/v1/projects/p-blank-wave/sources/upload",
                    files={"file": ("blocked.csv", b"id,val\n9,x\n", "text/csv")},
                    data={"kind": "csv", "wave_id": blank},
                )
                _assert_problem(r_sealed_mp, status=404, error_code=ErrorCode.RESOURCE_NOT_FOUND)

                r_sealed_re_json = await client.patch(
                    f"/api/v1/projects/p-blank-wave/sources/{target_sid}",
                    json={"wave_id": blank},
                )
                _assert_problem(
                    r_sealed_re_json, status=404, error_code=ErrorCode.RESOURCE_NOT_FOUND
                )

                r_sealed_re_mp = await client.patch(
                    f"/api/v1/projects/p-blank-wave/sources/{target_sid}",
                    files={"file": ("reattach.csv", b"id,val\n9,y\n", "text/csv")},
                    data={"wave_id": blank},
                )
                _assert_problem(r_sealed_re_mp, status=404, error_code=ErrorCode.RESOURCE_NOT_FOUND)

                assert svc.get_project("p-blank-wave").open_wave_id is None
                assert [w.wave_id for w in svc.list_waves("p-blank-wave")] == ["wave-1"]
                assert svc.list_sources("p-blank-wave") == sealed_sources

            # Omitting wave_id in multipart upload still auto-opens wave-2 as expected
            r_omitted = await client.post(
                "/api/v1/projects/p-blank-wave/sources/upload",
                files={"file": ("w2_ok.csv", b"id,val\n1,ok\n", "text/csv")},
                data={"kind": "csv"},
            )
            assert r_omitted.status_code == 200
            assert svc.get_project("p-blank-wave").open_wave_id == "wave-2"
    finally:
        svc.close()


def _write_workspace_agent_override(ws: Path) -> None:
    agent_dir = ws / ".opendv" / "agents" / "ontology-first-mate"
    agent_dir.mkdir(parents=True, exist_ok=True)
    (agent_dir / "SKILL.md").write_text(
        "---\n"
        "agent_id: ontology-first-mate\n"
        "name: Ontology First Mate Override\n"
        "role: Step 4 Read-Only Discovery Coordinator\n"
        "stage: step4\n"
        "model_tier: STANDARD_WORKER\n"
        "---\n\nOverride body.\n",
        encoding="utf-8",
    )


@pytest.mark.asyncio
async def test_import_bundle_trust_workspace_service_rest_json_and_multipart(
    tmp_path: Path,
) -> None:
    """GAP-R9-1: trust_workspace=True trusts workspace overrides across Service and REST JSON/multipart."""
    src_ws = tmp_path / "src_ws"
    src_ws.mkdir(parents=True, exist_ok=True)
    src_svc = OpenDVService(src_ws, state_dir=tmp_path / "src_state")
    try:
        src_svc.init_project(ProjectInitReq(project_id="p-trust", domain_namespace="commerce"))
        bundle_path, _ = src_svc.export_bundle("p-trust", output_path=tmp_path / "p-trust.opendv.zip")
    finally:
        src_svc.close()

    dst_ws = tmp_path / "dst_ws"
    _write_workspace_agent_override(dst_ws)
    dst_svc = OpenDVService(dst_ws, state_dir=tmp_path / "dst_state")
    try:
        # 1. Service: trust_workspace=False leaves workspace untrusted
        rep_untrusted = dst_svc.import_bundle(
            bundle_path, trust_workspace=False, enforce_workspace_containment=False
        )
        assert rep_untrusted.project_id == "p-trust"
        assert dst_svc.get_settings().trusted_workspaces == []
        doc_before = dst_svc.run_doctor(check_agents=True)
        assert doc_before.agents is not None
        assert doc_before.agents["workspace_overrides_trusted"] is False
        with pytest.raises(OpenDVError) as exc_untrusted:
            dst_svc.get_agent_pack("ontology-first-mate")
        assert exc_untrusted.value.error_code == ErrorCode.UNTRUSTED_WORKSPACE_OVERRIDE

        # 2. Failed import with trust_workspace=True (conflict="fail") must NOT trust workspace
        with pytest.raises(OpenDVError) as exc_conflict:
            dst_svc.import_bundle(
                bundle_path,
                conflict="fail",
                trust_workspace=True,
                enforce_workspace_containment=False,
            )
        assert exc_conflict.value.error_code == ErrorCode.PROJECT_ID_CONFLICT
        assert dst_svc.get_settings().trusted_workspaces == []

        # 3. Service: trust_workspace=True registers trust and enables agent overrides
        dst_svc.delete_project("p-trust")
        rep_trusted = dst_svc.import_bundle(
            bundle_path, trust_workspace=True, enforce_workspace_containment=False
        )
        assert rep_trusted.project_id == "p-trust"
        assert len(dst_svc.get_settings().trusted_workspaces) == 1
        doc_after = dst_svc.run_doctor(check_agents=True)
        assert doc_after.agents is not None
        assert doc_after.agents["workspace_overrides_trusted"] is True
        assert dst_svc.get_agent_pack("ontology-first-mate").trusted is True

        # 4. Missing workspace_root with trust_workspace=True does not crash
        alt_ws = tmp_path / "alt_ws"
        alt_ws.mkdir(parents=True, exist_ok=True)
        missing_svc = OpenDVService(alt_ws, state_dir=tmp_path / "missing_state")
        try:
            missing_svc.workspace_root = tmp_path / "truly_missing_ws"
            assert not missing_svc.workspace_root.exists()
            rep_missing = missing_svc.import_bundle(
                bundle_path, trust_workspace=True, enforce_workspace_containment=False
            )
            assert rep_missing.project_id == "p-trust"
            assert missing_svc.get_settings().trusted_workspaces == []
        finally:
            missing_svc.close()

        # 5. REST JSON and Multipart parity (trust_workspace=false vs true)
        app = create_app(dst_svc)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8420",
        ) as client:
            # Copy bundle inside dst_ws so JSON workspace containment permits it
            ws_bundle = dst_ws / "p-trust.opendv.zip"
            ws_bundle.write_bytes(bundle_path.read_bytes())

            dst_svc.delete_project("p-trust")
            dst_svc.revoke_trusted_workspace(dst_ws)
            r_json_false = await client.post(
                "/api/v1/projects/import",
                json={"bundle_path": str(ws_bundle), "trust_workspace": False},
            )
            assert r_json_false.status_code == 200
            assert dst_svc.get_settings().trusted_workspaces == []

            r_json_true = await client.post(
                "/api/v1/projects/import",
                json={"bundle_path": str(ws_bundle), "conflict": "replace", "trust_workspace": True},
            )
            assert r_json_true.status_code == 200
            assert len(dst_svc.get_settings().trusted_workspaces) == 1

            dst_svc.delete_project("p-trust")
            dst_svc.revoke_trusted_workspace(dst_ws)
            r_mp_false = await client.post(
                "/api/v1/projects/import",
                files={"file": ("p-trust.opendv.zip", bundle_path.read_bytes(), "application/zip")},
                data={"conflict": "fail", "trust_workspace": "false"},
            )
            assert r_mp_false.status_code == 200
            assert dst_svc.get_settings().trusted_workspaces == []

            r_mp_true = await client.post(
                "/api/v1/projects/import",
                files={"file": ("p-trust.opendv.zip", bundle_path.read_bytes(), "application/zip")},
                data={"conflict": "replace", "trust_workspace": "true"},
            )
            assert r_mp_true.status_code == 200
            assert len(dst_svc.get_settings().trusted_workspaces) == 1
    finally:
        dst_svc.close()


@pytest.mark.asyncio
async def test_workspace_settings_and_init_project_governance_validation(tmp_path: Path) -> None:
    """GAP-R9-2: WorkspaceSettings, SettingsService.update_settings, and init_project enforce V6b governance."""
    from pydantic import ValidationError

    from opendv.models.modeling_preferences import ModelingPreferences
    from opendv.models.project import WorkspaceSettings

    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    svc = OpenDVService(ws, state_dir=tmp_path / "state")
    try:
        # 1. WorkspaceSettings model rejects bogus rule IDs and strict + disabled_v6b_blocks
        with pytest.raises(ValidationError):
            WorkspaceSettings(
                modeling_preferences=ModelingPreferences(disabled_v6b_blocks=["BOGUS_RULE_ID"])
            )
        with pytest.raises(ValidationError):
            WorkspaceSettings(
                cegar_policy="strict",
                modeling_preferences=ModelingPreferences(disabled_v6b_blocks=["DV-AP-001"]),
            )

        # 2. SettingsService.update_settings rejects model_construct bypasses
        bypassed = WorkspaceSettings.model_construct(
            cegar_policy="strict",
            v7_critic_tier="FRONTIER_CRITIC",
            modeling_preferences=ModelingPreferences(disabled_v6b_blocks=["DV-AP-001"]),
        )
        with pytest.raises(OpenDVError) as exc_svc:
            svc.update_settings(bypassed)
        assert exc_svc.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

        # 3. init_project runs _validate_snapshot_governance even if settings_store yields unvalidated data
        legacy_ws = WorkspaceSettings.model_construct(
            cegar_policy="strict",
            v7_critic_tier="FRONTIER_CRITIC",
            modeling_preferences=ModelingPreferences(disabled_v6b_blocks=["BOGUS_RULE_ID"]),
        )
        orig_load = svc.settings_store.load_settings
        svc.settings_store.load_settings = lambda: legacy_ws  # type: ignore[method-assign]
        try:
            with pytest.raises(OpenDVError) as exc_init:
                svc.init_project(ProjectInitReq(project_id="gov-fail", domain_namespace="commerce"))
            assert exc_init.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT
            assert [p.project_id for p in svc.list_projects()] == []
        finally:
            svc.settings_store.load_settings = orig_load  # type: ignore[method-assign]

        # 4. REST: PUT /api/v1/settings rejects invalid governance; valid PUT -> POST /projects -> PATCH works
        app = create_app(svc)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8420",
        ) as client:
            r_bogus = await client.put(
                "/api/v1/settings",
                json={
                    "cegar_policy": "balanced",
                    "modeling_preferences": {"disabled_v6b_blocks": ["BOGUS_RULE_ID"]},
                },
            )
            _assert_problem(r_bogus, status=400, error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT)

            r_strict_dis = await client.put(
                "/api/v1/settings",
                json={
                    "cegar_policy": "strict",
                    "modeling_preferences": {"disabled_v6b_blocks": ["DV-AP-001"]},
                },
            )
            _assert_problem(r_strict_dis, status=400, error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT)

            r_valid = await client.put(
                "/api/v1/settings",
                json={
                    "cegar_policy": "strict",
                    "v7_critic_tier": "FRONTIER_CRITIC",
                    "modeling_preferences": {"disabled_v6b_blocks": []},
                },
            )
            assert r_valid.status_code == 200

            r_proj = await client.post(
                "/api/v1/projects",
                json={"project_id": "govproj", "domain_namespace": "commerce"},
            )
            assert r_proj.status_code == 200
            assert r_proj.json()["settings_snapshot"]["cegar_policy"] == "strict"

            r_patch = await client.patch(
                "/api/v1/projects/govproj/settings",
                json={"dbt_sql_dialect": "postgres"},
            )
            assert r_patch.status_code == 200
            assert r_patch.json()["settings_snapshot"]["dbt_sql_dialect"] == "postgres"

            # GAP-R10-2: Poisoned .opendv.zip governance settings must be rejected via HTTP import
            # without overwriting or wedging existing project settings.
            import hashlib

            from opendv.models.json_hasher import dumps_jcs_bytes

            exp_zip, _ = svc.export_bundle("govproj")
            with zipfile.ZipFile(exp_zip, "r") as zf:
                entries = {n: zf.read(n) for n in zf.namelist()}
            snap_obj = json.loads(entries["project.json"].decode("utf-8"))
            snap_obj["settings_snapshot"]["cegar_policy"] = "strict"
            snap_obj["settings_snapshot"]["modeling_preferences"]["disabled_v6b_blocks"] = [
                "DV-AP-001",
                "BOGUS_RULE",
            ]
            new_proj_bytes = dumps_jcs_bytes(snap_obj) + b"\n"
            manifest_obj = json.loads(entries["manifest.json"].decode("utf-8"))
            manifest_obj["entries"]["project.json"] = {
                "sha256": hashlib.sha256(new_proj_bytes).hexdigest(),
                "uncompressed_bytes": len(new_proj_bytes),
            }
            entries["project.json"] = new_proj_bytes
            entries["manifest.json"] = dumps_jcs_bytes(manifest_obj) + b"\n"

            poisoned_buf = io.BytesIO()
            with zipfile.ZipFile(poisoned_buf, "w") as out_zf:
                for k, v in entries.items():
                    out_zf.writestr(k, v)
            r_poisoned = await client.post(
                "/api/v1/projects/import",
                files={"file": ("poisoned.opendv.zip", poisoned_buf.getvalue(), "application/zip")},
                data={"conflict": "replace", "trust_workspace": "false"},
            )
            _assert_problem(r_poisoned, status=400, error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT)

            # Existing project settings remain intact and patchable
            r_patch_after = await client.patch(
                "/api/v1/projects/govproj/settings",
                json={"dbt_sql_dialect": "duckdb"},
            )
            assert r_patch_after.status_code == 200
            assert r_patch_after.json()["settings_snapshot"]["dbt_sql_dialect"] == "duckdb"
    finally:
        svc.close()


@pytest.mark.asyncio
async def test_import_json_bundle_path_validation_and_relative_anchoring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GAP-R11-1: REST /projects/import rejects blank/drive-relative/UNC paths with 400 and anchors relative paths."""
    ws = tmp_path / "ws"
    outside = tmp_path / "outside"
    ws.mkdir(parents=True, exist_ok=True)
    outside.mkdir(parents=True, exist_ok=True)

    svc = OpenDVService(ws, state_dir=tmp_path / "state")
    try:
        svc.init_project(ProjectInitReq(project_id="p-imp-rest", domain_namespace="commerce"))
        svc.export_bundle("p-imp-rest", output_path=ws / "rel_ok.opendv.zip")

        app = create_app(svc)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8420",
        ) as client:
            # 1. With cwd != workspace_root, validate both without and with OPENDV_WORKSPACE_ROOTS
            monkeypatch.chdir(outside)
            for roots_env in (None, str(ws)):
                if roots_env is None:
                    monkeypatch.delenv("OPENDV_WORKSPACE_ROOTS", raising=False)
                else:
                    monkeypatch.setenv("OPENDV_WORKSPACE_ROOTS", roots_env)

                for bad_path in (
                    "",
                    "   ",
                    "C:rel.zip",
                    "  C:rel.zip",
                    "//unc/share/x.zip",
                    "  //unc/share/x.zip",
                    "\\\\unc\\share\\x.zip",
                    "  \\\\unc\\share\\x.zip",
                ):
                    r_bad = await client.post(
                        "/api/v1/projects/import",
                        json={"bundle_path": bad_path, "conflict": "replace"},
                    )
                    _assert_problem(
                        r_bad, status=400, error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT
                    )

                for ok_rel in ("rel_ok.opendv.zip", "  rel_ok.opendv.zip"):
                    r_rel_ok = await client.post(
                        "/api/v1/projects/import",
                        json={"bundle_path": ok_rel, "conflict": "replace"},
                    )
                    assert r_rel_ok.status_code == 200
                    assert r_rel_ok.json()["project_id"] == "p-imp-rest"

            # 2. Even when cwd == workspace_root, drive-relative path C:rel_ok.opendv.zip must be 400
            monkeypatch.chdir(ws)
            monkeypatch.delenv("OPENDV_WORKSPACE_ROOTS", raising=False)
            r_drive_rel = await client.post(
                "/api/v1/projects/import",
                json={"bundle_path": "C:rel_ok.opendv.zip", "conflict": "replace"},
            )
            _assert_problem(
                r_drive_rel, status=400, error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT
            )

            # 3. Relative path escaping OPENDV_WORKSPACE_ROOTS -> 400
            monkeypatch.setenv("OPENDV_WORKSPACE_ROOTS", str(outside))
            r_escape = await client.post(
                "/api/v1/projects/import",
                json={"bundle_path": "rel_ok.opendv.zip", "conflict": "replace"},
            )
            _assert_problem(
                r_escape, status=400, error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT
            )
    finally:
        svc.close()


@pytest.mark.asyncio
async def test_sources_routes_reject_drive_relative_and_whitespace_unc_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GAP-R12-2 & GAP-R12-3: source inspect/attach/reattach reject C:src.csv and whitespace UNC."""
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    csv_file = ws / "src.csv"
    csv_file.write_text("id,name\n1,Alice\n", encoding="utf-8")

    svc = OpenDVService(ws, state_dir=tmp_path / "state")
    try:
        svc.init_project(ProjectInitReq(project_id="p-src-sec", domain_namespace="commerce"))
        attached = svc.attach_source(
            "p-src-sec", SourceAttachReq(kind="csv", uri_or_filename="src.csv")
        )
        app = create_app(svc)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8420",
        ) as client:
            monkeypatch.chdir(ws)
            for roots_env in (None, str(ws)):
                if roots_env is None:
                    monkeypatch.delenv("OPENDV_WORKSPACE_ROOTS", raising=False)
                else:
                    monkeypatch.setenv("OPENDV_WORKSPACE_ROOTS", roots_env)

                for bad_path in (
                    "C:src.csv",
                    "  C:src.csv",
                    "//unc/share/src.csv",
                    "  //unc/share/src.csv",
                    "\\\\unc\\share\\src.csv",
                    "  \\\\unc\\share\\src.csv",
                ):
                    r_ins = await client.post(
                        "/api/v1/sources/inspect",
                        json={"kind": "csv", "uri_or_path": bad_path},
                    )
                    _assert_problem(
                        r_ins, status=400, error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT
                    )

                    r_att = await client.post(
                        "/api/v1/projects/p-src-sec/sources",
                        json={"kind": "csv", "uri_or_filename": bad_path},
                    )
                    _assert_problem(
                        r_att, status=400, error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT
                    )

                    r_pat = await client.patch(
                        f"/api/v1/projects/p-src-sec/sources/{attached.source_id}",
                        json={"uri_or_filename": bad_path},
                    )
                    _assert_problem(
                        r_pat, status=400, error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT
                    )

                r_ok = await client.post(
                    "/api/v1/sources/inspect",
                    json={"kind": "csv", "uri_or_path": "  src.csv"},
                )
                assert r_ok.status_code == 200
    finally:
        svc.close()


@pytest.mark.asyncio
async def test_multi_wave_pre_certification_step7_endpoints(tmp_path: Path) -> None:
    """GAP-R12-1 API parity: sealed wave-1 + open uncertified wave-2 compiles/migrates/regens on wave-1."""
    svc = _make_certified_svc(tmp_path, project_id="p-mw-step7")
    app = create_app(svc)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8420",
        ) as client:
            r_build = await client.post(
                "/api/v1/projects/p-mw-step7/runs",
                json={"policy": "balanced", "wave_id": "wave-1", "seal": True},
            )
            assert r_build.status_code == 202
            rid = r_build.json()["run_id"]
            await wait_run_via_sse(client, f"/api/v1/projects/p-mw-step7/runs/{rid}/events")

            extra_csv = svc.workspace_root / "extra_w2.csv"
            extra_csv.write_text("acct_id,label\nA1,Hold\n", encoding="utf-8")
            r_att = await client.post(
                "/api/v1/projects/p-mw-step7/sources",
                json={"kind": "csv", "uri_or_filename": "extra_w2.csv"},
            )
            assert r_att.status_code == 200

            proj = (await client.get("/api/v1/projects/p-mw-step7")).json()
            assert proj["open_wave_id"] == "wave-2"
            assert proj["latest_sealed_wave_id"] == "wave-1"

            ir_resp = await client.get("/api/v1/projects/p-mw-step7/vault/ir")
            assert ir_resp.status_code == 200
            assert ir_resp.json()["wave_number"] == 1

            for ep, payload in (
                ("/storage/compile", {"target_id": "duckdb_local", "wave_id": "wave-1"}),
                ("/storage/migrate", {"target_id": "duckdb_local", "seal": False, "wave_id": "wave-1"}),
                ("/storage/regenerate", {"target_id": "duckdb_local", "seal": False, "wave_id": "wave-1"}),
            ):
                resp = await client.post(f"/api/v1/projects/p-mw-step7{ep}", json=payload)
                assert resp.status_code == 200
    finally:
        svc.close()


@pytest.mark.asyncio
async def test_create_project_with_starter_pack_and_skip_oversized_workspace_seed(
    tmp_path: Path,
) -> None:
    """POST /api/v1/projects seeds from starter_pack_id; GET /api/v1/workspace-seeds skips >2MiB files."""
    ws = tmp_path / "ws_seeds"
    ws.mkdir(parents=True, exist_ok=True)
    huge_seed = ws / "oversized_seed.yaml"
    huge_seed.write_bytes(b"#" * ((2 * 1024 * 1024) + 64))

    svc = OpenDVService(ws, state_dir=tmp_path / "state_seeds")
    app = create_app(svc)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8420",
        ) as client:
            r_seeds = await client.get("/api/v1/workspace-seeds")
            assert r_seeds.status_code == 200
            assert all(s["seed_id"] != "oversized_seed.yaml" for s in r_seeds.json())

            r_create = await client.post(
                "/api/v1/projects",
                json={
                    "project_id": "p-starter",
                    "domain_namespace": "custom_core",
                    "starter_pack_id": "core_spine",
                },
            )
            assert r_create.status_code in (200, 201), r_create.text
            assert r_create.json()["domain_namespace"] == "custom_core"
            bundle = svc.get_ontology_bundle("p-starter")
            assert bundle.ontology.domain_namespace == "custom_core"
            assert len(bundle.ontology.concepts) >= 1
    finally:
        svc.close()

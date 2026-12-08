"""M3-4 behavioral verification tests for Layer-5 cutover and legacy deletions."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from opendv.agents import AgentHarnessPort, AgentTurnRequest, AgentTurnResult
from opendv.api._tasks import RunTaskManager, _ensure_failed_state_and_release
from opendv.api.server import create_app
from opendv.cli._client import CliClient
from opendv.cli._output import CliGlobalOptions
from opendv.models import (
    AntiPatternJustification,
    CertifiedVaultIR,
    ClarificationQuestion,
    ErrorCode,
    OntologyCommitReq,
    OntologyConstructReq,
    OpenDVError,
    ProjectInitReq,
    RunStateResp,
    SourceAttachReq,
    VaultBuildReq,
    WaiverSubmitReq,
)
from opendv.modeling.models import DVModelingResult
from opendv.models.events import RunStreamEvent
from opendv.models.json_hasher import sha256_jcs
from opendv.models.ontology import ConceptAttribute, ConceptTableBinding
from opendv.models.ontology_deltas import AddConcept
from opendv.models.project import HarnessProvider, RevisionMetadata
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    WaveMutation,
)
from opendv.service import OpenDVService
from opendv.service.workflows._run_adapters import (
    ServiceRunEventSink,
    acquire_project_job_lease,
    load_latest_run_state,
    record_run_state,
)
from opendv.service.workflows._vault_revisions import save_cegar_result
from tests.helpers import (
    DeterministicMockHarness,
    InMemoryKeyringBackend,
    MockFaultSpec,
    MockTurnScript,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_service(tmp_path: Path) -> OpenDVService:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return OpenDVService(
        workspace_root=ws,
        state_dir=tmp_path / "state",
        keyring_backend=InMemoryKeyringBackend(),
    )


def test_legacy_files_absent_and_no_state_manager_on_service(tmp_path: Path) -> None:
    retired_files = [
        REPO_ROOT / "src" / "opendv" / "service" / "bundles" / "_bundle_ports.py",
        REPO_ROOT / "src" / "opendv" / "service" / "state_store.py",
        REPO_ROOT / "src" / "opendv" / "service" / "_state_ddl.py",
        REPO_ROOT / "src" / "opendv" / "service" / "_state_records.py",
        REPO_ROOT / "src" / "opendv" / "service" / "_state_leases.py",
        REPO_ROOT / "src" / "opendv" / "service" / "_os_acl.py",
        REPO_ROOT / "src" / "opendv" / "service" / "_os_locks.py",
        REPO_ROOT / "src" / "opendv" / "service" / "_os_proc_fs.py",
        REPO_ROOT / "src" / "opendv" / "service" / "workflows" / "projects_svc.py",
    ]
    for path in retired_files:
        assert not path.exists(), f"Retired legacy file still exists: {path}"

    svc = _make_service(tmp_path)
    try:
        assert not hasattr(svc, "state_manager")
    finally:
        svc.close()


def test_api_tasks_ensure_failed_state_and_release_bumps_epoch(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-task-fail", domain_namespace="finance"))
        acquire_project_job_lease(
            svc.project_service,
            "p-task-fail",
            "run-fail-1",
            harness_provider="claude",
            step="step4",
        )
        epoch_before = svc.project_service.get_project_view("p-task-fail").lease_fence_epoch
        ServiceRunEventSink(svc.runtime_store, "p-task-fail").emit(
            RunStreamEvent(
                seq=1,
                run_id="run-fail-1",
                ts="2026-11-28T00:00:00Z",
                event_type="SESSION_START",
                step="step4",
                payload={},
            )
        )

        _ensure_failed_state_and_release(
            svc,
            "p-task-fail",
            "run-fail-1",
            "step4",
            None,
            error_code=str(ErrorCode.AGENT_EXECUTION_FAILED),
            detail="simulated background crash",
        )

        failed = load_latest_run_state(svc.runtime_store, "p-task-fail", "run-fail-1")
        assert failed.status == "FAILED"
        logs = svc.get_run_logs("p-task-fail", "run-fail-1")
        assert logs.events[-1].event_type == "RUN_FAILED"
        assert logs.events[-1].payload["detail"] == "simulated background crash"
        assert svc.list_leases("p-task-fail") == []
        view_after = svc.project_service.get_project_view("p-task-fail")
        assert view_after.lease_fence_epoch > epoch_before
    finally:
        svc.close()


def test_api_multipart_source_reattach_and_bundle_import_without_state_manager(
    tmp_path: Path,
) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-multi", domain_namespace="finance"))
        src_csv = svc.workspace_root / "orig.csv"
        src_csv.write_text("id,val\n1,10\n", encoding="utf-8")
        attached = svc.attach_source(
            "p-multi", SourceAttachReq(kind="csv", uri_or_filename="orig.csv")
        )

        app = create_app(svc, static_dir=tmp_path / "empty_static")
        with TestClient(app) as client:
            reattach_resp = client.patch(
                f"/api/v1/projects/p-multi/sources/{attached.source_id}",
                files={"file": ("updated.csv", b"id,val\n1,10\n2,20\n", "text/csv")},
            )
            assert reattach_resp.status_code == 200, reattach_resp.text
            assert reattach_resp.json()["source_id"] == attached.source_id

            bundle_resp = client.get("/api/v1/projects/p-multi/bundle")
            assert bundle_resp.status_code == 200
            bundle_bytes = bundle_resp.content

            svc.delete_project("p-multi")
            import_resp = client.post(
                "/api/v1/projects/import",
                files={"file": ("p-multi.opendv.zip", bundle_bytes, "application/zip")},
                data={"conflict": "fail", "trust_workspace": "false"},
            )
            assert import_resp.status_code == 200, import_resp.text
            assert import_resp.json()["project_id"] == "p-multi"
            assert list((svc.opendv_home / "tmp").glob("opendv_import_*")) == []
    finally:
        svc.close()


def test_cli_client_remote_get_vault_status_uses_wave_pointers(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-cli-vs", domain_namespace="finance"))
        app = create_app(svc, static_dir=tmp_path / "empty_static")
        cli = CliClient(
            CliGlobalOptions(api_url="http://127.0.0.1:8765"),
            workspace_root=svc.workspace_root,
            state_dir=tmp_path / "state",
        )
        local_cli = CliClient(
            CliGlobalOptions(api_url=None),
            workspace_root=svc.workspace_root,
            state_dir=tmp_path / "state",
        )
        with TestClient(app) as tc:

            class _BorrowedTestClient:
                def __enter__(self) -> TestClient:
                    return tc

                def __exit__(self, *args: object) -> None:
                    return None

            with patch(
                "opendv.cli._client.httpx.Client",
                side_effect=lambda *a, **kw: _BorrowedTestClient(),
            ):
                vs_empty = cli.get_vault_status("p-cli-vs")
                assert vs_empty == local_cli.get_vault_status("p-cli-vs")
                assert vs_empty.open_wave_id == "wave-1"
                assert vs_empty.latest_sealed_wave_id is None
                assert vs_empty.active_vault_ir_rev_id is None
                assert vs_empty.certification_status is None
                assert vs_empty.waived_rules == []

                standalone_waiv = svc.submit_vault_waiver(
                    "p-cli-vs",
                    WaiverSubmitReq(
                        waiver_id="WAIV-REQ-PRE",
                        rule_id="DV-AP-009",
                        entity_name="sat_pre",
                        rationale="Pre-CEGAR standalone waiver parity check.",
                    ),
                )
                vs_pre_cegar = cli.get_vault_status("p-cli-vs")
                assert vs_pre_cegar == local_cli.get_vault_status("p-cli-vs")
                assert [w.waiver_id for w in vs_pre_cegar.waived_rules] == [
                    standalone_waiv.waiver_id
                ]

                view = svc.project_service.get_project_view("p-cli-vs")
                ir_payload = CertifiedVaultIR(
                    project_id="p-cli-vs",
                    ontology_version="ont-0",
                    wave_number=1,
                    justifications=[
                        AntiPatternJustification(
                            waiver_id="WAIV-001",
                            rule_id="DV-AP-003",
                            entity_name="sat_test",
                            rationale="Verified wave pointer status.",
                            actor="human",
                        )
                    ],
                ).model_dump(mode="json")
                svc.project_service.commit_changeset(
                    ProjectChangeSet(
                        project_id="p-cli-vs",
                        required_lease_epoch=view.lease_fence_epoch,
                        wave_mutations=[
                            WaveMutation(
                                action="update",
                                wave_id="wave-1",
                                certification_status="CERTIFIED",
                                active_vault_ir_rev_id="ir-w1",
                            )
                        ],
                        artifact_writes=[
                            ArtifactWriteOp(
                                revision_id="ir-w1",
                                kind=ArtifactKind.VAULT_IR,
                                key="wave-1",
                                wave_id="wave-1",
                                content_sha256=sha256_jcs(ir_payload),
                                payload=ir_payload,
                                metadata=RevisionMetadata(actor="human", reason="test"),
                            )
                        ],
                    )
                )
                vs_active = cli.get_vault_status("p-cli-vs")
                assert vs_active == local_cli.get_vault_status("p-cli-vs")
                assert vs_active.open_wave_id == "wave-1"
                assert vs_active.active_vault_ir_rev_id == "ir-w1"
                assert vs_active.certification_status == "CERTIFIED"
                assert {w.waiver_id for w in vs_active.waived_rules} == {
                    standalone_waiv.waiver_id,
                    "WAIV-001",
                }
    finally:
        svc.close()


def _create_dir_junction_or_symlink(link_path: Path, target_dir: Path) -> None:
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_dir)],
            check=True,
            capture_output=True,
            text=True,
        )
    else:
        link_path.symlink_to(target_dir, target_is_directory=True)


def test_api_multipart_source_reattach_cleans_staging_and_import_cleans_write_error(
    tmp_path: Path,
) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-stage", domain_namespace="finance"))
        src_csv = svc.workspace_root / "orig.csv"
        src_csv.write_text("id,val\n1,10\n", encoding="utf-8")
        attached = svc.attach_source(
            "p-stage", SourceAttachReq(kind="csv", uri_or_filename="orig.csv")
        )
        src_dir = svc.opendv_home / "projects" / "p-stage" / "sources" / attached.source_id

        app = create_app(svc, static_dir=tmp_path / "empty_static")
        with TestClient(app) as client:
            ok_resp = client.patch(
                f"/api/v1/projects/p-stage/sources/{attached.source_id}",
                files={"file": ("v2.csv", b"id,val\n1,10\n2,20\n", "text/csv")},
            )
            assert ok_resp.status_code == 200, ok_resp.text
            payload = ok_resp.json()
            assert payload["uri_or_filename"] == "v2.csv"
            assert "_reattach_" not in payload["uri_or_filename"]
            uploaded_relpath = payload["connector_config"]["uploaded_relpath"]
            assert uploaded_relpath is not None
            assert "_reattach_" not in uploaded_relpath
            assert uploaded_relpath.startswith(f"sources/{attached.source_id}/satt-")
            assert list(src_dir.glob("_reattach_*")) == []

            with patch.object(
                svc,
                "reattach_source",
                side_effect=OpenDVError(
                    "simulated reattach failure",
                    error_code=ErrorCode.VERIFICATION_GATE_FAILED,
                ),
            ):
                fail_resp = client.patch(
                    f"/api/v1/projects/p-stage/sources/{attached.source_id}",
                    files={"file": ("v3.csv", b"id,val\n1,99\n", "text/csv")},
                )
            assert fail_resp.status_code == 422
            assert list(src_dir.glob("_reattach_*")) == []

            with (
                patch(
                    "opendv.api._route_helpers.atomic_write_bytes",
                    side_effect=OSError("simulated disk full"),
                ),
                pytest.raises(OSError, match="simulated disk full"),
            ):
                client.post(
                    "/api/v1/projects/import",
                    files={"file": ("broken.opendv.zip", b"not-a-zip", "application/zip")},
                    data={"conflict": "fail", "trust_workspace": "false"},
                )
            assert list((svc.opendv_home / "tmp").glob("opendv_import_*")) == []
    finally:
        svc.close()


def test_api_multipart_source_reattach_rejects_junction_before_staging(
    tmp_path: Path,
) -> None:
    svc = _make_service(tmp_path)
    sources_dir = svc.opendv_home / "projects" / "p-junc" / "sources"
    outside_dir = tmp_path / "outside_junction_target"
    outside_dir.mkdir()
    try:
        svc.init_project(ProjectInitReq(project_id="p-junc", domain_namespace="finance"))
        src_csv = svc.workspace_root / "orig.csv"
        src_csv.write_text("id,val\n1,10\n", encoding="utf-8")
        attached = svc.attach_source(
            "p-junc", SourceAttachReq(kind="csv", uri_or_filename="orig.csv")
        )
        shutil.rmtree(sources_dir)
        _create_dir_junction_or_symlink(sources_dir, outside_dir)

        app = create_app(svc, static_dir=tmp_path / "empty_static")
        with TestClient(app) as client:
            resp = client.patch(
                f"/api/v1/projects/p-junc/sources/{attached.source_id}",
                files={"file": ("evil.csv", b"id,val\n1,2\n", "text/csv")},
            )
        assert resp.status_code == 422, resp.text
        assert resp.json()["error_code"] == ErrorCode.ARCHIVE_SECURITY_VIOLATION
        assert list(outside_dir.iterdir()) == []
    finally:
        if sources_dir.is_symlink() or sources_dir.exists():
            try:
                sources_dir.unlink()
            except OSError:
                sources_dir.rmdir()
        svc.close()


def test_cli_client_remote_get_vault_status_filters_waivers_and_gates_holds(
    tmp_path: Path,
) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-cli-parity", domain_namespace="finance"))
        view = svc.project_service.get_project_view("p-cli-parity")
        ir_payload = CertifiedVaultIR(
            project_id="p-cli-parity",
            ontology_version="ont-0",
            wave_number=1,
            justifications=[
                AntiPatternJustification(
                    waiver_id="WAIV-HUMAN",
                    rule_id="DV-AP-003",
                    entity_name="sat_human",
                    rationale="Human-authored waiver.",
                    actor="human",
                    reviewed_by_v7=False,
                ),
                AntiPatternJustification(
                    waiver_id="WAIV-AGENT-V7",
                    rule_id="DV-AP-004",
                    entity_name="sat_v7",
                    rationale="Agent waiver accepted by V7.",
                    actor="agent",
                    reviewed_by_v7=True,
                ),
                AntiPatternJustification(
                    waiver_id="WAIV-AGENT-UNREV",
                    rule_id="DV-AP-005",
                    entity_name="sat_unrev",
                    rationale="Unreviewed agent waiver should be filtered.",
                    actor="agent",
                    reviewed_by_v7=False,
                ),
            ],
        ).model_dump(mode="json")
        svc.project_service.commit_changeset(
            ProjectChangeSet(
                project_id="p-cli-parity",
                required_lease_epoch=view.lease_fence_epoch,
                wave_mutations=[
                    WaveMutation(
                        action="update",
                        wave_id="wave-1",
                        certification_status="CERTIFIED",
                        active_vault_ir_rev_id="ir-w1",
                    )
                ],
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id="ir-w1",
                        kind=ArtifactKind.VAULT_IR,
                        key="wave-1",
                        wave_id="wave-1",
                        content_sha256=sha256_jcs(ir_payload),
                        payload=ir_payload,
                        metadata=RevisionMetadata(actor="human", reason="parity test"),
                    )
                ],
            )
        )
        hold_q = ClarificationQuestion(
            question_id="q-hold-1",
            concept_name="Account",
            title="Confirm key",
            prompt="Confirm business key?",
            sample_rows=["A1"],
            impact_if_locked="Locks hub_account.",
        )
        record_run_state(
            svc.runtime_store,
            "p-cli-parity",
            RunStateResp(
                run_id="run-s6-1",
                project_id="p-cli-parity",
                step="step6",
                status="COMPLETED",
                policy="strict",
                phase="done",
                attempt=1,
                budget_turns_used=1,
                budget_tokens_used=100,
                pending_questions=[hold_q],
            ),
        )

        save_cegar_result(
            svc.runtime_store,
            "p-cli-parity",
            "run-s6-1",
            DVModelingResult(
                run_id="run-s6-1",
                status="CERTIFIED",
                next_action="READY_FOR_DOWNSTREAM",
                policy="strict",
                wave_number=1,
                attempts_used=1,
            ),
        )

        app = create_app(svc, static_dir=tmp_path / "empty_static")
        cli = CliClient(
            CliGlobalOptions(api_url="http://127.0.0.1:8765"),
            workspace_root=svc.workspace_root,
            state_dir=tmp_path / "state",
        )
        local_cli = CliClient(
            CliGlobalOptions(api_url=None),
            workspace_root=svc.workspace_root,
            state_dir=tmp_path / "state",
        )
        with TestClient(app) as tc:

            class _BorrowedTestClient:
                def __enter__(self) -> TestClient:
                    return tc

                def __exit__(self, *args: object) -> None:
                    return None

            with patch(
                "opendv.cli._client.httpx.Client",
                side_effect=lambda *a, **kw: _BorrowedTestClient(),
            ):
                vs_done = cli.get_vault_status("p-cli-parity")
                assert vs_done == local_cli.get_vault_status("p-cli-parity")
                assert vs_done.certification_status == "CERTIFIED"
                assert vs_done.status == "CERTIFIED"
                assert vs_done.next_action == "READY_FOR_DOWNSTREAM"
                assert {w.waiver_id for w in vs_done.waived_rules} == {
                    "WAIV-HUMAN",
                    "WAIV-AGENT-V7",
                }
                assert vs_done.open_holds == []

                record_run_state(
                    svc.runtime_store,
                    "p-cli-parity",
                    RunStateResp(
                        run_id="run-s6-1",
                        project_id="p-cli-parity",
                        step="step6",
                        status="HOLD_CHECKPOINTED",
                        policy="strict",
                        phase="hold",
                        attempt=1,
                        budget_turns_used=1,
                        budget_tokens_used=100,
                        pending_questions=[hold_q],
                    ),
                )
                save_cegar_result(
                    svc.runtime_store,
                    "p-cli-parity",
                    "run-s6-1",
                    DVModelingResult(
                        run_id="run-s6-1",
                        status="HOLD_CHECKPOINTED",
                        next_action="ASK_HUMAN_HOLD",
                        policy="strict",
                        wave_number=1,
                        attempts_used=1,
                        pending_questions=[hold_q],
                    ),
                )
                vs_hold = cli.get_vault_status("p-cli-parity")
                assert vs_hold == local_cli.get_vault_status("p-cli-parity")
                assert vs_hold.status == "HOLD_CHECKPOINTED"
                assert len(vs_hold.open_holds) == 1
                assert vs_hold.open_holds[0].question_id == "q-hold-1"
    finally:
        svc.close()


def _make_gate_probe_harness(
    *,
    release_event: asyncio.Event | None = None,
    gate_state: dict[str, asyncio.Event] | None = None,
    sync_boom: bool = False,
) -> DeterministicMockHarness:
    """Build a DeterministicMockHarness supporting async gate blocking and zero-await crashes."""

    async def _on_turn(_req: AgentTurnRequest) -> None:
        ev = gate_state["release"] if gate_state is not None else release_event
        if ev is not None:
            await ev.wait()

    return DeterministicMockHarness(
        fault=MockFaultSpec(
            raise_exception=RuntimeError("boom_zero_await") if sync_boom else None
        ),
        on_turn=_on_turn,
        selector=lambda _req: MockTurnScript(
            structured_output={
                "proposed_ops": [],
                "clarification_questions": [],
                "staged_candidate_ids": [],
                "summary": "Done.",
            },
            text_output="Done.",
            turns_used=1,
            input_tokens=5,
            output_tokens=5,
        ),
    )


_GateProbeHarness = _make_gate_probe_harness


def _seed_project_with_source_and_ontology(
    svc: OpenDVService, project_id: str
) -> None:
    svc.init_project(ProjectInitReq(project_id=project_id, domain_namespace="finance"))
    csv_file = svc.workspace_root / "parties.csv"
    csv_file.write_text("party_id,legal_name\nP1,Acme Corp\n", encoding="utf-8")
    src = svc.attach_source(
        project_id, SourceAttachReq(kind="csv", uri_or_filename=csv_file.name)
    )
    view = svc.project_service.get_project_view(project_id)
    assert view.active_ontology_rev_id is not None
    svc.commit_ontology(
        project_id,
        OntologyCommitReq(
            base_revision_id=view.active_ontology_rev_id,
            rationale="Seed ontology for M3-5 preflight gate tests.",
            waive_quarantine=True,
            operations=[
                AddConcept(
                    concept_uri="urn:finance:Party",
                    concept_name="Party",
                    description="Legal party entity.",
                    key_authority_tier="TIER_1_GLOBAL_STANDARD",
                    bkcc_default="GLOBAL",
                    attributes=[
                        ConceptAttribute(
                            name="party_id",
                            logical_type="UTF8_STRING",
                            sql_type_hint="VARCHAR",
                            nullable=False,
                            is_business_key=True,
                            is_pii=False,
                        ),
                        ConceptAttribute(
                            name="legal_name",
                            logical_type="UTF8_STRING",
                            sql_type_hint="VARCHAR",
                            nullable=False,
                            is_business_key=False,
                            is_pii=False,
                        ),
                    ],
                    table_bindings=[
                        ConceptTableBinding(
                            source_id=src.source_id,
                            table_id=f"{src.source_id}:{csv_file.stem}",
                            col_name="party_id",
                            attribute_name="party_id",
                        ),
                        ConceptTableBinding(
                            source_id=src.source_id,
                            table_id=f"{src.source_id}:{csv_file.stem}",
                            col_name="legal_name",
                            attribute_name="legal_name",
                        ),
                    ],
                )
            ],
        ),
    )


@pytest.mark.asyncio
async def test_run_task_manager_preflight_gate_blocks_202_and_cleans_step4_lease(
    tmp_path: Path,
) -> None:
    release = asyncio.Event()
    release.set()
    gate_state = {"release": release}
    harness = _GateProbeHarness(gate_state=gate_state)
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    svc = OpenDVService(
        workspace_root=ws,
        state_dir=tmp_path / "state",
        harness=harness,
        keyring_backend=InMemoryKeyringBackend(),
    )
    try:
        _seed_project_with_source_and_ontology(svc, "p-preflight-err")
        tm = RunTaskManager()

        # Simulate active lease held by another run -> thread-pool 409 must surface synchronously
        acquire_project_job_lease(
            svc.project_service,
            "p-preflight-err",
            "other-holder",
            harness_provider="agy",
            step="step4",
        )
        with pytest.raises(OpenDVError) as exc4:
            await tm.launch_run(
                svc,
                "p-preflight-err",
                "run4-blocked",
                lambda rid: svc.start_ontology_construction(
                    "p-preflight-err",
                    OntologyConstructReq(discovery_mode="incremental_new"),
                    run_id=rid,
                ),
                step="step4",
            )
        assert exc4.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
        assert svc.list_runs("p-preflight-err") == []
        assert [lease.holder_run_id for lease in svc.list_leases("p-preflight-err")] == [
            "other-holder"
        ]

        with pytest.raises(OpenDVError) as exc6:
            await tm.launch_run(
                svc,
                "p-preflight-err",
                "run6-blocked",
                lambda rid: svc.build_vault(
                    "p-preflight-err", VaultBuildReq(policy="fast"), run_id=rid
                ),
                step="step6",
                policy="fast",
            )
        assert exc6.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
        assert svc.list_runs("p-preflight-err") == []
        assert [lease.holder_run_id for lease in svc.list_leases("p-preflight-err")] == [
            "other-holder"
        ]

        svc.force_release_lease(
            "p-preflight-err",
            lease_key=svc.list_leases("p-preflight-err")[0].lease_key,
            reason="clear test holder",
        )

        # If record_run_state fails inside _prepare_turn_and_claim_lease, lease must be released
        with (
            patch(
                "opendv.service.workflows._discovery_run.record_run_state",
                side_effect=RuntimeError("simulated sqlite write failure"),
            ),
            pytest.raises(RuntimeError, match="simulated sqlite write failure"),
        ):
            await tm.launch_run(
                svc,
                "p-preflight-err",
                "run4-rec-fail",
                lambda rid: svc.start_ontology_construction(
                    "p-preflight-err",
                    OntologyConstructReq(discovery_mode="incremental_new"),
                    run_id=rid,
                ),
                step="step4",
            )
        assert svc.list_leases("p-preflight-err") == []
        assert svc.list_runs("p-preflight-err") == []
    finally:
        svc.close()


@pytest.mark.asyncio
async def test_run_task_manager_persists_running_before_202_and_fails_zero_await_sync(
    tmp_path: Path,
) -> None:
    release = asyncio.Event()
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    harness_ok = _GateProbeHarness(release_event=release, sync_boom=False)
    svc = OpenDVService(
        workspace_root=ws,
        state_dir=tmp_path / "state",
        harness=harness_ok,
        keyring_backend=InMemoryKeyringBackend(),
    )
    try:
        _seed_project_with_source_and_ontology(svc, "p-sse-ready")
        app = create_app(svc, static_dir=tmp_path / "empty_static")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8420",
        ) as client:
            resp = await client.post(
                "/api/v1/projects/p-sse-ready/ontology/construct",
                json={"discovery_mode": "incremental_new"},
            )
            assert resp.status_code == 202, resp.text
            rid = resp.json()["run_id"]
            # Run must already exist in runtime.sqlite right after 202 (never 404)
            get_resp = await client.get(f"/api/v1/projects/p-sse-ready/ontology/runs/{rid}")
            assert get_resp.status_code == 200
            assert get_resp.json()["status"] == "RUNNING"

            release.set()
            async with client.stream(
                "GET", f"/api/v1/projects/p-sse-ready/ontology/runs/{rid}/events"
            ) as sse_resp:
                assert sse_resp.status_code == 200
                body = (await sse_resp.aread()).decode("utf-8")
                assert "RUN_COMPLETED" in body

        # Zero-await crash after signal_run_preflight_ready() must return 500 and mark FAILED
        svc.close()
        harness_boom = _GateProbeHarness(release_event=release, sync_boom=True)
        svc_boom = OpenDVService(
            workspace_root=ws,
            state_dir=tmp_path / "state",
            harness=harness_boom,
            keyring_backend=InMemoryKeyringBackend(),
        )
        try:
            app_boom = create_app(svc_boom, static_dir=tmp_path / "empty_static")
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app_boom, raise_app_exceptions=False),
                base_url="http://127.0.0.1:8420",
            ) as crash_client:
                r_boom = await crash_client.post(
                    "/api/v1/projects/p-sse-ready/runs",
                    json={"policy": "fast"},
                )
                assert r_boom.status_code == 500
                runs_s6 = (
                    await crash_client.get("/api/v1/projects/p-sse-ready/runs?step=step6")
                ).json()
                assert len(runs_s6) == 1
                assert runs_s6[0]["status"] == "FAILED"
                logs_s6 = (
                    await crash_client.get(
                        f"/api/v1/projects/p-sse-ready/runs/{runs_s6[0]['run_id']}/logs"
                    )
                ).json()
                assert any(ev["event_type"] == "RUN_FAILED" for ev in logs_s6["events"])
                assert svc_boom.list_leases("p-sse-ready") == []
        finally:
            svc_boom.close()
    finally:
        svc.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("commit_before_pause", [False, True])
async def test_run_task_manager_mid_to_thread_cancel_step6_build_vault_probe_5b(
    tmp_path: Path,
    commit_before_pause: bool,
) -> None:
    """Probe 5b-det: mid-to_thread launch_run cancel in build_vault leaves no lease or RUNNING row."""
    from opendv.service.workflows import vault_svc as vault_svc_mod

    release = asyncio.Event()
    release.set()
    gate_state = {"release": release}
    harness = _GateProbeHarness(gate_state=gate_state)
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    svc = OpenDVService(
        workspace_root=ws,
        state_dir=tmp_path / "state",
        harness=harness,
        keyring_backend=InMemoryKeyringBackend(),
    )
    try:
        pid = f"p-cancel-5b-{int(commit_before_pause)}"
        _seed_project_with_source_and_ontology(svc, pid)
        tm = RunTaskManager()

        entered = threading.Event()
        proceed = threading.Event()
        finished = threading.Event()
        orig_prepare = vault_svc_mod.prepare_build_turn_and_lease

        def _gated_prepare(*args: Any, **kwargs: Any) -> Any:
            try:
                if commit_before_pause:
                    res = orig_prepare(*args, **kwargs)
                    entered.set()
                    proceed.wait(timeout=5.0)
                    return res
                entered.set()
                proceed.wait(timeout=5.0)
                return orig_prepare(*args, **kwargs)
            finally:
                finished.set()

        with patch.object(vault_svc_mod, "prepare_build_turn_and_lease", side_effect=_gated_prepare):
            launcher = asyncio.create_task(
                tm.launch_run(
                    svc,
                    pid,
                    "run6-cancel-5b",
                    lambda rid: svc.build_vault(pid, VaultBuildReq(policy="fast"), run_id=rid),
                    step="step6",
                    policy="fast",
                )
            )
            assert await asyncio.to_thread(entered.wait, 5.0)
            launcher.cancel()
            await asyncio.sleep(0.02)
            assert not launcher.done()
            proceed.set()
            with pytest.raises(asyncio.CancelledError):
                await launcher

        assert finished.is_set()
        assert svc.list_leases(pid) == []
        runs_after = svc.list_runs(pid)
        assert [r for r in runs_after if r.status == "RUNNING"] == []
        if not commit_before_pause:
            assert runs_after == []
        else:
            assert [r.status for r in runs_after] == ["FAILED"]

        # Immediate follow-up launch must succeed without 409 PROJECT_JOB_ACTIVE
        hold_release = asyncio.Event()
        gate_state["release"] = hold_release
        followup = await tm.launch_run(
            svc,
            pid,
            "run6-followup-5b",
            lambda rid: svc.build_vault(pid, VaultBuildReq(policy="fast"), run_id=rid),
            step="step6",
            policy="fast",
        )
        assert followup.status == "RUNNING"
        hold_release.set()
        await tm.shutdown()
    finally:
        svc.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("commit_before_pause", [False, True])
async def test_run_task_manager_mid_to_thread_cancel_step4_discovery_probe_5c(
    tmp_path: Path,
    commit_before_pause: bool,
) -> None:
    """Probe 5c-det: mid-to_thread launch_run cancel in _execute_turn leaves no lease or RUNNING row."""
    from opendv.service.workflows._discovery_run import DiscoveryRunHelper

    release = asyncio.Event()
    release.set()
    gate_state = {"release": release}
    harness = _GateProbeHarness(gate_state=gate_state)
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    svc = OpenDVService(
        workspace_root=ws,
        state_dir=tmp_path / "state",
        harness=harness,
        keyring_backend=InMemoryKeyringBackend(),
    )
    try:
        pid = f"p-cancel-5c-{int(commit_before_pause)}"
        _seed_project_with_source_and_ontology(svc, pid)
        tm = RunTaskManager()

        entered = threading.Event()
        proceed = threading.Event()
        finished = threading.Event()
        orig_prepare = DiscoveryRunHelper._prepare_turn_and_claim_lease

        def _gated_prepare(self: DiscoveryRunHelper, *args: Any, **kwargs: Any) -> Any:
            try:
                if commit_before_pause:
                    res = orig_prepare(self, *args, **kwargs)
                    entered.set()
                    proceed.wait(timeout=5.0)
                    return res
                entered.set()
                proceed.wait(timeout=5.0)
                return orig_prepare(self, *args, **kwargs)
            finally:
                finished.set()

        with patch.object(DiscoveryRunHelper, "_prepare_turn_and_claim_lease", _gated_prepare):
            launcher = asyncio.create_task(
                tm.launch_run(
                    svc,
                    pid,
                    "run4-cancel-5c",
                    lambda rid: svc.start_ontology_construction(
                        pid,
                        OntologyConstructReq(discovery_mode="incremental_new"),
                        run_id=rid,
                    ),
                    step="step4",
                )
            )
            assert await asyncio.to_thread(entered.wait, 5.0)
            launcher.cancel()
            await asyncio.sleep(0.02)
            assert not launcher.done()
            proceed.set()
            with pytest.raises(asyncio.CancelledError):
                await launcher

        assert finished.is_set()
        assert svc.list_leases(pid) == []
        runs_after = svc.list_runs(pid)
        assert [r for r in runs_after if r.status == "RUNNING"] == []
        if not commit_before_pause:
            assert runs_after == []
        else:
            assert [r.status for r in runs_after] == ["FAILED"]

        # Immediate follow-up launch must succeed without 409 PROJECT_JOB_ACTIVE
        hold_release = asyncio.Event()
        gate_state["release"] = hold_release
        followup = await tm.launch_run(
            svc,
            pid,
            "run4-followup-5c",
            lambda rid: svc.start_ontology_construction(
                pid,
                OntologyConstructReq(discovery_mode="incremental_new"),
                run_id=rid,
            ),
            step="step4",
        )
        assert followup.status == "RUNNING"
        hold_release.set()
        await tm.shutdown()
    finally:
        svc.close()

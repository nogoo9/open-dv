"""White-box unit tests for M5-1 stale_lease_epoch lease fencing across Steps 4, 6, and 7."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from opendv.agents import AgentHarnessPort, AgentTurnRequest, AgentTurnResult
from opendv.agents.ports import RunEventSink, ScoutToolDispatcher
from opendv.models.diagnostics import ClarificationQuestion
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.ontology import ConceptAttribute, ConceptTableBinding
from opendv.models.ontology_deltas import AddConcept
from opendv.models.project import (
    HarnessProvider,
    RevisionMetadata,
    StagedCandidateSpec,
)
from opendv.models.project_spi import ArtifactKind
from opendv.models.sources import ExternalMcpServerSpec
from opendv.models.vault_ir import (
    BusinessKeyPart,
    ColumnTriageEntry,
    DraftField,
    DraftHubSpec,
    DraftSatelliteSpec,
    DraftSourceBinding,
    DraftVaultIR,
)
from opendv.models.wire_dtos_discovery import (
    ConceptMemoryUpdate,
    HoldAnswersReq,
    OntologyCommitReq,
    OntologyConstructReq,
    ProjectInitReq,
    RunControlReq,
    SourceAttachReq,
)
from opendv.models.wire_dtos_vault import (
    HorizonCriticVerdict,
    SemanticCriticVerdict,
    StorageTargetReq,
    VaultBuildReq,
)
from opendv.service import OpenDVService
from opendv.service._mcp_grounding_tool import coord_ground_columns
from opendv.service._mcp_ports import list_all_project_artifacts, stage_candidate_writes
from opendv.service._mcp_tools import coord_ask_domain_clarification
from opendv.service.external_mcp import ExternalMcpGateway
from opendv.service.mcp_broker import JobMcpBroker
from opendv.service.workflows._harness_factory import (
    acquire_project_job_lease,
    active_job_lease_key,
    duckdb_write_lease_key,
)
from opendv.service.workflows._run_adapters import load_latest_run_state
from opendv.service.workflows._vault_helpers import load_cegar_result, persist_cegar_result
from opendv.storage import materialize_duckdb_local as real_materialize_duckdb_local
from tests.helpers import InMemoryKeyringBackend


def _make_service(
    tmp_path: Path, *, harness: AgentHarnessPort | None = None
) -> OpenDVService:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return OpenDVService(
        workspace_root=ws,
        state_dir=tmp_path / "state",
        harness=harness,
        keyring_backend=InMemoryKeyringBackend(),
    )


def _setup_csv_and_ontology(
    svc: OpenDVService, project_id: str
) -> tuple[str, str, str]:
    svc.init_project(ProjectInitReq(project_id=project_id, domain_namespace="finance"))
    csv_file = svc.workspace_root / "accounts.csv"
    csv_file.write_text("acct_id,balance\nA1,100\nA2,250\n", encoding="utf-8")
    src = svc.attach_source(
        project_id, SourceAttachReq(kind="csv", uri_or_filename="accounts.csv")
    )
    table_id = f"{src.source_id}:accounts"
    base_rev = svc.get_project(project_id).active_ontology_rev_id
    assert base_rev is not None
    ont = svc.commit_ontology(
        project_id,
        OntologyCommitReq(
            base_revision_id=base_rev,
            operations=[
                AddConcept(
                    concept_uri="urn:finance:Account",
                    concept_name="Account",
                    description="Financial account entity.",
                    key_authority_tier="TIER_1_GLOBAL_STANDARD",
                    bkcc_default="GLOBAL",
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
                            name="balance",
                            logical_type="INT64",
                            sql_type_hint="BIGINT",
                            nullable=False,
                            is_business_key=False,
                            is_pii=False,
                        ),
                    ],
                    table_bindings=[
                        ConceptTableBinding(
                            source_id=src.source_id,
                            table_id=table_id,
                            col_name="acct_id",
                            attribute_name="acct_id",
                        ),
                        ConceptTableBinding(
                            source_id=src.source_id,
                            table_id=table_id,
                            col_name="balance",
                            attribute_name="balance",
                        ),
                    ],
                )
            ],
            waive_quarantine=True,
            rationale="Commit Account concept for lease fencing tests.",
        ),
    )
    return src.source_id, table_id, ont.ontology_version


def _draft_ir(
    project_id: str,
    source_id: str,
    table_id: str,
    *,
    ontology_version: str = "0.1.0",
    wave_number: int = 1,
    pending_clarifications: list[ClarificationQuestion] | None = None,
) -> DraftVaultIR:
    return DraftVaultIR(
        project_id=project_id,
        ontology_version=ontology_version,
        wave_number=wave_number,
        hubs=[
            DraftHubSpec(
                hub_name="hub_account",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id=table_id,
                        col_name="acct_id",
                        source_id=source_id,
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id=source_id,
                        table_id=table_id,
                        col_mappings={"acct_id": "acct_id"},
                    )
                ],
            )
        ],
        links=[],
        satellites=[
            DraftSatelliteSpec(
                sat_name="sat_account_core",
                sat_kind="STANDARD",
                parent_name="hub_account",
                source_bindings=[
                    DraftSourceBinding(
                        source_id=source_id,
                        table_id=table_id,
                        col_mappings={"balance": "balance"},
                    )
                ],
                attributes=[
                    DraftField(
                        name="balance",
                        logical_type="INT64",
                        nullable=False,
                        is_pii=False,
                    )
                ],
            )
        ],
        column_triage=[
            ColumnTriageEntry(
                table_id=table_id,
                col_name="acct_id",
                disposition="MODELED",
                target_ref="hub_account",
            ),
            ColumnTriageEntry(
                table_id=table_id,
                col_name="balance",
                disposition="MODELED",
                target_ref="sat_account_core",
            ),
        ],
        pending_clarifications=list(pending_clarifications or []),
    )


class _BarrierVaultHarness(AgentHarnessPort):
    """Step 6 harness supporting async barrier pause on a chosen agent_id."""

    def __init__(
        self,
        *,
        draft_ir: DraftVaultIR,
        barrier_agent: str | None = None,
        entered: asyncio.Event | None = None,
        release: asyncio.Event | None = None,
        clarifications_on_first_ship: list[ClarificationQuestion] | None = None,
    ) -> None:
        self._draft_ir = draft_ir
        self._barrier_agent = barrier_agent
        self._entered = entered
        self._release = release
        self._clarifications = list(clarifications_on_first_ship or [])
        self._ship_calls = 0

    @property
    def provider_name(self) -> HarnessProvider:
        return "agy"

    async def run_turn(
        self,
        request: AgentTurnRequest,
        *,
        event_sink: RunEventSink | None = None,
        scout_dispatcher: ScoutToolDispatcher | None = None,
    ) -> AgentTurnResult:
        _ = event_sink, scout_dispatcher
        if (
            self._barrier_agent == request.agent_id
            and self._entered is not None
            and self._release is not None
        ):
            self._entered.set()
            await self._release.wait()

        if request.agent_id == "ship-vault":
            self._ship_calls += 1
            draft = self._draft_ir
            if self._ship_calls == 1 and self._clarifications:
                draft = draft.model_copy(update={"pending_clarifications": self._clarifications})
            else:
                draft = draft.model_copy(update={"pending_clarifications": []})
            return AgentTurnResult(
                agent_id=request.agent_id,
                provider="agy",
                model_id="mock-agy",
                structured_output=draft.model_dump(mode="json"),
                text_output="DraftVaultIR synthesized.",
                turns_used=1,
                total_tokens=100,
            )
        if request.agent_id == "dv-semantic-critic":
            return AgentTurnResult(
                agent_id=request.agent_id,
                provider="agy",
                model_id="mock-agy",
                structured_output=SemanticCriticVerdict(
                    score=94, findings=[], accepted_waiver_ids=[]
                ).model_dump(mode="json"),
                text_output="V7 passed.",
                turns_used=1,
                total_tokens=50,
            )
        if request.agent_id == "dv-horizon-critic":
            return AgentTurnResult(
                agent_id=request.agent_id,
                provider="agy",
                model_id="mock-agy",
                structured_output=HorizonCriticVerdict(
                    score=90,
                    classification="REASONABLY_STABLE",
                    absorbed_natively=["schema_growth"],
                ).model_dump(mode="json"),
                text_output="V8 passed.",
                turns_used=1,
                total_tokens=50,
            )
        raise AssertionError(f"Unexpected agent_id: {request.agent_id}")


class _BarrierStep4Harness(AgentHarnessPort):
    """Step 4 coordinator harness supporting barrier pause and optional MCP hold call."""

    def __init__(
        self,
        *,
        proposed_ops: list[dict[str, Any]],
        entered: asyncio.Event | None = None,
        release: asyncio.Event | None = None,
        call_ask_hold: bool = False,
    ) -> None:
        self._proposed_ops = proposed_ops
        self._entered = entered
        self._release = release
        self._call_ask_hold = call_ask_hold

    @property
    def provider_name(self) -> HarnessProvider:
        return "agy"

    async def run_turn(
        self,
        request: AgentTurnRequest,
        *,
        event_sink: RunEventSink | None = None,
        scout_dispatcher: ScoutToolDispatcher | None = None,
    ) -> AgentTurnResult:
        _ = event_sink, scout_dispatcher
        if self._entered is not None and self._release is not None:
            self._entered.set()
            await self._release.wait()

        if self._call_ask_hold:
            from mcp.client.session import ClientSession
            from mcp.client.streamable_http import streamable_http_client

            assert request.broker_url is not None and request.role_token is not None
            async with (
                httpx.AsyncClient(
                    headers={"Authorization": f"Bearer {request.role_token}"}
                ) as hc,
                streamable_http_client(request.broker_url, http_client=hc) as (r, w),
                ClientSession(r, w) as sess,
            ):
                await sess.initialize()
                res = await sess.call_tool(
                    "ask_domain_clarification",
                    {
                        "questions": [
                            {
                                "question_id": "q-mcp-hold",
                                "concept_name": "Account",
                                "title": "Confirm grain",
                                "prompt": "Confirm account grain?",
                                "sample_rows": ["acct_id=A1"],
                                "impact_if_locked": "Locks hub_account.",
                            }
                        ]
                    },
                )
                if getattr(res, "isError", False) or getattr(res, "is_error", False):
                    raise OpenDVError(
                        str(res.content),
                        error_code=ErrorCode.PROJECT_JOB_ACTIVE,
                        context={"reason": "stale_lease_epoch"},
                    )

        return AgentTurnResult(
            agent_id=request.agent_id,
            provider="agy",
            model_id="mock-agy",
            structured_output={
                "proposed_ops": self._proposed_ops,
                "clarification_questions": [],
                "staged_candidate_ids": [],
                "summary": "Step 4 turn complete.",
            },
            text_output="Step 4 turn complete.",
            turns_used=1,
            total_tokens=80,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("seal", [False, True])
async def test_vault_build_delayed_worker_fenced_stale_lease_epoch(
    tmp_path: Path, seal: bool
) -> None:
    sub = tmp_path / ("seal_true" if seal else "seal_false")
    svc_init = _make_service(sub)
    try:
        src_id, tid, ont_ver = _setup_csv_and_ontology(svc_init, "p-vbuild")
    finally:
        svc_init.close()

    entered = asyncio.Event()
    release = asyncio.Event()
    harness = _BarrierVaultHarness(
        draft_ir=_draft_ir("p-vbuild", src_id, tid, ontology_version=ont_ver),
        barrier_agent="ship-vault",
        entered=entered,
        release=release,
    )
    svc = _make_service(sub, harness=harness)
    try:
        task = asyncio.create_task(
            svc.build_vault(
                "p-vbuild",
                VaultBuildReq(policy="balanced"),
                run_id="run-delayed-vb",
                seal=seal,
            )
        )
        await asyncio.wait_for(entered.wait(), timeout=5.0)

        rel = svc.force_release_lease(
            "p-vbuild",
            lease_key=active_job_lease_key("p-vbuild"),
            reason="steward force release mid-vault",
        )
        assert rel.released is True
        release.set()

        with pytest.raises(OpenDVError) as exc_info:
            await task
        assert exc_info.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
        assert (exc_info.value.context or {}).get("reason") == "stale_lease_epoch"

        st = load_latest_run_state(svc.runtime_store, "p-vbuild", "run-delayed-vb")
        assert st.status == "FAILED"
        events = svc.runtime_store.tail_run_events("p-vbuild", "run-delayed-vb").events
        failed_evs = [e for e in events if e.event_type == "RUN_FAILED"]
        assert len(failed_evs) == 1
        assert failed_evs[0].payload.get("error_code") == ErrorCode.PROJECT_JOB_ACTIVE

        # Fenced worker must not leave phantom cegar_result or commit Vault IR
        assert load_cegar_result(svc.runtime_store, "p-vbuild", "run-delayed-vb") is None
        proj = svc.get_project("p-vbuild")
        assert proj.active_vault_ir_rev_id is None
        assert proj.open_wave_id == "wave-1"
        vstatus = svc.get_vault_status("p-vbuild", run_id="run-delayed-vb")
        assert vstatus.status == "FAILED"
    finally:
        svc.close()


@pytest.mark.asyncio
async def test_vault_split_brain_worker_a_fenced_does_not_clobber_worker_b(
    tmp_path: Path,
) -> None:
    svc_init = _make_service(tmp_path)
    try:
        src_id, tid, ont_ver = _setup_csv_and_ontology(svc_init, "p-split")
    finally:
        svc_init.close()

    entered_a = asyncio.Event()
    release_a = asyncio.Event()
    harness_a = _BarrierVaultHarness(
        draft_ir=_draft_ir("p-split", src_id, tid, ontology_version=ont_ver),
        barrier_agent="ship-vault",
        entered=entered_a,
        release=release_a,
    )
    harness_b = _BarrierVaultHarness(
        draft_ir=_draft_ir("p-split", src_id, tid, ontology_version=ont_ver),
    )
    svc_a = _make_service(tmp_path, harness=harness_a)
    svc_b = _make_service(tmp_path, harness=harness_b)
    try:
        task_a = asyncio.create_task(
            svc_a.build_vault("p-split", VaultBuildReq(policy="balanced"), run_id="run-a")
        )
        await asyncio.wait_for(entered_a.wait(), timeout=5.0)
        svc_b.force_release_lease(
            "p-split",
            lease_key=active_job_lease_key("p-split"),
            reason="steward takeover for worker B",
        )
        res_b = await svc_b.build_vault(
            "p-split", VaultBuildReq(policy="balanced"), run_id="run-b"
        )
        assert res_b.status == "COMPLETED"
        ir_b = svc_b.get_project("p-split").active_vault_ir_rev_id
        assert ir_b is not None

        release_a.set()
        with pytest.raises(OpenDVError) as exc_a:
            await task_a
        assert exc_a.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
        assert (exc_a.value.context or {}).get("reason") == "stale_lease_epoch"
        assert load_cegar_result(svc_a.runtime_store, "p-split", "run-a") is None
        assert svc_b.get_project("p-split").active_vault_ir_rev_id == ir_b
    finally:
        svc_a.close()
        svc_b.close()


@pytest.mark.asyncio
async def test_vault_submit_decisions_and_horizon_review_fenced_stale_lease_epoch(
    tmp_path: Path,
) -> None:
    # Part 1: submit_vault_decisions delayed worker
    sub1 = tmp_path / "resume"
    svc_init1 = _make_service(sub1)
    try:
        src1, tid1, ont1 = _setup_csv_and_ontology(svc_init1, "p-res-fence")
    finally:
        svc_init1.close()

    entered_res = asyncio.Event()
    release_res = asyncio.Event()
    q_hold = ClarificationQuestion(
        question_id="q-vault-hold",
        concept_name="Account",
        title="Confirm grain",
        prompt="Confirm acct_id?",
        sample_rows=["A1"],
        impact_if_locked="Locks hub_account.",
    )
    h1 = _BarrierVaultHarness(
        draft_ir=_draft_ir("p-res-fence", src1, tid1, ontology_version=ont1),
        clarifications_on_first_ship=[q_hold],
    )
    svc1 = _make_service(sub1, harness=h1)
    try:
        hold_run = await svc1.build_vault(
            "p-res-fence", VaultBuildReq(policy="balanced"), run_id="run-hold-1"
        )
        assert hold_run.status == "HOLD_CHECKPOINTED"

        # Enable barrier on second ship-vault turn (during submit_vault_decisions)
        h1._barrier_agent = "ship-vault"
        h1._entered = entered_res
        h1._release = release_res

        resume_task = asyncio.create_task(
            svc1.submit_vault_decisions(
                "p-res-fence",
                "run-hold-1",
                HoldAnswersReq(answers={"q-vault-hold": "acct_id"}),
            )
        )
        await asyncio.wait_for(entered_res.wait(), timeout=5.0)
        svc1.force_release_lease(
            "p-res-fence",
            lease_key=active_job_lease_key("p-res-fence"),
            reason="force release during hold resume",
        )
        release_res.set()

        with pytest.raises(OpenDVError) as exc_res:
            await resume_task
        assert exc_res.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
        assert (exc_res.value.context or {}).get("reason") == "stale_lease_epoch"
        assert svc1.get_project("p-res-fence").active_vault_ir_rev_id is None
        prior_saved = load_cegar_result(svc1.runtime_store, "p-res-fence", "run-hold-1")
        assert prior_saved is not None and prior_saved.status == "HOLD_CHECKPOINTED"
    finally:
        svc1.close()

    # Part 2: send_vault_control(..., action="horizon-review") delayed worker
    sub2 = tmp_path / "horizon"
    svc_init2 = _make_service(sub2)
    try:
        src2, tid2, ont2 = _setup_csv_and_ontology(svc_init2, "p-hor-fence")
    finally:
        svc_init2.close()

    entered_hor = asyncio.Event()
    release_hor = asyncio.Event()
    h2 = _BarrierVaultHarness(
        draft_ir=_draft_ir("p-hor-fence", src2, tid2, ontology_version=ont2),
    )
    svc2 = _make_service(sub2, harness=h2)
    try:
        fast_run = await svc2.build_vault(
            "p-hor-fence", VaultBuildReq(policy="fast"), run_id="run-fast-1"
        )
        assert fast_run.status == "COMPLETED"
        fast_ir_rev = svc2.get_project("p-hor-fence").active_vault_ir_rev_id
        assert fast_ir_rev is not None

        h2._barrier_agent = "dv-horizon-critic"
        h2._entered = entered_hor
        h2._release = release_hor

        hor_task = asyncio.create_task(
            svc2.send_vault_control(
                "p-hor-fence",
                "run-fast-1",
                RunControlReq(action="horizon-review"),
            )
        )
        await asyncio.wait_for(entered_hor.wait(), timeout=5.0)
        svc2.force_release_lease(
            "p-hor-fence",
            lease_key=active_job_lease_key("p-hor-fence"),
            reason="force release during horizon upgrade",
        )
        release_hor.set()

        with pytest.raises(OpenDVError) as exc_hor:
            await hor_task
        assert exc_hor.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
        assert (exc_hor.value.context or {}).get("reason") == "stale_lease_epoch"
        assert svc2.get_project("p-hor-fence").active_vault_ir_rev_id == fast_ir_rev
        w1 = svc2.get_wave_detail("p-hor-fence", "wave-1").wave
        assert w1.certification_status == "CERTIFIED_FAST"
    finally:
        svc2.close()


@pytest.mark.asyncio
async def test_vault_hold_checkpoint_save_fenced_stale_lease_epoch(tmp_path: Path) -> None:
    svc_init = _make_service(tmp_path)
    try:
        src_id, tid, ont_ver = _setup_csv_and_ontology(svc_init, "p-vhold-fence")
    finally:
        svc_init.close()

    entered = asyncio.Event()
    release = asyncio.Event()
    q_hold = ClarificationQuestion(
        question_id="q-vhold-fenced",
        concept_name="Account",
        title="Confirm grain",
        prompt="Confirm acct_id?",
        sample_rows=["A1"],
        impact_if_locked="Locks hub_account.",
    )
    harness = _BarrierVaultHarness(
        draft_ir=_draft_ir("p-vhold-fence", src_id, tid, ontology_version=ont_ver),
        barrier_agent="ship-vault",
        entered=entered,
        release=release,
        clarifications_on_first_ship=[q_hold],
    )
    svc = _make_service(tmp_path, harness=harness)
    try:
        task = asyncio.create_task(
            svc.build_vault("p-vhold-fence", VaultBuildReq(policy="balanced"), run_id="run-hf")
        )
        await asyncio.wait_for(entered.wait(), timeout=5.0)
        svc.force_release_lease(
            "p-vhold-fence",
            lease_key=active_job_lease_key("p-vhold-fence"),
            reason="force release before hold checkpoint",
        )
        release.set()

        with pytest.raises(OpenDVError) as exc_info:
            await task
        assert exc_info.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
        assert (exc_info.value.context or {}).get("reason") == "stale_lease_epoch"
        assert svc.runtime_store.get_run_state("p-vhold-fence", "run-hf", "run_checkpoint") is None
        assert load_latest_run_state(svc.runtime_store, "p-vhold-fence", "run-hf").status == "FAILED"
    finally:
        svc.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("with_ops", [True, False])
async def test_discovery_step4_delayed_worker_fenced_stale_lease_epoch(
    tmp_path: Path, with_ops: bool
) -> None:
    sub = tmp_path / ("with_ops" if with_ops else "no_ops")
    svc_init = _make_service(sub)
    try:
        svc_init.init_project(ProjectInitReq(project_id="p-s4", domain_namespace="finance"))
        csv_file = svc_init.workspace_root / "parties.csv"
        csv_file.write_text("party_id,legal_name\nP1,Acme\n", encoding="utf-8")
        svc_init.attach_source("p-s4", SourceAttachReq(kind="csv", uri_or_filename="parties.csv"))
    finally:
        svc_init.close()

    entered = asyncio.Event()
    release = asyncio.Event()
    ops = (
        [
            {
                "op_type": "AddConcept",
                "concept_uri": "urn:finance:Party",
                "concept_name": "Party",
                "description": "Counterparty.",
                "key_authority_tier": "TIER_1_GLOBAL_STANDARD",
            }
        ]
        if with_ops
        else []
    )
    harness = _BarrierStep4Harness(proposed_ops=ops, entered=entered, release=release)
    svc = _make_service(sub, harness=harness)
    try:
        task = asyncio.create_task(
            svc.start_ontology_construction(
                "p-s4",
                OntologyConstructReq(discovery_mode="incremental_new"),
                run_id="run4-fenced",
            )
        )
        await asyncio.wait_for(entered.wait(), timeout=5.0)
        svc.force_release_lease(
            "p-s4",
            lease_key=active_job_lease_key("p-s4"),
            reason="force release mid step4",
        )
        release.set()

        with pytest.raises(OpenDVError) as exc_info:
            await task
        assert exc_info.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
        assert (exc_info.value.context or {}).get("reason") == "stale_lease_epoch"

        st = load_latest_run_state(svc.runtime_store, "p-s4", "run4-fenced")
        assert st.status == "FAILED"
        events = svc.runtime_store.tail_run_events("p-s4", "run4-fenced").events
        assert any(e.event_type == "RUN_FAILED" for e in events)
        assert not any(e.event_type == "RUN_COMPLETED" for e in events)

        staged = list_all_project_artifacts(
            svc.project_service, "p-s4", kind=ArtifactKind.STAGED_CANDIDATE
        )
        assert staged == []
        audits = list_all_project_artifacts(
            svc.project_service, "p-s4", kind=ArtifactKind.AUDIT_LOG, include_payload=True
        )
        assert not any(
            isinstance(a.payload, dict) and a.payload.get("event_type") == "STEP4_DISCOVERY_TURN"
            for a in audits
        )
    finally:
        svc.close()


@pytest.mark.asyncio
async def test_discovery_mcp_hold_normal_vs_force_released_and_tools_fenced(
    tmp_path: Path,
) -> None:
    # 1. Normal MCP hold via start_ontology_construction (without force-release) succeeds cleanly
    sub_ok = tmp_path / "hold_ok"
    svc_init = _make_service(sub_ok)
    try:
        svc_init.init_project(ProjectInitReq(project_id="p-hold-ok", domain_namespace="finance"))
        csv_file = svc_init.workspace_root / "accounts.csv"
        csv_file.write_text("acct_id,balance\nA1,100\n", encoding="utf-8")
        svc_init.attach_source(
            "p-hold-ok", SourceAttachReq(kind="csv", uri_or_filename="accounts.csv")
        )
    finally:
        svc_init.close()

    svc_ok = _make_service(
        sub_ok,
        harness=_BarrierStep4Harness(proposed_ops=[], call_ask_hold=True),
    )
    try:
        hold_state = await svc_ok.start_ontology_construction(
            "p-hold-ok",
            OntologyConstructReq(discovery_mode="incremental_new"),
            run_id="run4-hold-ok",
        )
        assert hold_state.status == "HOLD_CHECKPOINTED"
        assert svc_ok.list_leases("p-hold-ok") == []
        audits = list_all_project_artifacts(
            svc_ok.project_service,
            "p-hold-ok",
            kind=ArtifactKind.AUDIT_LOG,
            include_payload=True,
        )
        assert any(
            isinstance(a.payload, dict)
            and a.payload.get("event_type") == "STEP4_DISCOVERY_TURN"
            for a in audits
        )
    finally:
        svc_ok.close()

    # 2. Force-released worker calling coord_ask_domain_clarification, coord_ground_columns,
    #    and ExternalMcpGateway with bound expected_lease_epoch fails 409 stale_lease_epoch
    sub_fence = tmp_path / "hold_fenced"
    svc_f = _make_service(sub_fence)
    try:
        svc_f.init_project(ProjectInitReq(project_id="p-hold-fence", domain_namespace="finance"))
        csv_f = svc_f.workspace_root / "accounts.csv"
        csv_f.write_text("acct_id,balance\nA1,100\n", encoding="utf-8")
        svc_f.attach_source(
            "p-hold-fence", SourceAttachReq(kind="csv", uri_or_filename="accounts.csv")
        )
        lease = acquire_project_job_lease(
            svc_f.project_service,
            "p-hold-fence",
            "run4-tool-fence",
            harness_provider="agy",
            step="step4",
        )
        broker = JobMcpBroker(
            project_id="p-hold-fence",
            run_id="run4-tool-fence",
            project_service=svc_f.project_service,
            runtime_store=svc_f.runtime_store,
            expected_lease_epoch=lease.lease_epoch,
        )
        svc_f.force_release_lease(
            "p-hold-fence",
            lease_key=lease.lease_key,
            reason="steward force release",
        )

        q = ClarificationQuestion(
            question_id="q-fenced",
            concept_name="Account",
            title="Hold",
            prompt="Confirm?",
            sample_rows=["A1"],
            impact_if_locked="Locks hub_account.",
        )
        with pytest.raises(OpenDVError) as exc_hold:
            await coord_ask_domain_clarification(broker.context, [q])
        assert exc_hold.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
        assert (exc_hold.value.context or {}).get("reason") == "stale_lease_epoch"
        assert (
            svc_f.runtime_store.get_run_state(
                "p-hold-fence", "run4-tool-fence", "run_checkpoint"
            )
            is None
        )

        with pytest.raises(OpenDVError) as exc_ground:
            coord_ground_columns(broker.context)
        assert exc_ground.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
        assert (exc_ground.value.context or {}).get("reason") == "stale_lease_epoch"

        # ExternalMcpGateway with bound expected_lease_epoch also fences on receipt commit
        svc_f.settings_store.save_mcp_servers(
            [
                ExternalMcpServerSpec(
                    server_id="ext-1",
                    transport="streamable_http",
                    url="https://example.invalid/mcp",
                    enabled=True,
                    allow_scout_calls=True,
                    allowed_stages=["step4_discovery"],
                )
            ]
        )

        async def _fake_call_http(*_args: Any, **_kwargs: Any) -> SimpleNamespace:
            return SimpleNamespace(isError=False, content=[{"text": "clean payload"}])

        gw = ExternalMcpGateway(
            project_service=svc_f.project_service,
            secret_store=svc_f.secret_store,
            settings_store=svc_f.settings_store,
            expected_lease_epoch=lease.lease_epoch,
        )
        gw._call_http = _fake_call_http  # type: ignore[method-assign]
        with pytest.raises(OpenDVError) as exc_gw:
            await gw.invoke_tool(
                project_id="p-hold-fence",
                run_id="run4-tool-fence",
                server_id="ext-1",
                tool_name="lookup",
                arguments={"q": "Account"},
            )
        assert exc_gw.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
        assert (exc_gw.value.context or {}).get("reason") == "stale_lease_epoch"
    finally:
        svc_f.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("seal", [True, False])
async def test_storage_migrate_target_delayed_worker_fenced_stale_lease_epoch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seal: bool
) -> None:
    sub = tmp_path / ("mig_seal" if seal else "mig_unsealed")
    svc_init = _make_service(sub)
    try:
        src_id, tid, ont_ver = _setup_csv_and_ontology(svc_init, "p-mig")
    finally:
        svc_init.close()

    harness = _BarrierVaultHarness(
        draft_ir=_draft_ir("p-mig", src_id, tid, ontology_version=ont_ver)
    )
    svc = _make_service(sub, harness=harness)
    try:
        built = await svc.build_vault("p-mig", VaultBuildReq(policy="balanced"))
        assert built.status == "COMPLETED"

        def _force_release_mid_materialize(*args: Any, **kwargs: Any) -> Any:
            resp = real_materialize_duckdb_local(*args, **kwargs)
            key = (
                active_job_lease_key("p-mig")
                if seal
                else duckdb_write_lease_key("p-mig", "duckdb_local")
            )
            svc.force_release_lease("p-mig", lease_key=key, reason="mid-migrate force release")
            return resp

        monkeypatch.setattr(
            "opendv.service.workflows.storage_svc.materialize_duckdb_local",
            _force_release_mid_materialize,
        )

        with pytest.raises(OpenDVError) as exc_mig:
            svc.migrate_target(
                "p-mig", StorageTargetReq(target_id="duckdb_local"), seal=seal
            )
        assert exc_mig.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
        assert (exc_mig.value.context or {}).get("reason") == "stale_lease_epoch"

        assert svc.list_target_manifests("p-mig") == []
        assert svc.get_project("p-mig").open_wave_id == "wave-1"
        audits = list_all_project_artifacts(
            svc.project_service, "p-mig", kind=ArtifactKind.AUDIT_LOG, include_payload=True
        )
        assert not any(
            isinstance(a.payload, dict) and a.payload.get("event_type") == "MIGRATION_APPLIED"
            for a in audits
        )
    finally:
        svc.close()


@pytest.mark.asyncio
async def test_unleased_disjoint_commits_succeed_after_force_release_and_fenced_worker(
    tmp_path: Path,
) -> None:
    svc_init = _make_service(tmp_path)
    try:
        src_id, tid, ont_ver = _setup_csv_and_ontology(svc_init, "p-disjoint")
    finally:
        svc_init.close()

    entered = asyncio.Event()
    release = asyncio.Event()
    draft = _draft_ir("p-disjoint", src_id, tid, ontology_version=ont_ver)
    svc = _make_service(
        tmp_path,
        harness=_BarrierVaultHarness(
            draft_ir=draft,
            barrier_agent="ship-vault",
            entered=entered,
            release=release,
        ),
    )
    try:
        task = asyncio.create_task(
            svc.build_vault("p-disjoint", VaultBuildReq(policy="balanced"), run_id="run-a")
        )
        await asyncio.wait_for(entered.wait(), timeout=5.0)
        svc.force_release_lease(
            "p-disjoint",
            lease_key=active_job_lease_key("p-disjoint"),
            reason="force release before disjoint writes",
        )
        release.set()
        with pytest.raises(OpenDVError) as exc_info:
            await task
        assert (exc_info.value.context or {}).get("reason") == "stale_lease_epoch"

        # Disjoint unleased mutations must succeed post-force-release
        snap = svc.get_project("p-disjoint").settings_snapshot
        updated_proj = svc.update_project_settings(
            "p-disjoint", snap.model_copy(update={"business_context_hints": "disjoint-ok"})
        )
        assert updated_proj.settings_snapshot.business_context_hints == "disjoint-ok"

        mem = svc.upsert_concept_memory(
            "p-disjoint",
            ConceptMemoryUpdate(
                term="Account",
                state="PINNED",
                concept_uri="urn:finance:Account",
            ),
        )
        assert mem.term == "Account"

        staged_ids = stage_candidate_writes(
            svc.project_service,
            "p-disjoint",
            run_id="run-unleased",
            wave_id="wave-1",
            staged_records=[
                (
                    "rev-unleased-1",
                    "CAND-unleased",
                    StagedCandidateSpec(
                        candidate_id="CAND-unleased",
                        concept_name="Portfolio",
                        concept_uri="urn:finance:Portfolio",
                        grounding_path="PATH_B2",
                        status="QUARANTINED",
                    ),
                    RevisionMetadata(actor="agent", reason="unleased stage"),
                )
            ],
        )
        assert staged_ids == ["CAND-unleased"]

        from opendv.modeling import DVModelingResult

        unleased_res = DVModelingResult(
            run_id="run-unleased-cegar",
            status="UNCERTIFIED_DRAFT",
            next_action="REPAIR_DRAFT_IR",
            policy="balanced",
            wave_number=1,
            attempts_used=1,
        )
        state_unleased = persist_cegar_result(
            svc.project_service,
            svc.runtime_store,
            project_id="p-disjoint",
            run_id="run-unleased-cegar",
            policy="balanced",
            ontology_rev_id=updated_proj.active_ontology_rev_id,
            target_wave_id="wave-1",
            result=unleased_res,
            holder_run_id=None,
        )
        assert state_unleased.status == "UNCERTIFIED_DRAFT"
        assert json.loads(
            svc.project_service.get_artifact(
                "p-disjoint", kind=ArtifactKind.STAGED_CANDIDATE, key="CAND-unleased"
            ).model_dump_json()
        )["key"] == "CAND-unleased"
    finally:
        svc.close()


class _ConfigurableVaultHarness(AgentHarnessPort):
    """Step 6 harness supporting configurable V7 score, holds, and mid-run failures."""

    def __init__(
        self,
        *,
        draft_ir: DraftVaultIR,
        v7_score: int = 94,
        clarifications_on_first_ship: list[ClarificationQuestion] | None = None,
        fail_agent: str | None = None,
    ) -> None:
        self._draft_ir = draft_ir
        self.v7_score = v7_score
        self._clarifications = list(clarifications_on_first_ship or [])
        self.fail_agent = fail_agent
        self._ship_calls = 0

    @property
    def provider_name(self) -> HarnessProvider:
        return "agy"

    async def run_turn(
        self,
        request: AgentTurnRequest,
        *,
        event_sink: RunEventSink | None = None,
        scout_dispatcher: ScoutToolDispatcher | None = None,
    ) -> AgentTurnResult:
        _ = event_sink, scout_dispatcher
        if self.fail_agent == request.agent_id:
            raise RuntimeError(f"Simulated crash in {request.agent_id}")
        if request.agent_id == "ship-vault":
            self._ship_calls += 1
            qs = self._clarifications if self._ship_calls == 1 else []
            draft = self._draft_ir.model_copy(update={"pending_clarifications": qs})
            return AgentTurnResult(
                agent_id=request.agent_id,
                provider="agy",
                model_id="mock-agy",
                structured_output=draft.model_dump(mode="json"),
                text_output="DraftVaultIR synthesized.",
                turns_used=1,
                total_tokens=100,
            )
        if request.agent_id == "dv-semantic-critic":
            return AgentTurnResult(
                agent_id=request.agent_id,
                provider="agy",
                model_id="mock-agy",
                structured_output=SemanticCriticVerdict(
                    score=self.v7_score, findings=[], accepted_waiver_ids=[]
                ).model_dump(mode="json"),
                text_output="V7 scored.",
                turns_used=1,
                total_tokens=50,
            )
        if request.agent_id == "dv-horizon-critic":
            return AgentTurnResult(
                agent_id=request.agent_id,
                provider="agy",
                model_id="mock-agy",
                structured_output=HorizonCriticVerdict(
                    score=90,
                    classification="REASONABLY_STABLE",
                    absorbed_natively=["schema_growth"],
                ).model_dump(mode="json"),
                text_output="V8 passed.",
                turns_used=1,
                total_tokens=50,
            )
        raise AssertionError(f"Unexpected agent_id: {request.agent_id}")


class _ConfigurableStep4Harness(AgentHarnessPort):
    """Step 4 harness supporting structured-output clarifications and mid-run failures."""

    def __init__(
        self,
        *,
        clarification_questions: list[dict[str, Any]] | None = None,
        fail: bool = False,
    ) -> None:
        self.clarification_questions = list(clarification_questions or [])
        self.fail = fail

    @property
    def provider_name(self) -> HarnessProvider:
        return "agy"

    async def run_turn(
        self,
        request: AgentTurnRequest,
        *,
        event_sink: RunEventSink | None = None,
        scout_dispatcher: ScoutToolDispatcher | None = None,
    ) -> AgentTurnResult:
        _ = request, event_sink, scout_dispatcher
        if self.fail:
            raise RuntimeError("Simulated Step 4 coordinator failure")
        return AgentTurnResult(
            agent_id="ontology-first-mate",
            provider="agy",
            model_id="mock-agy",
            structured_output={
                "proposed_ops": [],
                "clarification_questions": self.clarification_questions,
                "staged_candidate_ids": [],
                "summary": "Step 4 turn complete.",
            },
            text_output="Step 4 turn complete.",
            turns_used=1,
            total_tokens=40,
        )


def _install_terminal_lease_observer(
    monkeypatch: pytest.MonkeyPatch,
    svc: OpenDVService,
    project_id: str,
) -> list[tuple[str, str, list[str]]]:
    """Record active lease keys at the exact moment any terminal state/event is written."""
    observations: list[tuple[str, str, list[str]]] = []
    terminal_statuses = {"COMPLETED", "HOLD_CHECKPOINTED", "UNCERTIFIED_DRAFT", "FAILED"}
    terminal_events = {"RUN_COMPLETED", "HOLD_CHECKPOINTED", "RUN_FAILED"}

    real_upsert = svc.runtime_store.upsert_run_state
    real_append = svc.runtime_store.append_run_event

    def _spy_upsert(record: Any) -> Any:
        if record.project_id == project_id and record.record_kind == "run_state":
            payload = json.loads(record.payload_json)
            status = str(payload.get("status", ""))
            if status in terminal_statuses:
                lease_keys = [
                    lease.lease_key
                    for lease in svc.runtime_store.list_active_leases(project_id=project_id)
                ]
                observations.append(("run_state", status, lease_keys))
        return real_upsert(record)

    def _spy_append(pid: str, event: Any) -> Any:
        if pid == project_id and event.event_type in terminal_events:
            lease_keys = [
                lease.lease_key
                for lease in svc.runtime_store.list_active_leases(project_id=pid)
            ]
            observations.append(("run_event", event.event_type, lease_keys))
        return real_append(pid, event)

    monkeypatch.setattr(svc.runtime_store, "upsert_run_state", _spy_upsert)
    monkeypatch.setattr(svc.runtime_store, "append_run_event", _spy_append)
    return observations


@pytest.mark.asyncio
@pytest.mark.parametrize("seal", [False, True])
async def test_vault_build_releases_lease_before_terminal_state_and_seal_follow_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seal: bool
) -> None:
    sub = tmp_path / ("build_seal" if seal else "build_unsealed")
    svc_init = _make_service(sub)
    try:
        src_id, tid, ont_ver = _setup_csv_and_ontology(svc_init, "p-vorder")
    finally:
        svc_init.close()

    harness = _ConfigurableVaultHarness(
        draft_ir=_draft_ir("p-vorder", src_id, tid, ontology_version=ont_ver)
    )
    svc = _make_service(sub, harness=harness)
    try:
        obs = _install_terminal_lease_observer(monkeypatch, svc, "p-vorder")
        res = await svc.build_vault(
            "p-vorder", VaultBuildReq(policy="balanced"), run_id="run-vorder", seal=seal
        )
        assert res.status == "COMPLETED"
        assert ("run_state", "COMPLETED", []) in obs
        assert ("run_event", "RUN_COMPLETED", []) in obs
        assert all(keys == [] for _, _, keys in obs)
        assert svc.list_leases("p-vorder") == []
        if not seal:
            sealed = svc.seal_wave("p-vorder", wave_id="wave-1")
            assert sealed.wave_id == "wave-1"
            assert svc.get_wave_detail("p-vorder", "wave-1").wave.status == "SEALED"
    finally:
        svc.close()


@pytest.mark.asyncio
async def test_vault_hold_uncertified_resume_horizon_and_fail_release_lease_before_publish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. UNCERTIFIED_DRAFT (policy="strict" with low V7 score)
    sub_unc = tmp_path / "uncert"
    svc_init1 = _make_service(sub_unc)
    try:
        src1, tid1, ont1 = _setup_csv_and_ontology(svc_init1, "p-uncert")
    finally:
        svc_init1.close()

    svc1 = _make_service(
        sub_unc,
        harness=_ConfigurableVaultHarness(
            draft_ir=_draft_ir("p-uncert", src1, tid1, ontology_version=ont1),
            v7_score=50,
        ),
    )
    try:
        obs1 = _install_terminal_lease_observer(monkeypatch, svc1, "p-uncert")
        unc = await svc1.build_vault(
            "p-uncert", VaultBuildReq(policy="strict"), run_id="run-unc"
        )
        assert unc.status == "UNCERTIFIED_DRAFT"
        assert ("run_state", "UNCERTIFIED_DRAFT", []) in obs1
        assert all(keys == [] for _, _, keys in obs1)
        assert svc1.list_leases("p-uncert") == []
    finally:
        svc1.close()

    # 2. HOLD_CHECKPOINTED -> submit_vault_decisions -> COMPLETED -> fail path
    sub_hold = tmp_path / "hold_resume"
    svc_init2 = _make_service(sub_hold)
    try:
        src2, tid2, ont2 = _setup_csv_and_ontology(svc_init2, "p-vres")
    finally:
        svc_init2.close()

    q_hold = ClarificationQuestion(
        question_id="q-order-hold",
        concept_name="Account",
        title="Confirm grain",
        prompt="Confirm acct_id?",
        sample_rows=["A1"],
        impact_if_locked="Locks hub_account.",
    )
    h2 = _ConfigurableVaultHarness(
        draft_ir=_draft_ir("p-vres", src2, tid2, ontology_version=ont2),
        clarifications_on_first_ship=[q_hold],
    )
    svc2 = _make_service(sub_hold, harness=h2)
    try:
        obs2 = _install_terminal_lease_observer(monkeypatch, svc2, "p-vres")
        held = await svc2.build_vault(
            "p-vres", VaultBuildReq(policy="balanced"), run_id="run-hold-ord"
        )
        assert held.status == "HOLD_CHECKPOINTED"
        assert ("run_state", "HOLD_CHECKPOINTED", []) in obs2
        assert ("run_event", "HOLD_CHECKPOINTED", []) in obs2

        obs2.clear()
        resumed = await svc2.submit_vault_decisions(
            "p-vres",
            "run-hold-ord",
            HoldAnswersReq(answers={"q-order-hold": "acct_id"}),
        )
        assert resumed.status == "COMPLETED"
        assert ("run_state", "COMPLETED", []) in obs2
        assert ("run_event", "RUN_COMPLETED", []) in obs2

        # Fail path on build_vault -> FAILED + RUN_FAILED published only after lease release
        obs2.clear()
        h2.fail_agent = "ship-vault"
        with pytest.raises(RuntimeError, match="Simulated crash in ship-vault"):
            await svc2.build_vault(
                "p-vres", VaultBuildReq(policy="balanced"), run_id="run-fail-vb"
            )
        assert ("run_state", "FAILED", []) in obs2
        assert ("run_event", "RUN_FAILED", []) in obs2
        assert svc2.list_leases("p-vres") == []

        # Immediate follow-up run succeeds without 409 PROJECT_JOB_ACTIVE
        h2.fail_agent = None
        follow = await svc2.build_vault(
            "p-vres", VaultBuildReq(policy="balanced"), run_id="run-after-fail"
        )
        assert follow.status == "COMPLETED"
    finally:
        svc2.close()

    # 3. _run_horizon_upgrade (fast -> horizon-review -> COMPLETED, plus fail path)
    sub_hor = tmp_path / "horizon"
    svc_init3 = _make_service(sub_hor)
    try:
        src3, tid3, ont3 = _setup_csv_and_ontology(svc_init3, "p-hor-ord")
    finally:
        svc_init3.close()

    h3 = _ConfigurableVaultHarness(
        draft_ir=_draft_ir("p-hor-ord", src3, tid3, ontology_version=ont3)
    )
    svc3 = _make_service(sub_hor, harness=h3)
    try:
        obs3 = _install_terminal_lease_observer(monkeypatch, svc3, "p-hor-ord")
        fast_st = await svc3.build_vault(
            "p-hor-ord", VaultBuildReq(policy="fast"), run_id="run-fast-ord"
        )
        assert fast_st.status == "COMPLETED"

        obs3.clear()
        h3.fail_agent = "dv-horizon-critic"
        with pytest.raises(RuntimeError, match="Simulated crash in dv-horizon-critic"):
            await svc3.send_vault_control(
                "p-hor-ord", "run-fast-ord", RunControlReq(action="horizon-review")
            )
        assert ("run_state", "FAILED", []) in obs3
        assert ("run_event", "RUN_FAILED", []) in obs3
        assert svc3.list_leases("p-hor-ord") == []

        # Re-run fast build so run state is COMPLETED, then succeed horizon upgrade + seal
        h3.fail_agent = None
        fast2 = await svc3.build_vault(
            "p-hor-ord", VaultBuildReq(policy="fast"), run_id="run-fast-ord-2"
        )
        assert fast2.status == "COMPLETED"
        obs3.clear()
        upgraded = await svc3.send_vault_control(
            "p-hor-ord", "run-fast-ord-2", RunControlReq(action="horizon-review")
        )
        assert upgraded.status == "COMPLETED"
        assert ("run_state", "COMPLETED", []) in obs3
        assert ("run_event", "RUN_COMPLETED", []) in obs3
        assert all(keys == [] for _, _, keys in obs3)
        assert svc3.seal_wave("p-hor-ord", wave_id="wave-1").wave_id == "wave-1"
    finally:
        svc3.close()


@pytest.mark.asyncio
async def test_discovery_releases_lease_before_terminal_state_and_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc_init = _make_service(tmp_path)
    try:
        svc_init.init_project(ProjectInitReq(project_id="p-dord", domain_namespace="finance"))
        csv_file = svc_init.workspace_root / "accounts.csv"
        csv_file.write_text("acct_id,balance\nA1,100\n", encoding="utf-8")
        svc_init.attach_source(
            "p-dord", SourceAttachReq(kind="csv", uri_or_filename="accounts.csv")
        )
    finally:
        svc_init.close()

    # 1. COMPLETED path
    h_comp = _ConfigurableStep4Harness()
    svc_comp = _make_service(tmp_path, harness=h_comp)
    try:
        obs = _install_terminal_lease_observer(monkeypatch, svc_comp, "p-dord")
        st = await svc_comp.start_ontology_construction(
            "p-dord", OntologyConstructReq(discovery_mode="incremental_new"), run_id="r4-comp"
        )
        assert st.status == "COMPLETED"
        assert ("run_state", "COMPLETED", []) in obs
        assert ("run_event", "RUN_COMPLETED", []) in obs
        assert all(keys == [] for _, _, keys in obs)
    finally:
        svc_comp.close()

    # 2. HOLD_CHECKPOINTED via structured-output clarification_questions (non-MCP hold)
    h_hold = _ConfigurableStep4Harness(
        clarification_questions=[
            {
                "question_id": "q-d-hold",
                "concept_name": "Account",
                "title": "Confirm grain",
                "prompt": "Confirm acct_id?",
                "sample_rows": ["A1"],
                "impact_if_locked": "Locks grain.",
            }
        ]
    )
    svc_hold = _make_service(tmp_path, harness=h_hold)
    try:
        obs_h = _install_terminal_lease_observer(monkeypatch, svc_hold, "p-dord")
        st_h = await svc_hold.start_ontology_construction(
            "p-dord", OntologyConstructReq(discovery_mode="incremental_new"), run_id="r4-hold"
        )
        assert st_h.status == "HOLD_CHECKPOINTED"
        assert ("run_state", "HOLD_CHECKPOINTED", []) in obs_h
        assert ("run_event", "HOLD_CHECKPOINTED", []) in obs_h
        assert all(keys == [] for _, _, keys in obs_h)
    finally:
        svc_hold.close()

    # 3. HOLD_CHECKPOINTED via MCP ask_domain_clarification
    svc_mcp = _make_service(
        tmp_path, harness=_BarrierStep4Harness(proposed_ops=[], call_ask_hold=True)
    )
    try:
        obs_m = _install_terminal_lease_observer(monkeypatch, svc_mcp, "p-dord")
        st_m = await svc_mcp.start_ontology_construction(
            "p-dord", OntologyConstructReq(discovery_mode="incremental_new"), run_id="r4-mcp-hold"
        )
        assert st_m.status == "HOLD_CHECKPOINTED"
        assert ("run_state", "HOLD_CHECKPOINTED", []) in obs_m
        assert ("run_event", "HOLD_CHECKPOINTED", []) in obs_m
        assert all(keys == [] for _, _, keys in obs_m)
    finally:
        svc_mcp.close()

    # 4. FAILED path -> immediate follow-up run succeeds without 409 PROJECT_JOB_ACTIVE
    h_fail = _ConfigurableStep4Harness(fail=True)
    svc_fail = _make_service(tmp_path, harness=h_fail)
    try:
        obs_f = _install_terminal_lease_observer(monkeypatch, svc_fail, "p-dord")
        with pytest.raises(RuntimeError, match="Simulated Step 4 coordinator failure"):
            await svc_fail.start_ontology_construction(
                "p-dord",
                OntologyConstructReq(discovery_mode="incremental_new"),
                run_id="r4-fail",
            )
        assert ("run_state", "FAILED", []) in obs_f
        assert ("run_event", "RUN_FAILED", []) in obs_f
        assert all(keys == [] for _, _, keys in obs_f)

        h_fail.fail = False
        st_next = await svc_fail.start_ontology_construction(
            "p-dord", OntologyConstructReq(discovery_mode="incremental_new"), run_id="r4-recover"
        )
        assert st_next.status == "COMPLETED"
    finally:
        svc_fail.close()


@pytest.mark.asyncio
async def test_concurrent_poll_get_run_to_seal_wave_never_races_409(tmp_path: Path) -> None:
    svc_init = _make_service(tmp_path)
    try:
        src_id, tid, ont_ver = _setup_csv_and_ontology(svc_init, "p-race")
    finally:
        svc_init.close()

    svc = _make_service(
        tmp_path,
        harness=_ConfigurableVaultHarness(
            draft_ir=_draft_ir("p-race", src_id, tid, ontology_version=ont_ver)
        ),
    )
    try:
        task = asyncio.create_task(
            svc.build_vault(
                "p-race", VaultBuildReq(policy="balanced"), run_id="run-race", seal=False
            )
        )
        polled_completed = False
        deadline = asyncio.get_running_loop().time() + 10.0
        while asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.005)
            try:
                cur = svc.get_run("p-race", "run-race")
            except OpenDVError:
                continue
            if cur.status == "COMPLETED":
                polled_completed = True
                assert svc.list_leases("p-race") == []
                seal_resp = svc.seal_wave("p-race", wave_id="wave-1")
                assert seal_resp.wave_id == "wave-1"
                break
            if task.done():
                break
        await task
        assert polled_completed is True
        assert svc.get_wave_detail("p-race", "wave-1").wave.status == "SEALED"
    finally:
        svc.close()

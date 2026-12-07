"""M3-3b integration & contract tests for Vault/Proving, Storage/Modeling, and Wave lifecycle."""

from __future__ import annotations

import ast
import asyncio
import hashlib
import re
from collections.abc import Coroutine
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

import opendv.service.workflows as wf_pkg
from opendv.agents import AgentHarnessPort, AgentTurnRequest, AgentTurnResult
from opendv.agents.ports import RunEventSink, ScoutToolDispatcher
from opendv.api._tasks import RunTaskManager
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import OcrPageReceipt
from opendv.models.json_hasher import sha256_jcs
from opendv.models.ontology import ConceptAttribute, ConceptTableBinding
from opendv.models.ontology_deltas import AddConcept
from opendv.models.policy import CegarPolicy
from opendv.models.project import HarnessProvider, RevisionMetadata
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    SourceMutation,
)
from opendv.models.sources import ConnectorConfigPayload, SourceProfile
from opendv.models.vault_ir import (
    BusinessKeyPart,
    ColumnTriageEntry,
    DraftField,
    DraftSatelliteSpec,
    DraftSourceBinding,
    DraftVaultIR,
)
from opendv.models.wire_dtos_discovery import (
    HoldAnswersReq,
    OntologyCommitReq,
    ProjectInitReq,
    RunControlReq,
    RunStateResp,
    ScanApprovalReq,
    SourceAttachReq,
    SourceReattachReq,
)
from opendv.models.wire_dtos_vault import (
    HorizonActionReq,
    HorizonCriticVerdict,
    SemanticCriticVerdict,
    SqlQueryReq,
    StorageCompileReq,
    StorageTargetReq,
    VaultBuildReq,
    WaiverSubmitReq,
)
from opendv.service import OpenDVService
from opendv.service._mcp_ports import list_all_project_artifacts
from opendv.service.workflows._vault_helpers import load_cegar_result, load_verifier_inputs
from opendv.service.workflows._vault_proving import proving_sample_path, proving_samples_dir
from opendv.service.workflows._vault_revisions import resolve_evolution_lock_for_wave
from tests.helpers import InMemoryKeyringBackend

REPO_ROOT = Path(__file__).resolve().parents[2]
LEGACY_M3_4_FILES = frozenset(
    {
        "state_store.py",
        "_state_ddl.py",
        "_state_records.py",
        "_state_leases.py",
        "_os_acl.py",
        "_os_locks.py",
        "_os_proc_fs.py",
        "projects_svc.py",
    }
)
ALLOWED_TYPE_CHECKING_ONLY = frozenset(
    {
        "app_service.py",
        "_harness_factory.py",
        "_run_adapters.py",
        "_run_telemetry.py",
    }
)


class _DeterministicVaultHarness(AgentHarnessPort):
    """Deterministic AgentHarnessPort producing valid DraftVaultIR + V7/V8 verdicts."""

    def __init__(self, *, draft_ir: DraftVaultIR) -> None:
        self._draft_ir = draft_ir
        self.requests: list[AgentTurnRequest] = []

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
        self.requests.append(request)
        if request.agent_id == "ship-vault":
            m = re.search(r'"wave_number"\s*:\s*(\d+)', request.prompt)
            draft = (
                self._draft_ir.model_copy(update={"wave_number": int(m.group(1))})
                if m is not None
                else self._draft_ir
            )
            return AgentTurnResult(
                agent_id=request.agent_id,
                provider="agy",
                model_id="mock-agy",
                structured_output=draft.model_dump(mode="json"),
                text_output="DraftVaultIR synthesized.",
                turns_used=1,
                total_tokens=120,
            )
        if request.agent_id == "dv-semantic-critic":
            return AgentTurnResult(
                agent_id=request.agent_id,
                provider="agy",
                model_id="mock-agy",
                structured_output=SemanticCriticVerdict(
                    score=92, findings=[], accepted_waiver_ids=[]
                ).model_dump(mode="json"),
                text_output="V7 passed.",
                turns_used=1,
                total_tokens=60,
            )
        if request.agent_id == "dv-horizon-critic":
            return AgentTurnResult(
                agent_id=request.agent_id,
                provider="agy",
                model_id="mock-agy",
                structured_output=HorizonCriticVerdict(
                    score=88,
                    classification="REASONABLY_STABLE",
                    absorbed_natively=["schema_growth"],
                ).model_dump(mode="json"),
                text_output="V8 passed.",
                turns_used=1,
                total_tokens=60,
            )
        raise AssertionError(f"Unexpected agent_id: {request.agent_id}")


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


def _commit_account_ontology(
    svc: OpenDVService, project_id: str, source_id: str, table_id: str
) -> str:
    base_rev = svc.get_project(project_id).active_ontology_rev_id
    assert base_rev is not None
    rev = svc.commit_ontology(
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
                            source_id=source_id,
                            table_id=table_id,
                            col_name="acct_id",
                            attribute_name="acct_id",
                        ),
                        ConceptTableBinding(
                            source_id=source_id,
                            table_id=table_id,
                            col_name="balance",
                            attribute_name="balance",
                        ),
                    ],
                )
            ],
            waive_quarantine=True,
            rationale="Commit Account concept for Vault synthesis cutover tests.",
        ),
    )
    return rev.ontology_version


def _draft_ir_for_source(
    project_id: str,
    source_id: str,
    table_id: str,
    *,
    ontology_version: str = "0.1.0",
    wave_number: int = 1,
) -> DraftVaultIR:
    from opendv.models.vault_ir import DraftHubSpec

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
    )


def _make_pdf_with_text(path: Path, text: str) -> Path:
    safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT\n/F1 12 Tf\n72 720 Td\n({safe}) Tj\nET\n".encode("latin-1")
    objs = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n"
        ),
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        (
            f"5 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode("latin-1")
            + stream
            + b"endstream\nendobj\n"
        ),
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    path.write_bytes(bytes(out))
    return path


def test_workflows_init_and_zero_legacy_imports() -> None:
    assert "ProjectsService" not in wf_pkg.__all__
    assert not hasattr(wf_pkg, "ProjectsService")
    assert wf_pkg.__all__ == ["DiscoveryService", "StorageService", "VaultService"]

    service_root = REPO_ROOT / "src" / "opendv" / "service"
    legacy_mod_tokens = (
        "opendv.service.state_store",
        "opendv.service._state_",
        "opendv.service._os_",
        "opendv.service.workflows.projects_svc",
        "sqlite3",
    )
    runtime_violations: list[str] = []
    for py_file in sorted(service_root.rglob("*.py")):
        if py_file.name in LEGACY_M3_4_FILES:
            continue
        src = py_file.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.If) and (
                (isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING")
            ):
                continue
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if any(alias.name.startswith(tok) for tok in legacy_mod_tokens):
                        runtime_violations.append(f"{py_file.name}:{node.lineno}: {alias.name}")
            elif (
                isinstance(node, ast.ImportFrom)
                and node.module
                and any(node.module.startswith(tok) for tok in legacy_mod_tokens)
            ):
                if py_file.name in ALLOWED_TYPE_CHECKING_ONLY and (
                    node.col_offset > 0 or py_file.name == "app_service.py"
                ):
                    if py_file.name == "app_service.py":
                        assert node.module == "opendv.service.state_store"
                    continue
                runtime_violations.append(f"{py_file.name}:{node.lineno}: {node.module}")
    assert not runtime_violations, f"Legacy runtime imports found: {runtime_violations}"

    cutover_files = [
        service_root / "workflows" / "__init__.py",
        service_root / "workflows" / "vault_svc.py",
        *sorted((service_root / "workflows").glob("_vault_*.py")),
        service_root / "workflows" / "storage_svc.py",
        service_root / "workflows" / "_storage_helpers.py",
        service_root / "workflows" / "modeling_stateless.py",
        service_root / "workflows" / "_modeling_stateless_helpers.py",
    ]
    forbidden_text = (
        "ProjectStateManager",
        "state_store",
        "active_wave_id",
        "cegar_result_path",
        "sqlite3",
    )
    for cf in cutover_files:
        text = cf.read_text(encoding="utf-8")
        for needle in forbidden_text:
            assert needle not in text, f"Legacy symbol '{needle}' still in {cf.name}"


@pytest.mark.asyncio
async def test_vault_build_provenance_cegar_store_and_proving_containment(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-vault", domain_namespace="finance"))
        csv_file = svc.workspace_root / "accounts.csv"
        csv_file.write_text("acct_id,balance\nA1,100\nA2,250\n", encoding="utf-8")
        src = svc.attach_source(
            "p-vault", SourceAttachReq(kind="csv", uri_or_filename="accounts.csv")
        )
        tid = f"{src.source_id}:accounts"
        ont_ver = _commit_account_ontology(svc, "p-vault", src.source_id, tid)

        pdir = proving_samples_dir(svc.runtime_store, "p-vault")
        assert pdir.parent == svc.runtime_store.runtime_project_dir("p-vault").resolve()
        assert proving_sample_path(svc.runtime_store, "p-vault", src.source_id).is_file()
        with pytest.raises(OpenDVError) as trav:
            proving_sample_path(svc.runtime_store, "p-vault", "../escape")
        assert trav.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

        harness = _DeterministicVaultHarness(
            draft_ir=_draft_ir_for_source(
                "p-vault", src.source_id, tid, ontology_version=ont_ver
            )
        )
        svc_h = OpenDVService(
            workspace_root=svc.workspace_root,
            state_dir=tmp_path / "state",
            harness=harness,
            keyring_backend=InMemoryKeyringBackend(),
        )
        try:
            orig_to_thread = asyncio.to_thread
            thread_calls: list[str] = []

            async def _spy_to_thread(fn: Any, /, *args: Any, **kwargs: Any) -> Any:
                thread_calls.append(getattr(fn, "__name__", str(fn)))
                return await orig_to_thread(fn, *args, **kwargs)

            with patch("opendv.service.workflows.vault_svc.asyncio.to_thread", side_effect=_spy_to_thread):
                run_state = await svc_h.build_vault("p-vault", VaultBuildReq(policy="balanced"))

            assert run_state.status == "COMPLETED"
            assert "prepare_build_turn_and_lease" in thread_calls
            assert "persist_cegar_result" in thread_calls

            cegar_res = load_cegar_result(svc_h.runtime_store, "p-vault", run_state.run_id)
            assert cegar_res is not None
            assert cegar_res.status == "CERTIFIED"
            assert not list(svc_h.project_service._projects_root.rglob("*.cegar_result.json"))

            view = svc_h.project_service.get_project_view("p-vault")
            w1 = svc_h.get_wave_detail("p-vault", "wave-1").wave
            assert w1.certification_status == "CERTIFIED"
            assert w1.active_vault_ir_rev_id == view.active_vault_ir_rev_id
            assert w1.evolution_lock_rev_id is not None

            ir_env = svc_h.project_service.get_artifact(
                "p-vault", revision_id=w1.active_vault_ir_rev_id, include_payload=True
            )
            assert ir_env.input_provenance is not None
            assert ir_env.input_provenance.ontology_rev_id == view.active_ontology_rev_id
            assert src.source_id in ir_env.input_provenance.source_profile_rev_ids

            lock = resolve_evolution_lock_for_wave(
                svc_h.project_service, "p-vault", "wave-1", None
            )
            assert lock is not None
            assert lock.wave_number == 1

            status = svc_h.get_vault_status("p-vault")
            assert status.open_wave_id == "wave-1"
            assert status.latest_sealed_wave_id is None
            assert status.active_vault_ir_rev_id == w1.active_vault_ir_rev_id
            assert status.certification_status == "CERTIFIED"
        finally:
            svc_h.close()
    finally:
        svc.close()


@pytest.mark.asyncio
async def test_vault_build_seal_preflight_atomic_seal_and_lazy_wave_n_plus_1(
    tmp_path: Path,
) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-seal", domain_namespace="finance"))
        csv_file = svc.workspace_root / "accounts.csv"
        csv_file.write_text("acct_id,balance\nA1,100\n", encoding="utf-8")
        src = svc.attach_source(
            "p-seal", SourceAttachReq(kind="csv", uri_or_filename="accounts.csv")
        )
        tid = f"{src.source_id}:accounts"
        ont_ver = _commit_account_ontology(svc, "p-seal", src.source_id, tid)
        svc.close()

        harness = _DeterministicVaultHarness(
            draft_ir=_draft_ir_for_source(
                "p-seal", src.source_id, tid, ontology_version=ont_ver
            )
        )
        svc_h = OpenDVService(
            workspace_root=tmp_path / "ws",
            state_dir=tmp_path / "state",
            harness=harness,
            keyring_backend=InMemoryKeyringBackend(),
        )
        try:
            task_mgr = RunTaskManager()
            bad_policies: tuple[CegarPolicy, ...] = ("fast", "symbolic_only")
            for bad_policy in bad_policies:
                def _launch(
                    rid: str, pol: CegarPolicy = bad_policy
                ) -> Coroutine[Any, Any, RunStateResp]:
                    return svc_h.build_vault(
                        "p-seal",
                        VaultBuildReq(policy=pol),
                        run_id=rid,
                        seal=True,
                    )

                with pytest.raises(OpenDVError) as pre_exc:
                    await task_mgr.launch_run(
                        svc_h,
                        "p-seal",
                        f"run-{bad_policy}",
                        _launch,
                        step="step6",
                        policy=bad_policy,
                    )
                assert pre_exc.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED
                assert svc_h.list_leases("p-seal") == []
                assert svc_h.list_runs("p-seal") == []

            sealed_run = await svc_h.build_vault(
                "p-seal", VaultBuildReq(policy="balanced"), seal=True
            )
            assert sealed_run.status == "COMPLETED"
            assert svc_h.list_leases("p-seal") == []
            st1 = svc_h.get_project("p-seal")
            assert st1.open_wave_id is None
            assert st1.latest_sealed_wave_id == "wave-1"

            with pytest.raises(OpenDVError) as sealed_exc:
                await svc_h.build_vault(
                    "p-seal", VaultBuildReq(policy="balanced"), wave_id="wave-1"
                )
            assert sealed_exc.value.error_code == ErrorCode.WAVE_SEALED

            # Untargeted build_vault auto-opens wave-2 and carries wave-1 evolution locks
            run2 = await svc_h.build_vault("p-seal", VaultBuildReq(policy="balanced"))
            assert run2.status == "COMPLETED"
            st2 = svc_h.get_project("p-seal")
            assert st2.open_wave_id == "wave-2"
            assert st2.latest_sealed_wave_id == "wave-1"
            cegar2 = load_cegar_result(svc_h.runtime_store, "p-seal", run2.run_id)
            assert cegar2 is not None and cegar2.wave_number == 2
        finally:
            svc_h.close()
    finally:
        svc.close()


@pytest.mark.asyncio
async def test_step6_post_seal_gates_waivers_provenance_and_stale_open_wave_ir(
    tmp_path: Path,
) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-gate", domain_namespace="finance"))
        csv_file = svc.workspace_root / "accounts.csv"
        csv_file.write_text("acct_id,balance\nA1,100\n", encoding="utf-8")
        src = svc.attach_source(
            "p-gate", SourceAttachReq(kind="csv", uri_or_filename="accounts.csv")
        )
        tid = f"{src.source_id}:accounts"
        ont_ver = _commit_account_ontology(svc, "p-gate", src.source_id, tid)
        svc.close()

        harness = _DeterministicVaultHarness(
            draft_ir=_draft_ir_for_source(
                "p-gate", src.source_id, tid, ontology_version=ont_ver
            )
        )
        svc_h = OpenDVService(
            workspace_root=tmp_path / "ws",
            state_dir=tmp_path / "state",
            harness=harness,
            keyring_backend=InMemoryKeyringBackend(),
        )
        try:
            run1 = await svc_h.build_vault("p-gate", VaultBuildReq(policy="balanced"), seal=True)
            waiver_req = WaiverSubmitReq(
                waiver_id="WAIV-placeholder",
                rule_id="DV-AP-003",
                entity_name="sat_account_core",
                rationale="Approved single-satellite grouping for wave governance verification.",
            )

            # Untargeted interactive Step-6 actions fail 422 VERIFICATION_GATE_FAILED post-seal
            with pytest.raises(OpenDVError) as w_exc:
                svc_h.submit_vault_waiver("p-gate", waiver_req)
            assert w_exc.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED

            with pytest.raises(OpenDVError) as aw_exc:
                svc_h.apply_vault_waivers("p-gate", [waiver_req])
            assert aw_exc.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED

            with pytest.raises(OpenDVError) as ctrl_exc:
                await svc_h.send_vault_control(
                    "p-gate", run1.run_id, RunControlReq(action="horizon-review")
                )
            assert ctrl_exc.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED

            from opendv.service.workflows._run_telemetry import record_run_state

            with pytest.raises(OpenDVError) as dec_done_exc:
                await svc_h.submit_vault_decisions(
                    "p-gate", run1.run_id, HoldAnswersReq(answers={"q": "a"})
                )
            assert dec_done_exc.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

            record_run_state(
                svc_h.runtime_store,
                "p-gate",
                run1.model_copy(
                    update={
                        "run_id": "run6-hold-postseal",
                        "status": "HOLD_CHECKPOINTED",
                        "phase": "hold_checkpoint",
                    }
                ),
            )
            with pytest.raises(OpenDVError) as dec_exc:
                await svc_h.submit_vault_decisions(
                    "p-gate", "run6-hold-postseal", HoldAnswersReq(answers={"q": "a"})
                )
            assert dec_exc.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED

            with pytest.raises(OpenDVError) as steer_exc:
                await svc_h.submit_horizon_steering(
                    "p-gate", run1.run_id, HorizonActionReq(action="accept")
                )
            assert steer_exc.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED

            # Explicit sealed wave target fails 409 WAVE_SEALED
            with pytest.raises(OpenDVError) as sealed_w:
                svc_h.submit_vault_waiver("p-gate", waiver_req, wave_id="wave-1")
            assert sealed_w.value.error_code == ErrorCode.WAVE_SEALED

            # Open wave-2 via build_vault, apply waiver, verify InputProvenance & seal_wave
            await svc_h.build_vault("p-gate", VaultBuildReq(policy="balanced"))
            verify_resp = svc_h.apply_vault_waivers("p-gate", [waiver_req])
            assert verify_resp.passed is True

            w2 = svc_h.get_wave_detail("p-gate", "wave-2").wave
            assert w2.active_vault_ir_rev_id is not None
            ir2_env = svc_h.project_service.get_artifact(
                "p-gate", revision_id=w2.active_vault_ir_rev_id, include_payload=True
            )
            assert ir2_env.input_provenance is not None
            assert len(ir2_env.input_provenance.waiver_rev_ids) == 1

            # Drift open wave-2 (new waiver without rebuild -> certification_status becomes None)
            waiver2 = WaiverSubmitReq(
                waiver_id="WAIV-placeholder-2",
                rule_id="DV-AP-004",
                entity_name="hub_account",
                rationale="Intentional drift check after initial wave-2 verification pass.",
            )
            view2 = svc_h.project_service.get_project_view("p-gate")
            w2_payload = {
                "waiver_id": "WAIV-drift",
                "rule_id": "DV-AP-004",
                "entity_name": "hub_account",
                "rationale": waiver2.rationale,
                "actor": "human",
                "reviewed_by_v7": True,
            }
            svc_h.project_service.commit_changeset(
                ProjectChangeSet(
                    project_id="p-gate",
                    required_lease_epoch=view2.lease_fence_epoch,
                    artifact_writes=[
                        ArtifactWriteOp(
                            revision_id="vwaiv-drift-1",
                            kind=ArtifactKind.VAULT_WAIVER,
                            key="WAIV-drift",
                            wave_id="wave-2",
                            content_sha256=sha256_jcs(w2_payload),
                            payload=w2_payload,
                            metadata=RevisionMetadata(actor="human", reason="drift test"),
                            deactivate_prior_active=False,
                        )
                    ],
                )
            )
            st_drift = svc_h.get_vault_status("p-gate")
            assert st_drift.certification_status is None
            # Stale open-wave IR stays readable for diffing, while verify_vault gates 422
            stale_ir = svc_h.get_vault_ir("p-gate")
            assert stale_ir.wave_number == 2
            with pytest.raises(OpenDVError) as stale_v:
                svc_h.verify_vault("p-gate")
            assert stale_v.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED
            # Prior sealed wave-1 remains verifiable
            assert svc_h.verify_vault("p-gate", wave_id="wave-1").passed is True
        finally:
            svc_h.close()
    finally:
        svc.close()


@pytest.mark.asyncio
async def test_load_verifier_inputs_wave_pinned_consent_and_ocr_receipts(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-pins", domain_namespace="finance"))
        csv_file = svc.workspace_root / "accounts.csv"
        csv_file.write_text("acct_id,balance\nA1,100\n", encoding="utf-8")
        src_csv = svc.attach_source(
            "p-pins", SourceAttachReq(kind="csv", uri_or_filename="accounts.csv")
        )
        tid = f"{src_csv.source_id}:accounts"
        ont_ver = _commit_account_ontology(svc, "p-pins", src_csv.source_id, tid)

        pdf_path = _make_pdf_with_text(
            svc.workspace_root / "custody.pdf",
            "WAVE ONE PDF TEXT exceeding fifty characters for canonical page extraction.",
        )
        sha_v1 = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
        src_pdf = svc.attach_source(
            "p-pins", SourceAttachReq(kind="pdf", uri_or_filename="custody.pdf")
        )
        dm1_env = svc.project_service.get_artifact(
            "p-pins", kind=ArtifactKind.DOCUMENT_MAP, key=src_pdf.source_id, include_payload=True
        )
        rcpt1 = OcrPageReceipt(
            receipt_id="ocrr-w1",
            doc_id=src_pdf.source_id,
            page_number=1,
            ocr_text_masked="WAVE ONE OCR",
            content_sha256=hashlib.sha256(b"WAVE ONE OCR").hexdigest(),
            ocr_box_count=1,
            source_binary_sha256=sha_v1,
            document_map_rev_id=dm1_env.revision_id,
        )
        v0 = svc.project_service.get_project_view("p-pins")
        svc.project_service.commit_changeset(
            ProjectChangeSet(
                project_id="p-pins",
                required_lease_epoch=v0.lease_fence_epoch,
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id=rcpt1.receipt_id,
                        kind=ArtifactKind.OCR_RECEIPT,
                        key=src_pdf.source_id,
                        wave_id="wave-1",
                        content_sha256=sha256_jcs(rcpt1.model_dump(mode="json")),
                        payload=rcpt1.model_dump(mode="json"),
                        metadata=RevisionMetadata(actor="system", reason="w1 ocr"),
                        deactivate_prior_active=False,
                    )
                ],
            )
        )
        svc.approve_scan_pages(
            "p-pins",
            src_pdf.source_id,
            ScanApprovalReq(page_numbers=[1], rationale="Approve page 1 in wave-1."),
        )
        svc.close()

        harness = _DeterministicVaultHarness(
            draft_ir=_draft_ir_for_source(
                "p-pins", src_csv.source_id, tid, ontology_version=ont_ver
            )
        )
        svc_h = OpenDVService(
            workspace_root=tmp_path / "ws",
            state_dir=tmp_path / "state",
            harness=harness,
            keyring_backend=InMemoryKeyringBackend(),
        )
        try:
            await svc_h.build_vault("p-pins", VaultBuildReq(policy="balanced"), seal=True)
            # Reattach PDF in wave-2 with new bytes & consent
            _make_pdf_with_text(
                svc_h.workspace_root / "custody.pdf",
                "WAVE TWO PDF TEXT exceeding fifty characters for canonical page extraction.",
            )
            svc_h.reattach_source(
                "p-pins", src_pdf.source_id, SourceReattachReq(uri_or_filename="custody.pdf")
            )

            _, w1_profs, _, _, _, _, w1_ctx = load_verifier_inputs(
                svc_h.project_service,
                svc_h.runtime_store,
                svc_h.workspace_root,
                "p-pins",
                wave_id="wave-1",
                secret_store=svc_h.secret_store,
                parsing_service=svc_h.parsing,
            )
            assert [p.source_id for p in w1_profs] == [src_csv.source_id]
            assert w1_ctx.document_maps[0].approved_scan_pages == [1]
            assert "WAVE ONE PDF TEXT" in w1_ctx.parsed_doc_pages[src_pdf.source_id][1]
            assert [r.receipt_id for r in w1_ctx.ocr_receipts] == ["ocrr-w1"]
        finally:
            svc_h.close()
    finally:
        svc.close()


@pytest.mark.asyncio
async def test_storage_cutover_configs_manifests_sealed_fallback_leases_and_uploaded_bytes(
    tmp_path: Path,
) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-store", domain_namespace="finance"))
        # Upload CSV (disk_path is None!) to test uploaded source staging during DuckDB ETL
        up = svc.upload_source(
            "p-store",
            filename="accounts.csv",
            content=b"acct_id,balance\nA1,100\nA2,200\n",
            kind="csv",
        )
        tid = f"{up.source_id}:accounts"
        ont_ver = _commit_account_ontology(svc, "p-store", up.source_id, tid)

        # TARGET_CONFIG stored as ArtifactKind.TARGET_CONFIG, never target_configs.json
        cfg = svc.upsert_target_config("p-store", "duckdb_local", {"threads": 2})
        assert cfg == {"threads": 2}
        assert svc.project_service.get_artifact(
            "p-store", kind=ArtifactKind.TARGET_CONFIG, key="duckdb_local"
        ).payload == {"threads": 2}
        assert not (
            svc.runtime_store.runtime_project_dir("p-store") / "targets" / "target_configs.json"
        ).exists()
        with pytest.raises(OpenDVError):
            svc.upsert_target_config("p-store", "duckdb_local", {"api_key": "bad"})
        svc.close()

        harness = _DeterministicVaultHarness(
            draft_ir=_draft_ir_for_source(
                "p-store", up.source_id, tid, ontology_version=ont_ver
            )
        )
        svc_h = OpenDVService(
            workspace_root=tmp_path / "ws",
            state_dir=tmp_path / "state",
            harness=harness,
            keyring_backend=InMemoryKeyringBackend(),
        )
        try:
            # 1. Build wave-1 FAST -> migrate --seal preflight rejects 422 without creating .duckdb
            await svc_h.build_vault("p-store", VaultBuildReq(policy="fast"))
            duck_db = (
                svc_h.runtime_store.runtime_project_dir("p-store")
                / "targets"
                / "duckdb_local"
                / "p-store.duckdb"
            )
            with pytest.raises(OpenDVError) as fast_seal:
                svc_h.migrate_target(
                    "p-store", StorageTargetReq(target_id="duckdb_local"), seal=True
                )
            assert fast_seal.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED
            assert not duck_db.exists()
            assert svc_h.list_leases("p-store") == []

            # 2. Build wave-1 BALANCED -> test provenance drift preflight 409 before DuckDB write
            await svc_h.build_vault("p-store", VaultBuildReq(policy="balanced"))
            cur_settings = svc_h.get_project("p-store").settings_snapshot
            svc_h.update_project_settings(
                "p-store",
                cur_settings.model_copy(update={"business_context_hints": "drifted-hint"}),
            )
            # Clear certification_status happens on settings drift -> preflight rejects 422
            with pytest.raises(OpenDVError) as drift_exc:
                svc_h.migrate_target(
                    "p-store", StorageTargetReq(target_id="duckdb_local"), seal=True
                )
            assert drift_exc.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED
            assert not duck_db.exists()

            # 3. Rebuild wave-1 BALANCED and migrate --seal atomically from uploaded bytes!
            await svc_h.build_vault("p-store", VaultBuildReq(policy="balanced"))
            mig = svc_h.migrate_target(
                "p-store", StorageTargetReq(target_id="duckdb_local"), seal=True
            )
            assert mig.verified is True
            assert mig.rows_loaded == 2
            assert duck_db.is_file()
            assert svc_h.list_leases("p-store") == []
            st1 = svc_h.get_project("p-store")
            assert st1.open_wave_id is None
            assert st1.latest_sealed_wave_id == "wave-1"

            manifests = svc_h.list_target_manifests("p-store")
            assert len(manifests) == 1
            assert manifests[0].target_id == "duckdb_local"
            assert manifests[0].last_materialized_wave == 1

            # 4. Missing --wave on migrate_target when open_wave_id is None -> 422 (never auto-opens)
            with pytest.raises(OpenDVError) as no_open_mig:
                svc_h.migrate_target("p-store", StorageTargetReq(target_id="duckdb_local"))
            assert no_open_mig.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED
            assert svc_h.get_project("p-store").open_wave_id is None

            # 5. Non-sealing compile_target falls back to latest_sealed_wave IR
            compiled = svc_h.compile_target(
                "p-store", StorageCompileReq(target_id="duckdb_local")
            )
            assert not isinstance(compiled, list)
            assert compiled.manifest.last_compiled_wave == 1

            # 6. query_target claims/releases duckdb_export_read and respects duckdb_write lock
            q_res = svc_h.query_target(
                "p-store", SqlQueryReq(sql="SELECT COUNT(*) AS cnt FROM staging.stg_accounts")
            )
            assert q_res.rows == [[2]]
            assert svc_h.list_leases("p-store") == []

            write_lease = svc_h.project_service.claim_job_lease(
                "p-store",
                lease_kind="duckdb_write",
                target_id="duckdb_local",
                holder_run_id="writer-1",
                ttl_seconds=60,
            )
            try:
                with pytest.raises(OpenDVError) as blocked_q:
                    svc_h.query_target(
                        "p-store", SqlQueryReq(sql="SELECT 1 AS ok")
                    )
                assert blocked_q.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
            finally:
                svc_h.project_service.release_job_lease(
                    "p-store", lease_key=write_lease.lease_key, holder_run_id="writer-1"
                )

            # Concurrent read leases succeed when no duckdb_write is held
            r_lease = svc_h.project_service.claim_job_lease(
                "p-store",
                lease_kind="duckdb_export_read",
                target_id="duckdb_local",
                holder_run_id="reader-1",
                ttl_seconds=60,
            )
            try:
                q2 = svc_h.query_target(
                    "p-store", SqlQueryReq(sql="SELECT COUNT(*) AS cnt FROM staging.stg_accounts")
                )
                assert q2.rows == [[2]]
            finally:
                svc_h.project_service.release_job_lease(
                    "p-store", lease_key=r_lease.lease_key, holder_run_id="reader-1"
                )

            # 7. regenerate_target honors wave_id and cleans/rebuilds
            regen = svc_h.regenerate_target(
                "p-store",
                StorageTargetReq(target_id="duckdb_local"),
                wave_id="wave-1",
            )
            assert regen.verified is True
            assert regen.rows_loaded == 2
            assert svc_h.list_leases("p-store") == []
        finally:
            svc_h.close()
    finally:
        svc.close()


@pytest.mark.asyncio
async def test_regenerate_and_migrate_sealed_wave_after_wave2_structured_source(
    tmp_path: Path,
) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-w1-regen", domain_namespace="finance"))
        csv1 = svc.workspace_root / "accounts.csv"
        csv1.write_text("acct_id,balance\nA1,100\nA2,250\n", encoding="utf-8")
        src1 = svc.attach_source(
            "p-w1-regen", SourceAttachReq(kind="csv", uri_or_filename="accounts.csv")
        )
        tid = f"{src1.source_id}:accounts"
        ont_ver = _commit_account_ontology(svc, "p-w1-regen", src1.source_id, tid)
        svc.close()

        harness = _DeterministicVaultHarness(
            draft_ir=_draft_ir_for_source(
                "p-w1-regen", src1.source_id, tid, ontology_version=ont_ver
            )
        )
        svc_h = OpenDVService(
            workspace_root=tmp_path / "ws",
            state_dir=tmp_path / "state",
            harness=harness,
            keyring_backend=InMemoryKeyringBackend(),
        )
        try:
            await svc_h.build_vault("p-w1-regen", VaultBuildReq(policy="balanced"), seal=True)
            csv2 = svc_h.workspace_root / "orders.csv"
            csv2.write_text("order_id,acct_id\nO1,A1\n", encoding="utf-8")
            svc_h.attach_source(
                "p-w1-regen", SourceAttachReq(kind="csv", uri_or_filename="orders.csv")
            )
            assert svc_h.get_project("p-w1-regen").open_wave_id == "wave-2"

            regen = svc_h.regenerate_target(
                "p-w1-regen", StorageTargetReq(target_id="duckdb_local"), wave_id="wave-1"
            )
            assert regen.verified is True
            assert regen.wave_number == 1
            assert regen.rows_loaded == 2

            mig = svc_h.migrate_target(
                "p-w1-regen", StorageTargetReq(target_id="duckdb_local"), wave_id="wave-1"
            )
            assert mig.verified is True
            assert mig.wave_number == 1
            assert mig.rows_loaded == 2

            pq = svc_h.regenerate_target(
                "p-w1-regen", StorageTargetReq(target_id="parquet"), wave_id="wave-1"
            )
            assert pq.verified is True
            assert pq.wave_number == 1
            assert svc_h.list_leases("p-w1-regen") == []
        finally:
            svc_h.close()
    finally:
        svc.close()


@pytest.mark.asyncio
async def test_load_verifier_inputs_sealed_wave_isolated_from_wave2_metadata_absent(
    tmp_path: Path,
) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-meta-iso", domain_namespace="finance"))
        csv1 = svc.workspace_root / "accounts.csv"
        csv1.write_text("acct_id,balance\nA1,100\n", encoding="utf-8")
        src_csv = svc.attach_source(
            "p-meta-iso", SourceAttachReq(kind="csv", uri_or_filename="accounts.csv")
        )
        tid = f"{src_csv.source_id}:accounts"
        ont_ver = _commit_account_ontology(svc, "p-meta-iso", src_csv.source_id, tid)
        _make_pdf_with_text(
            svc.workspace_root / "custody.pdf",
            "WAVE ONE PDF TEXT exceeding fifty characters for canonical page extraction.",
        )
        src_pdf = svc.attach_source(
            "p-meta-iso", SourceAttachReq(kind="pdf", uri_or_filename="custody.pdf")
        )
        svc.approve_scan_pages(
            "p-meta-iso",
            src_pdf.source_id,
            ScanApprovalReq(page_numbers=[1], rationale="Approve wave-1 page 1."),
        )
        svc.close()

        harness = _DeterministicVaultHarness(
            draft_ir=_draft_ir_for_source(
                "p-meta-iso", src_csv.source_id, tid, ontology_version=ont_ver
            )
        )
        svc_h = OpenDVService(
            workspace_root=tmp_path / "ws",
            state_dir=tmp_path / "state",
            harness=harness,
            keyring_backend=InMemoryKeyringBackend(),
        )
        try:
            await svc_h.build_vault("p-meta-iso", VaultBuildReq(policy="balanced"), seal=True)

            # Open wave-2 and add a METADATA_ONLY_BINARY_ABSENT source
            csv2 = svc_h.workspace_root / "extra.csv"
            csv2.write_text("k,v\n1,2\n", encoding="utf-8")
            svc_h.attach_source(
                "p-meta-iso", SourceAttachReq(kind="csv", uri_or_filename="extra.csv")
            )
            v2 = svc_h.project_service.get_project_view("p-meta-iso")
            meta_prof = SourceProfile(
                source_id="src-meta-w2", schema_fingerprint="", table_count=0, tables=[]
            ).model_dump(mode="json")
            svc_h.project_service.commit_changeset(
                ProjectChangeSet(
                    project_id="p-meta-iso",
                    required_lease_epoch=v2.lease_fence_epoch,
                    source_mutations=[
                        SourceMutation(
                            action="upsert",
                            source_id="src-meta-w2",
                            kind="csv",
                            uri_or_filename="absent_w2.csv",
                            connector_config=ConnectorConfigPayload(
                                adapter_id="csv", display_name="CSV"
                            ).model_dump(mode="json"),
                            status="METADATA_ONLY_BINARY_ABSENT",
                            table_count=0,
                            page_count=0,
                        )
                    ],
                    artifact_writes=[
                        ArtifactWriteOp(
                            revision_id="sprof-meta-w2-1",
                            kind=ArtifactKind.SOURCE_PROFILE,
                            key="src-meta-w2",
                            wave_id="wave-2",
                            content_sha256=sha256_jcs(meta_prof),
                            payload=meta_prof,
                            metadata=RevisionMetadata(actor="human", reason="w2 absent source"),
                        )
                    ],
                )
            )

            _, _, _, _, _, _, w1_ctx = load_verifier_inputs(
                svc_h.project_service,
                svc_h.runtime_store,
                svc_h.workspace_root,
                "p-meta-iso",
                wave_id="wave-1",
                secret_store=svc_h.secret_store,
                parsing_service=svc_h.parsing,
            )
            assert w1_ctx.metadata_only_binary_absent is False

            _, _, _, _, _, _, w2_ctx = load_verifier_inputs(
                svc_h.project_service,
                svc_h.runtime_store,
                svc_h.workspace_root,
                "p-meta-iso",
                wave_id="wave-2",
                secret_store=svc_h.secret_store,
                parsing_service=svc_h.parsing,
            )
            assert w2_ctx.metadata_only_binary_absent is True
        finally:
            svc_h.close()
    finally:
        svc.close()


@pytest.mark.asyncio
async def test_apply_vault_waivers_stale_open_wave_no_store_mutation(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-waiv-stale", domain_namespace="finance"))
        csv1 = svc.workspace_root / "accounts.csv"
        csv1.write_text("acct_id,balance\nA1,100\n", encoding="utf-8")
        src1 = svc.attach_source(
            "p-waiv-stale", SourceAttachReq(kind="csv", uri_or_filename="accounts.csv")
        )
        tid = f"{src1.source_id}:accounts"
        ont_ver = _commit_account_ontology(svc, "p-waiv-stale", src1.source_id, tid)
        svc.close()

        harness = _DeterministicVaultHarness(
            draft_ir=_draft_ir_for_source(
                "p-waiv-stale", src1.source_id, tid, ontology_version=ont_ver
            )
        )
        svc_h = OpenDVService(
            workspace_root=tmp_path / "ws",
            state_dir=tmp_path / "state",
            harness=harness,
            keyring_backend=InMemoryKeyringBackend(),
        )
        try:
            await svc_h.build_vault("p-waiv-stale", VaultBuildReq(policy="balanced"))
            cur_settings = svc_h.get_project("p-waiv-stale").settings_snapshot
            svc_h.update_project_settings(
                "p-waiv-stale",
                cur_settings.model_copy(update={"business_context_hints": "stale-trigger"}),
            )
            w_before = svc_h.get_wave_detail("p-waiv-stale", "wave-1").wave
            assert w_before.certification_status is None
            assert w_before.active_vault_ir_rev_id is not None

            waivers_before = list_all_project_artifacts(
                svc_h.project_service, "p-waiv-stale", kind=ArtifactKind.VAULT_WAIVER
            )
            irs_before = list_all_project_artifacts(
                svc_h.project_service, "p-waiv-stale", kind=ArtifactKind.VAULT_IR
            )
            audits_before = list_all_project_artifacts(
                svc_h.project_service, "p-waiv-stale", kind=ArtifactKind.AUDIT_LOG
            )

            waiver_req = WaiverSubmitReq(
                waiver_id="WAIV-placeholder",
                rule_id="DV-AP-003",
                entity_name="sat_account_core",
                rationale="Should not persist onto stale open wave.",
            )
            with pytest.raises(OpenDVError) as exc_info:
                svc_h.apply_vault_waivers("p-waiv-stale", [waiver_req])
            assert exc_info.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED
            assert (exc_info.value.context or {}).get("reason") == "stale_open_wave_ir"

            waivers_after = list_all_project_artifacts(
                svc_h.project_service, "p-waiv-stale", kind=ArtifactKind.VAULT_WAIVER
            )
            irs_after = list_all_project_artifacts(
                svc_h.project_service, "p-waiv-stale", kind=ArtifactKind.VAULT_IR
            )
            audits_after = list_all_project_artifacts(
                svc_h.project_service, "p-waiv-stale", kind=ArtifactKind.AUDIT_LOG
            )
            w_after = svc_h.get_wave_detail("p-waiv-stale", "wave-1").wave

            assert len(waivers_after) == len(waivers_before)
            assert len(irs_after) == len(irs_before)
            assert len(audits_after) == len(audits_before)
            assert w_after.active_vault_ir_rev_id == w_before.active_vault_ir_rev_id

            # submit_vault_waiver enforces reject_stale_ir=True on stale open waves
            with pytest.raises(OpenDVError) as submit_exc:
                svc_h.submit_vault_waiver("p-waiv-stale", waiver_req)
            assert submit_exc.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED
            assert (submit_exc.value.context or {}).get("reason") == "stale_open_wave_ir"
            assert (
                len(
                    list_all_project_artifacts(
                        svc_h.project_service, "p-waiv-stale", kind=ArtifactKind.VAULT_WAIVER
                    )
                )
                == len(waivers_before)
            )
        finally:
            svc_h.close()
    finally:
        svc.close()

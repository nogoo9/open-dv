"""Focused regression tests for bugs surfaced in the Olist Claude Code trace audit."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from opendv.agents.cli_subprocess_base import stream_cli_subprocess_lines
from opendv.cli._output_holds import build_hold_remediation
from opendv.cli.main import app
from opendv.modeling.models import DVModelingResult
from opendv.models.diagnostics import ClarificationQuestion
from opendv.models.events import RunCheckpointRecord
from opendv.models.project import ProjectSettingsSnapshot
from opendv.models.project_spi import RunStateRecord
from opendv.models.wire_dtos_discovery import RunStateResp
from opendv.project import ProjectService, SqliteProjectStore, SqliteRuntimeStore
from opendv.service.workflows._run_event_sink import ServiceRunCheckpointStore
from opendv.service.workflows._run_telemetry import record_run_state
from opendv.service.workflows._step4_op_normalizer import (
    normalize_step4_raw_ops,
    validate_step4_additive_op,
)
from opendv.service.workflows._vault_revisions import save_cegar_result
from opendv.service.workflows._vault_run import reconcile_orphaned_step6_state


def _make_project(
    tmp_path: Path,
    project_id: str = "p1",
    settings: ProjectSettingsSnapshot | None = None,
) -> tuple[ProjectService, SqliteRuntimeStore]:
    proj_store = SqliteProjectStore(tmp_path)
    rt_store = SqliteRuntimeStore(tmp_path)
    proj_svc = ProjectService(proj_store, rt_store, opendv_home=tmp_path, sweep_on_init=False)
    proj_svc.init_project(project_id, "ecom", settings or ProjectSettingsSnapshot())
    return proj_svc, rt_store


def test_stream_subprocess_stdin_wait_closed_does_not_cancel_slow_future(tmp_path: Path) -> None:
    """Bug #2: slow stdin.wait_closed() must not be cancelled (Windows InvalidStateError)."""
    proto_holder: dict[str, asyncio.subprocess.SubprocessStreamProtocol] = {}

    class _SlowStdinTransport(asyncio.WriteTransport):
        def __init__(self) -> None:
            self.closed = False

        def write(self, data: bytes) -> None:
            pass

        def get_write_buffer_size(self) -> int:
            return 0

        def is_closing(self) -> bool:
            return self.closed

        def close(self) -> None:
            self.closed = True

    class _NullReadTransport(asyncio.ReadTransport):
        def is_closing(self) -> bool:
            return True

        def pause_reading(self) -> None:
            pass

        def resume_reading(self) -> None:
            pass

        def close(self) -> None:
            pass

    class _FakeSubprocessTransport(asyncio.SubprocessTransport):
        def __init__(self, stdin_t: _SlowStdinTransport) -> None:
            self._stdin_t = stdin_t
            self._read_t = _NullReadTransport()

        def get_pid(self) -> int:
            return 0

        def get_returncode(self) -> int:
            return 0

        def get_pipe_transport(self, fd: int) -> object | None:
            if fd == 0:
                return self._stdin_t
            if fd in (1, 2):
                return self._read_t
            return None

        def close(self) -> None:
            pass

        async def _wait(self) -> int:
            return 0

    base_loop = getattr(asyncio, "ProactorEventLoop", asyncio.SelectorEventLoop)

    class _SlowStdinLoop(base_loop):  # type: ignore[valid-type,misc]
        async def subprocess_exec(
            self,
            protocol_factory: object,
            program: object,
            *args: object,
            stdin: object = None,
            stdout: object = None,
            stderr: object = None,
            **kwargs: object,
        ) -> tuple[asyncio.SubprocessTransport, asyncio.BaseProtocol]:
            _ = (program, args, stdin, stdout, stderr, kwargs)
            protocol = protocol_factory()  # type: ignore[operator]
            transport = _FakeSubprocessTransport(_SlowStdinTransport())
            protocol.connection_made(transport)
            protocol.pipe_connection_lost(1, None)
            protocol.pipe_connection_lost(2, None)
            protocol.process_exited()
            proto_holder["proto"] = protocol
            return transport, protocol

    async def _run() -> None:
        state_out: dict[str, object] = {}
        lines = [
            ln
            async for ln in stream_cli_subprocess_lines(
                ["fake"],
                input_text="hi",
                env={},
                cwd=tmp_path,
                timeout_seconds=5.0,
                state_out=state_out,
                cli_label="fake",
            )
        ]
        assert lines == []
        proto = proto_holder["proto"]
        fut = proto._stdin_closed
        assert not fut.cancelled(), "wait_closed future must not be cancelled on 50ms timeout"
        # Simulates Windows pipe_connection_lost resolving _stdin_closed after timeout
        proto.pipe_connection_lost(0, None)
        assert fut.done()
        await asyncio.sleep(0)

    asyncio.run(_run(), loop_factory=_SlowStdinLoop)


def test_add_enumeration_code_normalizes_missing_description() -> None:
    """Bug #3: missing description on AddEnumerationCode defaults cleanly instead of exit 2."""
    raw = {
        "op_type": "AddEnumerationCode",
        "enum_uri": "urn:opendv:olist_commerce:OrderStatus",
        "code": "delivered",
    }
    ops = normalize_step4_raw_ops(raw)
    assert len(ops) == 1
    validated = validate_step4_additive_op(ops[0], run_id="run4-test")
    assert validated.op.op_type == "AddEnumerationCode"
    assert validated.op.description == "delivered"

    # Prefers label/meaning when supplied
    raw_label = {**raw, "label": "Delivered to customer"}
    ops_label = normalize_step4_raw_ops(raw_label)
    validated_label = validate_step4_additive_op(ops_label[0], run_id="run4-test")
    assert validated_label.op.description == "Delivered to customer"


def test_reconcile_orphaned_step6_state_respects_active_lease(tmp_path: Path) -> None:
    """Bug #4: orphan RUNNING run reconciles only when has_active_lease is False."""
    from opendv.service.workflows._harness_factory import active_job_lease_key

    q = ClarificationQuestion(
        question_id="q-1",
        concept_name="Customer",
        title="Test question",
        prompt="Pick one",
        sample_rows=[],
        impact_if_locked="Pins test decision.",
        recommended_answer="a",
    )
    running = RunStateResp(
        run_id="run6-orphan",
        project_id="p1",
        step="step6",
        status="RUNNING",
        phase="steward_hold",
        attempt=1,
        budget_turns_used=1,
        budget_tokens_used=100,
    )
    ckpt = RunCheckpointRecord(
        run_id="run6-orphan",
        step="step6",
        status="HOLD_CHECKPOINTED",
        phase="S6-02",
        sources_fingerprint="abc123",
        pending_questions=[q],
        last_seq=10,
        budget_turns_used=1,
        budget_tokens_used=100,
        token_count_source="reported",
    )
    prior_res = DVModelingResult(
        run_id="run6-orphan",
        status="HOLD_CHECKPOINTED",
        next_action="ASK_HUMAN_HOLD",
        policy="balanced",
        wave_number=1,
        attempts_used=1,
        pending_questions=[q],
    )
    proj_svc, rt_store = _make_project(tmp_path)
    save_cegar_result(rt_store, "p1", "run6-orphan", prior_res)
    ServiceRunCheckpointStore(rt_store, "p1", project_service=proj_svc).save_checkpoint(ckpt)

    # Active lease -> never reconcile (must stay RUNNING)
    proj_svc.claim_job_lease(
        "p1",
        lease_kind="active_job_lease",
        target_id=None,
        holder_run_id="run6-orphan",
        ttl_seconds=120,
        step="step6",
    )
    live = reconcile_orphaned_step6_state(proj_svc, rt_store, "p1", running)
    assert live.status == "RUNNING"

    # No active lease -> reconciles to checkpointed HOLD state with questions
    proj_svc.release_job_lease(
        "p1",
        lease_key=active_job_lease_key("p1"),
        holder_run_id="run6-orphan",
    )
    reconciled = reconcile_orphaned_step6_state(proj_svc, rt_store, "p1", running)
    assert reconciled.status == "HOLD_CHECKPOINTED"
    assert reconciled.phase == "S6-02"
    assert [pq.question_id for pq in reconciled.pending_questions] == ["q-1"]


def test_glossary_approval_hold_remediation_and_cli_help() -> None:
    """Bugs #6 & #7: glossary_approval points to show/approve and CLI --help lists show."""
    q = ClarificationQuestion(
        question_id="glossary_approval",
        concept_name="GlossaryApproval",
        title="Approve staged glossary draft",
        prompt="Review draft before Phase B.",
        sample_rows=[],
        impact_if_locked="Pins glossary revision.",
        recommended_answer="approve",
    )
    state = RunStateResp(
        run_id="run4-gloss",
        project_id="olist_commerce",
        step="step4",
        status="HOLD_CHECKPOINTED",
        phase="glossary_approval",
        attempt=1,
        budget_turns_used=1,
        budget_tokens_used=100,
        pending_questions=[q],
    )
    rem = build_hold_remediation("olist_commerce", state)
    assert rem is not None
    cmds = [a.command for a in rem.actions]
    assert any("ontology glossary" in c and "--action show" in c for c in cmds)
    assert any("ontology glossary" in c and "--action approve" in c for c in cmds)
    assert not any("ontology answer" in c for c in cmds)

    res = CliRunner().invoke(
        app, ["ontology", "glossary", "--help"], env={"NO_COLOR": "1", "TERM": "dumb"}
    )
    assert res.exit_code == 0
    assert "show|bootstrap|approve|reject" in re.sub(r"\x1b\[[0-9;]*m", "", res.output)


@pytest.mark.parametrize("default_name", ["include_docs"])
def test_vault_analysis_context_loads_docs_by_default(default_name: str) -> None:
    """Bug #5: load_vault_analysis_context defaults include_docs=True for domain_note citations."""
    import inspect

    from opendv.service.workflows._vault_analysis_context import load_vault_analysis_context

    sig = inspect.signature(load_vault_analysis_context)
    assert sig.parameters[default_name].default is True


def test_step4_resume_honors_raised_project_settings_and_control_budget(tmp_path: Path) -> None:
    """Paused Step 4 resume keeps the higher of prior_state (incl. raise-budget) and settings."""
    from opendv.service.secrets import KeyringSecretStore
    from opendv.service.settings_store import SettingsStore
    from opendv.service.workflows._semantic_scan_turn import prepare_step4_turn_and_claim_lease
    from tests.helpers.mock_harness import DeterministicMockHarness

    snap = ProjectSettingsSnapshot(max_turns=30, max_tokens=600_000, timeout_seconds=180)
    proj_svc, rt_store = _make_project(tmp_path, settings=snap)
    state_dir = tmp_path / "state"
    settings_store = SettingsStore(state_dir)
    secret_store = KeyringSecretStore(
        state_dir=state_dir, settings_store=settings_store, environ={}
    )
    prior_state = RunStateResp(
        run_id="run4-paused",
        project_id="p1",
        step="step4",
        status="HOLD_CHECKPOINTED",
        phase="steward_hold",
        attempt=1,
        budget_turns_used=9,
        budget_tokens_used=314_000,
        effective_max_turns=40,  # raised via raise-budget signal
        effective_max_tokens=300_000,  # lower than updated project settings (600k)
        effective_timeout_seconds=120,
    )
    ckpt = RunCheckpointRecord(
        run_id="run4-paused",
        step="step4",
        status="HOLD_CHECKPOINTED",
        phase="steward_hold",
        sources_fingerprint="fp",
        pending_questions=[],
        last_seq=5,
        budget_turns_used=9,
        budget_tokens_used=314_000,
        token_count_source="reported",
    )

    result = prepare_step4_turn_and_claim_lease(
        project_service=proj_svc,
        runtime_store=rt_store,
        settings_store=settings_store,
        secret_store=secret_store,
        readiness_service=None,
        injected_harness=DeterministicMockHarness(),
        stage1_queue=None,
        project_id="p1",
        run_id="run4-paused",
        discovery_mode=None,
        checkpoint=ckpt,
        prior_state=prior_state,
        requested_wave_id=None,
        attempt=2,
    )
    budget = result[3]
    assert budget.max_turns == 40
    assert budget.max_tokens == 600_000
    assert budget.timeout_seconds == 180


def test_pii_spans_exempts_backticked_snake_case_identifier() -> None:
    """E2E P2: backticked snake_case identifier in markdown must not trigger <MASKED_PII>."""
    from opendv.models._pii_spans import find_pii_spans

    text = "Maps codes to English names (`product_category_name_english`)."
    assert find_pii_spans(text, include_redacted_leaks=False) == []

    # Real high-entropy secret tokens remain caught
    secret_text = "token=aB3$kL9!mN2@pQ5#rS8%tU1^vW4&xY7*"
    assert len(find_pii_spans(secret_text, include_redacted_leaks=False)) >= 1


def test_list_project_runs_reconciles_orphaned_step6_running(tmp_path: Path) -> None:
    """E2E P2: Run Explorer list_project_runs reconciles orphaned RUNNING Step 6 rows."""
    from opendv.service.workflows._run_telemetry import list_project_runs

    proj_svc, rt_store = _make_project(tmp_path)
    running = RunStateResp(
        run_id="run6-orphan",
        project_id="p1",
        step="step6",
        status="RUNNING",
        phase="steward_hold",
        attempt=1,
        budget_turns_used=1,
        budget_tokens_used=100,
    )
    ckpt = RunCheckpointRecord(
        run_id="run6-orphan",
        step="step6",
        status="HOLD_CHECKPOINTED",
        phase="S6-02",
        sources_fingerprint="abc123",
        pending_questions=[],
        last_seq=1,
        budget_turns_used=1,
        budget_tokens_used=100,
        token_count_source="reported",
    )
    record_run_state(rt_store, "p1", running)
    ServiceRunCheckpointStore(rt_store, "p1", project_service=proj_svc).save_checkpoint(ckpt)

    runs = list_project_runs(rt_store, "p1", project_service=proj_svc)
    assert len(runs) == 1
    assert runs[0].status == "HOLD_CHECKPOINTED"
    assert runs[0].phase == "S6-02"


def test_scorecard_v6b_waived_reason_includes_waiver_id(tmp_path: Path) -> None:
    """E2E P2: V6b WAIVED scorecard rows include their WAIV-* id in plain_reason."""
    from opendv.models.diagnostics import AntiPatternJustification
    from opendv.models.json_hasher import sha256_jcs
    from opendv.models.project import RevisionMetadata
    from opendv.models.project_spi import (
        ArtifactKind,
        ArtifactWriteOp,
        ProjectChangeSet,
        WaveMutation,
    )
    from opendv.models._vault_ir_z1_z3 import PhysicalLayoutHints
    from opendv.models.vault_ir import BusinessKeyPart
    from opendv.models.vault_ir_certified import CertifiedHubSpec, CertifiedVaultIR
    from opendv.service.workflows._visibility_scorecard import get_vault_scorecard

    waiver = AntiPatternJustification(
        waiver_id="WAIV-b5a7d23c",
        rule_id="DV-AP-004",
        entity_name="hub_orderpayment",
        rationale="Composite payment key approved.",
        actor="agent",
        reviewed_by_v7=True,
    )
    ir = CertifiedVaultIR(
        project_id="p1",
        ontology_version="0.1.0",
        wave_number=1,
        hubs=[
            CertifiedHubSpec(
                hub_name="hub_orderpayment",
                business_keys=[
                    BusinessKeyPart(
                        table_id="src-1:payments",
                        col_name="payment_seq",
                        source_id="src-1",
                        key_tier="TIER_3_LOCAL_SCOPED",
                        bkcc_value="PAY",
                    )
                ],
                key_tier="TIER_3_LOCAL_SCOPED",
                physical_hints=PhysicalLayoutHints(),
            )
        ],
        justifications=[waiver],
    )
    ir_payload = ir.model_dump(mode="json")
    proj_svc, rt_store = _make_project(tmp_path)
    proj_svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            wave_mutations=[
                WaveMutation(
                    action="update",
                    wave_id="wave-1",
                    active_vault_ir_rev_id="rev-ir-1",
                )
            ],
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="rev-ir-1",
                    kind=ArtifactKind.VAULT_IR,
                    key="vault_ir",
                    wave_id="wave-1",
                    content_sha256=sha256_jcs(ir_payload),
                    payload=ir_payload,
                    metadata=RevisionMetadata(actor="agent", reason="seed IR"),
                ),
            ],
        )
    )
    resp = get_vault_scorecard(proj_svc, rt_store, "p1", gate="V6b")
    row = next(c for c in resp.checks if c.rule_id == "DV-AP-004")
    assert row.status == "WAIVED"
    assert row.waiver_id == "WAIV-b5a7d23c"
    assert "(WAIV-b5a7d23c)" in row.plain_reason


def test_cross_provider_critic_strips_primary_model_overrides_and_auto_falls_back(
    tmp_path: Path,
) -> None:
    """Bug #1: orthogonal critic does not inherit Gemini model_overrides; auto falls back on crash."""
    from unittest.mock import AsyncMock

    from opendv.modeling.critics import run_v7_semantic_critic, run_v8_horizon_critic
    from opendv.modeling.ports import ModelingTurnResult
    from opendv.models import (
        CertifiedVaultIR,
        ErrorCode,
        ModelingPreferences,
        OpenDVError,
    )
    from opendv.models.policy import HarnessBudget
    from opendv.service.secrets import KeyringSecretStore
    from opendv.service.settings_store import SettingsStore
    from opendv.service.workflows._harness_factory import resolve_secondary_critic_harness
    from opendv.verifier.ports import VerifierReport

    # Part A: _harness_factory clears model_overrides when instantiating orthogonal critic
    ws = ProjectSettingsSnapshot(
        harness_provider="agy",
        model_overrides={"FRONTIER_CRITIC": "gemini-4-neon-high"},
        modeling_preferences=ModelingPreferences(cross_provider_critics="auto"),
    )
    state_dir = tmp_path / "state"
    secret_store = KeyringSecretStore(
        state_dir=state_dir,
        settings_store=SettingsStore(state_dir),
        environ={"OPENDV_CLAUDE_CLI_BIN": "claude", "ANTHROPIC_API_KEY": "sk-ant-test"},
    )
    resolved = resolve_secondary_critic_harness(
        ws,
        secret_store,
        model_overrides={"FRONTIER_CRITIC": "gemini-4-neon-high"},
        which_fn=lambda name: f"/usr/bin/{name}",
        find_spec_fn=lambda _name: None,
    )
    assert resolved is not None
    assert resolved.provider_name == "claude-cli"
    assert resolved._model_overrides == {}  # type: ignore[attr-defined]

    # Part B: critics.py strips overrides for paired critic and auto falls back to primary
    seen_calls: list[tuple[str, str | None, dict[str, str]]] = []
    primary = SimpleNamespace(provider_name="agy")
    secondary = SimpleNamespace(provider_name="claude-cli")

    async def _primary_turn(req, event_sink=None):  # type: ignore[no-untyped-def]
        seen_calls.append(("agy", req.model_override, dict(req.metadata.get("model_overrides", {}))))
        return ModelingTurnResult(
            agent_id="dv-semantic-critic",
            provider="agy",
            model_id="gemini-4-neon-high",
            text_output='{"score": 90, "interrupt_questions": []}',
            turns_used=1,
            total_tokens=10,
            token_count_source="reported",
        )

    async def _secondary_fail(req, event_sink=None):  # type: ignore[no-untyped-def]
        seen_calls.append(
            ("claude-cli", req.model_override, dict(req.metadata.get("model_overrides", {})))
        )
        raise OpenDVError("unrecognized model", error_code=ErrorCode.AGENT_EXECUTION_FAILED)

    primary.run_turn = AsyncMock(side_effect=_primary_turn)
    secondary.run_turn = AsyncMock(side_effect=_secondary_fail)

    fake_ir = CertifiedVaultIR(
        project_id="p1",
        ontology_version="0.1.0",
        wave_number=1,
        hubs=[],
        links=[],
        satellites=[],
    )
    fake_rep = VerifierReport(passed=True, energy_e=0, v1_v6_fail_count=0, v6b_fail_count=0)
    bgt = HarnessBudget(max_turns=10, max_tokens=10_000, timeout_seconds=60)

    # auto mode strips override on secondary and falls back to primary with its override
    verdict, _ = asyncio.run(
        run_v7_semantic_critic(
            run_id="r-v7",
            ir=fake_ir,
            verifier_report=fake_rep,
            profiles=[],
            ontology=None,
            policy="balanced",
            budget=bgt,
            harness=primary,  # type: ignore[arg-type]
            secondary_critic_harness=secondary,  # type: ignore[arg-type]
            model_overrides={"FRONTIER_CRITIC": "gemini-4-neon-high"},
            modeling_preferences=ModelingPreferences(cross_provider_critics="auto"),
        )
    )
    assert verdict.cross_provider_paired is False
    assert seen_calls[0] == ("claude-cli", None, {})
    assert seen_calls[1] == (
        "agy",
        "gemini-4-neon-high",
        {"FRONTIER_CRITIC": "gemini-4-neon-high"},
    )

    # required mode remains strictly fail-closed
    seen_calls.clear()
    with pytest.raises(OpenDVError) as exc_info:
        asyncio.run(
            run_v8_horizon_critic(
                run_id="r-v8",
                ir=fake_ir,
                profiles=[],
                locks=None,
                horizon_assumptions=[],
                policy="balanced",
                budget=bgt,
                harness=primary,  # type: ignore[arg-type]
                secondary_critic_harness=secondary,  # type: ignore[arg-type]
                model_overrides={"FRONTIER_CRITIC": "gemini-4-neon-high"},
                modeling_preferences=ModelingPreferences(cross_provider_critics="required"),
            )
        )
    assert exc_info.value.error_code == ErrorCode.AGENT_EXECUTION_FAILED
    assert seen_calls[0] == ("claude-cli", None, {})


def test_configure_json_logging_keeps_mcp_info_off_stdout() -> None:
    """Bug #2: --json mode redirects stdout handlers to stderr and silences noisy INFO loggers."""
    import io
    import logging
    import sys

    from opendv.cli.main import _configure_json_logging

    mcp_logger = logging.getLogger("mcp")
    orig_level = mcp_logger.level
    handler = logging.StreamHandler(sys.stdout)
    mcp_logger.addHandler(handler)
    buf = io.StringIO()
    try:
        mcp_logger.setLevel(logging.INFO)
        _configure_json_logging()
        assert mcp_logger.level == logging.WARNING
        assert handler.stream is sys.stderr
        assert buf.getvalue() == ""
    finally:
        mcp_logger.removeHandler(handler)
        mcp_logger.setLevel(orig_level)


def test_build_vault_status_prefers_live_running_run_in_open_wave(tmp_path: Path) -> None:
    """Bug #3: vault status without --run returns active RUNNING run ahead of older wave run."""
    from opendv.service.workflows._vault_views import build_vault_status

    proj_svc, rt_store = _make_project(tmp_path)
    newest_running = RunStateResp(
        run_id="run6-live",
        project_id="p1",
        step="step6",
        status="RUNNING",
        phase="synthesis",
        attempt=1,
        budget_turns_used=1,
        budget_tokens_used=1000,
    )
    older_failed = RunStateResp(
        run_id="run6-old",
        project_id="p1",
        step="step6",
        status="FAILED",
        phase="error",
        attempt=1,
        budget_turns_used=1,
        budget_tokens_used=500,
    )
    rt_store.upsert_run_state(
        RunStateRecord(
            project_id="p1",
            run_id="run6-old",
            record_kind="run_state",
            seq=0,
            payload_json=older_failed.model_dump_json(),
            updated_at="2026-12-19T14:00:00+00:00",
        )
    )
    save_cegar_result(
        rt_store,
        "p1",
        "run6-old",
        DVModelingResult(
            run_id="run6-old",
            status="FAILED",
            next_action="FAILED",
            policy="balanced",
            wave_number=1,
            attempts_used=1,
        ),
    )
    rt_store.upsert_run_state(
        RunStateRecord(
            project_id="p1",
            run_id="run6-live",
            record_kind="run_state",
            seq=0,
            payload_json=newest_running.model_dump_json(),
            updated_at="2026-12-19T15:00:00+00:00",
        )
    )
    proj_svc.claim_job_lease(
        "p1",
        lease_kind="active_job_lease",
        target_id=None,
        holder_run_id="run6-live",
        ttl_seconds=120,
        step="step6",
    )
    resp = build_vault_status(proj_svc, rt_store, "p1")
    assert resp.run_id == "run6-live"
    assert resp.status == "RUNNING"


def test_project_runs_cli_validates_step_and_lists_runs(isolated_opendv_home: Path) -> None:
    """Bug #4: opendv project runs exposes list_runs and rejects invalid --step."""
    from opendv.cli.main import app
    from opendv.models import ProjectInitReq
    from opendv.service import OpenDVService

    bad = CliRunner().invoke(app, ["project", "runs", "--project", "p1", "--step", "step9"])
    assert bad.exit_code == 2

    svc = OpenDVService(isolated_opendv_home.parent)
    try:
        svc.init_project(ProjectInitReq(project_id="p1", domain_namespace="ecom"))
        record_run_state(
            svc.runtime_store,
            "p1",
            RunStateResp(
                run_id="run4-1",
                project_id="p1",
                step="step4",
                status="COMPLETED",
                phase="done",
                attempt=1,
                budget_turns_used=1,
                budget_tokens_used=10,
            ),
        )
        record_run_state(
            svc.runtime_store,
            "p1",
            RunStateResp(
                run_id="run6-1",
                project_id="p1",
                step="step6",
                status="COMPLETED",
                phase="done",
                attempt=1,
                budget_turns_used=1,
                budget_tokens_used=20,
            ),
        )
    finally:
        svc.close()

    ok = CliRunner().invoke(
        app, ["--json", "project", "runs", "--project", "p1", "--step", "step6"]
    )
    assert ok.exit_code == 0, ok.output
    payload = json.loads(ok.output)
    assert payload["ok"] is True
    assert [row["run_id"] for row in payload["data"]] == ["run6-1"]


def test_modeling_decision_patch_req_accepts_title_and_cli_option() -> None:
    """Bug #5: vault decisions revise accepts --title and propagates it into revised decision."""
    from opendv.cli.main import app
    from opendv.models.modeling_decisions import ModelingDecisionPatchReq

    req = ModelingDecisionPatchReq(
        action="revise",
        title="D1 Customer checkout crosswalk",
        custom_direction="Use companion hub_customer_checkout + sal_customer_checkout.",
    )
    assert req.title == "D1 Customer checkout crosswalk"

    help_res = CliRunner().invoke(
        app, ["vault", "decisions", "revise", "--help"], env={"NO_COLOR": "1", "TERM": "dumb"}
    )
    assert help_res.exit_code == 0
    assert "--title" in re.sub(r"\x1b\[[0-9;]*m", "", help_res.output)


def test_accountability_honors_graph_a_declared_pii_attribute() -> None:
    """Bug #6: evaluate_column_accountability marks Graph A attr.is_pii=True even without cp.pii_tags."""
    from opendv.models.ontology import (
        CanonicalBusinessConcept,
        ConceptAttribute,
        ConceptTableBinding,
        GraphAOntology,
    )
    from opendv.models.sources import ColumnProfile, TableProfile
    from opendv.verifier._ontology_accountability import evaluate_column_accountability

    ont = GraphAOntology(
        ontology_version="0.1.0",
        domain_namespace="test",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:test:Customer",
                concept_name="Customer",
                description="Customer.",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                attributes=[
                    ConceptAttribute(
                        name="customer_id",
                        is_business_key=True,
                        is_pii=False,
                        logical_type="UTF8_STRING",
                        sql_type_hint="VARCHAR",
                        nullable=False,
                    ),
                    ConceptAttribute(
                        name="customer_city",
                        is_business_key=False,
                        is_pii=True,
                        logical_type="UTF8_STRING",
                        sql_type_hint="VARCHAR",
                        nullable=True,
                    ),
                ],
                table_bindings=[
                    ConceptTableBinding(
                        source_id="src-1",
                        table_id="src-1:customers",
                        col_name="customer_id",
                        attribute_name="customer_id",
                    ),
                    ConceptTableBinding(
                        source_id="src-1",
                        table_id="src-1:customers",
                        col_name="customer_city",
                        attribute_name="customer_city",
                    ),
                ],
            )
        ],
    )
    tp = TableProfile(
        table_id="src-1:customers",
        table_name="customers",
        row_count_est=10,
        columns=[
            ColumnProfile(
                col_name="customer_id",
                sql_type="VARCHAR",
                nullable=False,
                is_pk=True,
                null_ratio=0.0,
                distinct_count_est=10,
                pii_tags=[],
            ),
            ColumnProfile(
                col_name="customer_city",
                sql_type="VARCHAR",
                nullable=True,
                is_pk=False,
                null_ratio=0.0,
                distinct_count_est=5,
                pii_tags=[],
            ),
        ],
    )
    acc = evaluate_column_accountability(ont, [tp])
    by_col = {e.col_name: e for e in acc.entries}
    assert by_col["customer_id"].is_pii is False
    assert by_col["customer_city"].is_pii is True


def test_glossary_term_evidence_matches_specific_tables() -> None:
    """Bug #7: _match_term_evidence_tables scopes evidence to matching shard tables."""
    from opendv.models.grounding_ext import GlossaryTermSpec
    from opendv.models.grounding_packets import BootstrapShardColumn, GlossaryBootstrapPacket
    from opendv.service.workflows._glossary_bootstrap import _match_term_evidence_tables

    pkt = GlossaryBootstrapPacket(
        packet_sha256="abc",
        shard_id="s1",
        total_shards=1,
        mode="cold_start",
        deduplicated_signatures=[
            BootstrapShardColumn(
                table_id="src-c:customers",
                table_name="customers",
                signature_hash="h1",
                sample_col_names=["customer_unique_id"],
                sql_type="VARCHAR",
                nullable=False,
                is_pk=True,
            ),
            BootstrapShardColumn(
                table_id="src-p:payments",
                table_name="payments",
                signature_hash="h2",
                sample_col_names=["payment_sequential"],
                sql_type="INT",
                nullable=False,
                is_pk=True,
            ),
        ],
        table_summaries=[
            {"table_id": "src-c:customers", "table_name": "customers"},
            {"table_id": "src-p:payments", "table_name": "payments"},
        ],
    )
    spec = GlossaryTermSpec(
        label="Customer",
        definition="Returning buyer.",
        aliases=["customer_unique_id"],
        kind="entity",
    )
    matched = _match_term_evidence_tables(
        "customer", spec, pkt, ["src-c:customers", "src-p:payments"]
    )
    assert matched == ["src-c:customers"]


def test_promote_column_to_hub_accepts_target_hub_composite_bk_and_link_parent() -> None:
    """Bug #8: PROMOTE_COLUMN_TO_HUB accepts target_hub, composite_bk_columns, bkcc_value on link MAS."""
    from opendv.models.diagnostics import BucketAOperatorCall
    from opendv.models.vault_ir import (
        BusinessKeyPart,
        DraftField,
        DraftHubSpec,
        DraftLinkSpec,
        DraftSatelliteSpec,
        DraftSourceBinding,
        DraftVaultIR,
        LinkParticipantSpec,
    )
    from opendv.verifier._l1_bucket_a_hub_ops import apply_promote_col_to_hub

    draft = DraftVaultIR(
        project_id="p1",
        ontology_version="0.1.0",
        wave_number=1,
        hubs=[
            DraftHubSpec(
                hub_name="hub_order",
                business_keys=[
                    BusinessKeyPart(
                        table_id="src-1:items",
                        col_name="order_id",
                        source_id="src-1",
                        key_tier="TIER_3_LOCAL_SCOPED",
                        bkcc_value="OLIST_ORDER",
                    )
                ],
                key_tier="TIER_3_LOCAL_SCOPED",
                source_bindings=[
                    DraftSourceBinding(
                        source_id="src-1",
                        table_id="src-1:items",
                        col_mappings={"order_id": "order_id"},
                    )
                ],
            )
        ],
        links=[
            DraftLinkSpec(
                link_name="lnk_order_item",
                link_kind="STANDARD",
                participants=[
                    LinkParticipantSpec(
                        hub_name="hub_order",
                        role_name="ORDER",
                        fk_col_name="hk_order",
                        source_col_names=["order_id"],
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="src-1",
                        table_id="src-1:items",
                        col_mappings={"order_id": "order_id"},
                    )
                ],
            )
        ],
        satellites=[
            DraftSatelliteSpec(
                sat_name="mas_order_item_items",
                sat_kind="MAS",
                parent_name="lnk_order_item",
                child_dependent_keys=["order_item_id"],
                attributes=[
                    DraftField(
                        name="order_item_id",
                        logical_type="UTF8_STRING",
                        nullable=False,
                        is_pii=False,
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="src-1",
                        table_id="src-1:items",
                        col_mappings={"order_item_id": "order_item_id"},
                    )
                ],
            )
        ],
    )
    call = BucketAOperatorCall(
        operator="PROMOTE_COLUMN_TO_HUB",
        target_hub="hub_order_item",
        sat_name="mas_order_item_items",
        table_id="src-1:items",
        source_column="order_item_id",
        params={
            "bkcc_value": "OLIST_ORDER_ITEM",
            "composite_bk_columns": "order_id,order_item_id",
        },
    )
    updated, _rerouted, esc = apply_promote_col_to_hub(draft, call, None)
    assert esc == []
    promoted = next(h for h in updated.hubs if h.hub_name == "hub_order_item")
    assert [bk.col_name for bk in promoted.business_keys] == ["order_id", "order_item_id"]
    assert all(bk.bkcc_value == "OLIST_ORDER_ITEM" for bk in promoted.business_keys)
    new_lnk = next(l for l in updated.links if l.link_name == "lnk_order_item_order_item")
    assert [p.hub_name for p in new_lnk.participants] == ["hub_order", "hub_order_item"]


def test_uncertified_draft_remediation_includes_status_preview_and_logs() -> None:
    """Bug #9: UNCERTIFIED_DRAFT emits actionable CLI remediation."""
    from opendv.cli._output_holds import build_uncertified_remediation

    state = RunStateResp(
        run_id="run6-unc",
        project_id="olist_commerce",
        step="step6",
        status="UNCERTIFIED_DRAFT",
        phase="uncertified_draft",
        attempt=4,
        budget_turns_used=4,
        budget_tokens_used=200_000,
    )
    rem = build_uncertified_remediation("olist_commerce", state)
    cmds = [a.command for a in rem.actions]
    assert any("vault status" in c and "run6-unc" in c for c in cmds)
    assert any("vault preview" in c and "run6-unc" in c for c in cmds)
    assert any("vault logs" in c and "run6-unc" in c for c in cmds)


def test_scorecard_v1b_lists_all_deduped_waiver_ids(tmp_path: Path) -> None:
    """Batch C: V1b WAIVED row keeps 1 row, waiver_id=ids[0], and lists all waiver IDs in plain_reason."""
    from opendv.models.diagnostics import AntiPatternJustification
    from opendv.models.json_hasher import sha256_jcs
    from opendv.models.project import ProjectSettingsSnapshot, RevisionMetadata
    from opendv.models.project_spi import (
        ArtifactKind,
        ArtifactWriteOp,
        ProjectChangeSet,
        WaveMutation,
    )
    from opendv.models.vault_ir_certified import CertifiedVaultIR
    from opendv.project import ProjectService, SqliteProjectStore, SqliteRuntimeStore
    from opendv.service.workflows._visibility_scorecard import get_vault_scorecard

    w1 = AntiPatternJustification(
        waiver_id="WAIV-001", rule_id="DV-STR-020", entity_name="ref_a",
        rationale="Keep inline.", actor="human",
    )
    w2 = AntiPatternJustification(
        waiver_id="WAIV-002", rule_id="DV-STR-020", entity_name="ref_b",
        rationale="Keep inline too.", actor="agent", reviewed_by_v7=True,
    )
    ir = CertifiedVaultIR(
        project_id="p1",
        ontology_version="0.1.0",
        wave_number=1,
        justifications=[w1, w1],
    )
    ir_payload = ir.model_dump(mode="json")
    w2_payload = w2.model_dump(mode="json")
    proj_store = SqliteProjectStore(tmp_path)
    rt_store = SqliteRuntimeStore(tmp_path)
    proj_svc = ProjectService(proj_store, rt_store, opendv_home=tmp_path, sweep_on_init=False)
    proj_svc.init_project("p1", "ecom", ProjectSettingsSnapshot())
    proj_svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            wave_mutations=[
                WaveMutation(
                    action="update",
                    wave_id="wave-1",
                    active_vault_ir_rev_id="rev-ir-1",
                )
            ],
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="rev-ir-1",
                    kind=ArtifactKind.VAULT_IR,
                    key="vault_ir",
                    wave_id="wave-1",
                    content_sha256=sha256_jcs(ir_payload),
                    payload=ir_payload,
                    metadata=RevisionMetadata(actor="agent", reason="seed IR"),
                ),
                ArtifactWriteOp(
                    revision_id="rev-waiv-2",
                    kind=ArtifactKind.VAULT_WAIVER,
                    key="WAIV-002",
                    wave_id="wave-1",
                    content_sha256=sha256_jcs(w2_payload),
                    payload=w2_payload,
                    metadata=RevisionMetadata(actor="agent", reason="seed waiver"),
                ),
            ],
        )
    )
    resp = get_vault_scorecard(proj_svc, rt_store, "p1")
    matches = [c for c in resp.checks if c.rule_id == "DV-STR-020"]
    assert len(matches) == 1
    assert matches[0].status == "WAIVED"
    assert matches[0].waiver_id == "WAIV-001"
    assert "(WAIV-001, WAIV-002)" in matches[0].plain_reason

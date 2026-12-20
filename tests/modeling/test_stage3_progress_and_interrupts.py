"""Phase 1 & 3 Stage 3 tests for progress labels, live state, sharded accounting, and interrupts."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import pytest

from opendv.modeling import (
    DVModelingRequest,
    ModelingPreferences,
    ModelingResumeInput,
    model_vault,
    run_v8_horizon_review,
)
from opendv.modeling._interrupt_policy import (
    can_hold_for_origin,
    select_decisions_for_prompt,
    select_decisions_for_shard,
)
from opendv.modeling._modeling_progress import phase_for_stage, stage_label_for, stage_payload
from opendv.modeling._s605_hold import load_s605_hold_state
from opendv.modeling._sharding import run_ship_vault_synthesis
from opendv.modeling.prompts import build_ship_vault_prompt
from opendv.modeling.token_utils import count_tokens
from opendv.models.diagnostics import ClarificationQuestion, HorizonOptionSpec
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.modeling_decisions import MAX_PROJECT_DECISIONS_TOKENS, ProjectModelingDecision
from opendv.models.ontology import CanonicalBusinessConcept, ConceptTableBinding, GraphAOntology
from opendv.models.policy import CegarPolicy, HarnessBudget
from opendv.models.project_spi import RunStateRecord
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from tests.helpers import extract_prompt_json
from opendv.models.vault_ir import (
    BusinessKeyPart,
    ColumnTriageEntry,
    DraftField,
    DraftHubSpec,
    DraftLinkSpec,
    DraftSatelliteSpec,
    DraftShardIR,
    DraftSourceBinding,
    DraftVaultIR,
    LinkParticipantSpec,
)
from opendv.models.wire_dtos_discovery import HoldAnswersReq, RunStateResp
from opendv.models.wire_dtos_vault import DraftPreviewRecord, HorizonCriticVerdict, SemanticCriticVerdict
from opendv.project.stores.runtime_sqlite import SqliteRuntimeStore
from opendv.service.workflows._run_adapters import ServiceRunCheckpointStore, ServiceRunEventSink
from opendv.service.workflows._run_telemetry import (
    load_latest_run_state,
    record_run_state,
    update_live_run_state,
)
from opendv.sources.profiler import profile_source
from opendv.storage import DuckDbProverAdapter
from tests.agents.test_cegar_modeling_and_horizon import (
    PUBLIC_AM,
    _build_12trap_draft,
    _build_12trap_ontology,
)
from tests.helpers import (
    DeterministicMockHarness,
    InMemoryRunCheckpointStore,
    InMemoryRunEventSink,
    MockTurnScript,
)
from tests.modeling.test_engine_steer import _ModelingMockHarness, _build_ambiguous_fixture


def _col(
    name: str,
    *,
    is_pk: bool = False,
    nullable: bool = False,
    format_shape: Literal["MIXED", "FREE_TEXT"] = "MIXED",
    distinct: int = 10,
) -> ColumnProfile:
    return ColumnProfile(
        col_name=name,
        sql_type="VARCHAR",
        nullable=nullable,
        is_pk=is_pk,
        pk_ord=1 if is_pk else None,
        null_ratio=0.0,
        distinct_count_est=distinct,
        format_shape=format_shape,
    )


def _run_state(
    run_id: str,
    project_id: str,
    *,
    status: Literal[
        "QUEUED",
        "RUNNING",
        "HOLD_REQUESTED",
        "HOLD_CHECKPOINTED",
        "UNCERTIFIED_DRAFT",
        "COMPLETED",
        "FAILED",
    ] = "QUEUED",
    phase: str = "queued",
    attempt: int = 0,
    turns: int = 0,
    tokens: int = 0,
    last_seq: int = 0,
) -> RunStateResp:
    return RunStateResp(
        run_id=run_id,
        project_id=project_id,
        step="step6",
        status=status,
        policy="balanced",
        phase=phase,
        attempt=attempt,
        budget_turns_used=turns,
        budget_tokens_used=tokens,
        last_seq=last_seq,
    )


def _harness(
    *,
    ship: list[Any] | None = None,
    sem: list[Any] | None = None,
    hor: list[Any] | None = None,
    selector: Any = None,
) -> _ModelingMockHarness:
    if selector is not None:
        return _ModelingMockHarness(DeterministicMockHarness(selector=selector))
    scripts: dict[str, list[Any]] = {
        "ship-vault": ship or [],
        "dv-semantic-critic": sem or [SemanticCriticVerdict(score=96, findings=[], accepted_waiver_ids=[])],
        "dv-horizon-critic": hor or [HorizonCriticVerdict(score=92, classification="REASONABLY_STABLE")],
    }
    return _ModelingMockHarness(DeterministicMockHarness(scripts_by_agent=scripts))


def _modeling_req(
    run_id: str,
    project_id: str,
    ontology: GraphAOntology,
    profiles: list[SourceProfile],
    harness: _ModelingMockHarness,
    *,
    policy: CegarPolicy = "balanced",
    prefs: ModelingPreferences | None = None,
    interrupts_mode: Literal["auto", "advisory_only"] = "auto",
    clusters: list[tuple[str, list[str]]] | None = None,
    fk_turnover_by_table: dict[str, dict[str, float]] | None = None,
    active_modeling_decisions: list[ProjectModelingDecision] | None = None,
    event_sink: Any = None,
    checkpoint_store: Any = None,
    on_live_state: Any = None,
    on_draft_preview: Any = None,
    resume: ModelingResumeInput | None = None,
    prover: DuckDbProverAdapter | None = None,
) -> DVModelingRequest:
    return DVModelingRequest(
        run_id=run_id,
        project_id=project_id,
        ontology=ontology,
        profiles=profiles,
        clusters=clusters or [],
        policy=policy,
        modeling_preferences=prefs or ModelingPreferences(clarify_mode="auto"),
        interrupts_mode=interrupts_mode,
        fk_turnover_by_table=fk_turnover_by_table or {},
        active_modeling_decisions=active_modeling_decisions or [],
        prover=prover or DuckDbProverAdapter(),
        harness=harness,
        event_sink=event_sink,
        checkpoint_store=checkpoint_store or InMemoryRunCheckpointStore(),
        on_live_state=on_live_state,
        on_draft_preview=on_draft_preview,
        resume=resume or ModelingResumeInput(),
    )


def _clean_single_table_fixture() -> tuple[list[SourceProfile], GraphAOntology, DraftVaultIR]:
    """Build a zero-survey-ambiguity 1-table fixture so synthesis/V7 holds run directly."""
    tid = "src_clean:accounts"
    prof = SourceProfile(
        source_id="src_clean",
        schema_fingerprint="fp_clean_s3",
        table_count=1,
        tables=[
            TableProfile(
                table_id=tid,
                table_name="accounts",
                row_count_est=50,
                columns=[
                    _col("account_id", is_pk=True, distinct=50),
                    _col("account_name", format_shape="FREE_TEXT", distinct=50),
                ],
                best_non_surrogate_bk_candidate_col="account_id",
                best_non_surrogate_bk_uniqueness_ratio=1.0,
            )
        ],
    )
    ont = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="ibor",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:ibor:Account",
                concept_name="Account",
                description="Clean investment account",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                table_bindings=[ConceptTableBinding(source_id="src_clean", table_id=tid, col_name="account_id")],
            )
        ],
    )
    draft = DraftVaultIR(
        project_id="proj-s3-clean",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[
            DraftHubSpec(
                hub_name="hub_account",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id=tid,
                        col_name="account_id",
                        source_id="src_clean",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="IBOR",
                    )
                ],
                source_bindings=[DraftSourceBinding(source_id="src_clean", table_id=tid, col_mappings={"account_id": "account_id"})],
            )
        ],
        satellites=[
            DraftSatelliteSpec(
                sat_name="sat_account_core",
                sat_kind="STANDARD",
                parent_name="hub_account",
                source_bindings=[DraftSourceBinding(source_id="src_clean", table_id=tid, col_mappings={"account_name": "account_name"})],
                attributes=[DraftField(name="account_name", logical_type="UTF8_STRING", nullable=False, is_pii=False)],
            )
        ],
        column_triage=[
            ColumnTriageEntry(table_id=tid, col_name="account_id", disposition="MODELED", target_ref="hub_account"),
            ColumnTriageEntry(table_id=tid, col_name="account_name", disposition="MODELED", target_ref="sat_account_core"),
        ],
    )
    return [prof], ont, draft


def _make_clarification(
    qid: str,
    *,
    reversibility: Literal["HIGH_LOCK_IN", "REVERSIBLE"] = "HIGH_LOCK_IN",
    source_agent: Literal["survey", "ship-vault", "dv-semantic-critic"] = "ship-vault",
    title: str | None = None,
) -> ClarificationQuestion:
    return ClarificationQuestion(
        question_id=qid,
        concept_name="Account",
        title=title or f"Clarify {qid}",
        prompt=f"Select choice for {qid}",
        sample_rows=["ACC-001"],
        impact_if_locked=f"Locks {qid} choice.",
        recommended_answer="opt_keep",
        reversibility=reversibility,
        source_agent=source_agent,
        risk_category="business_key",
        scope_entities=["hub_account"],
        options=[
            HorizonOptionSpec(
                option_id="opt_keep",
                label="Keep account_id",
                description="Use account_id as business key.",
                implications="Standard key policy.",
            )
        ],
    )


@pytest.mark.asyncio
async def test_p1_stage_labels_across_s6_01_to_07_and_review() -> None:
    """S6-01..S6-07 labels and STAGE_UPDATE payloads are plain-English across engine, horizon, and review."""
    unscoped = {
        "S6-01": "Running modeling survey & ambiguity check",
        "S6-05": "Awaiting Steward clarification",
        "S6-06": "Running V8 Horizon resilience review",
        "S6-07": "Certifying and sealing Data Vault wave",
    }
    attempt_scoped = {
        "S6-02": "Synthesizing Data Vault candidate",
        "S6-03": "Applying L1 deterministic lowering & codemods",
        "S6-04": "Running V1-V6 correctness checks",
    }
    for sid, label in unscoped.items():
        assert stage_label_for(sid) == label
        assert stage_label_for(sid, attempt=2) == label
        payload = stage_payload(sid, 2, energy_e=1, status="RUNNING")
        assert payload["stage_id"] == sid and payload["stage"] == label
    for sid, base in attempt_scoped.items():
        assert stage_label_for(sid) == base
        assert stage_label_for(sid, attempt=2) == f"{base} (Attempt 2)"
        assert stage_payload(sid, 2)["stage"] == f"{base} (Attempt 2)"

    expected_phases = {
        "S6-01": "survey",
        "S6-02": "synthesis",
        "S6-03": "l1_codemods",
        "S6-04": "gates",
        "S6-05": "synthesis",
        "S6-06": "v8_horizon",
        "S6-07": "certify",
    }
    assert {sid: phase_for_stage(sid) for sid in expected_phases} == expected_phases

    profiles, ont, clean_draft, rel_tid = _build_ambiguous_fixture()
    clusters = [("cluster_all", [t.table_id for p in profiles for t in p.tables])]
    prover = DuckDbProverAdapter()

    bal_sink = InMemoryRunEventSink()
    bal_res = await model_vault(
        _modeling_req(
            "run-p1-bal-stages",
            "proj-p1-stages",
            ont,
            profiles,
            _harness(ship=[clean_draft]),
            clusters=clusters,
            fk_turnover_by_table={rel_tid: {"manager_id": 0.4}},
            event_sink=bal_sink,
            prover=prover,
        )
    )
    assert bal_res.status == "CERTIFIED"
    bal_evs = [e for e in bal_sink.events if e.event_type == "STAGE_UPDATE" and "status" in e.payload]
    assert [e.payload["stage_id"] for e in bal_evs] == ["S6-01", "S6-02", "S6-03", "S6-04", "S6-06", "S6-07"]
    for ev in bal_evs:
        assert ev.payload["stage"] == stage_label_for(ev.payload["stage_id"], ev.payload["attempt"])

    fast_harness = _harness(ship=[clean_draft])
    fast_req = _modeling_req(
        "run-p1-fast-review",
        "proj-p1-stages",
        ont,
        profiles,
        fast_harness,
        policy="fast",
        clusters=clusters,
        fk_turnover_by_table={rel_tid: {"manager_id": 0.4}},
        event_sink=InMemoryRunEventSink(),
        prover=prover,
    )
    fast_res = await model_vault(fast_req)
    assert fast_res.status == "CERTIFIED_FAST"

    review_sink = InMemoryRunEventSink()
    review_res = await run_v8_horizon_review(
        fast_req, fast_res, harness=fast_harness, prover=prover, event_sink=review_sink, checkpoint_store=InMemoryRunCheckpointStore()
    )
    assert review_res.status == "CERTIFIED"
    rev_evs = [e for e in review_sink.events if e.event_type == "STAGE_UPDATE" and "status" in e.payload]
    assert [e.payload["stage_id"] for e in rev_evs] == ["S6-06", "S6-07"]
    for ev in rev_evs:
        assert ev.payload["stage"] == stage_label_for(ev.payload["stage_id"], ev.payload["attempt"])


def test_p1_update_live_run_state_immutability_and_status_preservation(tmp_path: Path) -> None:
    """update_live_run_state keeps seq=0 immutable, preserves active statuses, and no-ops when terminal/missing."""
    store = SqliteRuntimeStore(tmp_path / "opendv_home")
    pid, rid = "proj-p1-live", "run-p1-live-01"

    update_live_run_state(
        store, pid, "run-does-not-exist", phase="gates", attempt=1, budget_turns_used=1, budget_tokens_used=100, last_seq=1
    )
    assert store.list_run_states(pid, "run_state", run_id="run-does-not-exist") == []

    t0_iso = (datetime.now(tz=UTC) - timedelta(seconds=15)).isoformat()
    initial = _run_state(rid, pid)
    seq0_payload = initial.model_dump_json()
    store.upsert_run_state(
        RunStateRecord(project_id=pid, run_id=rid, record_kind="run_state", seq=0, payload_json=seq0_payload, updated_at=t0_iso)
    )

    update_live_run_state(store, pid, rid, phase="survey", attempt=0, budget_turns_used=1, budget_tokens_used=75, last_seq=2)
    rows = store.list_run_states(pid, "run_state", run_id=rid)
    assert [r.seq for r in rows] == [0, 1] and rows[0].updated_at == t0_iso and rows[0].payload_json == seq0_payload
    s1 = load_latest_run_state(store, pid, rid)
    assert (s1.status, s1.phase, s1.budget_turns_used, s1.budget_tokens_used, s1.last_seq) == ("QUEUED", "survey", 1, 75, 2)
    assert s1.elapsed_seconds >= 14

    record_run_state(store, pid, s1.model_copy(update={"status": "RUNNING", "phase": "synthesis", "attempt": 1}))
    update_live_run_state(store, pid, rid, phase="l1_codemods", attempt=1, budget_turns_used=2, budget_tokens_used=220, last_seq=4)
    rows = store.list_run_states(pid, "run_state", run_id=rid)
    assert [r.seq for r in rows] == [0, 1, 2] and rows[0].updated_at == t0_iso
    s2 = load_latest_run_state(store, pid, rid)
    assert s2.status == "RUNNING" and s2.phase == "l1_codemods" and s2.elapsed_seconds >= s1.elapsed_seconds

    record_run_state(store, pid, s2.model_copy(update={"status": "HOLD_REQUESTED"}))
    update_live_run_state(store, pid, rid, phase="v7_critic", attempt=1, budget_turns_used=3, budget_tokens_used=360, last_seq=6)
    rows = store.list_run_states(pid, "run_state", run_id=rid)
    assert [r.seq for r in rows] == [0, 1, 2, 3] and rows[0].updated_at == t0_iso
    s3 = load_latest_run_state(store, pid, rid)
    assert (s3.status, s3.phase, s3.budget_turns_used, s3.budget_tokens_used, s3.last_seq) == (
        "HOLD_REQUESTED", "v7_critic", 3, 360, 6
    )
    assert s3.elapsed_seconds >= s2.elapsed_seconds

    term_statuses: tuple[Literal["HOLD_CHECKPOINTED", "UNCERTIFIED_DRAFT", "COMPLETED", "FAILED"], ...] = (
        "HOLD_CHECKPOINTED", "UNCERTIFIED_DRAFT", "COMPLETED", "FAILED"
    )
    for idx, term_status in enumerate(term_statuses, start=1):
        trid = f"run-term-{idx}"
        record_run_state(store, pid, _run_state(trid, pid, status=term_status, phase="done", attempt=1, turns=2, tokens=200, last_seq=5))
        before = store.list_run_states(pid, "run_state", run_id=trid)
        update_live_run_state(store, pid, trid, phase="certify", attempt=9, budget_turns_used=99, budget_tokens_used=9999, last_seq=99)
        assert store.list_run_states(pid, "run_state", run_id=trid) == before


@pytest.mark.asyncio
async def test_p1_sharded_turn_accounting_includes_retry_turns() -> None:
    """run_ship_vault_synthesis sums out_res.turns_used + failed retries across parallel shards."""
    t_a = TableProfile(table_id="wide_src:tbl_001", table_name="tbl_001", row_count_est=10, columns=[_col("customer_id", is_pk=True)])
    t_b = TableProfile(table_id="wide_src:tbl_002", table_name="tbl_002", row_count_est=10, columns=[_col("order_id", is_pk=True)])
    profile = SourceProfile(source_id="wide_src", schema_fingerprint="fp_shard_retry", table_count=2, tables=[t_a, t_b])
    ontology = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="erp",
        concepts=[
            CanonicalBusinessConcept(concept_uri=f"urn:opendv:erp:{n}", concept_name=n, description=n, key_authority_tier="TIER_2_ENTERPRISE_SOR")
            for n in ("Customer", "Order")
        ],
    )

    def _shard_ir(cid: str, tid: str, col: str, hub_name: str) -> DraftShardIR:
        sb = [DraftSourceBinding(source_id="wide_src", table_id=tid, col_mappings={col: col})]
        return DraftShardIR(
            cluster_id=cid,
            hubs=[
                DraftHubSpec(
                    hub_name=hub_name,
                    key_tier="TIER_2_ENTERPRISE_SOR",
                    business_keys=[BusinessKeyPart(table_id=tid, col_name=col, source_id="wide_src", key_tier="TIER_2_ENTERPRISE_SOR", bkcc_value="ERP")],
                    source_bindings=sb,
                )
            ],
            links=[
                DraftLinkSpec(
                    link_name="lnk_customer_order",
                    link_kind="STANDARD",
                    participants=[
                        LinkParticipantSpec(hub_name="hub_customer", role_name="customer", fk_col_name="hk_customer", source_col_names=["customer_id"]),
                        LinkParticipantSpec(hub_name="hub_order", role_name="order", fk_col_name="hk_order", source_col_names=["order_id"]),
                    ],
                )
            ],
            satellites=[
                DraftSatelliteSpec(
                    sat_name=f"sat_{cid}",
                    sat_kind="STANDARD",
                    parent_name=hub_name,
                    source_bindings=sb,
                    attributes=[DraftField(name=f"attr_{cid}", logical_type="UTF8_STRING", nullable=True, is_pii=False)],
                )
            ],
            column_triage=[ColumnTriageEntry(table_id=tid, col_name=col, disposition="MODELED", target_ref=hub_name)],
        )

    shard_attempts: dict[str, int] = {}

    def _selector(req: object) -> MockTurnScript:
        cid = getattr(req, "cluster_id", None) or "shard_a"
        shard_attempts[cid] = shard_attempts.get(cid, 0) + 1
        if cid == "shard_a":
            if shard_attempts[cid] == 1:
                raise OpenDVError("Transient shard JSON error", error_code=ErrorCode.AGENT_EXECUTION_FAILED, run_id=getattr(req, "run_id", None))
            return MockTurnScript(structured_output=_shard_ir("shard_a", t_a.table_id, "customer_id", "hub_customer"), turns_used=1, input_tokens=150, output_tokens=150)
        return MockTurnScript(structured_output=_shard_ir("shard_b", t_b.table_id, "order_id", "hub_order"), turns_used=2, input_tokens=300, output_tokens=150)

    harness = _harness(selector=_selector)
    draft, _props, turns_used, total_tokens, tok_src = await run_ship_vault_synthesis(
        run_id="run-p1-shard-retry",
        project_id="proj-p1-shard-retry",
        wave_number=1,
        attempt=1,
        ontology=ontology,
        profiles=[profile],
        clusters=[("shard_a", [t_a.table_id]), ("shard_b", [t_b.table_id])],
        budget=HarnessBudget(max_turns=10, max_tokens=100_000, timeout_seconds=120),
        harness=harness,
    )

    assert len(harness.requests) == 3 and shard_attempts == {"shard_a": 2, "shard_b": 1}
    assert turns_used == 4 and total_tokens == 750 and tok_src == "reported"
    shard_a_reqs = [r for r in harness.requests if r.cluster_id == "shard_a"]
    assert "INVALID OUTPUT RETRY:" in shard_a_reqs[1].prompt
    assert {h.hub_name for h in draft.hubs} == {"hub_customer", "hub_order"}


@pytest.mark.asyncio
async def test_p1_on_live_state_midrun_integration_across_attempts_v7_v8(tmp_path: Path) -> None:
    """model_vault fires coarse on_live_state callbacks across attempts, V7, V8, and certify into SQLite."""
    profiles = [profile_source("trap_db", "duckdb", str(PUBLIC_AM / "ds_cegar_12trap.duckdb"))]
    ont = _build_12trap_ontology()
    harness = _harness(
        ship=[
            MockTurnScript(structured_output=_build_12trap_draft(profiles, defective=True), turns_used=1, input_tokens=100, output_tokens=50),
            MockTurnScript(structured_output=_build_12trap_draft(profiles, defective=False), turns_used=1, input_tokens=120, output_tokens=60),
        ],
        sem=[MockTurnScript(structured_output=SemanticCriticVerdict(score=96, findings=[], accepted_waiver_ids=[]), turns_used=1, input_tokens=80, output_tokens=40)],
        hor=[MockTurnScript(structured_output=HorizonCriticVerdict(score=92, classification="REASONABLY_STABLE"), turns_used=1, input_tokens=70, output_tokens=30)],
    )

    store = SqliteRuntimeStore(tmp_path / "opendv_home")
    pid, rid = "proj-p1-live-cegar", "run-p1-live-cegar"
    record_run_state(store, pid, _run_state(rid, pid, status="RUNNING"))

    observed: list[tuple[str, int, int, int, int]] = []

    def _on_live_state(phase: str, attempt: int, turns: int, tokens: int, last_seq: int) -> None:
        observed.append((phase, attempt, turns, tokens, last_seq))
        update_live_run_state(store, pid, rid, phase=phase, attempt=attempt, budget_turns_used=turns, budget_tokens_used=tokens, last_seq=last_seq)

    result = await model_vault(_modeling_req(rid, pid, ont, profiles, harness, event_sink=InMemoryRunEventSink(), on_live_state=_on_live_state))
    assert result.status == "CERTIFIED" and result.attempts_used == 2
    assert [(p, a) for p, a, _, _, _ in observed] == [
        ("survey", 0), ("synthesis", 1), ("l1_codemods", 1), ("gates", 1), ("gates", 1),
        ("synthesis", 2), ("l1_codemods", 2), ("gates", 2), ("v7_critic", 2), ("v7_critic", 2),
        ("v8_horizon", 2), ("certify", 2),
    ]
    for col_idx in (2, 3, 4):
        series = [row[col_idx] for row in observed]
        assert series == sorted(series)
    assert observed[-1][2] == result.turns_used == 4
    assert observed[-1][3] == result.tokens_used == 550
    assert observed[-1][4] > observed[0][4] > 0

    assert [r.seq for r in store.list_run_states(pid, "run_state", run_id=rid)] == [0, 1]
    latest = load_latest_run_state(store, pid, rid)
    assert (latest.phase, latest.attempt, latest.budget_turns_used, latest.budget_tokens_used, latest.last_seq) == (
        "certify", 2, result.turns_used, result.tokens_used, observed[-1][4]
    )


@pytest.mark.parametrize("max_rounds", [0, 1, 2, 4])
@pytest.mark.asyncio
async def test_p3_v7_reservation_across_max_interrupt_rounds(max_rounds: int) -> None:
    """Verify V7 pause slot reservation across max_interrupt_rounds in {0, 1, 2, 4}."""
    prefs = ModelingPreferences(clarify_mode="ask_on_ambiguity", max_interrupt_rounds=max_rounds)
    if max_rounds >= 2:
        assert can_hold_for_origin("synthesis_interrupt", policy="balanced", prefs=prefs, interrupts_mode="auto", synthesis_hold_rounds=max_rounds - 2, total_hold_rounds=max_rounds - 2)
        assert not can_hold_for_origin("synthesis_interrupt", policy="balanced", prefs=prefs, interrupts_mode="auto", synthesis_hold_rounds=max_rounds - 1, total_hold_rounds=max_rounds - 1)
        assert can_hold_for_origin("v7_critic_interrupt", policy="balanced", prefs=prefs, interrupts_mode="auto", synthesis_hold_rounds=max_rounds - 1, total_hold_rounds=max_rounds - 1)

    profiles, ont, clean_draft = _clean_single_table_fixture()
    prover = DuckDbProverAdapter()
    cp_store, sink = InMemoryRunCheckpointStore(), InMemoryRunEventSink()
    counts = {"syn": 0, "v7": 0}

    def _selector(req: object) -> MockTurnScript:
        aid = getattr(req, "agent_id", "")
        if aid == "ship-vault":
            counts["syn"] += 1
            return MockTurnScript(structured_output=clean_draft.model_copy(update={"pending_clarifications": [_make_clarification(f"q-syn-{counts['syn']}")]}))
        if aid == "dv-semantic-critic":
            counts["v7"] += 1
            return MockTurnScript(structured_output=SemanticCriticVerdict(score=96, interrupt_questions=[_make_clarification(f"q-v7-{counts['v7']}", source_agent="ship-vault")]))
        return MockTurnScript(structured_output=HorizonCriticVerdict(score=93, classification="REASONABLY_STABLE"))

    harness = _harness(selector=_selector)
    resume = ModelingResumeInput()
    hold_history: list[tuple[str, list[str]]] = []
    all_advisories: set[str] = set()
    while True:
        res = await model_vault(
            _modeling_req(
                f"run-p3-resv-{max_rounds}", "proj-s3-clean", ont, profiles, harness,
                prefs=prefs, prover=prover, event_sink=sink, checkpoint_store=cp_store, resume=resume,
            )
        )
        all_advisories.update(q.question_id for q in res.advisories)
        if res.status != "HOLD_CHECKPOINTED":
            break
        assert res.checkpoint is not None
        hold_history.append((str(res.checkpoint.resume_payload.get("s605_interrupt_origin", "")), [q.question_id for q in res.pending_questions]))
        resume = ModelingResumeInput(
            checkpoint=res.checkpoint,
            hold_answers=HoldAnswersReq(answers={q.question_id: "opt_keep" for q in res.pending_questions}),
            resumed_draft_ir=res.draft_ir,
        )

    assert res.status == "CERTIFIED"
    if max_rounds == 0:
        assert hold_history == [] and {"q-syn-1", "q-v7-1"}.issubset(all_advisories)
    elif max_rounds == 1:
        assert hold_history == [("synthesis_interrupt", ["q-syn-1"])] and "q-v7-1" in all_advisories
        v7_hold = await model_vault(
            _modeling_req(
                "run-p3-v7-solo-1", "proj-s3-clean", ont, profiles,
                _harness(
                    ship=[clean_draft],
                    sem=[SemanticCriticVerdict(score=95, interrupt_questions=[_make_clarification("q-v7-solo")]), SemanticCriticVerdict(score=95)],
                ),
                prefs=prefs, prover=prover,
            )
        )
        assert v7_hold.status == "HOLD_CHECKPOINTED" and v7_hold.checkpoint is not None
        assert v7_hold.checkpoint.resume_payload.get("s605_interrupt_origin") == "v7_critic_interrupt"
        assert len(v7_hold.pending_questions) == 1
        assert [q.source_agent for q in v7_hold.pending_questions if isinstance(q, ClarificationQuestion)] == ["dv-semantic-critic"]
    else:
        expected_syn = [("synthesis_interrupt", [f"q-syn-{i}"]) for i in range(1, max_rounds)]
        assert hold_history == [*expected_syn, ("v7_critic_interrupt", ["q-v7-1"])]
        assert f"q-syn-{max_rounds}" in all_advisories
        assert any(ev.event_type == "STAGE_UPDATE" and ev.payload.get("item_kind") == "advisory" for ev in sink.events)


@pytest.mark.parametrize(
    ("mode", "policy", "clarify_mode", "interrupts_mode", "reversibility", "expected_status"),
    [
        ("fast_auto", "fast", "auto", "auto", "HIGH_LOCK_IN", "CERTIFIED_FAST"),
        ("symbolic_only", "symbolic_only", "ask_on_ambiguity", "auto", "HIGH_LOCK_IN", "CERTIFIED"),
        ("advisory_only", "balanced", "ask_on_ambiguity", "advisory_only", "HIGH_LOCK_IN", "CERTIFIED"),
        ("reversible", "balanced", "ask_on_ambiguity", "auto", "REVERSIBLE", "CERTIFIED"),
    ],
)
@pytest.mark.asyncio
async def test_p3_non_blocking_downgrades_advisories_and_progress_frames(
    mode: str,
    policy: CegarPolicy,
    clarify_mode: Literal["auto", "ask_on_ambiguity"],
    interrupts_mode: Literal["auto", "advisory_only"],
    reversibility: Literal["HIGH_LOCK_IN", "REVERSIBLE"],
    expected_status: str,
) -> None:
    """fast/auto, symbolic_only, --no-interrupts, and REVERSIBLE downgrade to advisories without pausing."""
    profiles, ont, clean_draft = _clean_single_table_fixture()
    sink = InMemoryRunEventSink()
    syn_q = _make_clarification(f"q-adv-syn-{mode}", reversibility=reversibility, title="Clarify alice@example.com <MASKED_PII>")
    v7_q = _make_clarification(f"q-adv-v7-{mode}", reversibility=reversibility, source_agent="dv-semantic-critic")
    res = await model_vault(
        _modeling_req(
            f"run-p3-adv-{mode}", "proj-s3-clean", ont, profiles,
            _harness(
                ship=[clean_draft.model_copy(update={"pending_clarifications": [syn_q]})],
                sem=[SemanticCriticVerdict(score=95, interrupt_questions=[v7_q])],
            ),
            policy=policy,
            prefs=ModelingPreferences(clarify_mode=clarify_mode),
            interrupts_mode=interrupts_mode,
            event_sink=sink,
        )
    )
    assert res.status == expected_status
    assert not any(ev.event_type == "HOLD_CHECKPOINTED" for ev in sink.events)
    adv_ids = {q.question_id for q in res.advisories}
    assert f"q-adv-syn-{mode}" in adv_ids
    if policy == "balanced":
        assert f"q-adv-v7-{mode}" in adv_ids
    adv_obj = next(q for q in res.advisories if q.question_id == f"q-adv-syn-{mode}")
    assert "alice@example.com" not in adv_obj.title and "<MASKED_PII>" not in adv_obj.title
    assert [ev for ev in sink.events if ev.event_type == "STAGE_UPDATE" and ev.payload.get("item_kind") == "advisory"]


@pytest.mark.asyncio
async def test_p3_v7_checkpoint_ordering_legacy_s605_and_s602_reentry(tmp_path: Path) -> None:
    """Verify V7 AttemptSnapshot+preview saved before HOLD_CHECKPOINTED, legacy s605_hold_rounds, and S6-02 re-entry."""
    legacy_state = load_s605_hold_state({"s605_hold_rounds": 1}, HoldAnswersReq(answers={"q-legacy": "opt_keep"}), ())
    assert (legacy_state.synthesis_hold_rounds, legacy_state.total_hold_rounds) == (1, 1)
    assert legacy_state.extra["s605_synthesis_hold_rounds"] == 1 and legacy_state.extra["s605_total_hold_rounds"] == 1

    profiles, ont, clean_draft = _clean_single_table_fixture()
    store = SqliteRuntimeStore(tmp_path / "opendv_home")
    pid, rid = "proj-s3-v7-order", "run-p3-v7-order"
    sink, cp_store = ServiceRunEventSink(store, pid), ServiceRunCheckpointStore(store, pid)
    record_run_state(store, pid, _run_state(rid, pid, status="RUNNING", phase="synthesis", attempt=1))

    preview_events: list[tuple[int, int | None]] = []

    def _on_preview(rec: DraftPreviewRecord) -> None:
        store.upsert_draft_preview(pid, rec.run_id, rec.model_dump_json(), updated_at=rec.updated_at)
        preview_events.append((rec.attempt, rec.v7_score))

    v7_q = _make_clarification("q-v7-order", source_agent="dv-semantic-critic")
    harness = _harness(
        ship=[clean_draft, clean_draft],
        sem=[
            SemanticCriticVerdict(score=96, findings=["Confirm BK policy"], interrupt_questions=[v7_q]),
            SemanticCriticVerdict(score=96, findings=["Resolved"], interrupt_questions=[v7_q]),
        ],
        hor=[HorizonCriticVerdict(score=93, classification="REASONABLY_STABLE")],
    )
    req_kwargs: dict[str, Any] = dict(
        prefs=ModelingPreferences(clarify_mode="ask_on_ambiguity"),
        event_sink=sink,
        checkpoint_store=cp_store,
        on_draft_preview=_on_preview,
    )
    hold_res = await model_vault(_modeling_req(rid, pid, ont, profiles, harness, **req_kwargs))
    assert hold_res.status == "HOLD_CHECKPOINTED" and hold_res.checkpoint is not None
    assert hold_res.checkpoint.phase == "S6-05"
    assert hold_res.checkpoint.resume_payload.get("s605_interrupt_origin") == "v7_critic_interrupt"

    events_before = store.tail_run_events(pid, rid, since_seq=0).events
    seq_snap = next(e.seq for e in events_before if e.event_type == "ATTEMPT_SNAPSHOT")
    seq_req = next(e.seq for e in events_before if e.event_type == "HOLD_REQUESTED")
    seq_ckpt = next(e.seq for e in events_before if e.event_type == "HOLD_CHECKPOINTED")
    assert seq_snap < seq_req < seq_ckpt and any(v7 == 96 for _, v7 in preview_events)
    saved_preview = store.get_draft_preview(pid, rid)
    assert saved_preview is not None and DraftPreviewRecord.model_validate_json(saved_preview).v7_score == 96

    resumed = await model_vault(
        _modeling_req(
            rid, pid, ont, profiles, harness,
            resume=ModelingResumeInput(
                checkpoint=hold_res.checkpoint,
                hold_answers=HoldAnswersReq(answers={"q-v7-order": "opt_keep"}),
                resumed_draft_ir=hold_res.draft_ir,
            ),
            **req_kwargs,
        )
    )
    assert resumed.status == "CERTIFIED"
    post_events = store.tail_run_events(pid, rid, since_seq=seq_ckpt).events
    assert any(e.event_type == "STAGE_UPDATE" and e.payload.get("stage_id") == "S6-02" for e in post_events)
    ship_reqs = [r for r in harness.requests if r.agent_id == "ship-vault"]
    assert len(ship_reqs) == 2
    resume_prompt = extract_prompt_json(ship_reqs[1].prompt)
    assert resume_prompt["hold_answers"] == {"q-v7-order": "opt_keep"} and resume_prompt["resolved_dedup_keys"]


@pytest.mark.asyncio
async def test_p3_prompt_hold_resolution_rule_and_decision_overflow_cap() -> None:
    """Verify hold_resolution_rule, newest-first 1500-tok decision cap, shard filtering, and overflow warning."""
    profiles, ont, clean_draft = _clean_single_table_fixture()
    tid = profiles[0].tables[0].table_id

    def _dec(
        idx: int,
        *,
        status: Literal["ACTIVE", "REVOKED", "SUPERSEDED"] = "ACTIVE",
        entities: list[str] | None = None,
        direction: str = "Use natural key policy across waves.",
    ) -> ProjectModelingDecision:
        ts = f"2026-01-{idx + 1:02d}T00:00:00Z"
        return ProjectModelingDecision(
            decision_id=f"dec-{idx:04d}",
            status=status,
            origin="manual_steward",
            risk_category="business_key",
            dedup_key=f"business_key:hub_account:rule_{idx:04d}",
            title=f"Decision {idx:04d}",
            custom_direction=direction,
            rationale="Audited architecture constraint for deterministic joins.",
            scope_entities=entities if entities is not None else ["hub_account"],
            created_at=ts,
            updated_at=ts,
        )

    prompt_json = extract_prompt_json(
        build_ship_vault_prompt(
            project_id="proj-s3-clean",
            wave_number=1,
            ontology=ont,
            profiles=profiles,
            locks=None,
            prior_report=None,
            hints=[],
            hold_answers=HoldAnswersReq(answers={"q-1": "opt_keep"}),
            active_modeling_decisions=[_dec(1)],
            answered_dedup_keys=["business_key:hub_account:old_rule"],
        )
    )
    assert "still report newly discovered HIGH_LOCK_IN ambiguities" in prompt_json["hold_resolution_rule"]
    assert prompt_json["resolved_dedup_keys"] == ["business_key:hub_account:old_rule"]
    assert "[dec-0001]" in prompt_json["active_modeling_decisions"][0]
    assert count_tokens("\n".join(prompt_json["active_modeling_decisions"])) <= MAX_PROJECT_DECISIONS_TOKENS

    long_dir = "Preserve deterministic natural key hash ordering and composite lineage " * 8
    decisions = [
        *[_dec(i, direction=long_dir) for i in range(1, 22)],
        _dec(22, status="REVOKED", direction="Must never be selected"),
        _dec(23, status="SUPERSEDED", direction="Must never be selected"),
        _dec(24, entities=["hub_unrelated_other"], direction="Excluded by shard filter"),
    ]
    sel_global, used_tok, dropped_global = select_decisions_for_prompt(decisions)
    assert used_tok <= MAX_PROJECT_DECISIONS_TOKENS and dropped_global > 0
    assert all(d.status == "ACTIVE" for d in sel_global) and sel_global[0].decision_id == "dec-0024"
    assert [d.decision_id for d in sel_global] == sorted([d.decision_id for d in sel_global], reverse=True)

    sel_shard, shard_tok, dropped_shard = select_decisions_for_shard(
        decisions, profiles=profiles, ontology=ont, preallocated_hubs=["hub_account"], cluster_tables=profiles[0].tables
    )
    assert shard_tok <= MAX_PROJECT_DECISIONS_TOKENS and dropped_shard > 0
    assert all(d.decision_id != "dec-0024" for d in sel_shard) and sel_shard[0].decision_id == "dec-0021"

    sink = InMemoryRunEventSink()
    overflow_res = await model_vault(
        _modeling_req(
            "run-p3-overflow", "proj-s3-clean", ont, profiles, _harness(ship=[clean_draft]),
            clusters=[("cluster_accounts", [tid])], active_modeling_decisions=decisions, event_sink=sink,
        )
    )
    assert overflow_res.status == "CERTIFIED"
    assert overflow_res.telemetry.get("decision_overflow_dropped", 0) == dropped_shard
    progress_dropped = [
        ev.payload["decision_overflow_dropped"]
        for ev in sink.events
        if ev.event_type == "STAGE_UPDATE" and "decision_overflow_dropped" in ev.payload
    ]
    assert progress_dropped and max(progress_dropped) == dropped_shard

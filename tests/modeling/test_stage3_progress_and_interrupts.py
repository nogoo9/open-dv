"""Phase 1 Stage 3 tests for Step 6 stage labels, live state persistence, sharded turns, and on_live_state."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

import pytest

from opendv.modeling import (
    DVModelingRequest,
    ModelingPreferences,
    model_vault,
    run_v8_horizon_review,
)
from opendv.modeling._modeling_progress import phase_for_stage, stage_label_for, stage_payload
from opendv.modeling._sharding import run_ship_vault_synthesis
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.ontology import CanonicalBusinessConcept, GraphAOntology
from opendv.models.policy import HarnessBudget
from opendv.models.project_spi import RunStateRecord
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import (
    BusinessKeyPart,
    ColumnTriageEntry,
    DraftField,
    DraftHubSpec,
    DraftLinkSpec,
    DraftSatelliteSpec,
    DraftShardIR,
    DraftSourceBinding,
    LinkParticipantSpec,
)
from opendv.models.wire_dtos_discovery import RunStateResp
from opendv.models.wire_dtos_vault import HorizonCriticVerdict, SemanticCriticVerdict
from opendv.project.stores.runtime_sqlite import SqliteRuntimeStore
from opendv.service.workflows._run_telemetry import (
    load_latest_run_state,
    record_run_state,
    update_live_run_state,
)
from opendv.sources.profiler import profile_source
from opendv.storage import DuckDbProverAdapter
from tests.agents.test_cegar_v7_v8_horizon import (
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


@pytest.mark.asyncio
async def test_p1_stage_labels_across_s6_01_to_07_and_review() -> None:
    """S6-01..S6-07 labels and STAGE_UPDATE payloads are plain-English across engine, horizon, and review."""
    expected_unscoped = {
        "S6-01": "Running modeling survey & ambiguity check",
        "S6-05": "Awaiting Steward clarification",
        "S6-06": "Running V8 Horizon resilience review",
        "S6-07": "Certifying and sealing Data Vault wave",
    }
    expected_attempt_scoped = {
        "S6-02": "Synthesizing Data Vault candidate",
        "S6-03": "Applying L1 deterministic lowering & codemods",
        "S6-04": "Running V1-V6 correctness checks",
    }
    for sid, label in expected_unscoped.items():
        assert stage_label_for(sid) == label
        assert stage_label_for(sid, attempt=2) == label
        payload = stage_payload(sid, 2, energy_e=1, status="RUNNING")
        assert payload["stage_id"] == sid
        assert payload["stage"] == label
    for sid, base in expected_attempt_scoped.items():
        assert stage_label_for(sid) == base
        assert stage_label_for(sid, attempt=2) == f"{base} (Attempt 2)"
        payload = stage_payload(sid, 2)
        assert payload["stage"] == f"{base} (Attempt 2)"

    assert phase_for_stage("S6-01") == "survey"
    assert phase_for_stage("S6-02") == "synthesis"
    assert phase_for_stage("S6-03") == "l1_codemods"
    assert phase_for_stage("S6-04") == "gates"
    assert phase_for_stage("S6-05") == "synthesis"
    assert phase_for_stage("S6-06") == "v8_horizon"
    assert phase_for_stage("S6-07") == "certify"

    profiles, ont, clean_draft, rel_tid = _build_ambiguous_fixture()
    clusters = [("cluster_all", [t.table_id for p in profiles for t in p.tables])]
    prover = DuckDbProverAdapter()

    # Balanced run exercises engine.py (S6-01..S6-04), horizon.py (S6-06), and _engine_helpers.py seal_result (S6-07)
    bal_sink = InMemoryRunEventSink()
    bal_harness = _ModelingMockHarness(
        DeterministicMockHarness(
            scripts_by_agent={
                "ship-vault": [clean_draft],
                "dv-semantic-critic": [
                    SemanticCriticVerdict(score=96, findings=[], accepted_waiver_ids=[])
                ],
                "dv-horizon-critic": [
                    HorizonCriticVerdict(score=92, classification="REASONABLY_STABLE")
                ],
            }
        )
    )
    bal_res = await model_vault(
        DVModelingRequest(
            run_id="run-p1-bal-stages",
            project_id="proj-p1-stages",
            ontology=ont,
            profiles=profiles,
            clusters=clusters,
            policy="balanced",
            modeling_preferences=ModelingPreferences(clarify_mode="auto"),
            fk_turnover_by_table={rel_tid: {"manager_id": 0.4}},
            prover=prover,
            harness=bal_harness,
            event_sink=bal_sink,
            checkpoint_store=InMemoryRunCheckpointStore(),
        )
    )
    assert bal_res.status == "CERTIFIED"
    bal_stage_events = [
        e for e in bal_sink.events if e.event_type == "STAGE_UPDATE" and "status" in e.payload
    ]
    bal_ids = [e.payload["stage_id"] for e in bal_stage_events]
    assert bal_ids == ["S6-01", "S6-02", "S6-03", "S6-04", "S6-06", "S6-07"]
    for ev in bal_stage_events:
        assert ev.payload["stage"] == stage_label_for(
            ev.payload["stage_id"], ev.payload["attempt"]
        )

    # Fast run -> run_v8_horizon_review exercises review.py (S6-07) and horizon.py (S6-06)
    fast_sink = InMemoryRunEventSink()
    fast_harness = _ModelingMockHarness(
        DeterministicMockHarness(
            scripts_by_agent={
                "ship-vault": [clean_draft],
                "dv-semantic-critic": [
                    SemanticCriticVerdict(score=95, findings=[], accepted_waiver_ids=[])
                ],
                "dv-horizon-critic": [
                    HorizonCriticVerdict(score=91, classification="REASONABLY_STABLE")
                ],
            }
        )
    )
    fast_req = DVModelingRequest(
        run_id="run-p1-fast-review",
        project_id="proj-p1-stages",
        ontology=ont,
        profiles=profiles,
        clusters=clusters,
        policy="fast",
        modeling_preferences=ModelingPreferences(clarify_mode="auto"),
        fk_turnover_by_table={rel_tid: {"manager_id": 0.4}},
        prover=prover,
        harness=fast_harness,
        event_sink=fast_sink,
        checkpoint_store=InMemoryRunCheckpointStore(),
    )
    fast_res = await model_vault(fast_req)
    assert fast_res.status == "CERTIFIED_FAST"

    review_sink = InMemoryRunEventSink()
    review_res = await run_v8_horizon_review(
        fast_req,
        fast_res,
        harness=fast_harness,
        prover=prover,
        event_sink=review_sink,
        checkpoint_store=InMemoryRunCheckpointStore(),
    )
    assert review_res.status == "CERTIFIED"
    rev_stage_events = [
        e for e in review_sink.events if e.event_type == "STAGE_UPDATE" and "status" in e.payload
    ]
    assert [e.payload["stage_id"] for e in rev_stage_events] == ["S6-06", "S6-07"]
    for ev in rev_stage_events:
        assert ev.payload["stage"] == stage_label_for(
            ev.payload["stage_id"], ev.payload["attempt"]
        )


def test_p1_update_live_run_state_immutability_and_status_preservation(tmp_path: Path) -> None:
    """update_live_run_state keeps seq=0 immutable, preserves active statuses, and no-ops when terminal/missing."""
    store = SqliteRuntimeStore(tmp_path / "opendv_home")
    project_id = "proj-p1-live"
    run_id = "run-p1-live-01"

    # Missing run_id -> clean no-op
    update_live_run_state(
        store,
        project_id,
        "run-does-not-exist",
        phase="gates",
        attempt=1,
        budget_turns_used=1,
        budget_tokens_used=100,
        last_seq=1,
    )
    assert store.list_run_states(project_id, "run_state", run_id="run-does-not-exist") == []

    # Seed seq=0 with an explicit earlier timestamp to verify monotonic elapsed_seconds
    t0_iso = (datetime.now(tz=UTC) - timedelta(seconds=15)).isoformat()
    initial = RunStateResp(
        run_id=run_id,
        project_id=project_id,
        step="step6",
        status="QUEUED",
        policy="balanced",
        phase="queued",
        attempt=0,
        budget_turns_used=0,
        budget_tokens_used=0,
        last_seq=0,
    )
    store.upsert_run_state(
        RunStateRecord(
            project_id=project_id,
            run_id=run_id,
            record_kind="run_state",
            seq=0,
            payload_json=initial.model_dump_json(),
            updated_at=t0_iso,
        )
    )
    seq0_payload = initial.model_dump_json()

    # 1) QUEUED state updated via seq=1 while seq=0 remains untouched
    update_live_run_state(
        store,
        project_id,
        run_id,
        phase="survey",
        attempt=0,
        budget_turns_used=1,
        budget_tokens_used=75,
        last_seq=2,
    )
    rows = store.list_run_states(project_id, "run_state", run_id=run_id)
    assert [r.seq for r in rows] == [0, 1]
    assert rows[0].updated_at == t0_iso
    assert rows[0].payload_json == seq0_payload
    s1 = load_latest_run_state(store, project_id, run_id)
    assert s1.status == "QUEUED"
    assert s1.phase == "survey"
    assert s1.budget_turns_used == 1
    assert s1.budget_tokens_used == 75
    assert s1.last_seq == 2
    assert s1.elapsed_seconds >= 14

    # 2) RUNNING state recorded at seq=2, then updated in place at seq=2
    record_run_state(
        store,
        project_id,
        s1.model_copy(update={"status": "RUNNING", "phase": "synthesis", "attempt": 1}),
    )
    update_live_run_state(
        store,
        project_id,
        run_id,
        phase="l1_codemods",
        attempt=1,
        budget_turns_used=2,
        budget_tokens_used=220,
        last_seq=4,
    )
    rows = store.list_run_states(project_id, "run_state", run_id=run_id)
    assert [r.seq for r in rows] == [0, 1, 2]
    assert rows[0].updated_at == t0_iso
    s2 = load_latest_run_state(store, project_id, run_id)
    assert s2.status == "RUNNING"
    assert s2.phase == "l1_codemods"
    assert s2.elapsed_seconds >= s1.elapsed_seconds

    # 3) Concurrent HOLD_REQUESTED at seq=3 is preserved (not overwritten back to RUNNING)
    record_run_state(
        store,
        project_id,
        s2.model_copy(update={"status": "HOLD_REQUESTED"}),
    )
    update_live_run_state(
        store,
        project_id,
        run_id,
        phase="v7_critic",
        attempt=1,
        budget_turns_used=3,
        budget_tokens_used=360,
        last_seq=6,
    )
    rows = store.list_run_states(project_id, "run_state", run_id=run_id)
    assert [r.seq for r in rows] == [0, 1, 2, 3]
    assert rows[0].updated_at == t0_iso
    s3 = load_latest_run_state(store, project_id, run_id)
    assert s3.status == "HOLD_REQUESTED"
    assert s3.phase == "v7_critic"
    assert s3.budget_turns_used == 3
    assert s3.budget_tokens_used == 360
    assert s3.last_seq == 6
    assert s3.elapsed_seconds >= s2.elapsed_seconds

    # 4) Terminal/paused states no-op cleanly
    term_statuses: tuple[
        Literal["HOLD_CHECKPOINTED", "UNCERTIFIED_DRAFT", "COMPLETED", "FAILED"], ...
    ] = (
        "HOLD_CHECKPOINTED",
        "UNCERTIFIED_DRAFT",
        "COMPLETED",
        "FAILED",
    )
    for idx, term_status in enumerate(term_statuses, start=1):
        term_run_id = f"run-term-{idx}"
        record_run_state(
            store,
            project_id,
            RunStateResp(
                run_id=term_run_id,
                project_id=project_id,
                step="step6",
                status=term_status,
                policy="balanced",
                phase="done",
                attempt=1,
                budget_turns_used=2,
                budget_tokens_used=200,
                last_seq=5,
            ),
        )
        before = store.list_run_states(project_id, "run_state", run_id=term_run_id)
        update_live_run_state(
            store,
            project_id,
            term_run_id,
            phase="certify",
            attempt=9,
            budget_turns_used=99,
            budget_tokens_used=9999,
            last_seq=99,
        )
        after = store.list_run_states(project_id, "run_state", run_id=term_run_id)
        assert after == before


@pytest.mark.asyncio
async def test_p1_sharded_turn_accounting_includes_retry_turns() -> None:
    """run_ship_vault_synthesis sums out_res.turns_used + failed retries across parallel shards."""
    t_a = TableProfile(
        table_id="wide_src:tbl_001",
        table_name="tbl_001",
        row_count_est=10,
        columns=[
            ColumnProfile(
                col_name="customer_id",
                sql_type="VARCHAR",
                nullable=False,
                is_pk=True,
                pk_ord=1,
                null_ratio=0.0,
                distinct_count_est=10,
            )
        ],
    )
    t_b = TableProfile(
        table_id="wide_src:tbl_002",
        table_name="tbl_002",
        row_count_est=10,
        columns=[
            ColumnProfile(
                col_name="order_id",
                sql_type="VARCHAR",
                nullable=False,
                is_pk=True,
                pk_ord=1,
                null_ratio=0.0,
                distinct_count_est=10,
            )
        ],
    )
    profile = SourceProfile(
        source_id="wide_src",
        schema_fingerprint="fp_shard_retry",
        table_count=2,
        tables=[t_a, t_b],
    )
    ontology = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="erp",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:erp:Customer",
                concept_name="Customer",
                description="Customer",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:erp:Order",
                concept_name="Order",
                description="Order",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
            ),
        ],
    )

    def _shard_ir(cluster_id: str, tbl_id: str, col_name: str, hub_name: str) -> DraftShardIR:
        return DraftShardIR(
            cluster_id=cluster_id,
            hubs=[
                DraftHubSpec(
                    hub_name=hub_name,
                    key_tier="TIER_2_ENTERPRISE_SOR",
                    business_keys=[
                        BusinessKeyPart(
                            table_id=tbl_id,
                            col_name=col_name,
                            source_id="wide_src",
                            key_tier="TIER_2_ENTERPRISE_SOR",
                            bkcc_value="ERP",
                        )
                    ],
                    source_bindings=[
                        DraftSourceBinding(
                            source_id="wide_src",
                            table_id=tbl_id,
                            col_mappings={col_name: col_name},
                        )
                    ],
                )
            ],
            links=[
                DraftLinkSpec(
                    link_name="lnk_customer_order",
                    link_kind="STANDARD",
                    participants=[
                        LinkParticipantSpec(
                            hub_name="hub_customer",
                            role_name="customer",
                            fk_col_name="hk_customer",
                            source_col_names=["customer_id"],
                        ),
                        LinkParticipantSpec(
                            hub_name="hub_order",
                            role_name="order",
                            fk_col_name="hk_order",
                            source_col_names=["order_id"],
                        ),
                    ],
                )
            ],
            satellites=[
                DraftSatelliteSpec(
                    sat_name=f"sat_{cluster_id}",
                    sat_kind="STANDARD",
                    parent_name=hub_name,
                    source_bindings=[
                        DraftSourceBinding(
                            source_id="wide_src",
                            table_id=tbl_id,
                            col_mappings={col_name: col_name},
                        )
                    ],
                    attributes=[
                        DraftField(
                            name=f"attr_{cluster_id}",
                            logical_type="UTF8_STRING",
                            nullable=True,
                            is_pii=False,
                        )
                    ],
                )
            ],
            column_triage=[
                ColumnTriageEntry(
                    table_id=tbl_id,
                    col_name=col_name,
                    disposition="MODELED",
                    target_ref=hub_name,
                )
            ],
        )

    shard_attempts: dict[str, int] = {}

    def _selector(req: object) -> MockTurnScript:
        cid = getattr(req, "cluster_id", None) or "shard_a"
        shard_attempts[cid] = shard_attempts.get(cid, 0) + 1
        if cid == "shard_a":
            if shard_attempts[cid] == 1:
                raise OpenDVError(
                    "Transient shard JSON error",
                    error_code=ErrorCode.AGENT_EXECUTION_FAILED,
                    run_id=getattr(req, "run_id", None),
                )
            return MockTurnScript(
                structured_output=_shard_ir("shard_a", t_a.table_id, "customer_id", "hub_customer"),
                turns_used=1,
                input_tokens=150,
                output_tokens=150,
            )
        return MockTurnScript(
            structured_output=_shard_ir("shard_b", t_b.table_id, "order_id", "hub_order"),
            turns_used=2,
            input_tokens=300,
            output_tokens=150,
        )

    harness = _ModelingMockHarness(DeterministicMockHarness(selector=_selector))
    draft, _props, turns_used, total_tokens, tok_src = await run_ship_vault_synthesis(
        run_id="run-p1-shard-retry",
        project_id="proj-p1-shard-retry",
        wave_number=1,
        attempt=1,
        ontology=ontology,
        profiles=[profile],
        clusters=[
            ("shard_a", [t_a.table_id]),
            ("shard_b", [t_b.table_id]),
        ],
        budget=HarnessBudget(max_turns=10, max_tokens=100_000, timeout_seconds=120),
        harness=harness,
    )

    assert len(harness.requests) == 3
    assert shard_attempts == {"shard_a": 2, "shard_b": 1}
    # shard_a: out_res.turns_used (1) + failed (1) = 2; shard_b: out_res.turns_used (2) + failed (0) = 2
    assert turns_used == 4
    assert total_tokens == 750
    assert tok_src == "reported"
    shard_a_reqs = [r for r in harness.requests if r.cluster_id == "shard_a"]
    assert "INVALID OUTPUT RETRY:" in shard_a_reqs[1].prompt
    assert {h.hub_name for h in draft.hubs} == {"hub_customer", "hub_order"}


@pytest.mark.asyncio
async def test_p1_on_live_state_midrun_integration_across_attempts_v7_v8(tmp_path: Path) -> None:
    """model_vault fires coarse on_live_state callbacks across attempts, V7, V8, and certify into SQLite."""
    prof = profile_source("trap_db", "duckdb", str(PUBLIC_AM / "ds_cegar_12trap.duckdb"))
    profiles = [prof]
    ont = _build_12trap_ontology()
    prover = DuckDbProverAdapter()
    att1_draft = _build_12trap_draft(profiles, defective=True)
    att2_draft = _build_12trap_draft(profiles, defective=False)

    harness = _ModelingMockHarness(
        DeterministicMockHarness(
            scripts_by_agent={
                "ship-vault": [
                    MockTurnScript(
                        structured_output=att1_draft,
                        turns_used=1,
                        input_tokens=100,
                        output_tokens=50,
                    ),
                    MockTurnScript(
                        structured_output=att2_draft,
                        turns_used=1,
                        input_tokens=120,
                        output_tokens=60,
                    ),
                ],
                "dv-semantic-critic": [
                    MockTurnScript(
                        structured_output=SemanticCriticVerdict(
                            score=96, findings=[], accepted_waiver_ids=[]
                        ),
                        turns_used=1,
                        input_tokens=80,
                        output_tokens=40,
                    )
                ],
                "dv-horizon-critic": [
                    MockTurnScript(
                        structured_output=HorizonCriticVerdict(
                            score=92, classification="REASONABLY_STABLE"
                        ),
                        turns_used=1,
                        input_tokens=70,
                        output_tokens=30,
                    )
                ],
            }
        )
    )

    store = SqliteRuntimeStore(tmp_path / "opendv_home")
    project_id = "proj-p1-live-cegar"
    run_id = "run-p1-live-cegar"
    record_run_state(
        store,
        project_id,
        RunStateResp(
            run_id=run_id,
            project_id=project_id,
            step="step6",
            status="RUNNING",
            policy="balanced",
            phase="queued",
            attempt=0,
            budget_turns_used=0,
            budget_tokens_used=0,
            last_seq=0,
        ),
    )

    observed: list[tuple[str, int, int, int, int]] = []

    def _on_live_state(
        phase: str,
        attempt: int,
        budget_turns_used: int,
        budget_tokens_used: int,
        last_seq: int,
    ) -> None:
        observed.append((phase, attempt, budget_turns_used, budget_tokens_used, last_seq))
        update_live_run_state(
            store,
            project_id,
            run_id,
            phase=phase,
            attempt=attempt,
            budget_turns_used=budget_turns_used,
            budget_tokens_used=budget_tokens_used,
            last_seq=last_seq,
        )

    sink = InMemoryRunEventSink()
    result = await model_vault(
        DVModelingRequest(
            run_id=run_id,
            project_id=project_id,
            ontology=ont,
            profiles=profiles,
            policy="balanced",
            modeling_preferences=ModelingPreferences(clarify_mode="auto"),
            prover=prover,
            harness=harness,
            event_sink=sink,
            checkpoint_store=InMemoryRunCheckpointStore(),
            on_live_state=_on_live_state,
        )
    )
    assert result.status == "CERTIFIED"
    assert result.attempts_used == 2

    phases_and_attempts = [(p, a) for p, a, _, _, _ in observed]
    assert phases_and_attempts == [
        ("survey", 0),
        ("synthesis", 1),
        ("l1_codemods", 1),
        ("gates", 1),
        ("gates", 1),
        ("synthesis", 2),
        ("l1_codemods", 2),
        ("gates", 2),
        ("v7_critic", 2),
        ("v7_critic", 2),
        ("v8_horizon", 2),
        ("certify", 2),
    ]

    # Counters advance monotonically across attempts, V7, V8, and certification
    turns_series = [t for _, _, t, _, _ in observed]
    tokens_series = [tok for _, _, _, tok, _ in observed]
    seq_series = [s for _, _, _, _, s in observed]
    assert turns_series == sorted(turns_series)
    assert tokens_series == sorted(tokens_series)
    assert seq_series == sorted(seq_series)
    assert observed[-1][2] == result.turns_used == 4
    assert observed[-1][3] == result.tokens_used == 550
    assert observed[-1][4] > observed[0][4] > 0

    rows = store.list_run_states(project_id, "run_state", run_id=run_id)
    assert [r.seq for r in rows] == [0, 1]
    latest = load_latest_run_state(store, project_id, run_id)
    assert latest.phase == "certify"
    assert latest.attempt == 2
    assert latest.budget_turns_used == result.turns_used
    assert latest.budget_tokens_used == result.tokens_used
    assert latest.last_seq == observed[-1][4]

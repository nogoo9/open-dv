"""Regression tests for Step-6 S6-05 hold answer accumulation and hold-round cap."""

from __future__ import annotations

import json

import pytest

from opendv.modeling import (
    DVModelingRequest,
    ModelingPreferences,
    ModelingResumeInput,
    model_vault,
)
from opendv.models.diagnostics import ClarificationQuestion
from opendv.models.wire_dtos_discovery import HoldAnswersReq
from opendv.storage import DuckDbProverAdapter
from tests.helpers import (
    DeterministicMockHarness,
    InMemoryRunCheckpointStore,
    MockTurnScript,
    extract_prompt_json,
)
from tests.modeling.test_engine_steer import _ModelingMockHarness, _build_ambiguous_fixture


@pytest.mark.asyncio
async def test_s605_accumulates_hold_answers_and_caps_infinite_clarifications() -> None:
    """Rotating question IDs cannot trap S6-05 in an endless HOLD_CHECKPOINTED loop."""
    profiles, ont, clean_draft, rel_tid = _build_ambiguous_fixture()
    clusters = [("cluster_all", [t.table_id for p in profiles for t in p.tables])]
    prover = DuckDbProverAdapter()
    cp_store = InMemoryRunCheckpointStore()

    def _draft_with_q(qid: str) -> object:
        return clean_draft.model_copy(
            update={
                "pending_clarifications": [
                    ClarificationQuestion(
                        question_id=qid,
                        concept_name="Account",
                        title=f"Clarify {qid}",
                        prompt=f"Resolve question {qid}",
                        sample_rows=[],
                        impact_if_locked="Model structure depends on steward choice.",
                    )
                ]
            }
        )

    mock = _ModelingMockHarness(
        DeterministicMockHarness(
            scripts_by_agent={
                "ship-vault": [
                    MockTurnScript(structured_output=_draft_with_q("Q001")),
                    MockTurnScript(structured_output=_draft_with_q("Q002")),
                    MockTurnScript(structured_output=_draft_with_q("Q003")),
                ]
            }
        )
    )

    def _req(resume: ModelingResumeInput | None = None) -> DVModelingRequest:
        return DVModelingRequest(
            run_id="run-s605-cap",
            project_id="proj_ambig",
            ontology=ont,
            profiles=profiles,
            clusters=clusters,
            policy="fast",
            modeling_preferences=ModelingPreferences(
                clarify_mode="ask_on_ambiguity",
                max_interrupt_rounds=3,
            ),
            fk_turnover_by_table={rel_tid: {"manager_id": 0.4}},
            prover=prover,
            harness=mock,
            checkpoint_store=cp_store,
            resume=resume or ModelingResumeInput(),
        )

    # Round 0 -> S6-02 survey hold (ask_on_ambiguity enables blocking interrupts under fast)
    s0 = await model_vault(_req())
    assert s0.status == "HOLD_CHECKPOINTED"
    assert s0.checkpoint is not None
    assert s0.checkpoint.phase == "S6-02"
    s0_answers = {
        q.question_id: (q.recommended_answer or "accept") for q in s0.pending_questions
    }

    # Round 1 -> holds on Q001 (S6-05 synthesis round 1 of 2 allowed under max_interrupt_rounds=3)
    r1 = await model_vault(
        _req(
            ModelingResumeInput(
                checkpoint=s0.checkpoint,
                hold_answers=HoldAnswersReq(answers=s0_answers),
            )
        )
    )
    assert r1.status == "HOLD_CHECKPOINTED"
    assert r1.checkpoint is not None
    assert r1.checkpoint.phase == "S6-05"
    assert [q.question_id for q in r1.pending_questions] == ["Q001"]

    # Round 2 -> resume with A1, model re-asks under Q002 -> holds on Q002 (synthesis round 2)
    r2 = await model_vault(
        _req(
            ModelingResumeInput(
                checkpoint=r1.checkpoint,
                hold_answers=HoldAnswersReq(answers={"Q001": "Answer 1"}),
                resumed_draft_ir=r1.draft_ir,
            )
        )
    )
    assert r2.status == "HOLD_CHECKPOINTED"
    assert r2.checkpoint is not None
    assert r2.checkpoint.phase == "S6-05"
    assert [q.question_id for q in r2.pending_questions] == ["Q002"]
    assert extract_prompt_json(mock.requests[1].prompt)["hold_answers"] == {
        **s0_answers,
        "Q001": "Answer 1",
    }

    # Round 3 -> resume with A2; prompt sees S6-02 + Q001 + Q002; even if model still emits Q003,
    # synthesis hold cap (max_interrupt_rounds - 1 = 2) downgrades Q003 to advisory and seals CERTIFIED_FAST.
    r3 = await model_vault(
        _req(
            ModelingResumeInput(
                checkpoint=r2.checkpoint,
                hold_answers=HoldAnswersReq(answers={"Q002": "Answer 2"}),
                resumed_draft_ir=r2.draft_ir,
            )
        )
    )
    payload_turn3 = extract_prompt_json(mock.requests[2].prompt)
    assert payload_turn3["hold_answers"] == {
        **s0_answers,
        "Q001": "Answer 1",
        "Q002": "Answer 2",
    }
    assert "hold_resolution_rule" in payload_turn3
    assert r3.status == "CERTIFIED_FAST"
    assert r3.telemetry.get("s605_suppressed_clarifications") == 1
    assert [q.question_id for q in r3.advisories] == ["Q003"]

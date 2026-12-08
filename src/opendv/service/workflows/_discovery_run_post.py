"""Step 4 coordinator output parsing/staging and Phase-B uncertified checkpoint handling."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

from opendv.agents import AgentPackConfig, AgentTurnRequest, AgentTurnResult
from opendv.grounding.providers.fibo.loader import FiboPackQueryAdapter
from opendv.grounding.spi import KnowledgeSource
from opendv.models.diagnostics import ClarificationQuestion, HorizonQuestion
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import RunCheckpointRecord, RunStreamEvent
from opendv.models.policy import HarnessBudget
from opendv.models.project import DiscoveryMode
from opendv.models.wire_dtos_discovery import (
    AgentPackDetail,
    ConceptSummary,
    RunControlReq,
    RunStateResp,
)
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._glossary_store import get_latest_pinned_glossary, has_pinned_glossary_workflow
from opendv.service._mcp_tools import coord_propose_ontology_delta
from opendv.service.parsing_svc import ParsingService
from opendv.service.secrets import KeyringSecretStore
from opendv.service.settings_store import SettingsStore
from opendv.service.workflows._discovery_progress import (
    Step4RunMetrics,
    emit_discovery_progress,
)
from opendv.service.workflows._discovery_run_ctx import (
    Step4CoordinatorOutput as Step4CoordinatorOutput,
)
from opendv.service.workflows._discovery_run_ctx import (
    build_step4_wrapped_ops,
)
from opendv.service.workflows._discovery_run_ctx import (
    parse_step4_coordinator_output as _parse_step4_coordinator_fields,
)
from opendv.service.workflows._ontology_knowledge_ctx import (
    KnowledgeSourceQueryAdapter,
    build_reference_knowledge_source,
)
from opendv.service.workflows._run_adapters import (
    ServiceRunCheckpointStore,
    ServiceRunEventSink,
    enqueue_control_signal,
    load_latest_run_state,
    record_run_state,
    release_project_job_lease,
)

if TYPE_CHECKING:
    from opendv.service.mcp_broker import JobMcpBroker


def parse_step4_coordinator_output(turn_res: AgentTurnResult) -> Step4CoordinatorOutput | None:
    """Parse structured or JSON text output returned by the Step 4 coordinator."""
    return _parse_step4_coordinator_fields(turn_res.structured_output, turn_res.text_output)


def stage_coordinator_proposed_ops(
    *,
    broker: JobMcpBroker,
    run_id: str,
    proposed_ops: list[dict[str, Any]],
    reference_pack_id: str | None,
    reference_pack_sha256: str | None,
    knowledge_source: KnowledgeSource | None = None,
) -> None:
    """Normalize, verify additive-only policy, and stage coordinator-proposed ops."""
    wrapped_ops = build_step4_wrapped_ops(
        proposed_ops,
        run_id=run_id,
        knowledge_source=knowledge_source,
        reference_pack_id=reference_pack_id,
        reference_pack_sha256=reference_pack_sha256,
    )
    coord_propose_ontology_delta(broker.context, wrapped_ops)


async def finalize_phase_b_uncertified_draft(
    *,
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    run_id: str,
    running_state: RunStateResp,
    sink: ServiceRunEventSink,
    broker: JobMcpBroker,
    metrics: Step4RunMetrics | None = None,
) -> RunStateResp:
    """Stop broker, release lease, and emit UNCERTIFIED_DRAFT stage update on Phase-B exhaust."""
    await broker.stop()
    release_project_job_lease(project_service, project_id, run_id)
    p_seq = sink.current_seq(run_id) + 1
    state_updates: dict[str, Any] = {
        "status": "UNCERTIFIED_DRAFT",
        "phase": "phase_b_rerank",
        "last_seq": p_seq,
    }
    if metrics is not None:
        state_updates["budget_turns_used"] = metrics.turns_used
        state_updates["budget_tokens_used"] = metrics.tokens_used
    record_run_state(
        runtime_store,
        project_id,
        running_state.model_copy(update=state_updates),
    )
    sink.emit(
        RunStreamEvent(
            seq=p_seq,
            run_id=run_id,
            ts=datetime.now(tz=UTC).isoformat(),
            event_type="STAGE_UPDATE",
            step="step4",
            payload={"status": "UNCERTIFIED_DRAFT", "phase": "phase_b_rerank"},
        )
    )
    return load_latest_run_state(runtime_store, project_id, run_id)


def merge_steward_answers(
    resume_payload: Mapping[str, Any] | None,
    new_answers: Mapping[str, str] | None,
) -> dict[str, str]:
    """Merge persisted checkpoint steward_answers with new answers without losing prior turns."""
    merged: dict[str, str] = {}
    if resume_payload:
        raw_json = resume_payload.get("steward_answers_json")
        if isinstance(raw_json, str) and raw_json.strip().startswith("{"):
            try:
                decoded = json.loads(raw_json)
            except json.JSONDecodeError:
                decoded = None
            if isinstance(decoded, Mapping):
                for k, v in decoded.items():
                    merged[str(k)] = str(v)
        raw_list = resume_payload.get("steward_answers")
        if isinstance(raw_list, Sequence) and not isinstance(raw_list, (str, bytes)):
            for entry in raw_list:
                if isinstance(entry, str) and "=" in entry:
                    k, v = entry.split("=", 1)
                    merged.setdefault(k, v)
    if new_answers:
        for k, v in new_answers.items():
            merged[str(k)] = str(v)
    return merged


def filter_unanswered_questions(
    questions: Sequence[ClarificationQuestion | HorizonQuestion],
    answered: Mapping[str, str] | None,
) -> list[ClarificationQuestion | HorizonQuestion]:
    """Drop clarification questions already answered in prior Steward Hold turns."""
    if not answered:
        return list(questions)
    return [q for q in questions if q.question_id not in answered]


def build_hold_resume_payload(
    prior_payload: Mapping[str, Any] | None,
    discovery_mode: str,
    answers: Mapping[str, str] | None,
) -> dict[str, Any]:
    """Build resume_payload retaining accumulated steward_answers across hold turns."""
    out = dict(prior_payload) if prior_payload else {}
    out.pop("draft_sha256", None)
    out.pop("steward_answers_map", None)
    out["phase"] = "steward_hold"
    out["discovery_mode"] = discovery_mode
    if answers:
        out["steward_answers_json"] = json.dumps(dict(answers), sort_keys=True)
        out["steward_answers"] = [f"{k}={v}" for k, v in sorted(answers.items())]
    return out


def apply_run_control(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    run_id: str,
    req: RunControlReq,
) -> RunStateResp:
    """Enqueue a mid-run Step 4 control signal and return updated run state."""
    if req.action in ("accept-best", "horizon-review"):
        raise OpenDVError(
            f"Control action '{req.action}' is only valid for Step 6 runs.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            run_id=run_id,
        )
    current = load_latest_run_state(runtime_store, project_id, run_id)
    if current.step != "step4":
        raise OpenDVError(
            f"Step 4 run '{run_id}' not found in project '{project_id}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
            run_id=run_id,
        )
    enqueue_control_signal(runtime_store, project_id, run_id, req, project_service=project_service)
    current = load_latest_run_state(runtime_store, project_id, run_id)
    if req.action == "pause" and current.status == "RUNNING":
        updated = current.model_copy(
            update={"status": "HOLD_REQUESTED", "phase": "hold_requested_by_steward"}
        )
        record_run_state(runtime_store, project_id, updated)
        return load_latest_run_state(runtime_store, project_id, run_id)
    return current


async def initialize_step4_broker(
    *,
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    run_id: str,
    matcher: FiboPackQueryAdapter,
    secret_store: KeyringSecretStore,
    settings_store: SettingsStore,
    budget: HarnessBudget,
    sink: ServiceRunEventSink,
    workspace_seeds: list[ConceptSummary] | None,
    parsed_pages: dict[str, dict[int, str]] | None,
    parsing_service: ParsingService | None,
    ontology_rev_id: str | None,
    sources_fingerprint: str,
    discovery_mode: DiscoveryMode,
    steward_answers: dict[str, str] | None,
    wave_id: str,
    expected_lease_epoch: int,
    phase_b: bool,
) -> tuple[bool, KnowledgeSource, JobMcpBroker]:
    """Resolve Phase-B knowledge source and start fenced JobMcpBroker + ExternalMcpGateway."""
    import asyncio

    from opendv.service.external_mcp import ExternalMcpGateway
    from opendv.service.mcp_broker import JobMcpBroker

    view = await asyncio.to_thread(project_service.get_project_view, project_id)
    has_pin_flow = await asyncio.to_thread(
        has_pinned_glossary_workflow,
        project_service,
        project_id,
        domain_mode=view.settings_snapshot.domain_mode,
    )
    eff_phase_b = phase_b or has_pin_flow
    ref_source = await asyncio.to_thread(
        build_reference_knowledge_source,
        project_service,
        project_id,
        fibo_loader=matcher.loader,
    )
    query_adapter = KnowledgeSourceQueryAdapter(ref_source)
    ext_gateway = ExternalMcpGateway(
        project_service=project_service,
        secret_store=secret_store,
        settings_store=settings_store,
        expected_lease_epoch=expected_lease_epoch,
    )
    broker = JobMcpBroker(
        project_id=project_id,
        run_id=run_id,
        project_service=project_service,
        runtime_store=runtime_store,
        bm25_matcher=query_adapter,
        fibo_source=ref_source,
        external_gateway=ext_gateway,
        budget=budget,
        event_sink=sink,
        workspace_seeds=workspace_seeds,
        parsed_pages=parsed_pages,
        parsing_service=parsing_service,
        ontology_rev_id=ontology_rev_id,
        sources_fingerprint=sources_fingerprint,
        discovery_mode=discovery_mode,
        steward_answers=steward_answers,
        wave_id=wave_id,
        expected_lease_epoch=expected_lease_epoch,
        secret_store=secret_store,
    )
    prior_events = await asyncio.to_thread(
        runtime_store.tail_run_events, project_id, run_id, since_seq=0
    )
    broker.hold_coord.seq = max((ev.seq for ev in prior_events.events), default=0)
    await broker.start()
    return eff_phase_b, ref_source, broker


def build_final_hold_inputs(
    parsed_out: Step4CoordinatorOutput | None,
    checkpoint: Any,
    eff_mode: DiscoveryMode,
    eff_answers: dict[str, str] | None,
    eff_wave_id: str,
    *,
    extra_questions: Sequence[ClarificationQuestion] = (),
) -> tuple[list[ClarificationQuestion], dict[str, str | int | list[str]]]:
    """Filter unanswered ClarificationQuestions and construct typed hold resume payload."""
    merged_questions: list[ClarificationQuestion] = []
    seen_qids: set[str] = set()
    raw_seq: Sequence[Any] = (
        *extra_questions,
        *(parsed_out.clarification_questions if parsed_out is not None else ()),
    )
    for q in raw_seq:
        if isinstance(q, ClarificationQuestion) and q.question_id not in seen_qids:
            seen_qids.add(q.question_id)
            merged_questions.append(q)
    filtered_questions = [
        q
        for q in filter_unanswered_questions(merged_questions, eff_answers)
        if isinstance(q, ClarificationQuestion)
    ]
    hold_resume_payload: dict[str, str | int | list[str]] = {
        k: v
        for k, v in {
            **build_hold_resume_payload(
                checkpoint.resume_payload if checkpoint else None, eff_mode, eff_answers
            ),
            "wave_id": eff_wave_id,
        }.items()
        if isinstance(v, (str, int, list))
    }
    return filtered_questions, hold_resume_payload


def emit_step4_document_progress(
    sink: ServiceRunEventSink,
    run_id: str,
    doc_summaries: Sequence[str],
    metrics: Step4RunMetrics,
) -> None:
    """Emit a document-discovery progress frame when unstructured documents are attached."""
    if not doc_summaries:
        return
    emit_discovery_progress(
        sink,
        run_id,
        phase="phase_b_discovery",
        stage=f"Analyzing {len(doc_summaries)} attached documents for business concepts",
        item_kind="document",
        item_label=f"{len(doc_summaries)} documents",
        completed=len(doc_summaries),
        total=len(doc_summaries),
        recent_items=[str(d)[:80] for d in doc_summaries[:20]],
        turns_used=metrics.turns_used,
        tokens_used=metrics.tokens_used,
    )


def resolve_glossary_resume_inputs(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    run_id: str,
) -> tuple[RunStateResp, RunCheckpointRecord | None, DiscoveryMode | None, str | None]:
    """Validate paused run + local pinned glossary and load checkpoint resume inputs."""
    prior = load_latest_run_state(runtime_store, project_id, run_id)
    if prior.status not in ("HOLD_CHECKPOINTED", "UNCERTIFIED_DRAFT"):
        raise OpenDVError(
            f"Run '{run_id}' is in status '{prior.status}', cannot resume Phase B.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            run_id=run_id,
        )
    pin = get_latest_pinned_glossary(project_service, project_id)
    if pin is None or pin.provenance == "imported_unverified":
        raise OpenDVError(
            "Phase-B resume requires a locally confirmed PinnedGlossaryRevision.",
            error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
            run_id=run_id,
        )
    ckpt_store = ServiceRunCheckpointStore(
        runtime_store, project_id, project_service=project_service
    )
    ckpt = ckpt_store.load_checkpoint(run_id)
    raw_mode = ckpt.resume_payload.get("discovery_mode") if ckpt is not None else None
    mode: DiscoveryMode | None = (
        cast(DiscoveryMode, raw_mode)
        if raw_mode in ("incremental_new", "incremental_reverify", "full_rebuild")
        else None
    )
    raw_wave = ckpt.resume_payload.get("wave_id") if ckpt is not None else None
    resumed_wave = raw_wave if isinstance(raw_wave, str) and raw_wave else None
    return prior, ckpt, mode, resumed_wave


def build_step4_turn_request(
    *,
    run_id: str,
    prompt: str,
    pack_detail: AgentPackDetail,
    pack_cfg: AgentPackConfig,
    broker: JobMcpBroker,
    budget: HarnessBudget,
    checkpoint: RunCheckpointRecord | None,
    attempt: int,
    eff_mode: DiscoveryMode,
    model_overrides: Mapping[str, str],
) -> AgentTurnRequest:
    """Build AgentTurnRequest for the Step 4 ontology-first-mate coordinator."""
    return AgentTurnRequest(
        run_id=run_id,
        agent_id="ontology-first-mate",
        step="step4",
        prompt=prompt,
        system_instructions=pack_detail.markdown_body,
        output_schema=Step4CoordinatorOutput,
        model_tier=pack_cfg.model_tier,
        role_kind="coord",
        role_token=broker.coord_token,
        broker_url=broker.coord_url,
        allowed_tools=list(pack_cfg.allowed_tools),
        budget=budget,
        checkpoint=checkpoint,
        attempt=attempt,
        metadata={
            "discovery_mode": eff_mode,
            "model_overrides": dict(model_overrides),
        },
    )


__all__ = [
    "Step4CoordinatorOutput",
    "apply_run_control",
    "build_final_hold_inputs",
    "build_hold_resume_payload",
    "build_step4_turn_request",
    "emit_step4_document_progress",
    "filter_unanswered_questions",
    "finalize_phase_b_uncertified_draft",
    "initialize_step4_broker",
    "merge_steward_answers",
    "parse_step4_coordinator_output",
    "resolve_glossary_resume_inputs",
    "stage_coordinator_proposed_ops",
]

"""Step 4 coordinator output parsing/staging and Phase-B uncertified checkpoint handling."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

from opendv.agents import AgentTurnResult
from opendv.grounding.providers.fibo.loader import FiboPackQueryAdapter
from opendv.grounding.spi import KnowledgeSource
from opendv.models.diagnostics import ClarificationQuestion, HorizonQuestion
from opendv.models.enrichment import StewardControlLevel
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import RunCheckpointRecord, RunStreamEvent
from opendv.models.ontology import ConceptAttribute, GraphAOntology
from opendv.models.ontology_deltas import AddAttribute
from opendv.models.policy import HarnessBudget
from opendv.models.project import DiscoveryMode
from opendv.models.project_spi import ArtifactKind
from opendv.models.wire_dtos_discovery import (
    ClientAdditiveOp,
    ConceptSummary,
    RunControlReq,
    RunStateResp,
)
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._glossary_store import get_latest_pinned_glossary, has_pinned_glossary_workflow
from opendv.service._mcp_ports import latest_artifact_payload, list_all_project_artifacts
from opendv.service._mcp_tools import (
    coord_ask_domain_clarification,
    coord_propose_ontology_delta,
)
from opendv.service.parsing_svc import ParsingService
from opendv.service.secrets import KeyringSecretStore
from opendv.service.settings_store import SettingsStore
from opendv.service.workflows._discovery_run_ctx import (
    Step4CoordinatorOutput as Step4CoordinatorOutput,
)
from opendv.service.workflows._discovery_run_ctx import (
    build_eff_ont_and_attrs,
    normalize_step4_raw_op,
    validate_step4_additive_op,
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
)

if TYPE_CHECKING:
    from opendv.service.mcp_broker import JobMcpBroker


def parse_step4_coordinator_output(turn_res: AgentTurnResult) -> Step4CoordinatorOutput | None:
    """Parse structured or JSON text output returned by the Step 4 coordinator."""
    return _parse_step4_coordinator_fields(turn_res.structured_output, turn_res.text_output)


def _canon_ref(val: Any, by_name: Mapping[str, str], by_low: Mapping[str, str]) -> Any:
    if not isinstance(val, str):
        return val
    low = val.strip().lower()
    return by_low.get(low) or (by_name[low] if ":" not in val and low in by_name else val)


def _resolve_bare_urns(
    raw: dict[str, Any],
    c_names: Mapping[str, str],
    e_names: Mapping[str, str],
    c_low: Mapping[str, str] | None = None,
    e_low: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    op, cl, el = dict(raw), c_low or {}, e_low or {}
    ot = op.get("op_type") or op.get("type") or op.get("operation")
    for k in ("concept_uri", "target_concept_uri", "uri"):
        if k in op:
            op[k] = _canon_ref(op[k], c_names, cl)
    for k in ("enum_uri", "target_enum_uri"):
        if k in op:
            op[k] = _canon_ref(op[k], e_names, el)
    tgt = op.get("target") or op.get("target_uri")
    if ot == "AddSourceCitation" and isinstance(tgt, str):
        tlow, tk = tgt.strip().lower(), "target" if "target" in op else "target_uri"
        if tlow in el or (":" not in tgt and tlow in e_names):
            op["enum_uri"] = _canon_ref(tgt, e_names, el)
            op.pop(tk, None)
        elif tlow in cl or (":" not in tgt and tlow in c_names):
            op["concept_uri"] = _canon_ref(tgt, c_names, cl)
            op.pop(tk, None)
    if (
        ot != "AddConcept" and "concept_uri" not in op
        and isinstance(cn := op.get("concept_name"), str)
        and (cval := c_names.get(cn.strip().lower()))
    ):
        op["concept_uri"] = cval
    if ot == "AddConcept" and isinstance(cbox := op.get("concept"), dict):
        op["concept"] = {
            k: (_canon_ref(v, c_names, cl) if k in ("concept_uri", "uri") else v)
            for k, v in cbox.items()
        }
    if isinstance(abox := op.get("attribute"), dict) and "enum_uri" in abox:
        op["attribute"] = {**abox, "enum_uri": _canon_ref(abox["enum_uri"], e_names, el)}
    if ot == "AddRelationship":
        rel = dict(op["relationship"]) if isinstance(op.get("relationship"), dict) else op
        for rk in (
            "source_concept_uri", "source_concept", "from_concept_uri",
            "target_concept_uri", "target_concept", "to_concept_uri", "played_by_uri",
        ):
            if rk in rel:
                rel[rk] = _canon_ref(rel[rk], c_names, cl)
        if rel is not op:
            op["relationship"] = rel
    return op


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
    psvc, pid = broker.context.project_service, broker.context.project_id
    view = psvc.get_project_view(pid)
    raw_ont = latest_artifact_payload(psvc, pid, ArtifactKind.ONTOLOGY)
    base_ont = (
        GraphAOntology.model_validate(raw_ont) if raw_ont
        else GraphAOntology(ontology_version="0.0.0", domain_namespace=view.domain_namespace)
    )
    staged_envs = list_all_project_artifacts(
        psvc, pid, kind=ArtifactKind.STAGED_CANDIDATE, is_active_only=False, include_payload=True
    )
    eff_ont, known_attrs = build_eff_ont_and_attrs(base_ont, staged_envs, ())
    c_names = {c.concept_name.lower(): c.concept_uri for c in eff_ont.concepts}
    e_names = {e.enumeration_name.lower(): e.enum_uri for e in eff_ont.enumerations}
    c_low = {c.concept_uri.lower(): c.concept_uri for c in eff_ont.concepts}
    e_low = {e.enum_uri.lower(): e.enum_uri for e in eff_ont.enumerations}
    for raw in proposed_ops:
        b: Mapping[str, Any] = rc if isinstance(rc := raw.get("concept"), Mapping) else raw
        cn, cu = b.get("concept_name") or b.get("name"), b.get("concept_uri") or b.get("uri")
        if isinstance(cn, str) and isinstance(cu, str) and cn and cu:
            c_names.setdefault(cn.lower(), c_low.setdefault(cu.lower(), cu))
        en: Mapping[str, Any] = re_ if isinstance(re_ := raw.get("enumeration"), Mapping) else raw
        enn, enu = en.get("enumeration_name"), en.get("enum_uri")
        if isinstance(enn, str) and isinstance(enu, str) and enn and enu:
            e_names.setdefault(enn.lower(), e_low.setdefault(enu.lower(), enu))

    promoted_ops: list[ClientAdditiveOp] = []
    for raw in proposed_ops:
        item = validate_step4_additive_op(
            normalize_step4_raw_op(
                _resolve_bare_urns(raw, c_names, e_names, c_low, e_low),
                knowledge_source=knowledge_source, reference_pack_id=reference_pack_id,
                reference_pack_sha256=reference_pack_sha256,
            ),
            run_id=run_id,
        )
        op = item.op
        if op.op_type == "AddConcept":
            known_attrs.setdefault(op.concept_uri, set()).update(a.name for a in op.attributes)
        elif op.op_type == "AddAttribute":
            known_attrs.setdefault(op.concept_uri, set()).add(op.attribute.name)
        elif (
            op.op_type == "UpdateAttributeMetadata"
            and op.attribute_name not in known_attrs.get(op.concept_uri, set())
        ):
            known_attrs.setdefault(op.concept_uri, set()).add(op.attribute_name)
            is_bk = bool(op.is_business_key)
            item = ClientAdditiveOp(op=AddAttribute(
                op_id=op.op_id, rationale=op.rationale, concept_uri=op.concept_uri,
                attribute=ConceptAttribute(
                    name=op.attribute_name, logical_type=op.logical_type or "UTF8_STRING",
                    sql_type_hint=op.sql_type_hint or "TEXT",
                    nullable=op.nullable if op.nullable is not None else not is_bk,
                    is_business_key=is_bk, is_pii=bool(op.is_pii), pii_category=op.pii_category,
                    enum_uri=op.enum_uri, standard_property_uri=op.standard_property_uri,
                    description=op.description or "", synonyms=list(op.synonyms_add),
                    source_citations=list(op.source_citations_add),
                ),
            ))
        promoted_ops.append(item)
    coord_propose_ontology_delta(broker.context, promoted_ops)


def merge_steward_answers(
    resume_payload: Mapping[str, Any] | None, new_answers: Mapping[str, str] | None
) -> dict[str, str]:
    """Merge persisted checkpoint steward_answers with new answers without losing prior turns."""
    merged: dict[str, str] = {}
    if resume_payload:
        raw_json = resume_payload.get("steward_answers_json")
        if isinstance(raw_json, str) and raw_json.strip().startswith("{"):
            try:
                if isinstance(decoded := json.loads(raw_json), Mapping):
                    merged.update({str(k): str(v) for k, v in decoded.items()})
            except json.JSONDecodeError:
                pass
        raw_list = resume_payload.get("steward_answers")
        if isinstance(raw_list, Sequence) and not isinstance(raw_list, (str, bytes)):
            for entry in raw_list:
                if isinstance(entry, str) and "=" in entry:
                    k, v = entry.split("=", 1)
                    merged.setdefault(k, v)
    if new_answers:
        merged.update({str(k): str(v) for k, v in new_answers.items()})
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
    *,
    steward_control: StewardControlLevel | None = None,
) -> dict[str, Any]:
    """Build resume_payload retaining accumulated steward_answers and steward_control."""
    out = dict(prior_payload) if prior_payload else {}
    out.pop("draft_sha256", None)
    out.pop("steward_answers_map", None)
    out["phase"] = "steward_hold"
    out["discovery_mode"] = discovery_mode
    if steward_control is not None:
        out["steward_control"] = steward_control
    elif out.get("steward_control") not in ("structural", "all", "off"):
        out["steward_control"] = "structural"
    if answers:
        out["steward_answers_json"] = json.dumps(dict(answers), sort_keys=True)
        out["steward_answers"] = [f"{k}={v}" for k, v in sorted(answers.items())]
    return out


def build_final_hold_resume_payload(
    parsed_out: Step4CoordinatorOutput | None, prior_payload: Mapping[str, Any] | None,
    eff_mode: DiscoveryMode, eff_answers: Mapping[str, str] | None, *,
    steward_control: StewardControlLevel | None, eff_wave_id: str,
    extra_questions: Sequence[ClarificationQuestion] = (),
) -> tuple[list[ClarificationQuestion], dict[str, str | int | list[str]]]:
    """Filter unanswered ClarificationQuestions and build resume_payload for hold/checkpoint."""
    merged_questions: list[ClarificationQuestion] = []
    seen_qids: set[str] = set()
    raw_seq = (
        *extra_questions,
        *(parsed_out.clarification_questions if parsed_out is not None else ()),
    )
    for q in raw_seq:
        if isinstance(q, ClarificationQuestion) and q.question_id not in seen_qids:
            seen_qids.add(q.question_id)
            merged_questions.append(q)
    filtered_questions = [
        q for q in filter_unanswered_questions(merged_questions, eff_answers)
        if isinstance(q, ClarificationQuestion)
    ]
    resume_payload: dict[str, str | int | list[str]] = {
        k: v
        for k, v in {
            **build_hold_resume_payload(
                prior_payload, eff_mode, eff_answers, steward_control=steward_control
            ),
            "wave_id": eff_wave_id,
        }.items()
        if isinstance(v, (str, int, list))
    }
    return filtered_questions, resume_payload


def extract_checkpoint_resume_fields(
    ckpt: RunCheckpointRecord | None,
) -> tuple[DiscoveryMode | None, str | None, StewardControlLevel]:
    """Restore (discovery_mode, wave_id, steward_control) from a RunCheckpointRecord."""
    if ckpt is None:
        return None, None, "structural"
    rp = ckpt.resume_payload
    rm, rw, rc = rp.get("discovery_mode"), rp.get("wave_id"), rp.get("steward_control")
    modes = ("incremental_new", "incremental_reverify", "full_rebuild")
    mode = cast(DiscoveryMode, rm) if rm in modes else None
    wave = rw if isinstance(rw, str) and rw else None
    ctl: StewardControlLevel = (
        cast(StewardControlLevel, rc) if rc in ("structural", "all", "off") else "structural"
    )
    return mode, wave, ctl


async def drain_pending_enrichment_questions(
    broker: JobMcpBroker, *, sink: ServiceRunEventSink, run_id: str
) -> None:
    """Emit verification metrics and drain pending enrichment questions into HOLD_CHECKPOINTED."""
    if (ev_m := broker.context.enrichment_verification_metrics) is not None:
        sink.emit(RunStreamEvent(
            seq=sink.current_seq(run_id) + 1, run_id=run_id, ts=datetime.now(tz=UTC).isoformat(),
            event_type="STAGE_UPDATE", step="step4",
            payload={"phase": "stage_proposed_ops", "enrichment_verification_metrics": ev_m},
        ))
    if broker.context.pending_enrichment_questions and not broker.hold_coord.hold_requested:
        qs = list(broker.context.pending_enrichment_questions)
        broker.context.pending_enrichment_questions.clear()
        await coord_ask_domain_clarification(broker.context, qs)


def apply_run_control(
    project_service: ProjectService, runtime_store: RuntimeCoordinationStore,
    project_id: str, run_id: str, req: RunControlReq,
) -> RunStateResp:
    """Enqueue a mid-run Step 4 control signal and return updated run state."""
    if req.action in ("accept-best", "horizon-review"):
        raise OpenDVError(
            f"Control action '{req.action}' is only valid for Step 6 runs.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT, run_id=run_id,
        )
    current = load_latest_run_state(runtime_store, project_id, run_id)
    if current.step != "step4":
        raise OpenDVError(
            f"Step 4 run '{run_id}' not found in project '{project_id}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND, run_id=run_id,
        )
    enqueue_control_signal(runtime_store, project_id, run_id, req, project_service=project_service)
    current = load_latest_run_state(runtime_store, project_id, run_id)
    if req.action == "pause" and current.status == "RUNNING":
        record_run_state(runtime_store, project_id, current.model_copy(
            update={"status": "HOLD_REQUESTED", "phase": "hold_requested_by_steward"}
        ))
        return load_latest_run_state(runtime_store, project_id, run_id)
    return current


async def initialize_step4_broker(
    *,
    project_service: ProjectService, runtime_store: RuntimeCoordinationStore,
    project_id: str, run_id: str, matcher: FiboPackQueryAdapter,
    secret_store: KeyringSecretStore, settings_store: SettingsStore,
    budget: HarnessBudget, sink: ServiceRunEventSink,
    workspace_seeds: list[ConceptSummary] | None,
    parsed_pages: dict[str, dict[int, str]] | None,
    parsing_service: ParsingService | None, ontology_rev_id: str | None,
    sources_fingerprint: str, discovery_mode: DiscoveryMode,
    steward_answers: dict[str, str] | None, wave_id: str,
    expected_lease_epoch: int, phase_b: bool,
    steward_control: StewardControlLevel = "structural",
) -> tuple[bool, KnowledgeSource, JobMcpBroker]:
    """Resolve Phase-B knowledge source and start fenced JobMcpBroker + ExternalMcpGateway."""
    import asyncio

    from opendv.service.external_mcp import ExternalMcpGateway
    from opendv.service.mcp_broker import JobMcpBroker

    view = await asyncio.to_thread(project_service.get_project_view, project_id)
    has_pin = await asyncio.to_thread(
        has_pinned_glossary_workflow, project_service, project_id,
        domain_mode=view.settings_snapshot.domain_mode,
    )
    ref_source = await asyncio.to_thread(
        build_reference_knowledge_source, project_service, project_id, fibo_loader=matcher.loader
    )
    ext_gw = ExternalMcpGateway(
        project_service=project_service, secret_store=secret_store,
        settings_store=settings_store, expected_lease_epoch=expected_lease_epoch,
    )
    broker = JobMcpBroker(
        project_id=project_id, run_id=run_id, project_service=project_service,
        runtime_store=runtime_store, bm25_matcher=KnowledgeSourceQueryAdapter(ref_source),
        fibo_source=ref_source, external_gateway=ext_gw, budget=budget, event_sink=sink,
        workspace_seeds=workspace_seeds, parsed_pages=parsed_pages, parsing_service=parsing_service,
        ontology_rev_id=ontology_rev_id, sources_fingerprint=sources_fingerprint,
        discovery_mode=discovery_mode, steward_answers=steward_answers, wave_id=wave_id,
        expected_lease_epoch=expected_lease_epoch, secret_store=secret_store,
        steward_control=steward_control,
    )
    ev_resp = await asyncio.to_thread(
        runtime_store.tail_run_events, project_id, run_id, since_seq=0
    )
    broker.hold_coord.seq = max((ev.seq for ev in ev_resp.events), default=0)
    await broker.start()
    return (phase_b or has_pin), ref_source, broker


def build_final_hold_inputs(
    parsed_out: Step4CoordinatorOutput | None, checkpoint: Any, eff_mode: DiscoveryMode,
    eff_answers: dict[str, str] | None, eff_wave_id: str, *,
    extra_questions: Sequence[ClarificationQuestion] = (),
    steward_control: StewardControlLevel | None = None,
) -> tuple[list[ClarificationQuestion], dict[str, str | int | list[str]]]:
    """Filter unanswered ClarificationQuestions and construct typed hold resume payload."""
    return build_final_hold_resume_payload(
        parsed_out, checkpoint.resume_payload if checkpoint else None, eff_mode, eff_answers,
        steward_control=steward_control, eff_wave_id=eff_wave_id, extra_questions=extra_questions,
    )


def resolve_glossary_resume_inputs(
    project_service: ProjectService, runtime_store: RuntimeCoordinationStore,
    project_id: str, run_id: str,
) -> tuple[RunStateResp, RunCheckpointRecord | None, DiscoveryMode | None, str | None]:
    """Validate paused run + local pinned glossary and load checkpoint resume inputs."""
    prior = load_latest_run_state(runtime_store, project_id, run_id)
    if prior.status not in ("HOLD_CHECKPOINTED", "UNCERTIFIED_DRAFT"):
        raise OpenDVError(
            f"Run '{run_id}' is in status '{prior.status}', cannot resume Phase B.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT, run_id=run_id,
        )
    pin = get_latest_pinned_glossary(project_service, project_id)
    if pin is None or pin.provenance == "imported_unverified":
        raise OpenDVError(
            "Phase-B resume requires a locally confirmed PinnedGlossaryRevision.",
            error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION, run_id=run_id,
        )
    ckpt = ServiceRunCheckpointStore(
        runtime_store, project_id, project_service=project_service
    ).load_checkpoint(run_id)
    mode, resumed_wave, _ = extract_checkpoint_resume_fields(ckpt)
    return prior, ckpt, mode, resumed_wave


__all__ = [
    "Step4CoordinatorOutput",
    "apply_run_control",
    "build_final_hold_inputs",
    "build_final_hold_resume_payload",
    "build_hold_resume_payload",
    "drain_pending_enrichment_questions",
    "extract_checkpoint_resume_fields",
    "filter_unanswered_questions",
    "initialize_step4_broker",
    "merge_steward_answers",
    "parse_step4_coordinator_output",
    "resolve_glossary_resume_inputs",
    "stage_coordinator_proposed_ops",
]

"""Durable ProjectModelingDecision lifecycle, hold persistence, and wave-scoped queries."""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from opendv.modeling._interrupt_policy import build_dedup_key, select_decisions_for_prompt
from opendv.models.diagnostics import ClarificationQuestion
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import AuditLogRecord, RunCheckpointRecord
from opendv.models.modeling_decisions import (
    MAX_PROJECT_DECISIONS_TOKENS,
    ModelingDecisionCreateReq,
    ModelingDecisionOrigin,
    ModelingDecisionPatchReq,
    ModelingDecisionsListResp,
    ModelingDecisionStatus,
    ProjectModelingDecision,
)
from opendv.models.pii_tokenizer import REDACTED_LEAK_RE, detect_pii_in_value, strip_pii_spans
from opendv.models.project import RevisionMetadata
from opendv.models.project_spi import ArtifactKind, ArtifactWriteOp, WaveRecord
from opendv.models.wire_dtos_discovery import HoldAnswersReq
from opendv.project.core.service import ProjectService
from opendv.project.core.waves import utc_now_iso
from opendv.service._mcp_ports import list_all_project_artifacts
from opendv.service.workflows._discovery_wave_ops import (
    make_json_write_op,
    open_and_commit_governed_wave,
    resolve_wave_record,
)
from opendv.service.workflows._run_adapters import validate_project_id_or_error
from opendv.service.workflows._vault_provenance import commit_wave_artifacts


def _screen_user_text(value: str | None, field_name: str) -> str | None:
    if value is None:
        return None
    if REDACTED_LEAK_RE.search(value):
        raise OpenDVError(
            f"Modeling decision field '{field_name}' contains a forbidden redaction placeholder.",
            error_code=ErrorCode.REDACTED_PLACEHOLDER_LEAK,
        )
    if pii_tags := detect_pii_in_value(value, exempt_high_entropy=True):
        raise OpenDVError(
            f"Modeling decision field '{field_name}' contains raw PII ({','.join(pii_tags)}).",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    return value


def _clean_scope_list(values: Sequence[str], *, field_name: str) -> list[str]:
    out: list[str] = []
    for item in values:
        _screen_user_text(item, field_name)
        if s := item.strip():
            out.append(s)
    return out


def _clean_agent_text(value: str | None) -> str:
    if not value:
        return ""
    return strip_pii_spans(value, strip_placeholders=True).strip()


def _clean_agent_scope(values: Sequence[str]) -> list[str]:
    return [s for raw in values if (s := _clean_agent_text(raw))]


def _sort_decisions_desc(
    decisions: Sequence[ProjectModelingDecision],
) -> list[ProjectModelingDecision]:
    return sorted(
        decisions,
        key=lambda d: (d.updated_at, d.created_at, d.decision_id),
        reverse=True,
    )


def _load_decisions_for_target_wave(
    project_service: ProjectService,
    project_id: str,
    target_wave: WaveRecord | None,
) -> list[ProjectModelingDecision]:
    if target_wave is not None and target_wave.status == "SEALED":
        pins = project_service.list_wave_pins(project_id, target_wave.wave_id)
        out: list[ProjectModelingDecision] = []
        for pin in pins:
            if pin.role != "modeling_decision":
                continue
            env = project_service.get_artifact(
                project_id, revision_id=pin.revision_id, include_payload=True
            )
            if env.payload is not None:
                out.append(ProjectModelingDecision.model_validate(env.payload))
        return _sort_decisions_desc(out)

    arts = list_all_project_artifacts(
        project_service,
        project_id,
        kind=ArtifactKind.MODELING_DECISION,
        is_active_only=True,
        include_payload=True,
    )
    return _sort_decisions_desc(
        [ProjectModelingDecision.model_validate(a.payload) for a in arts if a.payload is not None]
    )


def load_effective_active_decisions(
    project_service: ProjectService,
    project_id: str,
    *,
    wave_id: str | None = None,
) -> list[ProjectModelingDecision]:
    """Load effective ACTIVE ProjectModelingDecisions for a SEALED pin or live OPEN wave."""
    clean_pid = validate_project_id_or_error(project_id)
    view = project_service.get_project_view(clean_pid)
    if wave_id is not None:
        target_wave = resolve_wave_record(view, wave_id)
    elif view.open_wave_id is not None:
        target_wave = resolve_wave_record(view, view.open_wave_id)
    elif view.latest_sealed_wave_id is not None:
        target_wave = resolve_wave_record(view, view.latest_sealed_wave_id)
    else:
        target_wave = None
    return [
        d
        for d in _load_decisions_for_target_wave(project_service, clean_pid, target_wave)
        if d.status == "ACTIVE"
    ]


def list_modeling_decisions(
    project_service: ProjectService,
    project_id: str,
    *,
    status: ModelingDecisionStatus | str | None = None,
    wave_id: str | None = None,
) -> ModelingDecisionsListResp:
    """List durable modeling decisions with prompt token accounting and optional filters."""
    clean_pid = validate_project_id_or_error(project_id)
    view = project_service.get_project_view(clean_pid)
    target_wave = resolve_wave_record(view, wave_id) if wave_id is not None else None
    ordered = _load_decisions_for_target_wave(project_service, clean_pid, target_wave)
    _, used_tokens, overflow_count = select_decisions_for_prompt(ordered)

    if status is not None:
        norm_status = status.strip().upper()
        if norm_status not in ("ACTIVE", "REVOKED", "SUPERSEDED"):
            raise OpenDVError(
                f"Invalid decision status '{status}'; expected ACTIVE, REVOKED, or SUPERSEDED.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        items = [d for d in ordered if d.status == norm_status]
    else:
        items = ordered

    return ModelingDecisionsListResp(
        items=items,
        active_prompt_tokens=used_tokens,
        token_budget_cap=MAX_PROJECT_DECISIONS_TOKENS,
        overflow_dropped_count=overflow_count,
        open_wave_id=view.open_wave_id,
    )


def create_modeling_decision(
    project_service: ProjectService,
    project_id: str,
    req: ModelingDecisionCreateReq,
) -> ProjectModelingDecision:
    """Create and persist a manual_steward ACTIVE ProjectModelingDecision (auto-opening wave)."""
    clean_pid = validate_project_id_or_error(project_id)
    _screen_user_text(req.title, "title")
    _screen_user_text(req.custom_direction, "custom_direction")
    _screen_user_text(req.rationale, "rationale")
    _screen_user_text(req.risk_category, "risk_category")
    s_ent = _clean_scope_list(req.scope_entities, field_name="scope_entities")
    s_tbl = _clean_scope_list(req.scope_tables, field_name="scope_tables")
    s_con = _clean_scope_list(req.scope_concepts, field_name="scope_concepts")

    title = req.title.strip()
    direction = req.custom_direction.strip()
    rationale = req.rationale.strip() if req.rationale and req.rationale.strip() else None
    risk_cat = req.risk_category.strip() or "general"

    _, eff_wave_id = open_and_commit_governed_wave(
        project_service, clean_pid, allow_auto_open=True
    )
    decision_id = f"dec-{uuid.uuid4().hex[:8]}"
    now_iso = utc_now_iso()
    dedup_key = build_dedup_key(
        title,
        risk_category=risk_cat,
        scope_entities=s_ent,
        scope_tables=s_tbl,
        scope_concepts=s_con,
    )
    dec = ProjectModelingDecision(
        decision_id=decision_id,
        status="ACTIVE",
        origin="manual_steward",
        risk_category=risk_cat,
        question_id=None,
        dedup_key=dedup_key,
        title=title,
        selected_option_id=None,
        selected_option_label=None,
        custom_direction=direction,
        rationale=rationale,
        scope_entities=s_ent,
        scope_tables=s_tbl,
        scope_concepts=s_con,
        linked_waiver_ids=[],
        superseded_by=None,
        created_run_id=None,
        created_wave_id=eff_wave_id,
        created_at=now_iso,
        updated_at=now_iso,
    )
    with project_service.project_lock(clean_pid):
        view = project_service.get_project_view(clean_pid)
        op = make_json_write_op(
            revision_id=f"mdec-{decision_id}-{uuid.uuid4().hex[:6]}",
            kind=ArtifactKind.MODELING_DECISION,
            key=decision_id,
            wave_id=eff_wave_id,
            payload=dec,
            metadata=RevisionMetadata(
                actor="human",
                reason=f"Recorded manual modeling decision '{decision_id}'",
            ),
        )
        commit_wave_artifacts(
            project_service,
            view,
            artifact_writes=[op],
            expected_revisions={f"{ArtifactKind.MODELING_DECISION}:{decision_id}": None},
            audit_records=[
                AuditLogRecord(
                    event_type="MODELING_DECISION_RECORDED",
                    actor="human",
                    step="step6",
                    summary=f"Recorded modeling decision '{decision_id}': {title}.",
                    details={
                        "decision_id": decision_id,
                        "origin": "manual_steward",
                        "wave_id": eff_wave_id,
                    },
                )
            ],
        )
    return dec


def patch_modeling_decision(
    project_service: ProjectService,
    project_id: str,
    decision_id: str,
    req: ModelingDecisionPatchReq,
) -> ProjectModelingDecision:
    """Revise (supersede + mint new ACTIVE) or revoke an existing ProjectModelingDecision."""
    clean_pid = validate_project_id_or_error(project_id)
    _screen_user_text(req.title, "title")
    _screen_user_text(req.custom_direction, "custom_direction")
    _screen_user_text(req.rationale, "rationale")
    new_ent = (
        _clean_scope_list(req.scope_entities, field_name="scope_entities")
        if req.scope_entities is not None
        else None
    )
    new_tbl = (
        _clean_scope_list(req.scope_tables, field_name="scope_tables")
        if req.scope_tables is not None
        else None
    )
    new_con = (
        _clean_scope_list(req.scope_concepts, field_name="scope_concepts")
        if req.scope_concepts is not None
        else None
    )

    pre_env = project_service.get_artifact(
        clean_pid, kind=ArtifactKind.MODELING_DECISION, key=decision_id, include_payload=True
    )
    pre_dec = ProjectModelingDecision.model_validate(pre_env.payload)
    if pre_dec.status in ("REVOKED", "SUPERSEDED"):
        raise OpenDVError(
            f"Modeling decision '{decision_id}' is already {pre_dec.status}.",
            error_code=ErrorCode.REVISION_CONFLICT,
            context={"decision_id": decision_id, "status": pre_dec.status},
        )

    _, eff_wave_id = open_and_commit_governed_wave(
        project_service, clean_pid, allow_auto_open=True
    )
    with project_service.project_lock(clean_pid):
        view = project_service.get_project_view(clean_pid)
        env = project_service.get_artifact(
            clean_pid, kind=ArtifactKind.MODELING_DECISION, key=decision_id, include_payload=True
        )
        old_dec = ProjectModelingDecision.model_validate(env.payload)
        if old_dec.status in ("REVOKED", "SUPERSEDED"):
            raise OpenDVError(
                f"Modeling decision '{decision_id}' is already {old_dec.status}.",
                error_code=ErrorCode.REVISION_CONFLICT,
                context={"decision_id": decision_id, "status": old_dec.status},
            )

        now_iso = utc_now_iso()
        if req.action == "revoke":
            revoked = old_dec.model_copy(update={"status": "REVOKED", "updated_at": now_iso})
            op = make_json_write_op(
                revision_id=f"mdec-{decision_id}-{uuid.uuid4().hex[:6]}",
                kind=ArtifactKind.MODELING_DECISION,
                key=decision_id,
                wave_id=eff_wave_id,
                parent_rev_id=env.revision_id,
                payload=revoked,
                metadata=RevisionMetadata(
                    actor="human",
                    reason=f"Revoked modeling decision '{decision_id}'",
                    base_revision_id=env.revision_id,
                ),
            )
            commit_wave_artifacts(
                project_service,
                view,
                artifact_writes=[op],
                expected_revisions={
                    f"{ArtifactKind.MODELING_DECISION}:{decision_id}": env.revision_id
                },
                audit_records=[
                    AuditLogRecord(
                        event_type="MODELING_DECISION_REVOKED",
                        actor="human",
                        step="step6",
                        summary=f"Revoked modeling decision '{decision_id}'.",
                        details={"decision_id": decision_id, "wave_id": eff_wave_id},
                    )
                ],
            )
            return revoked

        new_decision_id = f"dec-{uuid.uuid4().hex[:8]}"
        eff_ent = new_ent if new_ent is not None else list(old_dec.scope_entities)
        eff_tbl = new_tbl if new_tbl is not None else list(old_dec.scope_tables)
        eff_con = new_con if new_con is not None else list(old_dec.scope_concepts)
        eff_rat = (
            (req.rationale.strip() or None)
            if req.rationale is not None
            else old_dec.rationale
        )
        eff_dir = (req.custom_direction or "").strip()
        eff_title = req.title.strip() if req.title and req.title.strip() else old_dec.title
        new_dedup = build_dedup_key(
            eff_title,
            risk_category=old_dec.risk_category,
            scope_entities=eff_ent,
            scope_tables=eff_tbl,
            scope_concepts=eff_con,
        )
        superseded = old_dec.model_copy(
            update={
                "status": "SUPERSEDED",
                "superseded_by": new_decision_id,
                "updated_at": now_iso,
            }
        )
        revised = ProjectModelingDecision(
            decision_id=new_decision_id,
            status="ACTIVE",
            origin=old_dec.origin,
            risk_category=old_dec.risk_category,
            question_id=old_dec.question_id,
            dedup_key=new_dedup,
            title=eff_title,
            selected_option_id=None,
            selected_option_label=None,
            custom_direction=eff_dir,
            rationale=eff_rat,
            scope_entities=eff_ent,
            scope_tables=eff_tbl,
            scope_concepts=eff_con,
            linked_waiver_ids=[],
            superseded_by=None,
            created_run_id=old_dec.created_run_id,
            created_wave_id=eff_wave_id,
            created_at=now_iso,
            updated_at=now_iso,
        )
        writes = [
            make_json_write_op(
                revision_id=f"mdec-{decision_id}-{uuid.uuid4().hex[:6]}",
                kind=ArtifactKind.MODELING_DECISION,
                key=decision_id,
                wave_id=eff_wave_id,
                parent_rev_id=env.revision_id,
                payload=superseded,
                metadata=RevisionMetadata(
                    actor="human",
                    reason=f"Superseded modeling decision '{decision_id}' by '{new_decision_id}'",
                    base_revision_id=env.revision_id,
                ),
            ),
            make_json_write_op(
                revision_id=f"mdec-{new_decision_id}-{uuid.uuid4().hex[:6]}",
                kind=ArtifactKind.MODELING_DECISION,
                key=new_decision_id,
                wave_id=eff_wave_id,
                payload=revised,
                metadata=RevisionMetadata(
                    actor="human",
                    reason=f"Revised modeling decision '{decision_id}' into '{new_decision_id}'",
                    base_revision_id=env.revision_id,
                ),
            ),
        ]
        commit_wave_artifacts(
            project_service,
            view,
            artifact_writes=writes,
            expected_revisions={
                f"{ArtifactKind.MODELING_DECISION}:{decision_id}": env.revision_id,
                f"{ArtifactKind.MODELING_DECISION}:{new_decision_id}": None,
            },
            audit_records=[
                AuditLogRecord(
                    event_type="MODELING_DECISION_REVISED",
                    actor="human",
                    step="step6",
                    summary=f"Revised modeling decision '{decision_id}' -> '{new_decision_id}'.",
                    details={
                        "decision_id": decision_id,
                        "new_decision_id": new_decision_id,
                        "wave_id": eff_wave_id,
                    },
                )
            ],
        )
        return revised


def record_decisions_from_hold_answers(
    project_service: ProjectService,
    project_id: str,
    *,
    run_id: str,
    wave_id: str | None,
    checkpoint: RunCheckpointRecord | None,
    hold_answers: HoldAnswersReq,
    revert: bool = False,
    holder_run_id: str | None = None,
    expected_lease_epoch: int | None = None,
) -> list[ProjectModelingDecision]:
    """Convert submitted S6-02/S6-05 Hold answers into ACTIVE ProjectModelingDecisions."""
    if revert or checkpoint is None or checkpoint.phase not in ("S6-02", "S6-05"):
        return []
    if not hold_answers.answers:
        return []

    q_by_id = {
        q.question_id: q
        for q in checkpoint.pending_questions
        if isinstance(q, ClarificationQuestion)
    }
    if not q_by_id:
        return []

    now_iso = utc_now_iso()
    eff_wave = wave_id
    decisions: list[ProjectModelingDecision] = []
    writes: list[ArtifactWriteOp] = []
    expected_revs: dict[str, str | None] = {}
    audits: list[AuditLogRecord] = []

    for qid, raw_ans in hold_answers.answers.items():
        if qid in ("action", "__action__") or qid not in q_by_id:
            continue
        ans = raw_ans.strip()
        if not ans:
            continue
        q = q_by_id[qid]
        opt_map = {opt.option_id: opt for opt in q.options}
        sel_id: str | None = None
        sel_lbl: str | None = None
        custom_dir: str | None = None
        if ans in opt_map:
            opt = opt_map[ans]
            sel_id = opt.option_id
            sel_lbl = _clean_agent_text(opt.label) or opt.option_id
        elif not q.options and ans in ("lock_shared", "keep_scoped"):
            sel_id = ans
            sel_lbl = (
                "Lock shared business key" if ans == "lock_shared" else "Keep source-scoped"
            )
        else:
            _screen_user_text(ans, f"answers[{qid}]")
            custom_dir = ans

        if checkpoint.phase == "S6-02":
            origin: ModelingDecisionOrigin = "survey_clarification"
        elif (
            q.source_agent == "dv-semantic-critic"
            or checkpoint.resume_payload.get("s605_interrupt_origin") == "v7_critic_interrupt"
        ):
            origin = "v7_critic_interrupt"
        else:
            origin = "synthesis_interrupt"

        clean_title = (
            _clean_agent_text(q.title) or _clean_agent_text(q.concept_name) or q.question_id
        )
        clean_rat = _clean_agent_text(q.rationale) or None
        s_ent = _clean_agent_scope(q.scope_entities)
        s_tbl = _clean_agent_scope(q.scope_tables)
        s_con = _clean_agent_scope(q.scope_concepts)
        risk_cat = _clean_agent_text(q.risk_category) or None
        dedup_key = build_dedup_key(
            clean_title,
            risk_category=risk_cat,
            scope_entities=s_ent,
            scope_tables=s_tbl,
            scope_concepts=s_con,
            concept_name=_clean_agent_text(q.concept_name),
        )
        dec_id = f"dec-{uuid.uuid4().hex[:8]}"
        dec = ProjectModelingDecision(
            decision_id=dec_id,
            status="ACTIVE",
            origin=origin,
            risk_category=risk_cat,
            question_id=q.question_id,
            dedup_key=dedup_key,
            title=clean_title,
            selected_option_id=sel_id,
            selected_option_label=sel_lbl,
            custom_direction=custom_dir,
            rationale=clean_rat,
            scope_entities=s_ent,
            scope_tables=s_tbl,
            scope_concepts=s_con,
            linked_waiver_ids=[],
            superseded_by=None,
            created_run_id=run_id,
            created_wave_id=eff_wave,
            created_at=now_iso,
            updated_at=now_iso,
        )
        decisions.append(dec)
        writes.append(
            make_json_write_op(
                revision_id=f"mdec-{dec_id}-{uuid.uuid4().hex[:6]}",
                kind=ArtifactKind.MODELING_DECISION,
                key=dec_id,
                wave_id=eff_wave,
                run_id=run_id,
                payload=dec,
                metadata=RevisionMetadata(
                    actor="human",
                    reason=f"Recorded {origin} decision '{dec_id}' from run '{run_id}'",
                ),
            )
        )
        expected_revs[f"{ArtifactKind.MODELING_DECISION}:{dec_id}"] = None
        audits.append(
            AuditLogRecord(
                event_type="MODELING_DECISION_RECORDED",
                actor="human",
                step="step6",
                summary=f"Recorded hold decision '{dec_id}' for question '{q.question_id}'.",
                details={
                    "decision_id": dec_id,
                    "origin": origin,
                    "question_id": q.question_id,
                    "run_id": run_id,
                    "wave_id": eff_wave,
                },
            )
        )

    if writes:
        with project_service.project_lock(project_id):
            view = project_service.get_project_view(project_id)
            commit_wave_artifacts(
                project_service,
                view,
                artifact_writes=writes,
                expected_revisions=expected_revs,
                audit_records=audits,
                holder_run_id=holder_run_id,
                expected_lease_epoch=expected_lease_epoch,
            )
    return decisions


__all__ = [
    "create_modeling_decision",
    "list_modeling_decisions",
    "load_effective_active_decisions",
    "patch_modeling_decision",
    "record_decisions_from_hold_answers",
]

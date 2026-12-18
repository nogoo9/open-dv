"""Step 6 CEGAR revision persistence and fallback resolution."""

from __future__ import annotations

import contextlib
import re
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Literal

from opendv.modeling import DVModelingResult
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import AuditLogRecord, RunCheckpointRecord
from opendv.models.json_hasher import sha256_jcs
from opendv.models.modeling_preferences import ModelingStatus
from opendv.models.policy import CEGAR_POLICY_SPECS, CegarPolicy
from opendv.models.project import (
    HorizonAssumptionSpec,
    OntologyProposalSpec,
    RevisionMetadata,
)
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    RunStateRecord,
    WaveMutation,
)
from opendv.models.vault_ir import DraftVaultIR
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.wire_dtos_discovery import RunStateResp, RunStatus
from opendv.models.wire_dtos_vault import HorizonActionReq
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._mcp_ports import list_all_project_artifacts
from opendv.service.workflows._discovery_wave_ops import make_json_write_op, resolve_wave_record
from opendv.service.workflows._run_adapters import (
    list_revision_models,
    list_run_attempts,
    load_latest_run_state,
    record_run_state,
    validate_project_id_or_error,
)
from opendv.service.workflows._runtime_ir_blobs import (
    compact_attempt_snapshot,
    hydrate_attempt_snapshot,
)
from opendv.service.workflows._vault_provenance import (
    commit_wave_artifacts,
    compute_wave_input_provenance,
    resolve_evolution_lock_for_wave,
)

_SAFE_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def map_cegar_status_to_run_status(status: ModelingStatus) -> RunStatus:
    """Map ModelingStatus string onto unified RunStatus."""
    if status in ("CERTIFIED", "CERTIFIED_FAST"):
        return "COMPLETED"
    if status == "HOLD_CHECKPOINTED":
        return "HOLD_CHECKPOINTED"
    if status == "UNCERTIFIED_DRAFT":
        return "UNCERTIFIED_DRAFT"
    return "FAILED"


def _validate_run_id(run_id: str) -> str:
    if not _SAFE_RUN_ID_RE.fullmatch(run_id) or ".." in run_id:
        raise OpenDVError(
            f"Invalid run_id '{run_id}' for CEGAR result storage.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    return run_id


def save_cegar_result(
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    run_id: str,
    result: DVModelingResult,
    *,
    project_service: ProjectService | None = None,
) -> None:
    """Persist DVModelingResult inside RuntimeCoordinationStore (`record_kind='cegar_result'`)."""
    clean_pid = validate_project_id_or_error(project_id)
    clean_rid = _validate_run_id(run_id)
    stored = (
        result.model_copy(
            update={
                "attempts": [
                    compact_attempt_snapshot(
                        snap, runtime_store, clean_pid, project_service=project_service
                    )
                    for snap in result.attempts
                ]
            }
        )
        if result.attempts
        else result
    )
    runtime_store.upsert_run_state(
        RunStateRecord(
            project_id=clean_pid,
            run_id=clean_rid,
            record_kind="cegar_result",
            seq=0,
            attempt_id=None,
            payload_json=stored.model_dump_json(),
            updated_at=datetime.now(tz=UTC).isoformat(),
        )
    )


def load_cegar_result(
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    run_id: str,
) -> DVModelingResult | None:
    """Load persisted DVModelingResult from RuntimeCoordinationStore, or None if absent."""
    clean_pid = validate_project_id_or_error(project_id)
    clean_rid = _validate_run_id(run_id)
    rec = runtime_store.get_run_state(clean_pid, clean_rid, "cegar_result")
    if rec is None:
        return None
    return DVModelingResult.model_validate_json(rec.payload_json)


def save_horizon_assumption_revision(
    project_service: ProjectService,
    project_id: str,
    req: HorizonActionReq,
    *,
    wave_id: str | None = None,
    holder_run_id: str | None = None,
    expected_lease_epoch: int | None = None,
    brk_code: str | None = None,
    entity_names: Sequence[str] = (),
) -> HorizonAssumptionSpec:
    """Persist Steward Accept/Steer HorizonAssumptionSpec artifact atomically under project_lock."""
    raw_brk = brk_code if brk_code is not None else req.brk_code
    if raw_brk is not None:
        eff_brk = raw_brk.strip()
        if not eff_brk:
            raise OpenDVError(
                "Horizon assumption brk_code must not be blank.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
    else:
        eff_brk = "BRK-01"
    raw_entities = entity_names if entity_names else req.entity_names
    eff_entities = list(
        dict.fromkeys(e.strip() for e in raw_entities if isinstance(e, str) and e.strip())
    )
    decision: Literal["ACCEPT", "STEER"] = "ACCEPT" if req.action == "accept" else "STEER"
    assumption = HorizonAssumptionSpec(
        assumption_id=f"ha-{uuid.uuid4().hex[:8]}",
        brk_code=eff_brk,
        title=f"Steward Horizon {decision}",
        notes=req.notes or f"Steward selected {req.action}",
        steward_decision=decision,
        selected_option_ids=[req.action],
        added_fields=list(req.added_fields),
        entity_names=eff_entities,
    )
    with project_service.project_lock(project_id):
        view = project_service.get_project_view(project_id)
        eff_wave_id = wave_id or view.open_wave_id
        if eff_wave_id is None:
            raise OpenDVError(
                f"Project '{project_id}' has no OPEN wave for Horizon assumption.",
                error_code=ErrorCode.VERIFICATION_GATE_FAILED,
                context={"project_id": project_id, "reason": "no_open_wave"},
            )
        op = make_json_write_op(
            revision_id=f"hor-{assumption.assumption_id}",
            kind=ArtifactKind.HORIZON_ASSUMPTION,
            key=assumption.assumption_id,
            wave_id=eff_wave_id,
            payload=assumption,
            metadata=RevisionMetadata(actor="human", reason=assumption.notes),
        )
        exp_key = f"{ArtifactKind.HORIZON_ASSUMPTION}:{assumption.assumption_id}"
        required_epoch = (
            expected_lease_epoch if expected_lease_epoch is not None else view.lease_fence_epoch
        )
        project_service.commit_changeset(
            ProjectChangeSet(
                project_id=project_id,
                required_lease_epoch=required_epoch,
                artifact_writes=[op],
                expected_revisions={exp_key: None},
            ),
            holder_run_id=holder_run_id,
        )
    return assumption


def _active_rev_for_key(
    project_service: ProjectService, project_id: str, kind: ArtifactKind, key: str
) -> str | None:
    match = next(
        (
            a
            for a in list_all_project_artifacts(
                project_service,
                project_id,
                kind=kind,
                is_active_only=True,
                include_payload=False,
            )
            if a.key == key
        ),
        None,
    )
    return match.revision_id if match is not None else None


def persist_cegar_result(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    *,
    project_id: str,
    run_id: str,
    policy: CegarPolicy,
    ontology_rev_id: str | None,
    target_wave_id: str | None = None,
    result: DVModelingResult,
    holder_run_id: str | None = None,
    expected_lease_epoch: int | None = None,
    defer_terminal_state: bool = False,
) -> RunStateResp:
    """Persist CEGAR result, vault IR with InputProvenance, evolution lock, and run state."""
    run_status = map_cegar_status_to_run_status(result.status)
    budget = CEGAR_POLICY_SPECS[policy].budget

    with project_service.project_lock(project_id):
        view = project_service.get_project_view(project_id)
        eff_wave_id = target_wave_id or view.open_wave_id
        target_wave = resolve_wave_record(view, eff_wave_id) if eff_wave_id is not None else None
        if target_wave is not None and target_wave.status == "SEALED":
            raise OpenDVError(
                f"Wave '{target_wave.wave_id}' is SEALED and immutable.",
                error_code=ErrorCode.WAVE_SEALED,
                context={"wave_id": target_wave.wave_id},
            )

        writes: list[ArtifactWriteOp] = []
        wave_mutations: list[WaveMutation] = []
        expected_revs: dict[str, str | None] = {}

        existing_assumptions = {
            a.assumption_id
            for _, a in list_revision_models(
                project_service, project_id, "horizon_assumption", HorizonAssumptionSpec
            )
            if a.assumption_id != "ha-hq-v8-low-score"
        }
        existing_ha_keys = {
            art.key
            for art in list_all_project_artifacts(
                project_service,
                project_id,
                kind=ArtifactKind.HORIZON_ASSUMPTION,
                include_payload=False,
            )
        }
        for assumption in result.horizon_assumptions:
            rev_key: str | None = None
            if assumption.assumption_id == "ha-hq-v8-low-score":
                cand_key = f"ha-hq-v8-low-score-{run_id}-{assumption.steward_decision.lower()}"
                if cand_key not in existing_ha_keys:
                    rev_key = cand_key
            elif assumption.assumption_id not in existing_assumptions:
                rev_key = f"{assumption.assumption_id}-{uuid.uuid4().hex[:6]}"
            if rev_key is not None:
                existing_ha_keys.add(rev_key)
                writes.append(
                    make_json_write_op(
                        revision_id=f"hor-{rev_key}-{uuid.uuid4().hex[:6]}",
                        kind=ArtifactKind.HORIZON_ASSUMPTION,
                        key=rev_key,
                        wave_id=eff_wave_id,
                        run_id=run_id,
                        payload=assumption,
                        metadata=RevisionMetadata(
                            actor="human",
                            reason=f"Horizon {assumption.brk_code}: {assumption.steward_decision}",
                        ),
                    )
                )

        existing_props = {
            p.proposal_id
            for _, p in list_revision_models(
                project_service, project_id, "ontology_proposal", OntologyProposalSpec
            )
        }
        for prop in result.ontology_proposals:
            if prop.proposal_id not in existing_props:
                reason = f"Step 6 CEGAR proposal {prop.proposal_id} (wave {result.wave_number})"
                writes.append(
                    make_json_write_op(
                        revision_id=f"prop-{prop.proposal_id}-{uuid.uuid4().hex[:6]}",
                        kind=ArtifactKind.ONTOLOGY_PROPOSAL,
                        key=prop.proposal_id,
                        wave_id=eff_wave_id,
                        run_id=run_id,
                        parent_rev_id=ontology_rev_id,
                        payload=prop,
                        metadata=RevisionMetadata(
                            actor="agent",
                            reason=reason,
                            base_revision_id=ontology_rev_id,
                        ),
                    )
                )

        if result.certified_ir is not None and result.status in ("CERTIFIED", "CERTIFIED_FAST"):
            if target_wave is None:
                raise OpenDVError(
                    f"Project '{project_id}' has no OPEN wave for Vault IR persistence.",
                    error_code=ErrorCode.VERIFICATION_GATE_FAILED,
                    context={"project_id": project_id, "reason": "no_open_wave"},
                )
            prov = compute_wave_input_provenance(
                project_service,
                view,
                target_wave.wave_id,
                pending_writes=writes,
            )
            active_ir_rev = _active_rev_for_key(
                project_service, project_id, ArtifactKind.VAULT_IR, "default"
            )
            prior_ir_rev = (
                active_ir_rev
                if active_ir_rev is not None
                else (target_wave.active_vault_ir_rev_id or view.active_vault_ir_rev_id)
            )
            expected_revs[f"{ArtifactKind.VAULT_IR}:default"] = active_ir_rev
            wave_rev_id = f"wave-{result.wave_number}-{uuid.uuid4().hex[:8]}"
            ir_payload = result.certified_ir.model_dump(mode="json")
            writes.append(
                ArtifactWriteOp(
                    revision_id=wave_rev_id,
                    kind=ArtifactKind.VAULT_IR,
                    key="default",
                    wave_id=target_wave.wave_id,
                    run_id=run_id,
                    parent_rev_id=prior_ir_rev,
                    content_sha256=sha256_jcs(ir_payload),
                    payload=ir_payload,
                    input_provenance=prov,
                    metadata=RevisionMetadata(
                        actor="agent",
                        reason=f"Step 6 CEGAR {result.status} ({policy}) wave {result.wave_number}",
                        base_revision_id=ontology_rev_id,
                    ),
                    deactivate_prior_active=True,
                )
            )

            lock_rev_id: str | None = None
            if result.evolution_lock is not None:
                prior_lock_rev = _active_rev_for_key(
                    project_service, project_id, ArtifactKind.EVOLUTION_LOCK, "default"
                )
                expected_revs[f"{ArtifactKind.EVOLUTION_LOCK}:default"] = prior_lock_rev
                lock_rev_id = f"lock-{result.wave_number}-{uuid.uuid4().hex[:8]}"
                writes.append(
                    make_json_write_op(
                        revision_id=lock_rev_id,
                        kind=ArtifactKind.EVOLUTION_LOCK,
                        key="default",
                        wave_id=target_wave.wave_id,
                        run_id=run_id,
                        parent_rev_id=prior_lock_rev,
                        payload=result.evolution_lock,
                        metadata=RevisionMetadata(
                            actor="agent",
                            reason=f"Wave {result.wave_number} evolution locks",
                            base_revision_id=wave_rev_id,
                        ),
                    )
                )

            wm_kwargs: dict[str, object] = {
                "action": "update",
                "wave_id": target_wave.wave_id,
                "certification_status": result.status,
                "active_vault_ir_rev_id": wave_rev_id,
            }
            if lock_rev_id is not None:
                wm_kwargs["evolution_lock_rev_id"] = lock_rev_id
            wave_mutations.append(WaveMutation(**wm_kwargs))  # type: ignore[arg-type]

        audit_records = [
            AuditLogRecord(
                event_type="STEP6_CEGAR_OUTCOME",
                actor="agent",
                step="step6",
                summary=f"Step 6 CEGAR ended with {result.status} (wave={result.wave_number}).",
                details={
                    "run_id": run_id,
                    "status": result.status,
                    "wave_number": result.wave_number,
                    "attempts_used": result.attempts_used,
                    "energy_e": result.final_energy_e,
                },
            )
        ]
        conflict_sigs: set[tuple[str, str, str, str]] = set()
        conflict_decision_ids: set[str] = set()
        if result.verifier_report is not None:
            for diag in result.verifier_report.all_diagnostics:
                if diag.conflicting_decision_ids:
                    conflict_sigs.add((diag.gate, diag.rule_id, diag.entity_name, diag.message))
                    conflict_decision_ids.update(diag.conflicting_decision_ids)
        if conflict_sigs:
            audit_records.append(
                AuditLogRecord(
                    event_type="DECISION_GATE_CONFLICT_DETECTED",
                    actor="system",
                    step="step6",
                    summary=(
                        f"Detected {len(conflict_sigs)} gate diagnostic conflict(s) across "
                        f"{len(conflict_decision_ids)} active modeling decision(s)."
                    ),
                    details={
                        "run_id": run_id,
                        "wave_number": result.wave_number,
                        "status": result.status,
                        "conflict_count": len(conflict_sigs),
                        "decision_count": len(conflict_decision_ids),
                    },
                )
            )
        commit_wave_artifacts(
            project_service,
            view,
            wave_mutations=wave_mutations,
            artifact_writes=writes,
            expected_revisions=expected_revs,
            audit_records=audit_records,
            holder_run_id=holder_run_id,
            expected_lease_epoch=expected_lease_epoch,
        )
    save_cegar_result(
        runtime_store, project_id, run_id, result, project_service=project_service
    )

    pending = (
        list(result.checkpoint.pending_questions)
        if result.checkpoint is not None
        else list(result.pending_questions)
    )
    phase_map: dict[ModelingStatus, str] = {
        "CERTIFIED": "wave_certified",
        "CERTIFIED_FAST": "wave_certified_fast",
        "HOLD_CHECKPOINTED": "steward_hold",
        "UNCERTIFIED_DRAFT": "uncertified_draft",
        "FAILED": "failed",
    }
    state = RunStateResp(
        run_id=run_id,
        project_id=project_id,
        step="step6",
        status=run_status,
        policy=policy,
        phase=phase_map[result.status],
        attempt=result.attempts_used,
        budget_turns_used=result.turns_used,
        budget_tokens_used=result.tokens_used,
        effective_max_turns=budget.max_turns,
        effective_max_tokens=budget.max_tokens,
        effective_timeout_seconds=budget.timeout_seconds,
        pending_questions=pending,
        last_seq=result.last_seq,
    )
    if defer_terminal_state:
        return state
    record_run_state(runtime_store, project_id, state)
    return load_latest_run_state(runtime_store, project_id, run_id)


def resolve_pre_steer_fallback(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    run_id: str,
    prior_res: DVModelingResult | None,
    checkpoint: RunCheckpointRecord | None,
    *,
    revert_requested: bool,
) -> tuple[DraftVaultIR | None, CertifiedVaultIR | None]:
    """Resolve pre-steer DraftVaultIR and CertifiedVaultIR from attempts or wave history."""
    fb_ref = checkpoint.pre_steer_fallback_ref if checkpoint is not None else None
    if fb_ref is None and prior_res is not None:
        raw_ref = prior_res.telemetry.get("pre_steer_fallback_ref")
        fb_ref = raw_ref if isinstance(raw_ref, str) else None
    target_sha = (
        fb_ref.removeprefix("sha256:")
        if isinstance(fb_ref, str) and fb_ref.startswith("sha256:")
        else None
    )

    fb_draft: DraftVaultIR | None = None
    fb_cert: CertifiedVaultIR | None = None
    if target_sha:
        attempts = list(prior_res.attempts) if prior_res is not None else []
        with contextlib.suppress(OpenDVError):
            attempts.extend(
                list_run_attempts(
                    runtime_store, project_id, run_id, project_service=project_service
                )
            )
        for snap in attempts:
            if snap.ir_sha256 == target_sha:
                hydrated = hydrate_attempt_snapshot(
                    snap, runtime_store, project_id, project_service=project_service
                )
                fb_draft = hydrated.draft_ir
                if fb_draft is not None:
                    break
        if (
            prior_res is not None
            and prior_res.certified_ir is not None
            and sha256_jcs(prior_res.certified_ir.model_dump(mode="json")) == target_sha
        ):
            fb_cert = prior_res.certified_ir
        if fb_cert is None:
            for art in reversed(
                list_all_project_artifacts(
                    project_service,
                    project_id,
                    kind=ArtifactKind.VAULT_IR,
                    is_active_only=False,
                    include_payload=True,
                )
            ):
                if isinstance(art.payload, dict) and sha256_jcs(art.payload) == target_sha:
                    fb_cert = CertifiedVaultIR.model_validate(art.payload)
                    break

    if revert_requested and fb_draft is None and fb_cert is None and prior_res is not None:
        fb_draft = prior_res.draft_ir
        fb_cert = prior_res.certified_ir
    return fb_draft, fb_cert


__all__ = [
    "compute_wave_input_provenance",
    "load_cegar_result",
    "map_cegar_status_to_run_status",
    "persist_cegar_result",
    "resolve_evolution_lock_for_wave",
    "resolve_pre_steer_fallback",
    "save_cegar_result",
    "save_horizon_assumption_revision",
]

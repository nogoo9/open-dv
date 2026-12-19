"""Wave-scoped Vault IR reading, deterministic verification, and Steward waiver commits."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Sequence
from pathlib import Path

from opendv.modeling._interrupt_policy import attach_conflicting_decision_ids
from opendv.models.diagnostics import AntiPatternJustification
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import AuditLogRecord
from opendv.models.json_hasher import sha256_jcs
from opendv.models.modeling_decisions import ProjectModelingDecision
from opendv.models.project import RevisionMetadata
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactWriteOp,
    ProjectView,
    WaveMutation,
    WaveRecord,
)
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.wire_dtos_vault import VaultVerifyResp, WaiverSubmitReq
from opendv.project.core.service import ProjectService
from opendv.project.core.waves import utc_now_iso
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._wave_doc_resolve import resolve_sealed_wave_pin
from opendv.service.parsing_svc import ParsingService
from opendv.service.secrets import KeyringSecretStore
from opendv.service.workflows._discovery_wave_ops import (
    make_json_write_op,
    resolve_governed_write_wave,
    resolve_wave_record,
)
from opendv.service.workflows._vault_decisions import load_effective_active_decisions
from opendv.service.workflows._vault_helpers import load_verifier_inputs_for_scaling
from opendv.service.workflows._vault_provenance import (
    commit_wave_artifacts,
    compute_wave_input_provenance,
)
from opendv.storage.prover.duckdb_prover import DuckDbProverAdapter
from opendv.verifier import VerifierReport, run_v1_to_v6_gates
from opendv.verifier._v25_conf_rules import (
    raise_for_conformance_diagnostics,
    verify_v5_conformance,
)


def resolve_target_wave_for_vault_read(
    project_service: ProjectService,
    project_id: str,
    wave_id: str | None = None,
) -> tuple[ProjectView, WaveRecord | None]:
    """Resolve wave for Vault read/verify (explicit wave -> open wave w/ IR -> latest sealed)."""
    view = project_service.get_project_view(project_id)
    if wave_id is not None:
        return view, resolve_wave_record(view, wave_id)
    open_wave = resolve_wave_record(view, view.open_wave_id) if view.open_wave_id else None
    if open_wave is not None and open_wave.active_vault_ir_rev_id is not None:
        return view, open_wave
    sealed_wave = (
        resolve_wave_record(view, view.latest_sealed_wave_id)
        if view.latest_sealed_wave_id
        else None
    )
    if sealed_wave is not None and sealed_wave.active_vault_ir_rev_id is not None:
        return view, sealed_wave
    return view, open_wave or sealed_wave


def get_vault_ir_for_wave(
    project_service: ProjectService,
    project_id: str,
    *,
    wave_id: str | None = None,
) -> CertifiedVaultIR:
    """Load CertifiedVaultIR for wave_id (keeping stale open-wave IR readable)."""
    _, _, ir = _load_vault_ir_with_digest(project_service, project_id, wave_id=wave_id)
    return ir


def _load_vault_ir_with_digest(
    project_service: ProjectService,
    project_id: str,
    *,
    wave_id: str | None = None,
) -> tuple[WaveRecord | None, str, CertifiedVaultIR]:
    view, target_wave = resolve_target_wave_for_vault_read(project_service, project_id, wave_id)
    rev_id: str | None = target_wave.active_vault_ir_rev_id if target_wave is not None else None
    if rev_id is None and target_wave is not None and target_wave.status == "SEALED":
        pin = resolve_sealed_wave_pin(
            project_service, project_id, target_wave.wave_id, role="vault_ir"
        )
        rev_id = pin.revision_id if pin is not None else None
    if rev_id is None and wave_id is None:
        rev_id = view.active_vault_ir_rev_id
    if rev_id is None:
        raise OpenDVError(
            f"Project '{project_id}' has no active certified Vault IR.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    env = project_service.get_artifact(project_id, revision_id=rev_id, include_payload=True)
    return target_wave, env.content_sha256, CertifiedVaultIR.model_validate(env.payload)


def verify_vault_for_wave(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    workspace_root: Path,
    project_id: str,
    *,
    wave_id: str | None = None,
    secret_store: KeyringSecretStore | None = None,
    parsing_service: ParsingService | None = None,
) -> VaultVerifyResp:
    """Run deterministic V1-V6 + V6b verification, gating stale open-wave IR."""
    _view, target_wave = resolve_target_wave_for_vault_read(project_service, project_id, wave_id)
    if (
        target_wave is not None
        and target_wave.status == "OPEN"
        and target_wave.active_vault_ir_rev_id is not None
        and target_wave.certification_status is None
    ):
        raise OpenDVError(
            f"Open wave '{target_wave.wave_id}' has stale Vault IR after input drift; "
            "rebuild before verifying.",
            error_code=ErrorCode.VERIFICATION_GATE_FAILED,
            context={"wave_id": target_wave.wave_id, "reason": "stale_open_wave_ir"},
        )
    eff_wave_id = target_wave.wave_id if target_wave is not None else wave_id
    _, ir_sha256, ir = _load_vault_ir_with_digest(project_service, project_id, wave_id=eff_wave_id)
    bundle = load_verifier_inputs_for_scaling(
        project_service,
        runtime_store,
        workspace_root,
        project_id,
        wave_id=eff_wave_id,
        secret_store=secret_store,
        parsing_service=parsing_service,
    )
    active_decisions = load_effective_active_decisions(
        project_service, project_id, wave_id=eff_wave_id
    )
    ctx = bundle.ctx.model_copy(update={"active_modeling_decisions": tuple(active_decisions)})
    report: VerifierReport = run_v1_to_v6_gates(
        ir,
        ctx,
        prover=DuckDbProverAdapter(),
        include_v6b=True,
        proving_row_store=bundle.proving_row_store,
    )
    attach_conflicting_decision_ids(
        report, ir, ontology=ctx.ontology, active_decisions=active_decisions
    )
    if eff_wave_id is not None:
        runtime_store.upsert_verify_receipt(
            project_id,
            wave_id=eff_wave_id,
            ir_sha256=ir_sha256,
            report_json=report.model_dump_json(),
        )
    return VaultVerifyResp(passed=report.passed, diagnostics=report.all_diagnostics)


def _build_waiver_write_op(
    project_id: str,
    wave_id: str,
    base_ir_rev_id: str | None,
    req: WaiverSubmitReq,
) -> tuple[AntiPatternJustification, ArtifactWriteOp]:
    digest = hashlib.sha256(
        f"{project_id}:{req.rule_id}:{req.entity_name}:{req.rationale}".encode()
    ).hexdigest()[:8]
    waiver_id = f"WAIV-{digest}"
    linked_ids = list(dict.fromkeys(d.strip() for d in req.linked_decision_ids if d.strip()))
    just = AntiPatternJustification(
        waiver_id=waiver_id,
        rule_id=req.rule_id,
        entity_name=req.entity_name,
        rationale=req.rationale,
        actor="human",
        reviewed_by_v7=True,
        linked_decision_ids=linked_ids,
    )
    payload = just.model_dump(mode="json")
    op = ArtifactWriteOp(
        revision_id=f"vwaiv-{waiver_id}-{uuid.uuid4().hex[:6]}",
        kind=ArtifactKind.VAULT_WAIVER,
        key=f"{waiver_id}-{uuid.uuid4().hex[:6]}",
        wave_id=wave_id,
        parent_rev_id=base_ir_rev_id,
        content_sha256=sha256_jcs(payload),
        payload=payload,
        metadata=RevisionMetadata(
            actor="human",
            reason=req.rationale,
            base_revision_id=base_ir_rev_id,
            is_waiver_signed=True,
            waiver_rationale=req.rationale,
        ),
        deactivate_prior_active=False,
    )
    return just, op


def _commit_waivers_atomic(
    project_service: ProjectService,
    project_id: str,
    waivers: Sequence[WaiverSubmitReq],
    *,
    wave_id: str | None = None,
    require_ir: bool = False,
    reject_stale_ir: bool = False,
) -> tuple[str, list[AntiPatternJustification]]:
    with project_service.project_lock(project_id):
        view = project_service.get_project_view(project_id)
        eff_wave_id, _, _ = resolve_governed_write_wave(
            project_service,
            view,
            requested_wave_id=wave_id,
            allow_auto_open=False,
        )
        target_wave = next(w for w in view.waves if w.wave_id == eff_wave_id)
        ir_rev_id = target_wave.active_vault_ir_rev_id
        if require_ir and ir_rev_id is None:
            raise OpenDVError(
                f"Wave '{eff_wave_id}' has no active certified Vault IR.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        if (
            reject_stale_ir
            and target_wave.status == "OPEN"
            and ir_rev_id is not None
            and target_wave.certification_status is None
        ):
            raise OpenDVError(
                f"Open wave '{target_wave.wave_id}' has stale Vault IR after input drift; "
                "rebuild before verifying.",
                error_code=ErrorCode.VERIFICATION_GATE_FAILED,
                context={"wave_id": target_wave.wave_id, "reason": "stale_open_wave_ir"},
            )

        writes: list[ArtifactWriteOp] = []
        justs: list[AntiPatternJustification] = []
        for w in waivers:
            just, w_op = _build_waiver_write_op(project_id, eff_wave_id, ir_rev_id, w)
            justs.append(just)
            writes.append(w_op)

        wave_mutations: list[WaveMutation] = []
        expected_revs: dict[str, str | None] = {}
        waivers_by_decision: dict[str, list[str]] = {}
        for just in justs:
            for did in just.linked_decision_ids:
                bucket = waivers_by_decision.setdefault(did, [])
                if just.waiver_id not in bucket:
                    bucket.append(just.waiver_id)
        if waivers_by_decision:
            now_iso = utc_now_iso()
            for did, new_wids in waivers_by_decision.items():
                dec_env = project_service.get_artifact(
                    project_id, kind=ArtifactKind.MODELING_DECISION, key=did, include_payload=True
                )
                dec = ProjectModelingDecision.model_validate(dec_env.payload)
                if dec.status != "ACTIVE":
                    raise OpenDVError(
                        f"Modeling decision '{did}' is '{dec.status}' and cannot link waivers.",
                        error_code=ErrorCode.REVISION_CONFLICT,
                        context={"decision_id": did, "status": dec.status},
                    )
                merged_wids = list(dict.fromkeys([*dec.linked_waiver_ids, *new_wids]))
                if merged_wids != dec.linked_waiver_ids:
                    updated_dec = dec.model_copy(
                        update={"linked_waiver_ids": merged_wids, "updated_at": now_iso}
                    )
                    writes.append(
                        make_json_write_op(
                            revision_id=f"mdec-{did}-{uuid.uuid4().hex[:6]}",
                            kind=ArtifactKind.MODELING_DECISION,
                            key=did,
                            wave_id=eff_wave_id,
                            parent_rev_id=dec_env.revision_id,
                            payload=updated_dec,
                            metadata=RevisionMetadata(
                                actor="human",
                                reason=f"Linked V6b waiver(s) {', '.join(new_wids)}",
                                base_revision_id=dec_env.revision_id,
                            ),
                        )
                    )
                    expected_revs[f"{ArtifactKind.MODELING_DECISION}:{did}"] = dec_env.revision_id

        if ir_rev_id is not None:
            ir_env = project_service.get_artifact(
                project_id, revision_id=ir_rev_id, include_payload=True
            )
            ir = CertifiedVaultIR.model_validate(ir_env.payload)
            existing = list(ir.justifications)
            for just in justs:
                existing = [
                    j
                    for j in existing
                    if not (j.rule_id == just.rule_id and j.entity_name == just.entity_name)
                ]
                existing.append(just)
            updated_ir = ir.model_copy(update={"justifications": existing})
            prov = compute_wave_input_provenance(
                project_service,
                view,
                eff_wave_id,
                pending_writes=writes,
            )
            next_rev = f"wave-{ir.wave_number}-waived-{uuid.uuid4().hex[:6]}"
            ir_payload = updated_ir.model_dump(mode="json")
            expected_revs[f"{ArtifactKind.VAULT_IR}:{ir_env.key}"] = ir_env.revision_id
            writes.append(
                ArtifactWriteOp(
                    revision_id=next_rev,
                    kind=ArtifactKind.VAULT_IR,
                    key=ir_env.key,
                    wave_id=eff_wave_id,
                    parent_rev_id=ir_env.revision_id,
                    content_sha256=sha256_jcs(ir_payload),
                    payload=ir_payload,
                    input_provenance=prov,
                    metadata=RevisionMetadata(
                        actor="human",
                        reason="Applied Steward V6b waiver(s)",
                        base_revision_id=ir_env.revision_id,
                        is_waiver_signed=True,
                    ),
                    deactivate_prior_active=True,
                )
            )
            wave_mutations.append(
                WaveMutation(
                    action="update",
                    wave_id=eff_wave_id,
                    active_vault_ir_rev_id=next_rev,
                )
            )

        commit_wave_artifacts(
            project_service,
            view,
            wave_mutations=wave_mutations,
            artifact_writes=writes,
            expected_revisions=expected_revs,
            audit_records=[
                AuditLogRecord(
                    event_type="VAULT_WAIVER_APPLIED",
                    actor="human",
                    step="step6",
                    summary=f"Recorded {len(justs)} Steward V6b waiver(s) on '{eff_wave_id}'.",
                    details={"wave_id": eff_wave_id, "waiver_count": len(justs)},
                )
            ],
        )
        return eff_wave_id, justs


def submit_vault_waiver_op(
    project_service: ProjectService,
    project_id: str,
    req: WaiverSubmitReq,
    *,
    wave_id: str | None = None,
) -> AntiPatternJustification:
    """Record a single V6b waiver on the open wave (fail 422 if post-seal, 409 if sealed)."""
    _, justs = _commit_waivers_atomic(
        project_service,
        project_id,
        [req],
        wave_id=wave_id,
        require_ir=False,
        reject_stale_ir=True,
    )
    return justs[0]


def _preflight_conformance_before_waiver(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    workspace_root: Path,
    project_id: str,
    *,
    wave_id: str | None = None,
    secret_store: KeyringSecretStore | None = None,
    parsing_service: ParsingService | None = None,
) -> None:
    """Reject superseded mounted epochs (DV-CONF-004 -> 409) before mutating SQLite."""
    view = project_service.get_project_view(project_id)
    eff_wave_id, _, _ = resolve_governed_write_wave(
        project_service, view, requested_wave_id=wave_id, allow_auto_open=False
    )
    target_wave = next(w for w in view.waves if w.wave_id == eff_wave_id)
    if (
        target_wave.status != "OPEN"
        or target_wave.active_vault_ir_rev_id is None
        or target_wave.certification_status is None
    ):
        return
    _, _, ir = _load_vault_ir_with_digest(project_service, project_id, wave_id=eff_wave_id)
    bundle = load_verifier_inputs_for_scaling(
        project_service,
        runtime_store,
        workspace_root,
        project_id,
        wave_id=eff_wave_id,
        secret_store=secret_store,
        parsing_service=parsing_service,
    )
    conf_diags = verify_v5_conformance(
        ir,
        conformance_pack=bundle.ctx.conformance_pack,
        mounted_contracts=bundle.ctx.mounted_contracts,
        logical_ports=bundle.ctx.logical_ports,
        locks=bundle.ctx.evolution_locks,
        prior_ir=bundle.ctx.prior_certified_ir,
    )
    raise_for_conformance_diagnostics(conf_diags, include_contract_violations=False)


def apply_vault_waivers_op(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    workspace_root: Path,
    project_id: str,
    waivers: Sequence[WaiverSubmitReq],
    *,
    wave_id: str | None = None,
    secret_store: KeyringSecretStore | None = None,
    parsing_service: ParsingService | None = None,
) -> VaultVerifyResp:
    """Apply V6b waivers onto open wave Vault IR with InputProvenance and re-verify."""
    _preflight_conformance_before_waiver(
        project_service,
        runtime_store,
        workspace_root,
        project_id,
        wave_id=wave_id,
        secret_store=secret_store,
        parsing_service=parsing_service,
    )
    eff_wave_id, _ = _commit_waivers_atomic(
        project_service,
        project_id,
        waivers,
        wave_id=wave_id,
        require_ir=True,
        reject_stale_ir=True,
    )
    return verify_vault_for_wave(
        project_service,
        runtime_store,
        workspace_root,
        project_id,
        wave_id=eff_wave_id,
        secret_store=secret_store,
        parsing_service=parsing_service,
    )


__all__ = [
    "apply_vault_waivers_op",
    "get_vault_ir_for_wave",
    "resolve_target_wave_for_vault_read",
    "submit_vault_waiver_op",
    "verify_vault_for_wave",
]

"""Wave provenance, evolution lock resolution, and fenced changeset commit helpers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from opendv.models.events import AuditLogRecord
from opendv.models.project import EvolutionLockSpec
from opendv.models.project_spi import (
    ARTIFACT_KIND_POLICIES,
    ArtifactEnvelope,
    ArtifactKind,
    ArtifactWriteOp,
    CommitResult,
    InputProvenance,
    ProjectChangeSet,
    ProjectView,
    WaveMutation,
    WaveRecord,
)
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.project.core.service import ProjectService
from opendv.project.core.waves import build_input_provenance, utc_now_iso
from opendv.service._mcp_ports import list_all_project_artifacts
from opendv.service._wave_doc_resolve import resolve_sealed_wave_pin
from opendv.verifier import build_evolution_lock_from_certified


def resolve_evolution_lock_for_wave(
    project_service: ProjectService,
    project_id: str,
    wave_id: str | None,
    prior_ir: CertifiedVaultIR | None,
) -> EvolutionLockSpec | None:
    """Resolve EvolutionLockSpec from WaveRecord.evolution_lock_rev_id, sealed pin, or IR."""
    if wave_id is None and prior_ir is None:
        return None
    view = project_service.get_project_view(project_id)
    wave: WaveRecord | None = None
    if wave_id is not None:
        wave = next(
            (w for w in view.waves if w.wave_id == wave_id or w.active_vault_ir_rev_id == wave_id),
            None,
        )
    if wave is None and prior_ir is not None:
        wave = next((w for w in view.waves if w.wave_number == prior_ir.wave_number), None)
    if wave is not None:
        if wave.evolution_lock_rev_id is not None:
            env = project_service.get_artifact(
                project_id, revision_id=wave.evolution_lock_rev_id, include_payload=True
            )
            if env.payload is not None:
                return EvolutionLockSpec.model_validate(env.payload)
        if wave.status == "SEALED":
            pin = resolve_sealed_wave_pin(
                project_service, project_id, wave.wave_id, role="evolution_lock"
            )
            if pin is not None:
                env = project_service.get_artifact(
                    project_id, revision_id=pin.revision_id, include_payload=True
                )
                if env.payload is not None:
                    return EvolutionLockSpec.model_validate(env.payload)

    if prior_ir is not None:
        lock_arts = list_all_project_artifacts(
            project_service,
            project_id,
            kind=ArtifactKind.EVOLUTION_LOCK,
            is_active_only=False,
            include_payload=True,
        )
        by_wave = next(
            (
                art
                for art in reversed(lock_arts)
                if isinstance(art.payload, dict)
                and art.payload.get("wave_number") == prior_ir.wave_number
            ),
            None,
        )
        if by_wave is not None and by_wave.payload is not None:
            return EvolutionLockSpec.model_validate(by_wave.payload)
        return build_evolution_lock_from_certified(prior_ir)
    return None


def compute_wave_input_provenance(
    project_service: ProjectService,
    view: ProjectView,
    target_wave_id: str,
    *,
    pending_writes: Sequence[ArtifactWriteOp] = (),
) -> InputProvenance:
    """Compute InputProvenance for target_wave_id including pending same-changeset writes."""
    all_meta = list_all_project_artifacts(
        project_service, view.project_id, is_active_only=False, include_payload=False
    )
    has_ocr = any(a.kind == ArtifactKind.OCR_RECEIPT for a in all_meta)
    need_payload_ids = {
        a.revision_id
        for a in all_meta
        if a.kind == ArtifactKind.OCR_RECEIPT
        or (
            a.is_active
            and (
                a.kind in (ArtifactKind.MODELING_DECISION, ArtifactKind.PROJECT_GLOSSARY)
                or (has_ocr and a.kind == ArtifactKind.DOCUMENT_MAP)
            )
        )
    }
    # Hydrate only the active/receipt kinds inspected by build_input_provenance();
    # historical VAULT_IR/SOURCE_PROFILE/ONTOLOGY blobs stay unhydrated across waves.
    all_arts = [
        project_service.get_artifact(
            view.project_id, revision_id=a.revision_id, include_payload=True
        )
        if a.revision_id in need_payload_ids
        else a
        for a in all_meta
    ]
    now_iso = utc_now_iso()
    pending_envs: list[ArtifactEnvelope] = []
    for op in pending_writes:
        policy = ARTIFACT_KIND_POLICIES[op.kind]
        pending_envs.append(
            ArtifactEnvelope(
                revision_id=op.revision_id,
                kind=op.kind,
                key=op.key,
                wave_id=op.wave_id,
                run_id=op.run_id,
                parent_rev_id=op.parent_rev_id,
                content_sha256=op.content_sha256,
                payload=dict(op.payload) if op.payload is not None else None,
                input_provenance=op.input_provenance,
                metadata=op.metadata,
                is_active=policy.mutability != "append_only",
                created_at=now_iso,
            )
        )
    superseded_keys = {
        (op.kind, op.key)
        for op in pending_writes
        if (
            op.deactivate_prior_active
            and ARTIFACT_KIND_POLICIES[op.kind].mutability != "append_only"
        )
    }
    active_arts = [
        a for a in all_arts if a.is_active and (a.kind, a.key) not in superseded_keys
    ] + [e for e in pending_envs if e.is_active]
    wave_arts = [
        a
        for a in (*all_arts, *pending_envs)
        if a.wave_id == target_wave_id
        or (
            a.wave_id is None
            and a.kind in (ArtifactKind.VAULT_WAIVER, ArtifactKind.ONTOLOGY_WAIVER)
        )
    ]
    ocr_rcpts = [a for a in all_arts if a.kind == ArtifactKind.OCR_RECEIPT]
    return build_input_provenance(
        view,
        active_artifacts=active_arts,
        wave_artifacts=wave_arts,
        ocr_receipts=ocr_rcpts,
        target_wave_id=target_wave_id,
    )


def commit_wave_artifacts(
    project_service: ProjectService,
    view: ProjectView,
    *,
    wave_mutations: Sequence[WaveMutation] = (),
    artifact_writes: Sequence[ArtifactWriteOp] = (),
    expected_revisions: Mapping[str, str | None] | None = None,
    audit_records: Sequence[AuditLogRecord] = (),
    holder_run_id: str | None = None,
    expected_lease_epoch: int | None = None,
) -> CommitResult:
    """Commit wave-scoped artifact writes, mutations, and audit records under fence epoch."""
    required_epoch = (
        expected_lease_epoch if expected_lease_epoch is not None else view.lease_fence_epoch
    )
    return project_service.commit_changeset(
        ProjectChangeSet(
            project_id=view.project_id,
            required_lease_epoch=required_epoch,
            wave_mutations=list(wave_mutations),
            artifact_writes=list(artifact_writes),
            expected_revisions=dict(expected_revisions or {}),
        ),
        audit_records=list(audit_records),
        holder_run_id=holder_run_id,
    )


__all__ = [
    "commit_wave_artifacts",
    "compute_wave_input_provenance",
    "resolve_evolution_lock_for_wave",
]

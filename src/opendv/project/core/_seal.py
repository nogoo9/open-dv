"""Wave sealing and project verification orchestration helpers for `ProjectService`."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence

from opendv.models._security_guards import ARCHIVE_STREAM_CHUNK_BYTES
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.json_hasher import CanonicalizationError, sha256_jcs
from opendv.models.project import ActorKind
from opendv.models.project_spi import (
    ARTIFACT_KIND_POLICIES,
    ArtifactEnvelope,
    ArtifactKind,
    ArtifactWriteOp,
    CommitResult,
    InputProvenance,
    ProjectChangeSet,
    ProjectVerifyReport,
    ProjectView,
    WaveMutation,
    WavePinOp,
    WaveSealResp,
)
from opendv.project.core._leases import (
    enrich_job_active_error,
    preflight_commit_fencing,
    preflight_seal_fencing,
)
from opendv.project.core._policies import (
    audit_records_to_write_ops,
    build_derived_heads_and_mutations,
    validate_sealed_wave_and_source_guards,
)
from opendv.project.core.waves import (
    build_input_provenance,
    build_seal_audit_record,
    build_seal_head_update,
    collect_seal_pins,
    utc_now_iso,
    verify_seal_provenance,
)
from opendv.project.core.waves import open_next_wave_if_needed as compute_next_wave_open
from opendv.project.spi import ProjectStore, RuntimeCoordinationStore


def list_all_artifacts(
    project_store: ProjectStore,
    project_id: str,
    *,
    kind: ArtifactKind | None = None,
    wave_id: str | None = None,
    is_active_only: bool = False,
    include_payload: bool = False,
) -> list[ArtifactEnvelope]:
    """Drain paginated `list_artifacts` into a complete list for internal policies."""
    collected: list[ArtifactEnvelope] = []
    cursor: str | None = None
    while True:
        page = project_store.list_artifacts(
            project_id,
            kind=kind,
            wave_id=wave_id,
            is_active_only=is_active_only,
            cursor=cursor,
            limit=200,
            include_payload=include_payload,
        )
        collected.extend(page.items)
        if page.next_cursor is None:
            break
        cursor = page.next_cursor
    return collected


def seal_wave_under_lock(
    project_store: ProjectStore,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    *,
    wave_id: str | None,
    actor: ActorKind,
    expected_provenance: InputProvenance | None,
    release_lease_key: str | None,
    holder_run_id: str | None,
) -> WaveSealResp:
    """Execute certified wave sealing under `<project_id>.lock`."""
    if wave_id is not None and not wave_id.strip():
        raise OpenDVError(
            "wave_id must not be blank.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            context={"wave_id": wave_id},
        )
    view = project_store.get_project_view(project_id)
    target_id = view.open_wave_id if wave_id is None else wave_id
    if target_id is None:
        raise OpenDVError(
            f"Project '{project_id}' has no OPEN wave to seal.",
            error_code=ErrorCode.WAVE_SEALED,
            context={"project_id": project_id, "reason": "no_open_wave"},
        )
    target_wave = next((w for w in view.waves if w.wave_id == target_id), None)
    if target_wave is None:
        raise OpenDVError(
            f"Wave '{target_id}' not found in project '{project_id}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    if target_wave.status == "SEALED":
        raise OpenDVError(
            f"Wave '{target_id}' is already SEALED.",
            error_code=ErrorCode.WAVE_SEALED,
            context={"wave_id": target_id},
        )
    if (
        target_wave.certification_status != "CERTIFIED"
        or target_wave.active_vault_ir_rev_id is None
    ):
        raise OpenDVError(
            f"Wave '{target_id}' must be CERTIFIED with a built vault IR before sealing.",
            error_code=ErrorCode.VERIFICATION_GATE_FAILED,
            context={"wave_id": target_id},
        )

    ir_env = project_store.get_artifact(
        project_id, revision_id=target_wave.active_vault_ir_rev_id
    )
    if ir_env.input_provenance is None:
        raise OpenDVError(
            f"Vault IR '{ir_env.revision_id}' lacks InputProvenance required for sealing.",
            error_code=ErrorCode.VERIFICATION_GATE_FAILED,
            context={"wave_id": target_id, "revision_id": ir_env.revision_id},
        )

    active_artifacts = list_all_artifacts(project_store, project_id, is_active_only=True)
    wave_specific = list_all_artifacts(project_store, project_id, wave_id=target_id)
    null_waivers = [
        art
        for kind in (ArtifactKind.VAULT_WAIVER, ArtifactKind.ONTOLOGY_WAIVER)
        for art in list_all_artifacts(project_store, project_id, kind=kind)
        if art.wave_id is None
    ]
    seen_wave_revs: set[str] = set()
    wave_artifacts: list[ArtifactEnvelope] = []
    for art in (*wave_specific, *null_waivers):
        if art.revision_id not in seen_wave_revs:
            seen_wave_revs.add(art.revision_id)
            wave_artifacts.append(art)
    ocr_receipts = list_all_artifacts(
        project_store, project_id, kind=ArtifactKind.OCR_RECEIPT, include_payload=True
    )
    doc_maps = list_all_artifacts(
        project_store,
        project_id,
        kind=ArtifactKind.DOCUMENT_MAP,
        is_active_only=True,
        include_payload=True,
    )
    glossaries = list_all_artifacts(
        project_store,
        project_id,
        kind=ArtifactKind.PROJECT_GLOSSARY,
        is_active_only=True,
        include_payload=True,
    )
    modeling_decisions = list_all_artifacts(
        project_store,
        project_id,
        kind=ArtifactKind.MODELING_DECISION,
        is_active_only=True,
        include_payload=True,
    )
    conformance_snaps = list_all_artifacts(
        project_store,
        project_id,
        kind=ArtifactKind.CONFORMANCE_SNAPSHOT,
        is_active_only=True,
        include_payload=True,
    )
    mounted_contracts = list_all_artifacts(
        project_store,
        project_id,
        kind=ArtifactKind.MOUNTED_CONTRACT,
        is_active_only=True,
        include_payload=True,
    )
    for conf_art in (*conformance_snaps, *mounted_contracts):
        if conf_art.payload is None or sha256_jcs(conf_art.payload) != conf_art.content_sha256:
            raise OpenDVError(
                f"Cannot seal wave '{target_id}': active '{conf_art.kind}' revision "
                f"'{conf_art.revision_id}' failed JCS digest validation.",
                error_code=ErrorCode.REVISION_CONFLICT,
                context={
                    "wave_id": target_id,
                    "revision_id": conf_art.revision_id,
                    "reason": "conformance_provenance_drift",
                },
            )
    enriched_by_rev = {
        d.revision_id: d
        for d in (
            *doc_maps,
            *glossaries,
            *modeling_decisions,
            *conformance_snaps,
            *mounted_contracts,
        )
    }
    enriched_active = [enriched_by_rev.get(a.revision_id, a) for a in active_artifacts]

    live_prov = build_input_provenance(
        view,
        active_artifacts=enriched_active,
        wave_artifacts=wave_artifacts,
        ocr_receipts=ocr_receipts,
        target_wave_id=target_id,
    )
    verify_seal_provenance(
        ir_env.input_provenance,
        live_prov,
        caller_expected=expected_provenance,
        wave_id=target_id,
    )

    release_bump, evict_expired_job = preflight_seal_fencing(
        project_store,
        runtime_store,
        view,
        release_lease_key=release_lease_key,
        holder_run_id=holder_run_id,
    )

    pins = collect_seal_pins(
        view,
        target_wave=target_wave,
        active_artifacts=enriched_active,
        wave_artifacts=wave_artifacts,
        ocr_receipts=ocr_receipts,
    )
    frozen_consent = {s.source_id: sorted(s.approved_scan_pages) for s in view.sources}
    sealed_at = utc_now_iso()
    seal_mut = WaveMutation(
        action="update",
        wave_id=target_id,
        status="SEALED",
        frozen_source_consent=frozen_consent,
        sealed_at=sealed_at,
    )
    audit_ops = audit_records_to_write_ops(
        [
            build_seal_audit_record(
                project_id,
                wave_id=target_id,
                actor=actor,
                pinned_count=len(pins),
                vault_ir_rev_id=target_wave.active_vault_ir_rev_id,
            )
        ],
        wave_id=target_id,
    )
    commit_res = project_store.commit_changeset(
        ProjectChangeSet(
            project_id=project_id,
            required_lease_epoch=view.lease_fence_epoch,
            bump_lease_epoch=release_bump,
            wave_mutations=[seal_mut],
            artifact_writes=audit_ops,
            pin_revisions=pins,
            project_updates=build_seal_head_update(target_id),
        )
    )
    if evict_expired_job:
        runtime_store.release_lease(
            project_id,
            lease_key=f"active_job_lease:{project_id}",
        )
    if release_lease_key is not None:
        runtime_store.release_lease(
            project_id,
            lease_key=release_lease_key,
            holder_run_id=holder_run_id,
        )
    return WaveSealResp(
        project_id=project_id,
        wave_id=target_id,
        sealed_at=sealed_at,
        pinned_count=len(pins),
        lease_fence_epoch=commit_res.lease_fence_epoch,
    )


def verify_project_under_lock(
    project_store: ProjectStore,
    project_id: str,
) -> ProjectVerifyReport:
    """Verify SQLite integrity, JCS digests, binary attachments, and wave invariants."""
    report_fn: Callable[[str], ProjectVerifyReport] | None = getattr(
        project_store, "verify_project_report", None
    )
    if callable(report_fn):
        return report_fn(project_id)

    integrity_ok, errors = project_store.verify_integrity(project_id)
    err_list = list(errors)
    checked_revisions = 0
    checked_attachments = 0
    for art in list_all_artifacts(project_store, project_id, include_payload=True):
        checked_revisions += 1
        policy = ARTIFACT_KIND_POLICIES[art.kind]
        if policy.is_binary:
            checked_attachments += 1
            if art.attachment_ref is None:
                err_list.append(f"Binary artifact '{art.revision_id}' lacks attachment_ref")
                continue
            try:
                hasher = hashlib.sha256()
                with project_store.open_attachment(project_id, art.attachment_ref) as stream:
                    while chunk := stream.read(ARCHIVE_STREAM_CHUNK_BYTES):
                        hasher.update(chunk)
                if hasher.hexdigest() != art.content_sha256:
                    err_list.append(f"Attachment SHA-256 mismatch on '{art.revision_id}'")
            except (OpenDVError, OSError) as exc:
                err_list.append(f"Attachment read failed on '{art.revision_id}': {exc}")
        else:
            try:
                if art.payload is None or sha256_jcs(art.payload) != art.content_sha256:
                    err_list.append(f"JCS SHA-256 mismatch on '{art.revision_id}'")
            except CanonicalizationError as exc:
                err_list.append(f"JCS error on '{art.revision_id}': {exc}")

    view = project_store.get_project_view(project_id)
    checked_pins = sum(
        len(project_store.list_wave_pins(project_id, w.wave_id)) for w in view.waves
    )
    return ProjectVerifyReport(
        project_id=project_id,
        ok=integrity_ok and len(err_list) == 0,
        integrity_ok=integrity_ok,
        checked_revisions=checked_revisions,
        checked_attachments=checked_attachments,
        checked_pins=checked_pins,
        errors=err_list,
    )


def commit_changeset_under_lock(
    project_store: ProjectStore,
    runtime_store: RuntimeCoordinationStore,
    pid: str,
    changeset: ProjectChangeSet,
    all_writes: Sequence[ArtifactWriteOp],
    *,
    holder_run_id: str | None,
) -> CommitResult:
    """Execute fenced changeset commit under `<project_id>.lock`."""
    view = project_store.get_project_view(pid)
    evicted_expired = preflight_commit_fencing(
        project_store, runtime_store, view, changeset, holder_run_id=holder_run_id
    )
    validate_sealed_wave_and_source_guards(
        view, changeset, normalized_writes=all_writes,
        list_wave_pins_fn=project_store.list_wave_pins,
    )
    needs_src_heads = any(
        op.kind in (ArtifactKind.SOURCE_PROFILE, ArtifactKind.DOCUMENT_MAP) for op in all_writes
    )
    active_src_arts = (
        [
            *list_all_artifacts(
                project_store, pid, kind=ArtifactKind.SOURCE_PROFILE, is_active_only=True
            ),
            *list_all_artifacts(
                project_store, pid, kind=ArtifactKind.DOCUMENT_MAP, is_active_only=True
            ),
        ]
        if needs_src_heads
        else []
    )
    wave_mutations, derived_heads = build_derived_heads_and_mutations(
        view, changeset, normalized_writes=all_writes, active_source_artifacts=active_src_arts
    )
    effective_bump = evicted_expired if holder_run_id is None else changeset.bump_lease_epoch
    effective_cs = changeset.model_copy(
        update={
            "bump_lease_epoch": effective_bump,
            "wave_mutations": wave_mutations,
            "artifact_writes": list(all_writes),
        }
    )
    try:
        res = project_store.commit_changeset(effective_cs, derived_heads=derived_heads)
    except OpenDVError as exc:
        raise enrich_job_active_error(exc, runtime_store, pid) from exc
    if holder_run_id is None and evicted_expired:
        runtime_store.release_lease(pid, lease_key=f"active_job_lease:{pid}")
    return res


def open_next_wave_under_lock(
    project_store: ProjectStore,
    view: ProjectView,
    *,
    allow_auto_open: bool,
) -> tuple[WaveMutation, list[WavePinOp]] | None:
    """Compute Wave N+1 open mutation & inherited pins when no wave is currently OPEN."""
    if view.open_wave_id is not None:
        return None
    if not allow_auto_open:
        raise OpenDVError(
            f"Project '{view.project_id}' has no OPEN wave and auto-open is disallowed.",
            error_code=ErrorCode.VERIFICATION_GATE_FAILED,
            context={"project_id": view.project_id, "reason": "no_open_wave"},
        )
    active_artifacts = list_all_artifacts(project_store, view.project_id, is_active_only=True)
    modeling_decisions = list_all_artifacts(
        project_store, view.project_id, kind=ArtifactKind.MODELING_DECISION,
        is_active_only=True, include_payload=True,
    )
    if modeling_decisions:
        by_rev = {d.revision_id: d for d in modeling_decisions}
        active_artifacts = [by_rev.get(a.revision_id, a) for a in active_artifacts]
    return compute_next_wave_open(
        view, allow_auto_open=allow_auto_open, active_artifacts=active_artifacts
    )


__all__ = [
    "commit_changeset_under_lock",
    "list_all_artifacts",
    "open_next_wave_under_lock",
    "seal_wave_under_lock",
    "verify_project_under_lock",
]

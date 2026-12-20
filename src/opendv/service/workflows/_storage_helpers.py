"""Step 7 Storage wave/IR resolution, seal preflight, source staging, and manifest persistence."""

from __future__ import annotations

import contextlib
import hashlib
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import AuditLogRecord
from opendv.models.json_hasher import sha256_jcs
from opendv.models.project import EvolutionLockSpec, RevisionMetadata, TargetManifest
from opendv.models.project_spi import (
    ArtifactEnvelope,
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    ProjectView,
    WaveRecord,
)
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.wire_dtos_discovery import RunStateResp
from opendv.models.wire_dtos_vault import ArtifactFileSpec
from opendv.project.core.service import ProjectService
from opendv.project.core.waves import verify_seal_provenance
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._wave_doc_resolve import (
    resolve_sealed_wave_pin,
    resolve_sealed_wave_source_ids,
    resolve_wave_from_view,
)
from opendv.service.workflows._discovery_wave_ops import resolve_wave_record
from opendv.service.workflows._source_doc_pages import resolve_doc_source_with_digest
from opendv.service.workflows._source_docs import as_source_kind
from opendv.service.workflows._vault_revisions import (
    compute_wave_input_provenance,
    resolve_evolution_lock_for_wave,
)
from opendv.storage import ALL_TARGET_IDS
from opendv.storage.emitters._estate_verify_sql import (
    emit_estate_verification_pack,
    execute_estate_pack_duckdb,
)
from opendv.storage.local_runner import SourceAttachment
from opendv.storage.prover._witness_prover import scrub_prover_exception

_STRUCTURED_KINDS: frozenset[str] = frozenset({"sqlite", "duckdb", "parquet", "csv", "xlsx"})


_CANONICAL_TARGET_IDS: dict[str, str] = {tid: tid for tid in ALL_TARGET_IDS}


def validate_target_id(target_id: str) -> str:
    """Validate that target_id is one of ALL_TARGET_IDS."""
    canonical = _CANONICAL_TARGET_IDS.get(target_id)
    if canonical is None:
        raise OpenDVError(
            f"Unsupported target_id '{target_id}'. Valid targets: {', '.join(ALL_TARGET_IDS)}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    return canonical


def classify_target_artifact_kind(
    target_id: str,
    relpath: str,
) -> Literal["ddl", "dml", "manifest", "metadata", "parquet", "dbt"]:
    """Map generated target file relpath to ArtifactFileSpec kind."""
    lower = relpath.lower()
    if lower.endswith("manifest.json"):
        return "manifest"
    if lower.endswith(".port.json"):
        return "metadata"
    if target_id == "parquet":
        return "parquet" if lower.endswith(".parquet") else "manifest"
    if target_id == "dbt":
        return "dbt"
    if target_id == "iceberg":
        return "metadata"
    if "ddl" in lower or "00_mounted_stubs" in lower:
        return "ddl"
    return "dml"


def scan_target_artifacts(target_id: str, target_dir: Path) -> list[ArtifactFileSpec]:
    """Scan generated disposable files in target_dir into ArtifactFileSpec descriptors."""
    specs: list[ArtifactFileSpec] = []
    if not target_dir.is_dir():
        return specs
    for p in sorted(target_dir.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(target_dir).as_posix()
        raw = p.read_bytes()
        specs.append(
            ArtifactFileSpec(
                relpath=rel,
                kind=classify_target_artifact_kind(target_id, rel),
                size_bytes=len(raw),
                sha256=hashlib.sha256(raw).hexdigest(),
            )
        )
    return specs


def deterministic_receipt_id(
    project_id: str,
    wave_number: int,
    target_id: str,
    artifacts: list[ArtifactFileSpec],
) -> str:
    """Compute deterministic EVAL-<sha8> receipt identifier for compiled target artifacts."""
    h = hashlib.sha256(f"{project_id}:w{wave_number}:{target_id}".encode())
    for art in artifacts:
        if art.relpath != "target_manifest.json":
            h.update(f"{art.relpath}:{art.sha256}\n".encode())
    return f"EVAL-{h.hexdigest()[:8]}"


@dataclass(frozen=True)
class StorageIrContext:
    """Resolved wave, CertifiedVaultIR, prior IR, locks, and certification status for Step 7."""

    view: ProjectView
    target_wave: WaveRecord | None
    eff_wave_id: str | None
    ir_env: ArtifactEnvelope
    ir: CertifiedVaultIR
    prior_ir: CertifiedVaultIR | None
    locks: EvolutionLockSpec | None
    cert_status: Literal["CERTIFIED", "CERTIFIED_FAST"]


def _resolve_step6_cert_status(
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    target_wave: WaveRecord | None,
) -> Literal["CERTIFIED", "CERTIFIED_FAST"]:
    if target_wave is not None and target_wave.certification_status is not None:
        return target_wave.certification_status
    runs = runtime_store.list_run_states(project_id, "run_state")
    step6 = [
        RunStateResp.model_validate_json(r.payload_json)
        for r in runs
    ]
    completed = [r for r in step6 if r.step == "step6" and r.status == "COMPLETED"]
    if completed and completed[-1].policy == "fast":
        return "CERTIFIED_FAST"
    return "CERTIFIED"


def _load_ir_rev_for_wave(
    project_service: ProjectService,
    project_id: str,
    view: ProjectView,
    target_wave: WaveRecord | None,
    *,
    allow_project_fallback: bool,
) -> str:
    rev_id = target_wave.active_vault_ir_rev_id if target_wave is not None else None
    if rev_id is None and target_wave is not None and target_wave.status == "SEALED":
        pin = resolve_sealed_wave_pin(
            project_service, project_id, target_wave.wave_id, role="vault_ir"
        )
        rev_id = pin.revision_id if pin is not None else None
    if rev_id is None and allow_project_fallback:
        rev_id = view.active_vault_ir_rev_id
    if rev_id is None:
        raise OpenDVError(
            f"Project '{project_id}' has no active certified Vault IR.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    return rev_id


def resolve_storage_ir_context(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    *,
    wave_id: str | None,
    require_explicit_or_open: bool,
    seal: bool = False,
) -> StorageIrContext:
    """Resolve target wave, Vault IR, prior IR, and evolution lock for compile/migrate/regen."""
    view = project_service.get_project_view(project_id)
    target_wave: WaveRecord | None
    if wave_id is not None:
        target_wave = resolve_wave_record(view, wave_id)
        if seal and target_wave is not None and target_wave.status == "SEALED":
            raise OpenDVError(
                f"Wave '{wave_id}' is already SEALED.",
                error_code=ErrorCode.WAVE_SEALED,
                context={"wave_id": wave_id},
            )
    elif require_explicit_or_open:
        if view.open_wave_id is None:
            raise OpenDVError(
                f"Project '{project_id}' has no OPEN wave; pass wave_id to migrate a sealed wave.",
                error_code=ErrorCode.VERIFICATION_GATE_FAILED,
                context={"project_id": project_id, "reason": "no_open_wave"},
            )
        target_wave = resolve_wave_record(view, view.open_wave_id)
    else:
        open_wave = resolve_wave_record(view, view.open_wave_id) if view.open_wave_id else None
        if open_wave is not None and open_wave.active_vault_ir_rev_id is not None:
            target_wave = open_wave
        elif view.latest_sealed_wave_id is not None:
            target_wave = resolve_wave_record(view, view.latest_sealed_wave_id)
        else:
            target_wave = open_wave

    if (
        require_explicit_or_open
        and not seal
        and target_wave is not None
        and target_wave.status == "OPEN"
        and target_wave.active_vault_ir_rev_id is not None
        and target_wave.certification_status is None
    ):
        raise OpenDVError(
            f"Open wave '{target_wave.wave_id}' has stale Vault IR after input drift; "
            "rebuild before migrating.",
            error_code=ErrorCode.VERIFICATION_GATE_FAILED,
            context={"wave_id": target_wave.wave_id, "reason": "stale_open_wave_ir"},
        )

    ir_rev_id = _load_ir_rev_for_wave(
        project_service,
        project_id,
        view,
        target_wave,
        allow_project_fallback=(wave_id is None and not require_explicit_or_open),
    )
    ir_env = project_service.get_artifact(project_id, revision_id=ir_rev_id, include_payload=True)
    ir = CertifiedVaultIR.model_validate(ir_env.payload)

    eff_wave_id = target_wave.wave_id if target_wave is not None else ir_env.wave_id
    prior_candidates = [
        w
        for w in view.waves
        if w.status == "SEALED" and (target_wave is None or w.wave_number < target_wave.wave_number)
    ]
    prior_wave = max(prior_candidates, key=lambda w: w.wave_number, default=None)
    prior_ir: CertifiedVaultIR | None = None
    if prior_wave is not None:
        p_rev_id = prior_wave.active_vault_ir_rev_id
        if p_rev_id is None:
            p_pin = resolve_sealed_wave_pin(
                project_service, project_id, prior_wave.wave_id, role="vault_ir"
            )
            p_rev_id = p_pin.revision_id if p_pin is not None else None
        if p_rev_id is not None:
            p_env = project_service.get_artifact(
                project_id, revision_id=p_rev_id, include_payload=True
            )
            if p_env.payload is not None:
                prior_ir = CertifiedVaultIR.model_validate(p_env.payload)

    locks: EvolutionLockSpec | None = None
    if target_wave is not None:
        locks = resolve_evolution_lock_for_wave(
            project_service, project_id, target_wave.wave_id, None
        )
    if locks is None and prior_wave is not None:
        locks = resolve_evolution_lock_for_wave(
            project_service, project_id, prior_wave.wave_id, prior_ir
        )

    cert_status = _resolve_step6_cert_status(runtime_store, project_id, target_wave)
    return StorageIrContext(
        view=view,
        target_wave=target_wave,
        eff_wave_id=eff_wave_id,
        ir_env=ir_env,
        ir=ir,
        prior_ir=prior_ir,
        locks=locks,
        cert_status=cert_status,
    )


def preflight_storage_seal(
    project_service: ProjectService,
    ctx: StorageIrContext,
) -> None:
    """Verify CERTIFIED wave status and undrifted InputProvenance BEFORE claiming leases."""
    wave = ctx.target_wave
    if wave is None:
        raise OpenDVError(
            f"Project '{ctx.view.project_id}' has no OPEN wave to seal.",
            error_code=ErrorCode.VERIFICATION_GATE_FAILED,
            context={"project_id": ctx.view.project_id, "reason": "no_open_wave"},
        )
    if wave.status == "SEALED":
        raise OpenDVError(
            f"Wave '{wave.wave_id}' is already SEALED.",
            error_code=ErrorCode.WAVE_SEALED,
            context={"wave_id": wave.wave_id},
        )
    if wave.certification_status != "CERTIFIED":
        raise OpenDVError(
            f"Wave '{wave.wave_id}' must be CERTIFIED before sealing "
            f"(status={wave.certification_status}).",
            error_code=ErrorCode.VERIFICATION_GATE_FAILED,
            context={
                "wave_id": wave.wave_id,
                "certification_status": wave.certification_status,
                "reason": "seal_requires_certified_wave",
            },
        )
    if ctx.ir_env.input_provenance is None:
        raise OpenDVError(
            f"Vault IR '{ctx.ir_env.revision_id}' lacks InputProvenance required for sealing.",
            error_code=ErrorCode.VERIFICATION_GATE_FAILED,
            context={"wave_id": wave.wave_id, "revision_id": ctx.ir_env.revision_id},
        )
    live_prov = compute_wave_input_provenance(project_service, ctx.view, wave.wave_id)
    verify_seal_provenance(
        ctx.ir_env.input_provenance,
        live_prov,
        caller_expected=None,
        wave_id=wave.wave_id,
    )


def stage_structured_source_attachments(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    workspace_root: Path,
    project_id: str,
    view: ProjectView,
    *,
    wave_id: str | None,
    exit_stack: contextlib.ExitStack,
) -> tuple[list[SourceAttachment], bool]:
    """Resolve local or attachment-backed structured sources, staging bytes safely on disk."""
    attachments: list[SourceAttachment] = []
    meta_only = False
    rt_proj = runtime_store.runtime_project_dir(project_id)
    wave = resolve_wave_from_view(view, wave_id)
    pinned_source_ids = resolve_sealed_wave_source_ids(
        project_service,
        project_id,
        wave,
        roles=("source_profile", "source_attachment"),
    )

    for src in view.sources:
        if pinned_source_ids is not None and src.source_id not in pinned_source_ids:
            continue
        if src.kind not in _STRUCTURED_KINDS:
            continue
        if src.status == "METADATA_ONLY_BINARY_ABSENT":
            meta_only = True
            continue
        disk_path, raw_bytes, _sha = resolve_doc_source_with_digest(
            project_service,
            workspace_root,
            project_id,
            src,
            wave_id=wave_id,
        )
        if disk_path is not None:
            attachments.append(
                SourceAttachment(
                    source_id=src.source_id, kind=as_source_kind(src.kind), path=disk_path
                )
            )
            continue
        if raw_bytes is not None:
            rt_proj.mkdir(parents=True, exist_ok=True)
            stg_dir = Path(
                exit_stack.enter_context(
                    tempfile.TemporaryDirectory(dir=str(rt_proj), prefix=".tmp-src-")
                )
            )
            safe_name = Path(src.uri_or_filename).name or f"{src.source_id}.{src.kind}"
            staged_path = stg_dir / safe_name
            staged_path.write_bytes(raw_bytes)
            attachments.append(
                SourceAttachment(
                    source_id=src.source_id, kind=as_source_kind(src.kind), path=staged_path
                )
            )
            continue
        raise OpenDVError(
            f"Source binary absent for '{src.source_id}'.",
            error_code=ErrorCode.SOURCE_BINARY_ABSENT,
            context={"source_id": src.source_id},
        )
    return attachments, meta_only


def persist_target_manifest_artifact(
    project_service: ProjectService,
    project_id: str,
    *,
    target_id: str,
    wave_id: str | None,
    manifest: TargetManifest,
    audit_record: AuditLogRecord,
    holder_run_id: str | None = None,
    expected_lease_epoch: int | None = None,
) -> None:
    """Persist TargetManifest onto ArtifactKind.TARGET_MANIFEST alongside an AuditLogRecord."""
    with project_service.project_lock(project_id):
        view = project_service.get_project_view(project_id)
        required_epoch = (
            expected_lease_epoch if expected_lease_epoch is not None else view.lease_fence_epoch
        )
        payload = manifest.model_dump(mode="json")
        op = ArtifactWriteOp(
            revision_id=f"tm-{target_id}-{uuid.uuid4().hex[:8]}",
            kind=ArtifactKind.TARGET_MANIFEST,
            key=target_id,
            wave_id=wave_id,
            content_sha256=sha256_jcs(payload),
            payload=payload,
            metadata=RevisionMetadata(actor="system", reason=audit_record.summary),
            deactivate_prior_active=False,
        )
        project_service.commit_changeset(
            ProjectChangeSet(
                project_id=project_id,
                required_lease_epoch=required_epoch,
                artifact_writes=[op],
            ),
            audit_records=[audit_record],
            holder_run_id=holder_run_id,
        )


def emit_and_validate_estate_tests(
    ir: CertifiedVaultIR,
    target_id: str,
    target_dir: Path,
    *,
    dbt_sql_dialect: str = "duckdb",
    locks: EvolutionLockSpec | None = None,
    high_water_mark: str = "1970-01-01T00:00:00Z",
    prefix_len: int = 8,
    core_schema_override: str | None = None,
    include_estate_tests: bool = False,
) -> tuple[str | None, list[str]]:
    """Optionally emit and validate Step-7 estate SQL/dbt tests under target_dir."""
    if not include_estate_tests:
        return None, []
    pack = emit_estate_verification_pack(
        ir,
        target_id,
        dbt_sql_dialect=dbt_sql_dialect,  # type: ignore[arg-type]
        locks=locks,
        high_water_mark=high_water_mark,
        prefix_len=prefix_len,
        core_schema_override=core_schema_override,
        output_dir=target_dir,
    )
    relpaths = ["verification/estate_verification_pack.sql"]
    if target_id == "dbt":
        relpaths.append("verification/estate_schema_tests.yml")
    return pack.sha256, relpaths


def execute_estate_tests_local(
    db_path: Path,
    pack_sql: str,
    *,
    execute_estate_tests: bool = False,
    dialect: str = "duckdb_local",
    timeout_seconds: float = 15.0,
) -> list[dict[str, Any]]:
    """Run read-only estate SQL checks only when execute_estate_tests is explicitly True."""
    if not execute_estate_tests:
        return []
    try:
        return execute_estate_pack_duckdb(
            db_path,
            pack_sql,
            dialect=dialect,
            timeout_seconds=timeout_seconds,
        )
    except Exception as exc:
        if isinstance(exc, OpenDVError):
            raise
        raise OpenDVError(
            f"Estate verification query execution failed: {scrub_prover_exception(str(exc))}",
            error_code=ErrorCode.VERIFICATION_GATE_FAILED,
            context={"reason": "estate_verification_failed"},
        ) from exc


__all__ = [
    "StorageIrContext",
    "classify_target_artifact_kind",
    "deterministic_receipt_id",
    "emit_and_validate_estate_tests",
    "execute_estate_tests_local",
    "persist_target_manifest_artifact",
    "preflight_storage_seal",
    "resolve_storage_ir_context",
    "scan_target_artifacts",
    "stage_structured_source_attachments",
    "validate_target_id",
]

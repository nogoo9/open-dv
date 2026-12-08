"""Deterministic sealed-wave pin selection and digest-verified document source resolution."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from pathlib import Path

from opendv.models.document_ir import SourceBlob
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.project import StagedCandidateSpec
from opendv.models.project_spi import (
    ArtifactEnvelope,
    ArtifactKind,
    ProjectView,
    WavePinOp,
    WavePinRole,
    WaveRecord,
)
from opendv.models.sources import SourceSummary
from opendv.project.core.service import ProjectService


def resolve_wave_from_view(view: ProjectView, wave_id: str | None) -> WaveRecord | None:
    """Resolve wave_id against ProjectView.waves, raising 404 if unknown."""
    if wave_id is None:
        return None
    wave = next((w for w in view.waves if w.wave_id == wave_id), None)
    if wave is None:
        raise OpenDVError(
            f"Wave '{wave_id}' not found in project '{view.project_id}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    return wave


def _pick_canonical_pin(
    project_service: ProjectService,
    project_id: str,
    wave_id: str,
    candidates: Sequence[WavePinOp],
) -> WavePinOp:
    if len(candidates) == 1:
        return candidates[0]
    envs = [
        (
            pin,
            project_service.get_artifact(
                project_id, revision_id=pin.revision_id, include_payload=False
            ),
        )
        for pin in candidates
    ]
    superseded = {env.parent_rev_id for _, env in envs if env.parent_rev_id is not None}
    heads = [pair for pair in envs if pair[0].revision_id not in superseded] or envs
    best_pin, _ = max(
        heads,
        key=lambda pair: (
            pair[1].wave_id == wave_id,
            pair[1].is_active,
            pair[1].created_at,
            pair[0].revision_id,
        ),
    )
    return best_pin


def resolve_sealed_wave_pin(
    project_service: ProjectService,
    project_id: str,
    wave_id: str,
    *,
    role: WavePinRole,
    source_id: str | None = None,
) -> WavePinOp | None:
    """Resolve a single deterministic WavePinOp for (role, source_id) on a SEALED wave."""
    pins = [
        p
        for p in project_service.list_wave_pins(project_id, wave_id)
        if p.role == role and p.source_id == source_id
    ]
    if not pins:
        return None
    return _pick_canonical_pin(project_service, project_id, wave_id, pins)


def resolve_sealed_wave_pins_by_source(
    project_service: ProjectService,
    project_id: str,
    wave_id: str,
    *,
    role: WavePinRole,
    allowed_source_ids: set[str] | None = None,
) -> list[WavePinOp]:
    """Resolve deduplicated WavePinOps per source_id for role on a SEALED wave."""
    grouped: dict[str | None, list[WavePinOp]] = {}
    for pin in project_service.list_wave_pins(project_id, wave_id):
        if pin.role != role:
            continue
        if (
            allowed_source_ids is not None
            and pin.source_id is not None
            and pin.source_id not in allowed_source_ids
        ):
            continue
        grouped.setdefault(pin.source_id, []).append(pin)
    return [
        _pick_canonical_pin(project_service, project_id, wave_id, group)
        for group in grouped.values()
    ]


def resolve_sealed_wave_source_ids(
    project_service: ProjectService,
    project_id: str,
    wave: WaveRecord | None,
    *,
    roles: Sequence[WavePinRole],
) -> set[str] | None:
    """Return pinned source_ids when wave is SEALED, or None for non-sealed waves."""
    if wave is None or wave.status != "SEALED":
        return None
    role_set = set(roles)
    return {
        pin.source_id
        for pin in project_service.list_wave_pins(project_id, wave.wave_id)
        if pin.source_id is not None and pin.role in role_set
    }


def _verify_disk_file_sha256(
    cand: Path,
    source_id: str,
    expected_sha: str | None,
    verify_sha256: bool,
) -> None:
    if verify_sha256 and expected_sha is not None:
        blob = SourceBlob.from_path(cand)
        if blob.binary_sha256 != expected_sha:
            raise OpenDVError(
                f"Source file '{cand.name}' was modified externally (binary_sha256 mismatch).",
                error_code=ErrorCode.REVISION_CONFLICT,
                context={
                    "source_id": source_id,
                    "expected_sha256": expected_sha,
                    "actual_sha256": blob.binary_sha256,
                },
            )


def _read_verified_attachment_bytes(
    project_service: ProjectService,
    project_id: str,
    att_env: ArtifactEnvelope,
    source_id: str,
    *,
    verify_sha256: bool,
    label: str,
    wave_id: str | None = None,
) -> bytes:
    assert att_env.attachment_ref is not None
    with project_service.open_attachment(project_id, att_env.attachment_ref) as stream:
        raw_bytes = stream.read()
    if (
        verify_sha256
        and att_env.content_sha256
        and hashlib.sha256(raw_bytes).hexdigest() != att_env.content_sha256
    ):
        ctx: dict[str, str | int | bool | None] = {"source_id": source_id}
        if wave_id is not None:
            ctx["wave_id"] = wave_id
        raise OpenDVError(
            f"{label} '{source_id}' failed binary digest verification.",
            error_code=ErrorCode.REVISION_CONFLICT,
            context=ctx,
        )
    return raw_bytes


def resolve_doc_source_bytes_or_path(
    project_service: ProjectService,
    project_id: str,
    src: SourceSummary,
    *,
    workspace_root: Path | None = None,
    source_path_resolver: Callable[[str, str], Path | None] | None = None,
    wave_id: str | None = None,
    verify_sha256: bool = True,
) -> tuple[Path | None, bytes | None, str | None]:
    """Resolve local path or pinned attachment bytes while verifying binary_sha256."""
    view = project_service.get_project_view(project_id)
    wave = resolve_wave_from_view(view, wave_id)
    if wave is not None and wave.status == "SEALED":
        att_pin = resolve_sealed_wave_pin(
            project_service,
            project_id,
            wave.wave_id,
            role="source_attachment",
            source_id=src.source_id,
        )
        if att_pin is None:
            return None, None, None
        att_env = project_service.get_artifact(
            project_id, revision_id=att_pin.revision_id, include_payload=False
        )
        if att_env.attachment_ref is not None:
            raw_bytes = _read_verified_attachment_bytes(
                project_service,
                project_id,
                att_env,
                src.source_id,
                verify_sha256=verify_sha256,
                label="Pinned attachment",
                wave_id=wave.wave_id,
            )
            return None, raw_bytes, att_env.content_sha256
        return None, None, att_env.content_sha256

    att_env_opt: ArtifactEnvelope | None = None
    try:
        att_env_opt = project_service.get_artifact(
            project_id,
            kind=ArtifactKind.SOURCE_ATTACHMENT,
            key=src.source_id,
            include_payload=False,
        )
    except OpenDVError as exc:
        if exc.error_code != ErrorCode.RESOURCE_NOT_FOUND:
            raise
    expected_sha = att_env_opt.content_sha256 if att_env_opt is not None else None
    cfg = src.connector_config
    if (
        cfg is not None
        and cfg.uploaded_relpath
        and att_env_opt is not None
        and att_env_opt.attachment_ref is not None
    ):
        raw_bytes = _read_verified_attachment_bytes(
            project_service,
            project_id,
            att_env_opt,
            src.source_id,
            verify_sha256=verify_sha256,
            label="Uploaded attachment",
        )
        return None, raw_bytes, expected_sha

    if source_path_resolver is not None:
        resolved = source_path_resolver(project_id, src.source_id)
        if resolved is not None and resolved.is_file():
            _verify_disk_file_sha256(resolved, src.source_id, expected_sha, verify_sha256)
            return resolved, None, expected_sha

    raw_uris = (cfg.uri_or_path if cfg is not None else None, src.uri_or_filename)
    for raw_uri in raw_uris:
        if not raw_uri:
            continue
        cand = Path(raw_uri)
        if not cand.is_absolute() and workspace_root is not None:
            cand = workspace_root / cand
        if cand.is_file():
            _verify_disk_file_sha256(cand, src.source_id, expected_sha, verify_sha256)
            return cand, None, expected_sha
    return None, None, expected_sha


def list_all_project_artifacts(
    project_service: ProjectService,
    project_id: str,
    *,
    kind: ArtifactKind | None = None,
    wave_id: str | None = None,
    run_id: str | None = None,
    is_active_only: bool = False,
    include_payload: bool = False,
) -> list[ArtifactEnvelope]:
    """Drain cursor-paginated artifacts from ProjectService."""
    out: list[ArtifactEnvelope] = []
    cur: str | None = None
    while True:
        pg = project_service.list_artifacts(
            project_id,
            kind=kind,
            wave_id=wave_id,
            run_id=run_id,
            is_active_only=is_active_only,
            cursor=cur,
            limit=200,
            include_payload=include_payload,
        )
        out.extend(pg.items)
        if not pg.next_cursor:
            return out
        cur = pg.next_cursor


def iter_active_staged_candidates(
    project_service: ProjectService,
    project_id: str,
) -> list[tuple[ArtifactEnvelope, StagedCandidateSpec]]:
    """Load and validate all active STAGED_CANDIDATE rows with non-null payloads."""
    out: list[tuple[ArtifactEnvelope, StagedCandidateSpec]] = []
    for row in list_all_project_artifacts(
        project_service,
        project_id,
        kind=ArtifactKind.STAGED_CANDIDATE,
        is_active_only=True,
        include_payload=True,
    ):
        if row.payload is None:
            continue
        out.append((row, StagedCandidateSpec.model_validate(row.payload)))
    return out


__all__ = [
    "iter_active_staged_candidates",
    "list_all_project_artifacts",
    "resolve_doc_source_bytes_or_path",
    "resolve_sealed_wave_pin",
    "resolve_sealed_wave_pins_by_source",
    "resolve_sealed_wave_source_ids",
    "resolve_wave_from_view",
]

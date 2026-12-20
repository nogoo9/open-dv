"""ArtifactKind policy validation, digest verification, sealed guards, and head derivation."""

from __future__ import annotations

import hashlib
import os
import re
import uuid
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from opendv.models._security_guards import ARCHIVE_STREAM_CHUNK_BYTES
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import AuditLogRecord
from opendv.models.json_hasher import CanonicalizationError, sha256_jcs
from opendv.models.merkle import (
    DECOMPOSABLE_ARTIFACT_KINDS,
    KIND_ALLOWED_LEAF_KINDS,
    MerkleArtifactManifest,
)
from opendv.models.project import RevisionMetadata
from opendv.models.project_spi import (
    ARTIFACT_KIND_POLICIES,
    ArtifactEnvelope,
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    ProjectHeadUpdate,
    ProjectView,
    WaveMutation,
    WavePinOp,
)
from opendv.project._os.acl import open_staged_file_no_follow
from opendv.project.core.waves import settings_modeling_changed

_DRIFT_ARTIFACT_KINDS: frozenset[ArtifactKind] = frozenset(
    {
        ArtifactKind.ONTOLOGY,
        ArtifactKind.SOURCE_PROFILE,
        ArtifactKind.DOCUMENT_MAP,
        ArtifactKind.SOURCE_ATTACHMENT,
        ArtifactKind.VAULT_WAIVER,
        ArtifactKind.ONTOLOGY_WAIVER,
        ArtifactKind.HORIZON_ASSUMPTION,
        ArtifactKind.CONCEPT_MEMORY,
        ArtifactKind.PROJECT_GLOSSARY,
        ArtifactKind.CATALOG_DESCRIPTIONS,
        ArtifactKind.MODELING_DECISION,
    }
)


def parse_artifact_kind(raw_kind: object) -> ArtifactKind:
    """Validate and return closed ArtifactKind, failing with 400 + artifact_kind context."""
    raw_str = str(raw_kind)
    try:
        kind = ArtifactKind(raw_str)
    except ValueError as exc:
        raise OpenDVError(
            f"Unknown artifact kind '{raw_str}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            context={"artifact_kind": raw_str},
        ) from exc
    if kind not in ARTIFACT_KIND_POLICIES:
        raise OpenDVError(
            f"Unregistered artifact kind '{raw_str}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            context={"artifact_kind": raw_str},
        )
    return kind


def _hash_staged_attachment(staged_path: str) -> str:
    fd = open_staged_file_no_follow(Path(staged_path))
    hasher = hashlib.sha256()
    with os.fdopen(fd, "rb") as stream:
        while chunk := stream.read(ARCHIVE_STREAM_CHUNK_BYTES):
            hasher.update(chunk)
    return hasher.hexdigest()


_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


def _validate_merkle_manifest_op(
    op: ArtifactWriteOp, kind: ArtifactKind, payload: Mapping[str, Any]
) -> str:
    """Validate a `merkle_v1` payload for decomposable kinds and return logical SHA-256."""
    ctx: dict[str, str | int | bool | None] = {
        "revision_id": op.revision_id,
        "artifact_kind": str(kind),
        "field": "payload",
    }
    if kind not in DECOMPOSABLE_ARTIFACT_KINDS:
        raise OpenDVError(
            f"Artifact kind '{kind}' does not support merkle_v1 manifests.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            context=ctx,
        )
    try:
        manifest = MerkleArtifactManifest.model_validate(payload)
    except ValueError as exc:
        raise OpenDVError(
            f"Invalid Merkle manifest for '{op.revision_id}': {exc}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            context=ctx,
        ) from exc
    if manifest.artifact_kind != kind:
        raise OpenDVError(
            f"Merkle manifest artifact_kind '{manifest.artifact_kind}' != '{kind}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            context=ctx,
        )
    extra_kinds = set(manifest.sorted_leaves) - KIND_ALLOWED_LEAF_KINDS[kind]
    if extra_kinds:
        raise OpenDVError(
            f"Disallowed Merkle leaf kind(s) {sorted(extra_kinds)} for '{kind}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            context=ctx,
        )
    for ekind, bucket in manifest.sorted_leaves.items():
        for ekey, esha in bucket.items():
            if not ekey or not _HEX64_RE.match(esha):
                raise OpenDVError(
                    f"Invalid Merkle leaf entry '{ekind}:{ekey}' in '{op.revision_id}'.",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                    context=ctx,
                )
    hdr = manifest.header
    rec_self = hdr.get("manifest_sha256")
    rec_logical = hdr.get("logical_content_sha256")
    hdr_no_self = {k: v for k, v in hdr.items() if k != "manifest_sha256"}
    try:
        calc_self = sha256_jcs(
            {
                "envelope_version": "merkle_v1",
                "artifact_kind": str(kind),
                "header": hdr_no_self,
                "sorted_leaves": manifest.sorted_leaves,
            }
        )
    except CanonicalizationError as exc:
        raise OpenDVError(
            f"Manifest for '{op.revision_id}' is not JCS-canonicalizable: {exc}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            context=ctx,
        ) from exc
    if not isinstance(rec_self, str) or rec_self != calc_self:
        raise OpenDVError(
            f"Merkle manifest self-digest mismatch for '{op.revision_id}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            context=ctx,
        )
    if not isinstance(rec_logical, str) or not _HEX64_RE.match(rec_logical.lower()):
        raise OpenDVError(
            f"Merkle manifest missing valid logical_content_sha256 for '{op.revision_id}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            context=ctx,
        )
    return rec_logical.lower()


def validate_and_normalize_artifact_op(op: ArtifactWriteOp) -> ArtifactWriteOp:
    """Verify ArtifactKind policy, JCS/binary SHA-256 digest, and append_only normalization."""
    kind = parse_artifact_kind(op.kind)
    policy = ARTIFACT_KIND_POLICIES[kind]

    if policy.is_binary:
        if op.attachment_bytes is not None:
            actual_sha = hashlib.sha256(op.attachment_bytes).hexdigest()
        else:
            actual_sha = _hash_staged_attachment(op.staged_attachment_path or "")
    else:
        payload = op.payload
        if isinstance(payload, Mapping) and payload.get("envelope_version") == "merkle_v1":
            actual_sha = _validate_merkle_manifest_op(op, kind, payload)
        else:
            try:
                actual_sha = sha256_jcs(payload)
            except CanonicalizationError as exc:
                raise OpenDVError(
                    f"Payload for '{op.revision_id}' is not JCS-canonicalizable: {exc}",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                    context={"revision_id": op.revision_id, "field": "payload"},
                ) from exc

    if actual_sha != op.content_sha256.lower():
        raise OpenDVError(
            f"content_sha256 mismatch for '{op.revision_id}': "
            f"expected {actual_sha}, got {op.content_sha256}.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            context={"revision_id": op.revision_id, "field": "content_sha256"},
        )

    if policy.mutability == "append_only" and op.deactivate_prior_active:
        return op.model_copy(update={"deactivate_prior_active": False})
    return op


def validate_expected_revision_keys(expected_revisions: Mapping[str, str | None]) -> None:
    """Validate `<kind>:<key>` syntax and closed ArtifactKind values before store mutation."""
    for kind_key in expected_revisions:
        if ":" not in kind_key:
            raise OpenDVError(
                f"Malformed expected_revisions key '{kind_key}'; expected '<kind>:<key>'.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        kind_str, _ = kind_key.split(":", 1)
        parse_artifact_kind(kind_str)


def audit_records_to_write_ops(
    records: Sequence[AuditLogRecord],
    *,
    wave_id: str | None = None,
    run_id: str | None = None,
) -> list[ArtifactWriteOp]:
    """Convert AuditLogRecord entries into append-only `core.audit_log` ArtifactWriteOp rows."""
    ops: list[ArtifactWriteOp] = []
    for rec in records:
        payload = rec.model_dump(mode="json")
        rev_id = f"aud-{uuid.uuid4().hex[:16]}"
        ops.append(
            ArtifactWriteOp(
                revision_id=rev_id,
                kind=ArtifactKind.AUDIT_LOG,
                key=rev_id,
                wave_id=wave_id,
                run_id=run_id,
                content_sha256=sha256_jcs(payload),
                payload=payload,
                metadata=RevisionMetadata(
                    actor=rec.actor,
                    reason=rec.summary or rec.event_type,
                ),
                deactivate_prior_active=False,
            )
        )
    return ops


def validate_sealed_wave_and_source_guards(
    view: ProjectView,
    changeset: ProjectChangeSet,
    *,
    normalized_writes: Sequence[ArtifactWriteOp],
    list_wave_pins_fn: Callable[[str, str], list[WavePinOp]],
) -> None:
    """Enforce sealed-wave immutability, sealed_wave_policy, and sealed-source delete locks."""
    wave_status = {w.wave_id: w.status for w in view.waves}
    inserted_waves: dict[str, str] = {}
    for wm in changeset.wave_mutations:
        if wm.action == "update" and wave_status.get(wm.wave_id) == "SEALED":
            raise OpenDVError(
                f"Wave '{wm.wave_id}' is SEALED and immutable.",
                error_code=ErrorCode.WAVE_SEALED,
                context={"wave_id": wm.wave_id},
            )
        if wm.action == "insert" and wm.status is not None:
            inserted_waves[wm.wave_id] = wm.status

    known_waves = set(wave_status) | set(inserted_waves)
    has_open_wave = (view.open_wave_id is not None) or ("OPEN" in inserted_waves.values())

    for op in normalized_writes:
        policy = ARTIFACT_KIND_POLICIES[op.kind]
        if op.wave_id is not None:
            if op.wave_id not in known_waves:
                raise OpenDVError(
                    f"Wave '{op.wave_id}' not found in project '{view.project_id}'.",
                    error_code=ErrorCode.RESOURCE_NOT_FOUND,
                )
            if wave_status.get(op.wave_id) == "SEALED" and policy.sealed_wave_policy == "freeze":
                raise OpenDVError(
                    f"Cannot write '{op.kind}' into SEALED wave '{op.wave_id}'.",
                    error_code=ErrorCode.WAVE_SEALED,
                    context={"wave_id": op.wave_id, "artifact_kind": str(op.kind)},
                )
        elif policy.sealed_wave_policy == "freeze" and not has_open_wave:
            raise OpenDVError(
                f"Cannot write '{op.kind}' without an OPEN wave.",
                error_code=ErrorCode.WAVE_SEALED,
                context={"artifact_kind": str(op.kind), "reason": "no_open_wave"},
            )

    for pin in changeset.pin_revisions:
        if pin.wave_id not in known_waves:
            raise OpenDVError(
                f"Wave '{pin.wave_id}' not found in project '{view.project_id}'.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        if wave_status.get(pin.wave_id) == "SEALED":
            raise OpenDVError(
                f"Cannot pin revision '{pin.revision_id}' into SEALED wave '{pin.wave_id}'.",
                error_code=ErrorCode.WAVE_SEALED,
                context={"wave_id": pin.wave_id, "revision_id": pin.revision_id},
            )

    needs_sealed_pin_check = bool(changeset.artifact_deletes) or any(
        sm.action == "delete" for sm in changeset.source_mutations
    )
    if not needs_sealed_pin_check:
        return

    sealed_pinned_revs: set[str] = set()
    sealed_pinned_sources: set[str] = {
        s.source_id for s in view.sources if s.locked_in_wave is not None
    }
    for wave in view.waves:
        if wave.status == "SEALED":
            for pin in list_wave_pins_fn(view.project_id, wave.wave_id):
                sealed_pinned_revs.add(pin.revision_id)
                if pin.source_id is not None:
                    sealed_pinned_sources.add(pin.source_id)

    for del_op in changeset.artifact_deletes:
        if del_op.revision_id in sealed_pinned_revs:
            raise OpenDVError(
                f"Cannot delete revision '{del_op.revision_id}' pinned in a SEALED wave.",
                error_code=ErrorCode.WAVE_SEALED,
                context={"revision_id": del_op.revision_id},
            )

    for sm in changeset.source_mutations:
        if sm.action == "delete" and sm.source_id in sealed_pinned_sources:
            raise OpenDVError(
                f"Source '{sm.source_id}' is committed in a SEALED wave and cannot be deleted.",
                error_code=ErrorCode.SOURCE_COMMITTED_IN_VAULT,
                context={"source_id": sm.source_id},
            )


def _detect_open_wave_drift(
    view: ProjectView,
    changeset: ProjectChangeSet,
    normalized_writes: Sequence[ArtifactWriteOp],
) -> bool:
    if changeset.project_updates is not None:
        caller_upd = changeset.project_updates
        if (
            "settings_snapshot" in caller_upd.model_fields_set
            and caller_upd.settings_snapshot is not None
            and settings_modeling_changed(view.settings_snapshot, caller_upd.settings_snapshot)
        ):
            return True

    source_pages = {s.source_id: list(s.approved_scan_pages) for s in view.sources}
    for sm in changeset.source_mutations:
        if sm.action == "delete" and sm.source_id in source_pages:
            return True
        if (
            sm.action == "update_consent"
            and sm.approved_scan_pages is not None
            and sm.source_id in source_pages
            and sorted(sm.approved_scan_pages) != sorted(source_pages[sm.source_id])
        ):
            return True
        if sm.action == "upsert" and sm.source_id in source_pages:
            new_pages = sm.approved_scan_pages if sm.approved_scan_pages is not None else []
            if sorted(new_pages) != sorted(source_pages[sm.source_id]):
                return True

    writes_ir = any(op.kind == ArtifactKind.VAULT_IR for op in normalized_writes)
    return not writes_ir and any(op.kind in _DRIFT_ARTIFACT_KINDS for op in normalized_writes)


def build_derived_heads_and_mutations(
    view: ProjectView,
    changeset: ProjectChangeSet,
    *,
    normalized_writes: Sequence[ArtifactWriteOp],
    active_source_artifacts: Sequence[ArtifactEnvelope],
) -> tuple[list[WaveMutation], ProjectHeadUpdate | None]:
    """Compute drift-triggered certification_status resets and non-clobbering ProjectHeadUpdate."""
    wave_mutations = list(changeset.wave_mutations)
    open_wave_id = view.open_wave_id
    if open_wave_id is not None:
        open_wave = next((w for w in view.waves if w.wave_id == open_wave_id), None)
        explicitly_touched = any(
            wm.wave_id == open_wave_id
            and (
                "certification_status" in wm.model_fields_set
                or wm.status == "SEALED"
            )
            for wm in wave_mutations
        )
        if (
            open_wave is not None
            and open_wave.certification_status is not None
            and not explicitly_touched
            and _detect_open_wave_drift(view, changeset, normalized_writes)
        ):
            wave_mutations.append(
                WaveMutation(
                    action="update",
                    wave_id=open_wave_id,
                    certification_status=None,
                )
            )

    caller_fields = (
        set(changeset.project_updates.model_fields_set)
        if changeset.project_updates is not None
        else set()
    )
    caller_src_heads = (
        dict(changeset.project_updates.source_head_updates)
        if changeset.project_updates is not None
        else {}
    )

    derived_kwargs: dict[str, object] = {}
    inserted_open_wave: str | None = None
    sealed_in_changeset: set[str] = set()

    for wm in wave_mutations:
        if wm.action == "insert" and wm.status == "OPEN":
            inserted_open_wave = wm.wave_id
            if "open_wave_id" not in caller_fields:
                derived_kwargs["open_wave_id"] = wm.wave_id
        elif wm.status == "SEALED":
            sealed_in_changeset.add(wm.wave_id)
            if wm.wave_id == open_wave_id and "open_wave_id" not in caller_fields:
                derived_kwargs["open_wave_id"] = None
            if "latest_sealed_wave_id" not in caller_fields:
                derived_kwargs["latest_sealed_wave_id"] = wm.wave_id

    existing_prof = {
        a.key: a.revision_id
        for a in active_source_artifacts
        if a.kind == ArtifactKind.SOURCE_PROFILE and a.is_active
    }
    existing_doc = {
        a.key: a.revision_id
        for a in active_source_artifacts
        if a.kind == ArtifactKind.DOCUMENT_MAP and a.is_active
    }
    touched_sources: dict[str, list[str | None]] = {}
    latest_ont_rev: str | None = None
    latest_ir_rev: str | None = None

    for op in normalized_writes:
        if op.kind == ArtifactKind.ONTOLOGY:
            latest_ont_rev = op.revision_id
            if "active_ontology_rev_id" not in caller_fields:
                derived_kwargs["active_ontology_rev_id"] = op.revision_id
        elif op.kind == ArtifactKind.VAULT_IR:
            latest_ir_rev = op.revision_id
            if "active_vault_ir_rev_id" not in caller_fields:
                derived_kwargs["active_vault_ir_rev_id"] = op.revision_id
        elif op.kind == ArtifactKind.SOURCE_PROFILE:
            pair = touched_sources.setdefault(
                op.key, [existing_prof.get(op.key), existing_doc.get(op.key)]
            )
            pair[0] = op.revision_id
        elif op.kind == ArtifactKind.DOCUMENT_MAP:
            pair = touched_sources.setdefault(
                op.key, [existing_prof.get(op.key), existing_doc.get(op.key)]
            )
            pair[1] = op.revision_id

    target_open_wave = inserted_open_wave or (
        open_wave_id
        if open_wave_id is not None and open_wave_id not in sealed_in_changeset
        else None
    )
    for field_name, rev_val in (
        ("ontology_rev_id", latest_ont_rev),
        ("active_vault_ir_rev_id", latest_ir_rev),
    ):
        if rev_val is None or target_open_wave is None:
            continue
        updated_insert = False
        for idx, wm in enumerate(wave_mutations):
            if wm.wave_id == target_open_wave and wm.action == "insert":
                if field_name not in wm.model_fields_set:
                    wave_mutations[idx] = wm.model_copy(update={field_name: rev_val})
                updated_insert = True
                break
        if not updated_insert and not any(
            wm.wave_id == target_open_wave and field_name in wm.model_fields_set
            for wm in wave_mutations
        ):
            wave_mutations.append(
                WaveMutation(
                    action="update",
                    wave_id=target_open_wave,
                    **{field_name: rev_val},  # type: ignore[arg-type]
                )
            )

    if touched_sources:
        src_head_map: dict[str, tuple[str | None, str | None]] = {}
        for sid, (prof_rev, doc_rev) in touched_sources.items():
            if sid not in caller_src_heads:
                src_head_map[sid] = (prof_rev, doc_rev)
        if src_head_map:
            derived_kwargs["source_head_updates"] = src_head_map

    derived = ProjectHeadUpdate(**derived_kwargs) if derived_kwargs else None  # type: ignore[arg-type]
    return wave_mutations, derived


__all__ = [
    "audit_records_to_write_ops",
    "build_derived_heads_and_mutations",
    "parse_artifact_kind",
    "validate_and_normalize_artifact_op",
    "validate_expected_revision_keys",
    "validate_sealed_wave_and_source_guards",
]

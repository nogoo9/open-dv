"""Canonical v2 artifact envelope mapping, rename transforms, and write-op helpers."""

from __future__ import annotations

import hashlib
from pathlib import Path, PurePosixPath

from pydantic import BaseModel

from opendv.models.events import GroundingReceipt
from opendv.models.grounding_ext import PinnedGlossaryRevision
from opendv.models.json_hasher import sha256_jcs
from opendv.models.merkle import MerkleArtifactManifest
from opendv.models.project import TargetManifest
from opendv.models.project_spi import (
    ARTIFACT_KIND_POLICIES,
    ArtifactEnvelope,
    ArtifactKind,
    ArtifactWriteOp,
)
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.service.bundles._streaming_jsonl import (
    LOGICAL_SHA_KEY,
    MANIFEST_SHA_KEY,
    compute_manifest_self_sha256,
    is_merkle_manifest_dict,
)
from opendv.service.bundles.zip_guard import CHUNK_SIZE

ARTIFACT_BUNDLE_GROUP_FILE: dict[ArtifactKind, str] = {
    ArtifactKind.ONTOLOGY: "artifacts/ontology.json",
    ArtifactKind.VAULT_IR: "artifacts/vault_ir.json",
    ArtifactKind.EVOLUTION_LOCK: "artifacts/evolution_locks.json",
    ArtifactKind.HORIZON_ASSUMPTION: "artifacts/horizon_assumptions.json",
    ArtifactKind.CONCEPT_MEMORY: "artifacts/concept_memory.json",
    ArtifactKind.PROJECT_GLOSSARY: "artifacts/project_glossary.json",
    ArtifactKind.CATALOG_DESCRIPTIONS: "artifacts/catalog_descriptions.json",
    ArtifactKind.MODELING_DECISION: "artifacts/modeling_decisions.json",
    ArtifactKind.STAGED_CANDIDATE: "artifacts/staged_candidates.json",
    ArtifactKind.ONTOLOGY_PROPOSAL: "artifacts/ontology_proposals.json",
    ArtifactKind.SOURCE_PROFILE: "artifacts/source_profiles.json",
    ArtifactKind.DOCUMENT_MAP: "artifacts/document_maps.json",
    ArtifactKind.SOURCE_ATTACHMENT: "artifacts/source_attachments.json",
    ArtifactKind.TARGET_CONFIG: "artifacts/target_config.json",
    ArtifactKind.VAULT_WAIVER: "artifacts/vault_waivers.jsonl",
    ArtifactKind.ONTOLOGY_WAIVER: "artifacts/ontology_waivers.jsonl",
    ArtifactKind.TARGET_MANIFEST: "artifacts/target_manifests.jsonl",
    ArtifactKind.AUDIT_LOG: "artifacts/audit.jsonl",
    ArtifactKind.GROUNDING_RECEIPT: "artifacts/grounding_receipts.jsonl",
    ArtifactKind.OCR_RECEIPT: "artifacts/ocr_receipts.jsonl",
    ArtifactKind.MCP_RECEIPT: "artifacts/external_mcp_receipts.jsonl",
    ArtifactKind.CONFORMANCE_SNAPSHOT: "artifacts/conformance_snapshots.json",
    ArtifactKind.MOUNTED_CONTRACT: "artifacts/mounted_contracts.json",
}


def make_revision_id(rev_kind: str, rev_key: str, payload: BaseModel) -> str:
    """Compute deterministic revision_id from kind, key, and RFC 8785 payload hash."""
    digest = sha256_jcs(payload)
    if rev_kind in (str(ArtifactKind.SOURCE_ATTACHMENT), "source_attachment"):
        return f"att-{rev_key}-{digest[:12]}"
    return f"{rev_kind}:{rev_key}:{digest[:12]}"


def safe_archive_segment(raw: str) -> str:
    """Sanitize a key or revision ID for safe archive entry path usage (no ':', '/', '\\')."""
    cleaned = raw.replace(":", "-").replace("/", "-").replace("\\", "-").strip(" .")
    return cleaned or "default"


def sha256_file(path: Path) -> str:
    """Compute SHA-256 hex digest of a regular file in CHUNK_SIZE reads."""
    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(CHUNK_SIZE):
            hasher.update(chunk)
    return hasher.hexdigest()


def rewrite_target_manifest_for_rename(
    tm: TargetManifest, orig_pid: str, resolved_pid: str
) -> TargetManifest:
    """Rewrite duckdb_local generated_files references from orig_pid to resolved_pid."""
    if orig_pid == resolved_pid or tm.target_id != "duckdb_local":
        return tm
    old_name = f"{orig_pid}.duckdb"
    new_name = f"{resolved_pid}.duckdb"
    updated_files = [(new_name if f == old_name else f) for f in tm.generated_files]
    return tm.model_copy(update={"generated_files": updated_files})


def rename_artifact_envelope(
    env: ArtifactEnvelope,
    orig_pid: str,
    resolved_pid: str,
) -> ArtifactEnvelope:
    """Apply rename rewrites to VAULT_IR and TARGET_MANIFEST envelopes with JCS re-hash."""
    if orig_pid == resolved_pid or env.payload is None:
        return env
    if env.kind == ArtifactKind.VAULT_IR:
        if is_merkle_manifest_dict(env.payload):
            # Under conflict_policy="rename", entity_blobs remain immutable;
            # logical_content_sha256/content_sha256 recompute from renamed header + sorted_leaves.
            manifest = MerkleArtifactManifest.model_validate(env.payload)
            new_header = dict(manifest.header)
            new_header["project_id"] = resolved_pid
            hdr_no_hashes = {
                k: v
                for k, v in new_header.items()
                if k not in (LOGICAL_SHA_KEY, MANIFEST_SHA_KEY)
            }
            new_logical = compute_manifest_self_sha256(
                manifest.artifact_kind, hdr_no_hashes, manifest.sorted_leaves
            )
            new_header[LOGICAL_SHA_KEY] = new_logical
            new_manifest_sha = compute_manifest_self_sha256(
                manifest.artifact_kind, new_header, manifest.sorted_leaves
            )
            new_header[MANIFEST_SHA_KEY] = new_manifest_sha
            new_payload = manifest.model_copy(update={"header": new_header}).model_dump(
                mode="json"
            )
            new_rev_id = f"{env.kind}:{env.key}:{new_manifest_sha[:12]}"
            return env.model_copy(
                update={
                    "revision_id": new_rev_id,
                    "payload": new_payload,
                    "content_sha256": new_logical,
                }
            )
        ir = CertifiedVaultIR.model_validate(env.payload)
        new_payload = ir.model_copy(update={"project_id": resolved_pid}).model_dump(mode="json")
        return env.model_copy(
            update={"payload": new_payload, "content_sha256": sha256_jcs(new_payload)}
        )
    if env.kind == ArtifactKind.TARGET_MANIFEST and (
        env.key == "duckdb_local" or env.payload.get("target_id") == "duckdb_local"
    ):
        tm = TargetManifest.model_validate(env.payload)
        new_payload = rewrite_target_manifest_for_rename(
            tm, orig_pid, resolved_pid
        ).model_dump(mode="json")
        return env.model_copy(
            update={"payload": new_payload, "content_sha256": sha256_jcs(new_payload)}
        )
    return env


def _default_wave_for_kind(
    kind: ArtifactKind,
    default_wave_id: str | None,
) -> str | None:
    if ARTIFACT_KIND_POLICIES[kind].scope in ("wave", "source"):
        return default_wave_id
    return None


def _resolve_staged_attachment(
    prelock_staging: Path,
    attachment_ref: str | None,
) -> Path | None:
    if not attachment_ref:
        return None
    candidate = prelock_staging / Path(*PurePosixPath(attachment_ref).parts)
    if candidate.is_file():
        return candidate
    return None


def build_artifact_write_ops(
    *,
    artifact_envelopes: list[ArtifactEnvelope],
    prelock_staging: Path,
    default_wave_id: str | None,
) -> list[ArtifactWriteOp]:
    """Assemble deduplicated, dependency-ordered ArtifactWriteOp list for replace_project."""
    ops_by_rev: dict[str, tuple[ArtifactWriteOp, bool]] = {}

    for env in artifact_envelopes:
        policy = ARTIFACT_KIND_POLICIES[env.kind]
        if policy.is_binary:
            staged_path = _resolve_staged_attachment(prelock_staging, env.attachment_ref)
            if staged_path is None:
                continue
            op = ArtifactWriteOp(
                revision_id=env.revision_id,
                kind=env.kind,
                key=env.key,
                wave_id=env.wave_id,
                run_id=env.run_id,
                parent_rev_id=env.parent_rev_id,
                content_sha256=env.content_sha256,
                staged_attachment_path=str(staged_path),
                attachment_filename=PurePosixPath(env.attachment_ref or staged_path.name).name,
                metadata=env.metadata,
                deactivate_prior_active=True,
            )
            ops_by_rev[env.revision_id] = (op, env.is_active)
            continue

        payload = dict(env.payload or {})
        sha = env.content_sha256
        if env.kind == ArtifactKind.GROUNDING_RECEIPT:
            g_rec = GroundingReceipt.model_validate(payload).model_copy(
                update={"provenance": "imported_unverified"}
            )
            payload = g_rec.model_dump(mode="json")
            sha = sha256_jcs(payload)
        elif env.kind == ArtifactKind.PROJECT_GLOSSARY:
            pin = PinnedGlossaryRevision.model_validate(payload)
            if pin.active and pin.provenance != "imported_unverified":
                pin = pin.model_copy(update={"provenance": "imported_unverified"})
                payload = pin.model_dump(mode="json")
                sha = sha256_jcs(payload)

        resolved_wave = (
            env.wave_id
            if env.wave_id is not None
            else _default_wave_for_kind(env.kind, default_wave_id)
        )
        op = ArtifactWriteOp(
            revision_id=env.revision_id,
            kind=env.kind,
            key=env.key,
            wave_id=resolved_wave,
            run_id=env.run_id,
            parent_rev_id=env.parent_rev_id,
            content_sha256=sha,
            payload=payload,
            input_provenance=env.input_provenance,
            metadata=env.metadata,
            deactivate_prior_active=(policy.mutability != "append_only"),
        )
        ops_by_rev[env.revision_id] = (op, env.is_active)

    # Order inactive revisions before active ones so populate_staged_project preserves heads.
    ordered = sorted(
        enumerate(ops_by_rev.values()),
        key=lambda item: (1 if item[1][1] else 0, item[0]),
    )
    return [op for _, (op, _) in ordered]


__all__ = [
    "ARTIFACT_BUNDLE_GROUP_FILE",
    "build_artifact_write_ops",
    "make_revision_id",
    "rename_artifact_envelope",
    "rewrite_target_manifest_for_rename",
    "safe_archive_segment",
    "sha256_file",
]

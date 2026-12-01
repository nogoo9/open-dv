"""Artifact envelope mapping, rename transforms, and write-op helpers for .opendv.zip bundles."""

from __future__ import annotations

import hashlib
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic import BaseModel

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import (
    AuditLogRecord,
    ExternalMcpReceipt,
    GroundingReceipt,
    OcrPageReceipt,
)
from opendv.models.grounding_ext import PinnedGlossaryRevision
from opendv.models.json_hasher import sha256_jcs
from opendv.models.project import (
    BundleProjectSnapshot,
    RevisionMetadata,
    TargetManifest,
)
from opendv.models.project_spi import (
    ARTIFACT_KIND_POLICIES,
    ArtifactEnvelope,
    ArtifactKind,
    ArtifactWriteOp,
)
from opendv.models.sources import DocumentMap, SourceProfile
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.service.bundles.zip_guard import CHUNK_SIZE

LEGACY_KIND_TO_ARTIFACT: dict[str, ArtifactKind] = {
    "ontology_version": ArtifactKind.ONTOLOGY,
    "wave_ir": ArtifactKind.VAULT_IR,
    "evolution_lock": ArtifactKind.EVOLUTION_LOCK,
    "horizon_assumption": ArtifactKind.HORIZON_ASSUMPTION,
    "concept_memory": ArtifactKind.CONCEPT_MEMORY,
    "project_glossary": ArtifactKind.PROJECT_GLOSSARY,
    "pinned_glossary": ArtifactKind.PROJECT_GLOSSARY,
    "catalog_descriptions": ArtifactKind.PROJECT_GLOSSARY,
    "staged_candidate": ArtifactKind.STAGED_CANDIDATE,
    "ontology_proposal": ArtifactKind.ONTOLOGY_PROPOSAL,
    "vault_waiver": ArtifactKind.VAULT_WAIVER,
    "ontology_waiver": ArtifactKind.ONTOLOGY_WAIVER,
    "source_profile": ArtifactKind.SOURCE_PROFILE,
    "document_map": ArtifactKind.DOCUMENT_MAP,
    "source_attachment": ArtifactKind.SOURCE_ATTACHMENT,
    "target_manifest": ArtifactKind.TARGET_MANIFEST,
    "target_config": ArtifactKind.TARGET_CONFIG,
    "audit_log": ArtifactKind.AUDIT_LOG,
    "grounding_receipt": ArtifactKind.GROUNDING_RECEIPT,
    "ocr_receipt": ArtifactKind.OCR_RECEIPT,
    "mcp_receipt": ArtifactKind.MCP_RECEIPT,
}
ARTIFACT_TO_LEGACY_KIND: dict[ArtifactKind, str] = {
    v: k for k, v in LEGACY_KIND_TO_ARTIFACT.items()
}
ARTIFACT_TO_LEGACY_KIND[ArtifactKind.PROJECT_GLOSSARY] = "project_glossary"

ARTIFACT_BUNDLE_GROUP_FILE: dict[ArtifactKind, str] = {
    ArtifactKind.ONTOLOGY: "artifacts/ontology.json",
    ArtifactKind.VAULT_IR: "artifacts/vault_ir.json",
    ArtifactKind.EVOLUTION_LOCK: "artifacts/evolution_locks.json",
    ArtifactKind.HORIZON_ASSUMPTION: "artifacts/horizon_assumptions.json",
    ArtifactKind.CONCEPT_MEMORY: "artifacts/concept_memory.json",
    ArtifactKind.PROJECT_GLOSSARY: "artifacts/project_glossary.json",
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
}


def coerce_payload_dict(raw: Any) -> dict[str, Any]:
    """Convert BaseModel, JSON string, or mapping into a plain dict."""
    import json

    if isinstance(raw, BaseModel):
        return raw.model_dump(mode="json")
    if isinstance(raw, str):
        loaded = json.loads(raw)
        return dict(loaded) if isinstance(loaded, dict) else {}
    if isinstance(raw, dict):
        return dict(raw)
    return {}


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
    """Rewrite duckdb_local generated_files references from orig_pid/demo_vault to resolved_pid."""
    if orig_pid == resolved_pid or tm.target_id != "duckdb_local":
        return tm
    old_names = {f"{orig_pid}.duckdb", "demo_vault.duckdb"}
    new_name = f"{resolved_pid}.duckdb"
    updated_files = [(new_name if f in old_names else f) for f in tm.generated_files]
    return tm.model_copy(update={"generated_files": updated_files})


def rename_artifact_envelope(
    env: ArtifactEnvelope,
    orig_pid: str,
    resolved_pid: str,
) -> tuple[ArtifactEnvelope, str | None]:
    """Apply rename rewrites to VAULT_IR and TARGET_MANIFEST envelopes with JCS re-hash."""
    if orig_pid == resolved_pid or env.payload is None:
        return env, None
    if env.kind == ArtifactKind.VAULT_IR:
        ir = CertifiedVaultIR.model_validate(env.payload)
        new_payload = ir.model_copy(update={"project_id": resolved_pid}).model_dump(mode="json")
        new_sha = sha256_jcs(new_payload)
        return env.model_copy(update={"payload": new_payload, "content_sha256": new_sha}), new_sha
    if env.kind == ArtifactKind.TARGET_MANIFEST and (
        env.key == "duckdb_local" or env.payload.get("target_id") == "duckdb_local"
    ):
        tm = TargetManifest.model_validate(env.payload)
        new_payload = rewrite_target_manifest_for_rename(
            tm, orig_pid, resolved_pid
        ).model_dump(mode="json")
        new_sha = sha256_jcs(new_payload)
        return env.model_copy(update={"payload": new_payload, "content_sha256": new_sha}), new_sha
    return env, None


def _default_wave_for_kind(
    kind: ArtifactKind,
    default_wave_id: str | None,
) -> str | None:
    policy = ARTIFACT_KIND_POLICIES[kind]
    if policy.scope in ("wave", "source"):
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
    snapshot: BundleProjectSnapshot,
    artifact_envelopes: list[ArtifactEnvelope],
    validated_revs: list[tuple[str, str, str, str | None, BaseModel, RevisionMetadata]],
    recomputed_rev_hashes: dict[str, str],
    profiles_by_src: dict[str, SourceProfile],
    doc_maps_by_id: dict[str, DocumentMap],
    mcp_receipts: list[ExternalMcpReceipt],
    ocr_receipts: list[OcrPageReceipt],
    grounding_receipts: list[GroundingReceipt],
    audit_records: list[AuditLogRecord],
    prelock_staging: Path,
    default_wave_id: str | None,
) -> list[ArtifactWriteOp]:
    """Assemble deduplicated, dependency-ordered ArtifactWriteOp list for replace_project."""
    ops_by_rev: dict[str, tuple[ArtifactWriteOp, bool]] = {}
    covered_sources_attachments: set[str] = set()
    covered_profiles: set[str] = set()
    covered_doc_maps: set[str] = set()
    covered_mcp: set[str] = set()
    covered_ocr: set[str] = set()
    covered_grounding: set[str] = set()
    covered_audits: set[str] = set()

    for env in artifact_envelopes:
        policy = ARTIFACT_KIND_POLICIES[env.kind]
        if policy.is_binary:
            staged_path = _resolve_staged_attachment(prelock_staging, env.attachment_ref)
            if staged_path is None:
                continue
            covered_sources_attachments.add(env.key)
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
            covered_grounding.add(g_rec.receipt_id)
        elif env.kind == ArtifactKind.SOURCE_PROFILE:
            covered_profiles.add(env.key)
        elif env.kind == ArtifactKind.DOCUMENT_MAP:
            covered_doc_maps.add(env.key)
        elif env.kind == ArtifactKind.OCR_RECEIPT:
            covered_ocr.add(str(payload.get("receipt_id", "")))
        elif env.kind == ArtifactKind.MCP_RECEIPT:
            covered_mcp.add(str(payload.get("receipt_id", "")))
        elif env.kind == ArtifactKind.AUDIT_LOG:
            covered_audits.add(sha256_jcs(payload))
        elif env.kind == ArtifactKind.PROJECT_GLOSSARY and env.key.startswith("pinned:"):
            pin = PinnedGlossaryRevision.model_validate(payload).model_copy(
                update={"provenance": "imported_unverified"}
            )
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

    for rev_id, r_kind, r_key, parent_rev_id, payload_obj, meta_obj in validated_revs:
        if rev_id in ops_by_rev:
            continue
        kind = LEGACY_KIND_TO_ARTIFACT.get(r_kind)
        if kind is None:
            raise OpenDVError(
                f"Unknown legacy revision kind '{r_kind}'.",
                error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
            )
        policy = ARTIFACT_KIND_POLICIES[kind]
        eff_key = r_key or "default"
        eff_obj = payload_obj
        if r_kind == "pinned_glossary" and isinstance(eff_obj, PinnedGlossaryRevision):
            eff_obj = eff_obj.model_copy(update={"provenance": "imported_unverified"})
            eff_key = f"pinned:{r_key}"
        elif r_kind == "catalog_descriptions":
            eff_key = f"catalog_desc:{r_key.removeprefix('src:')}"
        payload = eff_obj.model_dump(mode="json")
        sha = (
            sha256_jcs(payload)
            if eff_obj is not payload_obj
            else (recomputed_rev_hashes.get(rev_id) or sha256_jcs(payload))
        )
        is_active_hint = True
        if kind == ArtifactKind.ONTOLOGY and snapshot.active_ontology_rev_id is not None:
            is_active_hint = rev_id == snapshot.active_ontology_rev_id
        elif kind == ArtifactKind.VAULT_IR and snapshot.active_vault_ir_rev_id is not None:
            is_active_hint = rev_id == snapshot.active_vault_ir_rev_id
        ops_by_rev[rev_id] = (
            ArtifactWriteOp(
                revision_id=rev_id,
                kind=kind,
                key=eff_key,
                wave_id=_default_wave_for_kind(kind, default_wave_id),
                parent_rev_id=parent_rev_id,
                content_sha256=sha,
                payload=payload,
                metadata=meta_obj,
                deactivate_prior_active=(policy.mutability != "append_only"),
            ),
            is_active_hint,
        )

    sys_meta = RevisionMetadata(actor="system", reason="bundle_import")

    for src_id, prof in sorted(profiles_by_src.items()):
        if src_id in covered_profiles:
            continue
        rev_id = make_revision_id("source_profile", src_id, prof)
        if rev_id not in ops_by_rev:
            payload = prof.model_dump(mode="json")
            ops_by_rev[rev_id] = (
                ArtifactWriteOp(
                    revision_id=rev_id,
                    kind=ArtifactKind.SOURCE_PROFILE,
                    key=src_id,
                    wave_id=default_wave_id,
                    content_sha256=sha256_jcs(payload),
                    payload=payload,
                    metadata=sys_meta,
                ),
                True,
            )

    for doc_id, dm in sorted(doc_maps_by_id.items()):
        if doc_id in covered_doc_maps:
            continue
        rev_id = make_revision_id("document_map", doc_id, dm)
        if rev_id not in ops_by_rev:
            payload = dm.model_dump(mode="json")
            ops_by_rev[rev_id] = (
                ArtifactWriteOp(
                    revision_id=rev_id,
                    kind=ArtifactKind.DOCUMENT_MAP,
                    key=doc_id,
                    wave_id=default_wave_id,
                    content_sha256=sha256_jcs(payload),
                    payload=payload,
                    metadata=sys_meta,
                ),
                True,
            )

    sources_stage = prelock_staging / "sources"
    if sources_stage.is_dir():
        for src_dir in sorted(p for p in sources_stage.iterdir() if p.is_dir()):
            src_id = src_dir.name
            if src_id in covered_sources_attachments:
                continue
            files = sorted(f for f in src_dir.rglob("*") if f.is_file())
            if not files:
                continue
            file_path = files[0]
            file_sha = sha256_file(file_path)
            rev_id = f"att-{safe_archive_segment(src_id)}-{file_sha[:12]}"
            if rev_id not in ops_by_rev:
                ops_by_rev[rev_id] = (
                    ArtifactWriteOp(
                        revision_id=rev_id,
                        kind=ArtifactKind.SOURCE_ATTACHMENT,
                        key=src_id,
                        wave_id=default_wave_id,
                        content_sha256=file_sha,
                        staged_attachment_path=str(file_path),
                        attachment_filename=file_path.name,
                        metadata=sys_meta,
                    ),
                    True,
                )

    for g_rec in grounding_receipts:
        if g_rec.receipt_id in covered_grounding:
            continue
        imported_g = g_rec.model_copy(update={"provenance": "imported_unverified"})
        payload = imported_g.model_dump(mode="json")
        rev_id = make_revision_id("grounding_receipt", g_rec.receipt_id, imported_g)
        ops_by_rev[rev_id] = (
            ArtifactWriteOp(
                revision_id=rev_id,
                kind=ArtifactKind.GROUNDING_RECEIPT,
                key=g_rec.receipt_id,
                wave_id=default_wave_id,
                content_sha256=sha256_jcs(payload),
                payload=payload,
                metadata=sys_meta,
                deactivate_prior_active=False,
            ),
            False,
        )

    for o_rec in ocr_receipts:
        if o_rec.receipt_id in covered_ocr:
            continue
        payload = o_rec.model_dump(mode="json")
        rev_id = make_revision_id("ocr_receipt", o_rec.receipt_id, o_rec)
        ops_by_rev[rev_id] = (
            ArtifactWriteOp(
                revision_id=rev_id,
                kind=ArtifactKind.OCR_RECEIPT,
                key=o_rec.receipt_id,
                wave_id=default_wave_id,
                content_sha256=sha256_jcs(payload),
                payload=payload,
                metadata=sys_meta,
                deactivate_prior_active=False,
            ),
            False,
        )

    for m_rec in mcp_receipts:
        if m_rec.receipt_id in covered_mcp:
            continue
        payload = m_rec.model_dump(mode="json")
        rev_id = make_revision_id("mcp_receipt", m_rec.receipt_id, m_rec)
        ops_by_rev[rev_id] = (
            ArtifactWriteOp(
                revision_id=rev_id,
                kind=ArtifactKind.MCP_RECEIPT,
                key=m_rec.receipt_id,
                content_sha256=sha256_jcs(payload),
                payload=payload,
                metadata=sys_meta,
                deactivate_prior_active=False,
            ),
            False,
        )

    for idx, a_rec in enumerate(audit_records):
        payload = a_rec.model_dump(mode="json")
        p_sha = sha256_jcs(payload)
        if p_sha in covered_audits:
            continue
        rev_id = f"aud-{idx:04d}-{p_sha[:12]}"
        ops_by_rev[rev_id] = (
            ArtifactWriteOp(
                revision_id=rev_id,
                kind=ArtifactKind.AUDIT_LOG,
                key=rev_id,
                content_sha256=p_sha,
                payload=payload,
                metadata=RevisionMetadata(
                    actor=a_rec.actor, reason=a_rec.summary or a_rec.event_type
                ),
                deactivate_prior_active=False,
            ),
            False,
        )

    # Order inactive/older revisions before active revisions so populate_staged_project
    # preserves active pointers and is_active=1 on the active revision.
    ordered = sorted(
        enumerate(ops_by_rev.values()),
        key=lambda item: (1 if item[1][1] else 0, item[0]),
    )
    return [op for _, (op, _) in ordered]


__all__ = [
    "ARTIFACT_BUNDLE_GROUP_FILE",
    "ARTIFACT_TO_LEGACY_KIND",
    "LEGACY_KIND_TO_ARTIFACT",
    "build_artifact_write_ops",
    "coerce_payload_dict",
    "make_revision_id",
    "rename_artifact_envelope",
    "rewrite_target_manifest_for_rename",
    "safe_archive_segment",
    "sha256_file",
]

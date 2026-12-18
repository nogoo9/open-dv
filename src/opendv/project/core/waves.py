"""Pure domain wave lifecycle, provenance, and pin inheritance policies."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Final

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import AuditLogRecord
from opendv.models.json_hasher import sha256_jcs
from opendv.models.project import ActorKind, ProjectSettingsSnapshot
from opendv.models.project_spi import (
    ARTIFACT_KIND_POLICIES,
    ArtifactEnvelope,
    ArtifactKind,
    InputProvenance,
    ProjectHeadUpdate,
    ProjectView,
    WaveMutation,
    WavePinOp,
    WavePinRole,
    WaveRecord,
)

MODELING_SETTINGS_FIELDS: Final[tuple[str, ...]] = (
    "modeling_preferences",
    "business_context_hints",
    "cegar_policy",
    "v7_critic_tier",
    "dbt_sql_dialect",
    "proving_sample_rows",
    "real_row_proving",
)

INHERITABLE_OPEN_WAVE_ROLES: Final[tuple[tuple[ArtifactKind, WavePinRole], ...]] = (
    (ArtifactKind.SOURCE_PROFILE, "source_profile"),
    (ArtifactKind.DOCUMENT_MAP, "document_map"),
    (ArtifactKind.SOURCE_ATTACHMENT, "source_attachment"),
    (ArtifactKind.ONTOLOGY, "ontology"),
    (ArtifactKind.EVOLUTION_LOCK, "evolution_lock"),
    (ArtifactKind.CONCEPT_MEMORY, "concept_memory"),
    (ArtifactKind.MODELING_DECISION, "modeling_decision"),
    (ArtifactKind.CONFORMANCE_SNAPSHOT, "conformance_snapshot"),
    (ArtifactKind.MOUNTED_CONTRACT, "mounted_contract"),
)

_SEAL_WAVE_ARTIFACT_ROLES: Final[tuple[tuple[ArtifactKind, WavePinRole], ...]] = (
    (ArtifactKind.ONTOLOGY, "ontology"),
    (ArtifactKind.VAULT_IR, "vault_ir"),
    (ArtifactKind.EVOLUTION_LOCK, "evolution_lock"),
    (ArtifactKind.HORIZON_ASSUMPTION, "horizon_assumption"),
    (ArtifactKind.CONCEPT_MEMORY, "concept_memory"),
    (ArtifactKind.MODELING_DECISION, "modeling_decision"),
    (ArtifactKind.PROJECT_GLOSSARY, "project_glossary"),
    (ArtifactKind.STAGED_CANDIDATE, "staged_candidate"),
    (ArtifactKind.ONTOLOGY_PROPOSAL, "ontology_proposal"),
    (ArtifactKind.VAULT_WAIVER, "vault_waiver"),
    (ArtifactKind.ONTOLOGY_WAIVER, "ontology_waiver"),
    (ArtifactKind.CONFORMANCE_SNAPSHOT, "conformance_snapshot"),
    (ArtifactKind.MOUNTED_CONTRACT, "mounted_contract"),
)

_SEAL_SOURCE_ARTIFACT_ROLES: Final[tuple[tuple[ArtifactKind, WavePinRole], ...]] = (
    (ArtifactKind.SOURCE_PROFILE, "source_profile"),
    (ArtifactKind.DOCUMENT_MAP, "document_map"),
    (ArtifactKind.SOURCE_ATTACHMENT, "source_attachment"),
)


def utc_now_iso() -> str:
    """Return current UTC ISO-8601 timestamp."""
    return datetime.now(tz=UTC).isoformat()


def compute_preferences_sha256(settings: ProjectSettingsSnapshot) -> str:
    """Compute canonical JCS SHA-256 of ModelingPreferences."""
    return sha256_jcs(settings.modeling_preferences)


def compute_settings_modeling_sha256(settings: ProjectSettingsSnapshot) -> str:
    """Compute canonical JCS SHA-256 of modeling-relevant project settings fields."""
    return sha256_jcs(
        {
            "business_context_hints": settings.business_context_hints,
            "cegar_policy": settings.cegar_policy,
            "dbt_sql_dialect": settings.dbt_sql_dialect,
            "v7_critic_tier": settings.v7_critic_tier,
        }
    )


def settings_modeling_changed(
    previous: ProjectSettingsSnapshot,
    updated: ProjectSettingsSnapshot,
) -> bool:
    """Return True if any modeling-relevant field differs between two settings snapshots."""
    return any(
        getattr(previous, field) != getattr(updated, field)
        for field in MODELING_SETTINGS_FIELDS
    )


def _match_ocr_receipt(
    receipt: ArtifactEnvelope,
    *,
    source_id: str,
    doc_map: ArtifactEnvelope | None,
    attachment_sha: str | None,
    target_wave_id: str | None,
) -> bool:
    payload = receipt.payload or {}
    doc_payload = (doc_map.payload or {}) if doc_map is not None else {}
    doc_id = doc_payload.get("doc_id")
    matches_source = receipt.key == source_id or (
        isinstance(doc_id, str) and doc_id != "" and payload.get("doc_id") == doc_id
    )
    if not matches_source:
        return False

    rec_bin_sha = payload.get("source_binary_sha256")
    binary_sha_matched = (
        isinstance(rec_bin_sha, str)
        and bool(rec_bin_sha)
        and attachment_sha is not None
        and rec_bin_sha == attachment_sha
    )
    if (
        isinstance(rec_bin_sha, str)
        and rec_bin_sha
        and attachment_sha is not None
        and rec_bin_sha != attachment_sha
    ):
        return False

    rec_doc_rev = payload.get("document_map_rev_id")
    if (
        not binary_sha_matched
        and isinstance(rec_doc_rev, str)
        and rec_doc_rev
        and doc_map is not None
        and rec_doc_rev != doc_map.revision_id
    ):
        return False

    if (
        not isinstance(rec_bin_sha, str)
        and not isinstance(rec_doc_rev, str)
        and doc_map is not None
    ):
        pages = doc_payload.get("pages")
        if isinstance(pages, list) and pages:
            digests = {
                p.get("canonical_text_sha256")
                for p in pages
                if isinstance(p, dict) and isinstance(p.get("canonical_text_sha256"), str)
            }
            rec_sha = payload.get("content_sha256")
            if digests and isinstance(rec_sha, str) and rec_sha not in digests:
                return False

    return not (target_wave_id is not None and receipt.wave_id not in (None, target_wave_id))


def _resolve_concept_memory_rev(active_artifacts: Sequence[ArtifactEnvelope]) -> str | None:
    cm_revs = sorted(
        a.revision_id
        for a in active_artifacts
        if a.kind == ArtifactKind.CONCEPT_MEMORY and a.is_active
    )
    if not cm_revs:
        return None
    if len(cm_revs) == 1:
        return cm_revs[0]
    return sha256_jcs(cm_revs)


def _glossary_sort_key(art: ArtifactEnvelope) -> tuple[int, str, str]:
    raw_k = art.key.removeprefix("pinned:").strip()
    m = re.fullmatch(r"v(\d+)", raw_k)
    return (int(m.group(1)) if m is not None else 0, art.created_at, art.revision_id)


def _resolve_glossary_rev(active_artifacts: Sequence[ArtifactEnvelope]) -> str | None:
    gloss = [
        a
        for a in active_artifacts
        if a.kind == ArtifactKind.PROJECT_GLOSSARY and a.is_active
    ]
    if not gloss:
        return None
    latest = max(gloss, key=_glossary_sort_key)
    if isinstance(latest.payload, dict) and latest.payload.get("active") is False:
        return None
    return latest.revision_id


def _resolve_conformance_registry_sha256(
    active_artifacts: Sequence[ArtifactEnvelope],
) -> str | None:
    snaps = [
        a
        for a in active_artifacts
        if a.kind == ArtifactKind.CONFORMANCE_SNAPSHOT and a.is_active
    ]
    if not snaps:
        return None
    if len(snaps) == 1:
        return snaps[0].content_sha256
    return sha256_jcs({a.key: a.content_sha256 for a in sorted(snaps, key=lambda x: x.key)})


def _resolve_mounted_contract_digests(
    active_artifacts: Sequence[ArtifactEnvelope],
) -> dict[str, str]:
    return {
        a.key: a.content_sha256
        for a in sorted(active_artifacts, key=lambda x: x.key)
        if a.kind == ArtifactKind.MOUNTED_CONTRACT and a.is_active
    }


def build_input_provenance(
    view: ProjectView,
    *,
    active_artifacts: Sequence[ArtifactEnvelope],
    wave_artifacts: Sequence[ArtifactEnvelope] = (),
    ocr_receipts: Sequence[ArtifactEnvelope] = (),
    target_wave_id: str | None = None,
) -> InputProvenance:
    """Compute canonical InputProvenance from live ProjectView and current revisions."""
    eff_wave_id = target_wave_id or view.open_wave_id
    source_ids = {s.source_id for s in view.sources}

    active_ont = next(
        (
            a.revision_id
            for a in active_artifacts
            if a.kind == ArtifactKind.ONTOLOGY and a.key == "default"
        ),
        None,
    )
    if active_ont is None:
        active_ont = next(
            (a.revision_id for a in active_artifacts if a.kind == ArtifactKind.ONTOLOGY),
            view.active_ontology_rev_id,
        )

    prof_map: dict[str, str] = {}
    doc_map_envs: dict[str, ArtifactEnvelope] = {}
    att_shas: dict[str, str] = {}
    for art in active_artifacts:
        if art.key not in source_ids:
            continue
        if art.kind == ArtifactKind.SOURCE_PROFILE:
            prof_map[art.key] = art.revision_id
        elif art.kind == ArtifactKind.DOCUMENT_MAP:
            doc_map_envs[art.key] = art
        elif art.kind == ArtifactKind.SOURCE_ATTACHMENT:
            att_shas[art.key] = art.content_sha256

    doc_map_rev_ids = {k: doc_map_envs[k].revision_id for k in sorted(doc_map_envs)}
    scan_hashes = {
        s.source_id: sha256_jcs(sorted(s.approved_scan_pages))
        for s in sorted(view.sources, key=lambda src: src.source_id)
    }

    matched_ocr_revs: list[str] = []
    seen_ocr: set[str] = set()
    for src in sorted(view.sources, key=lambda item: item.source_id):
        sid = src.source_id
        dmap = doc_map_envs.get(sid)
        att_sha = att_shas.get(sid)
        for rec in ocr_receipts:
            if rec.kind != ArtifactKind.OCR_RECEIPT or rec.revision_id in seen_ocr:
                continue
            if _match_ocr_receipt(
                rec,
                source_id=sid,
                doc_map=dmap,
                attachment_sha=att_sha,
                target_wave_id=eff_wave_id,
            ):
                seen_ocr.add(rec.revision_id)
                matched_ocr_revs.append(rec.revision_id)

    waiver_revs = sorted(
        {
            a.revision_id
            for a in wave_artifacts
            if a.kind in (ArtifactKind.VAULT_WAIVER, ArtifactKind.ONTOLOGY_WAIVER)
            and a.wave_id in (eff_wave_id, None)
        }
    )
    horizon_revs = sorted(
        {
            a.revision_id
            for a in active_artifacts
            if a.kind == ArtifactKind.HORIZON_ASSUMPTION
            and a.wave_id in (eff_wave_id, None)
        }
    )
    modeling_decision_revs = sorted(
        {
            a.revision_id
            for a in active_artifacts
            if a.kind == ArtifactKind.MODELING_DECISION
            and a.is_active
            and (a.payload or {}).get("status") == "ACTIVE"
        }
    )

    return InputProvenance(
        ontology_rev_id=active_ont,
        source_profile_rev_ids=dict(sorted(prof_map.items())),
        document_map_rev_ids=doc_map_rev_ids,
        approved_scan_pages_hashes=scan_hashes,
        ocr_receipt_rev_ids=sorted(matched_ocr_revs),
        waiver_rev_ids=waiver_revs,
        horizon_assumption_rev_ids=horizon_revs,
        modeling_decision_rev_ids=modeling_decision_revs,
        concept_memory_rev_id=_resolve_concept_memory_rev(active_artifacts),
        glossary_rev_id=_resolve_glossary_rev(active_artifacts),
        preferences_sha256=compute_preferences_sha256(view.settings_snapshot),
        settings_modeling_sha256=compute_settings_modeling_sha256(view.settings_snapshot),
        conformance_registry_sha256=_resolve_conformance_registry_sha256(active_artifacts),
        mounted_contract_digests=_resolve_mounted_contract_digests(active_artifacts),
    )


def verify_seal_provenance(
    ir_provenance: InputProvenance,
    live_provenance: InputProvenance,
    *,
    caller_expected: InputProvenance | None,
    wave_id: str,
) -> None:
    """Fail closed with 409 REVISION_CONFLICT if IR, live, or caller provenance differ."""
    if (
        ir_provenance.conformance_registry_sha256 != live_provenance.conformance_registry_sha256
        or ir_provenance.mounted_contract_digests != live_provenance.mounted_contract_digests
    ):
        raise OpenDVError(
            f"Cannot seal wave '{wave_id}': conformance or mounted contract digests drifted "
            "from certified vault IR.",
            error_code=ErrorCode.REVISION_CONFLICT,
            context={"wave_id": wave_id, "reason": "conformance_provenance_drift"},
        )
    if ir_provenance != live_provenance:
        raise OpenDVError(
            f"Cannot seal wave '{wave_id}': live inputs drifted from certified vault IR.",
            error_code=ErrorCode.REVISION_CONFLICT,
            context={"wave_id": wave_id, "reason": "input_provenance_drift"},
        )
    if caller_expected is not None and caller_expected != live_provenance:
        raise OpenDVError(
            f"Cannot seal wave '{wave_id}': caller expected_provenance does not match live state.",
            error_code=ErrorCode.REVISION_CONFLICT,
            context={"wave_id": wave_id, "reason": "expected_provenance_mismatch"},
        )


def open_next_wave_if_needed(
    view: ProjectView,
    *,
    allow_auto_open: bool,
    active_artifacts: Sequence[ArtifactEnvelope] = (),
) -> tuple[WaveMutation, list[WavePinOp]] | None:
    """Compute lazy Wave N+1 insert mutation and inherited OPEN pins when open_wave_id is None."""
    if view.open_wave_id is not None:
        return None
    if not allow_auto_open:
        raise OpenDVError(
            f"Project '{view.project_id}' has no OPEN wave and auto-open is disallowed.",
            error_code=ErrorCode.VERIFICATION_GATE_FAILED,
            context={"project_id": view.project_id, "reason": "no_open_wave"},
        )

    next_num = max((w.wave_number for w in view.waves), default=0) + 1
    next_wave_id = f"wave-{next_num}"
    valid_sources = {s.source_id for s in view.sources}

    ont_rev = view.active_ontology_rev_id
    pins: list[WavePinOp] = []
    seen_pins: set[tuple[str, str]] = set()
    role_by_kind = dict(INHERITABLE_OPEN_WAVE_ROLES)

    for art in active_artifacts:
        role = role_by_kind.get(art.kind)
        if role is None or not art.is_active:
            continue
        if (
            art.kind == ArtifactKind.MODELING_DECISION
            and (art.payload or {}).get("status") != "ACTIVE"
        ):
            continue
        if art.kind == ArtifactKind.ONTOLOGY and ont_rev is None:
            ont_rev = art.revision_id
        policy = ARTIFACT_KIND_POLICIES[art.kind]
        source_id: str | None = None
        if policy.scope == "source":
            if art.key not in valid_sources:
                continue
            source_id = art.key
        pin_key = (art.revision_id, role)
        if pin_key in seen_pins:
            continue
        seen_pins.add(pin_key)
        pins.append(
            WavePinOp(
                wave_id=next_wave_id,
                revision_id=art.revision_id,
                role=role,
                source_id=source_id,
            )
        )

    wave_mut = WaveMutation(
        action="insert",
        wave_id=next_wave_id,
        wave_number=next_num,
        status="OPEN",
        ontology_rev_id=ont_rev,
    )
    return wave_mut, pins


def collect_seal_pins(
    view: ProjectView,
    *,
    target_wave: WaveRecord,
    active_artifacts: Sequence[ArtifactEnvelope],
    wave_artifacts: Sequence[ArtifactEnvelope],
    ocr_receipts: Sequence[ArtifactEnvelope],
) -> list[WavePinOp]:
    """Collect all immutable, waiver, and source-scoped WavePinOp rows for sealing."""
    wave_id = target_wave.wave_id
    valid_sources = {s.source_id for s in view.sources}
    pins: list[WavePinOp] = []
    seen: set[tuple[str, str, str]] = set()
    pinned_roles: set[WavePinRole] = set()

    def _add(rev_id: str, role: WavePinRole, source_id: str | None) -> None:
        dedup_key = (wave_id, rev_id, role)
        if dedup_key in seen:
            return
        seen.add(dedup_key)
        pinned_roles.add(role)
        pins.append(
            WavePinOp(
                wave_id=wave_id,
                revision_id=rev_id,
                role=role,
                source_id=source_id,
            )
        )

    if target_wave.active_vault_ir_rev_id is not None:
        _add(target_wave.active_vault_ir_rev_id, "vault_ir", None)

    non_source_roles = dict(_SEAL_WAVE_ARTIFACT_ROLES)
    source_roles = dict(_SEAL_SOURCE_ARTIFACT_ROLES)
    doc_map_envs: dict[str, ArtifactEnvelope] = {}
    att_shas: dict[str, str] = {}

    for art in [*active_artifacts, *wave_artifacts]:
        if art.kind in source_roles:
            if art.is_active and art.key in valid_sources:
                _add(art.revision_id, source_roles[art.kind], art.key)
                if art.kind == ArtifactKind.DOCUMENT_MAP:
                    doc_map_envs[art.key] = art
                elif art.kind == ArtifactKind.SOURCE_ATTACHMENT:
                    att_shas[art.key] = art.content_sha256
            continue

        role = non_source_roles.get(art.kind)
        if role is None or art.kind == ArtifactKind.PROJECT_GLOSSARY:
            continue
        if art.kind in (ArtifactKind.VAULT_WAIVER, ArtifactKind.ONTOLOGY_WAIVER):
            if art.wave_id in (wave_id, None):
                _add(art.revision_id, role, None)
        elif art.is_active:
            if (
                art.kind == ArtifactKind.MODELING_DECISION
                and (art.payload or {}).get("status") != "ACTIVE"
            ):
                continue
            policy = ARTIFACT_KIND_POLICIES[art.kind]
            if (
                policy.scope == "project"
                or art.kind in (ArtifactKind.CONFORMANCE_SNAPSHOT, ArtifactKind.MOUNTED_CONTRACT)
                or art.wave_id in (wave_id, None)
            ):
                _add(art.revision_id, role, None)

    active_gloss_rev = _resolve_glossary_rev(active_artifacts)
    if active_gloss_rev is not None:
        _add(active_gloss_rev, "project_glossary", None)

    if "ontology" not in pinned_roles and target_wave.ontology_rev_id is not None:
        _add(target_wave.ontology_rev_id, "ontology", None)
    if "evolution_lock" not in pinned_roles and target_wave.evolution_lock_rev_id is not None:
        _add(target_wave.evolution_lock_rev_id, "evolution_lock", None)

    for sid in sorted(valid_sources):
        dmap = doc_map_envs.get(sid)
        att_sha = att_shas.get(sid)
        for rec in ocr_receipts:
            if rec.kind != ArtifactKind.OCR_RECEIPT:
                continue
            if _match_ocr_receipt(
                rec,
                source_id=sid,
                doc_map=dmap,
                attachment_sha=att_sha,
                target_wave_id=wave_id,
            ):
                _add(rec.revision_id, "ocr_receipt", sid)

    return pins


def build_seal_audit_record(
    project_id: str,
    *,
    wave_id: str,
    actor: ActorKind,
    pinned_count: int,
    vault_ir_rev_id: str,
) -> AuditLogRecord:
    """Build AuditLogRecord emitted upon wave sealing."""
    return AuditLogRecord(
        event_type="WAVE_SEALED",
        actor=actor,
        step="step6",
        summary=f"Sealed wave '{wave_id}' with {pinned_count} pinned revisions.",
        details={
            "project_id": project_id,
            "wave_id": wave_id,
            "vault_ir_rev_id": vault_ir_rev_id,
            "pinned_count": pinned_count,
        },
    )


def build_seal_head_update(wave_id: str) -> ProjectHeadUpdate:
    """Build ProjectHeadUpdate clearing open_wave_id and advancing latest_sealed_wave_id."""
    return ProjectHeadUpdate(
        open_wave_id=None,
        latest_sealed_wave_id=wave_id,
    )


__all__ = [
    "INHERITABLE_OPEN_WAVE_ROLES",
    "MODELING_SETTINGS_FIELDS",
    "build_input_provenance",
    "build_seal_audit_record",
    "build_seal_head_update",
    "collect_seal_pins",
    "compute_preferences_sha256",
    "compute_settings_modeling_sha256",
    "open_next_wave_if_needed",
    "settings_modeling_changed",
    "utc_now_iso",
    "verify_seal_provenance",
]

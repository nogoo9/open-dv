"""Pre-validation helpers and strict schemas for .opendv.zip bundle imports."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from opendv.models.diagnostics import AntiPatternJustification
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import (
    AuditLogRecord,
    ExternalMcpReceipt,
    GroundingReceipt,
    OcrPageReceipt,
)
from opendv.models.json_hasher import CanonicalizationError, sha256_jcs
from opendv.models.ontology import GraphAOntology
from opendv.models.project import (
    BundleProjectSnapshot,
    ConceptMemorySpec,
    EvolutionLockSpec,
    HorizonAssumptionSpec,
    OntologyProposalSpec,
    OntologyWaiverSpec,
    ProjectGlossarySpec,
    RevisionMetadata,
    StagedCandidateSpec,
    TargetManifest,
)
from opendv.models.project_spi import (
    ARTIFACT_KIND_POLICIES,
    ArtifactEnvelope,
    ArtifactKind,
    WavePinOp,
    WaveRecord,
)
from opendv.models.sources import DocumentMap, SourceProfile, SourceSummary, TableIndexEntry
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.service.bundles._bundle_artifacts import (
    coerce_payload_dict,
    make_revision_id,
    rename_artifact_envelope,
    rewrite_target_manifest_for_rename,
)
from opendv.service.bundles.zip_guard import (
    MAX_JSON_NESTING_DEPTH,
    MAX_JSON_OBJECT_BYTES,
    TARGET_MANIFEST_ENTRY,
    parse_json_bounded,
    parse_jsonl_bounded,
)

_REV_MODEL_BY_KIND: dict[str, type[BaseModel]] = {
    "ontology_version": GraphAOntology,
    "wave_ir": CertifiedVaultIR,
    "evolution_lock": EvolutionLockSpec,
    "horizon_assumption": HorizonAssumptionSpec,
    "concept_memory": ConceptMemorySpec,
    "staged_candidate": StagedCandidateSpec,
    "ontology_proposal": OntologyProposalSpec,
    "project_glossary": ProjectGlossarySpec,
    "vault_waiver": AntiPatternJustification,
    "ontology_waiver": OntologyWaiverSpec,
}

_OPTIONAL_REV_FILES: tuple[tuple[str, str], ...] = (
    ("vault_waivers.json", "vault_waiver"),
    ("evolution_locks.json", "evolution_lock"),
    ("horizon_assumptions.json", "horizon_assumption"),
    ("concept_memory.json", "concept_memory"),
    ("staged_candidates.json", "staged_candidate"),
    ("ontology_proposals.json", "ontology_proposal"),
    ("project_glossary.json", "project_glossary"),
    ("ontology_waivers.json", "ontology_waiver"),
)


class SourceDigestEntry(BaseModel):
    """Strict schema for a single source entry in source_digests.json."""

    model_config = ConfigDict(strict=True, extra="ignore")

    binary_sha256: str | None = None
    approved_scan_pages: list[int] = Field(default_factory=list)


@dataclass(frozen=True, slots=True)
class PrevalidatedBundle:
    """Validated in-memory bundle models prior to any disk or DB mutation."""

    profiles_by_src: dict[str, SourceProfile]
    tables_by_src: dict[str, list[TableIndexEntry]]
    doc_maps_by_id: dict[str, DocumentMap]
    source_digests: dict[str, SourceDigestEntry]
    validated_revs: list[tuple[str, str, str, str | None, BaseModel, RevisionMetadata]]
    mcp_receipts: list[ExternalMcpReceipt]
    ocr_receipts: list[OcrPageReceipt]
    grounding_receipts: list[GroundingReceipt]
    audit_records: list[AuditLogRecord]
    sources: list[SourceSummary] = field(default_factory=list)
    waves: list[WaveRecord] = field(default_factory=list)
    wave_pins: list[WavePinOp] = field(default_factory=list)
    target_manifest: TargetManifest | None = None
    recomputed_rev_hashes: dict[str, str] = field(default_factory=dict)
    artifact_envelopes: list[ArtifactEnvelope] = field(default_factory=list)
    explicit_dm_revs_by_doc: dict[str, set[str]] = field(default_factory=dict)


def parse_json(raw: bytes | None, default: Any, label: str) -> Any:
    """Decode UTF-8 JSON bytes or return default when absent, enforcing size and depth caps."""
    if raw is None:
        return default
    return parse_json_bounded(
        raw,
        max_bytes=MAX_JSON_OBJECT_BYTES,
        max_depth=MAX_JSON_NESTING_DEPTH,
        label=label,
    )


def parse_json_list(raw: bytes | None, label: str) -> list[Any]:
    """Decode UTF-8 JSON bytes and require a top-level JSON array."""
    parsed = parse_json(raw, [], label)
    if not isinstance(parsed, list):
        raise OpenDVError(
            f"Invalid '{label}' list in bundle: expected JSON array.",
            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        )
    return parsed


def parse_jsonl(raw: bytes | None, label: str) -> list[dict[str, Any]]:
    """Decode UTF-8 JSONL rows from bundle bytes, enforcing per-line size and depth caps."""
    if not raw:
        return []
    return parse_jsonl_bounded(
        raw,
        max_line_bytes=MAX_JSON_OBJECT_BYTES,
        max_depth=MAX_JSON_NESTING_DEPTH,
        label=label,
    )


def _sec_invalid(msg: str) -> OpenDVError:
    return OpenDVError(msg, error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION)


def _verify_jcs_digest(payload: Any, expected_sha: str, label: str) -> None:
    try:
        actual_sha = sha256_jcs(payload)
    except CanonicalizationError as exc:
        raise _sec_invalid(f"Non-canonical JSON value in '{label}': {exc}") from exc
    if actual_sha != expected_sha:
        raise OpenDVError(
            f"Inner JCS content_sha256 mismatch in '{label}': "
            f"expected {expected_sha}, got {actual_sha}.",
            error_code=ErrorCode.BUNDLE_HASH_MISMATCH,
        )


def validate_source_digests(raw: bytes | None) -> dict[str, SourceDigestEntry]:
    """Validate source_digests.json strictly as dict[str, SourceDigestEntry]."""
    parsed = parse_json(raw, {}, "source_digests.json")
    if not isinstance(parsed, dict):
        raise _sec_invalid("Invalid 'source_digests.json' in bundle: expected JSON object.")
    out: dict[str, SourceDigestEntry] = {}
    for src_id, meta in parsed.items():
        if not isinstance(src_id, str) or not isinstance(meta, dict):
            raise _sec_invalid(
                "Invalid entry in 'source_digests.json': expected object per source_id."
            )
        try:
            out[src_id] = SourceDigestEntry.model_validate(meta)
        except ValidationError as exc:
            raise _sec_invalid(f"Invalid source_digests entry for '{src_id}': {exc}") from exc
    return out


def _validate_sources_json(
    entries: dict[str, bytes],
    snapshot: BundleProjectSnapshot | None,
) -> list[SourceSummary]:
    if "sources.json" not in entries:
        return []
    sources_list = [
        SourceSummary.model_validate(s)
        for s in parse_json_list(entries["sources.json"], "sources.json")
    ]
    seen_ids: set[str] = set()
    for src in sources_list:
        if src.source_id in seen_ids:
            raise _sec_invalid(f"Duplicate source_id '{src.source_id}' in 'sources.json'.")
        seen_ids.add(src.source_id)
    if snapshot is not None:
        snap_ids = {s.source_id for s in snapshot.sources}
        if seen_ids != snap_ids:
            raise _sec_invalid(
                "Bundle 'sources.json' source_ids do not match 'project.json' sources."
            )
    return sources_list


def _validate_artifacts_entries(
    entries: dict[str, bytes],
    orig_pid: str,
    resolved_pid: str,
    recomputed_rev_hashes: dict[str, str],
) -> tuple[list[ArtifactEnvelope], set[str]]:
    envelopes: list[ArtifactEnvelope] = []
    artifact_rev_ids: set[str] = set()
    for name, raw_bytes in sorted(entries.items()):
        lower_name = name.lower()
        if not lower_name.startswith("artifacts/"):
            continue
        if lower_name.endswith(".json"):
            parsed = parse_json(raw_bytes, None, name)
            items = parsed if isinstance(parsed, list) else [parsed]
        elif lower_name.endswith(".jsonl"):
            items = parse_jsonl(raw_bytes, name)
        else:
            continue
        for item in items:
            if not isinstance(item, dict):
                raise _sec_invalid(f"Invalid ArtifactEnvelope object in '{name}'.")
            art = ArtifactEnvelope.model_validate(item)
            policy = ARTIFACT_KIND_POLICIES[art.kind]
            if not policy.is_binary:
                if art.payload is None:
                    raise _sec_invalid(
                        f"Non-binary artifact '{art.revision_id}' in '{name}' missing payload."
                    )
                _verify_jcs_digest(item.get("payload"), art.content_sha256, name)
            if art.kind == ArtifactKind.TARGET_MANIFEST and art.payload is not None:
                TargetManifest.model_validate(art.payload)
            if art.revision_id in artifact_rev_ids:
                continue
            renamed_art, renamed_sha = rename_artifact_envelope(art, orig_pid, resolved_pid)
            if renamed_sha is not None:
                recomputed_rev_hashes[renamed_art.revision_id] = renamed_sha
            envelopes.append(renamed_art)
            artifact_rev_ids.add(renamed_art.revision_id)
    return envelopes, artifact_rev_ids


def _validate_waves_and_pins(
    entries: dict[str, bytes],
    *,
    rev_ids: set[str],
    source_ids: set[str],
    artifact_envelopes: list[ArtifactEnvelope],
) -> tuple[list[WaveRecord], list[WavePinOp]]:
    waves: list[WaveRecord] = []
    wave_ids: set[str] = set()
    wave_numbers: set[int] = set()
    if "waves.json" in entries:
        open_count = 0
        for item in parse_json_list(entries["waves.json"], "waves.json"):
            wave = WaveRecord.model_validate(item)
            if wave.wave_id in wave_ids:
                raise _sec_invalid(f"Duplicate wave_id '{wave.wave_id}' in 'waves.json'.")
            if wave.wave_number in wave_numbers:
                raise _sec_invalid(
                    f"Duplicate wave_number {wave.wave_number} in 'waves.json'."
                )
            if wave.status == "OPEN":
                open_count += 1
                if open_count > 1:
                    raise _sec_invalid("Bundle 'waves.json' contains more than one OPEN wave.")
            if wave.status == "SEALED" and wave.certification_status != "CERTIFIED":
                raise _sec_invalid(
                    f"SEALED wave '{wave.wave_id}' must have certification_status='CERTIFIED'."
                )
            wave_ids.add(wave.wave_id)
            wave_numbers.add(wave.wave_number)
            waves.append(wave)

        for art in artifact_envelopes:
            if art.wave_id is not None and art.wave_id not in wave_ids:
                raise _sec_invalid(
                    f"Artifact '{art.revision_id}' references unknown wave_id '{art.wave_id}'."
                )

    pins: list[WavePinOp] = []
    if "wave_pinned_revisions.json" in entries:
        raw_pins = parse_json_list(
            entries["wave_pinned_revisions.json"], "wave_pinned_revisions.json"
        )
        if "waves.json" not in entries:
            raise _sec_invalid("'wave_pinned_revisions.json' requires 'waves.json' in bundle.")
        for item in raw_pins:
            pin = WavePinOp.model_validate(item)
            if pin.wave_id not in wave_ids:
                raise _sec_invalid(
                    f"Pin references unknown wave_id '{pin.wave_id}' "
                    "in 'wave_pinned_revisions.json'."
                )
            if pin.revision_id not in rev_ids:
                raise _sec_invalid(
                    f"Pin references unknown revision_id '{pin.revision_id}' "
                    "in 'wave_pinned_revisions.json'."
                )
            if pin.source_id is not None and pin.source_id not in source_ids:
                raise _sec_invalid(
                    f"Pin references unknown source_id '{pin.source_id}' "
                    "in 'wave_pinned_revisions.json'."
                )
            pins.append(pin)

    return waves, pins


def _merge_artifact_derived_records(
    artifact_envelopes: list[ArtifactEnvelope],
    profiles_by_src: dict[str, SourceProfile],
    doc_maps_by_id: dict[str, DocumentMap],
    mcp_receipts: list[ExternalMcpReceipt],
    ocr_receipts: list[OcrPageReceipt],
    grounding_receipts: list[GroundingReceipt],
) -> dict[str, set[str]]:
    explicit_dm_revs_by_doc: dict[str, set[str]] = {}
    seen_mcp = {r.receipt_id for r in mcp_receipts}
    seen_ocr = {r.receipt_id for r in ocr_receipts}
    seen_grounding = {r.receipt_id for r in grounding_receipts}

    for env in artifact_envelopes:
        if env.payload is None:
            continue
        if env.kind == ArtifactKind.SOURCE_PROFILE and (
            env.is_active or env.key not in profiles_by_src
        ):
            profiles_by_src[env.key] = SourceProfile.model_validate(env.payload)
        elif env.kind == ArtifactKind.DOCUMENT_MAP:
            explicit_dm_revs_by_doc.setdefault(env.key, set()).add(env.revision_id)
            if env.is_active or env.key not in doc_maps_by_id:
                doc_maps_by_id[env.key] = DocumentMap.model_validate(env.payload)
        elif env.kind == ArtifactKind.MCP_RECEIPT:
            rec = ExternalMcpReceipt.model_validate(env.payload)
            if rec.receipt_id not in seen_mcp:
                seen_mcp.add(rec.receipt_id)
                mcp_receipts.append(rec)
        elif env.kind == ArtifactKind.OCR_RECEIPT:
            rec_o = OcrPageReceipt.model_validate(env.payload)
            if rec_o.receipt_id not in seen_ocr:
                seen_ocr.add(rec_o.receipt_id)
                ocr_receipts.append(rec_o)
        elif env.kind == ArtifactKind.GROUNDING_RECEIPT:
            rec_g = GroundingReceipt.model_validate(env.payload)
            if rec_g.receipt_id not in seen_grounding:
                seen_grounding.add(rec_g.receipt_id)
                grounding_receipts.append(rec_g)

    return explicit_dm_revs_by_doc


def prevalidate_bundle_entries(
    entries: dict[str, bytes],
    orig_pid: str,
    resolved_pid: str,
    *,
    snapshot: BundleProjectSnapshot | None = None,
) -> PrevalidatedBundle:
    """Validate all bundle metadata, revisions, waves, and receipts before disk or DB writes."""
    try:
        sources_list = _validate_sources_json(entries, snapshot)
        profiles_list = [
            SourceProfile.model_validate(p)
            for p in parse_json_list(entries.get("profile.json"), "profile.json")
        ]
        profiles_by_src = {p.source_id: p for p in profiles_list}

        t_idx_list = [
            TableIndexEntry.model_validate(t)
            for t in parse_json_list(entries.get("tables_index.json"), "tables_index.json")
        ]
        tables_by_src: dict[str, list[TableIndexEntry]] = {}
        for t_entry in t_idx_list:
            tables_by_src.setdefault(t_entry.source_id, []).append(t_entry)

        doc_maps = [
            DocumentMap.model_validate(d)
            for d in parse_json_list(entries.get("document_map.json"), "document_map.json")
        ]
        doc_maps_by_id = {d.doc_id: d for d in doc_maps}
        source_digests = validate_source_digests(entries.get("source_digests.json"))

        rev_envelopes: list[tuple[str, str, dict[str, Any]]] = []
        for name, raw_bytes in sorted(entries.items()):
            lower_name = name.lower()
            if lower_name.startswith("versions/") and lower_name.endswith(".json"):
                rev_envelopes.append((name, "ontology_version", parse_json(raw_bytes, {}, name)))
            elif lower_name.startswith("waves/") and lower_name.endswith(".json"):
                rev_envelopes.append((name, "wave_ir", parse_json(raw_bytes, {}, name)))
        for fname, r_kind in _OPTIONAL_REV_FILES:
            if fname in entries:
                for item in parse_json_list(entries[fname], fname):
                    rev_envelopes.append((fname, r_kind, item))

        validated_revs: list[
            tuple[str, str, str, str | None, BaseModel, RevisionMetadata]
        ] = []
        recomputed_rev_hashes: dict[str, str] = {}
        for label, r_kind, env in rev_envelopes:
            if not isinstance(env, dict):
                raise _sec_invalid(
                    f"Invalid revision envelope for '{r_kind}': expected JSON object."
                )
            raw_payload = env.get("payload", {})
            if not isinstance(raw_payload, dict):
                raise _sec_invalid(f"Invalid revision payload in '{label}': expected JSON object.")
            expected_sha = env.get("content_sha256")
            if expected_sha is not None and str(expected_sha).strip() != "":
                _verify_jcs_digest(raw_payload, str(expected_sha), label)

            model_cls = _REV_MODEL_BY_KIND[r_kind]
            payload_obj = model_cls.model_validate(raw_payload)
            is_renamed_ir = isinstance(payload_obj, CertifiedVaultIR) and resolved_pid != orig_pid
            if is_renamed_ir:
                payload_obj = payload_obj.model_copy(update={"project_id": resolved_pid})

            raw_meta = env.get("metadata") or {"actor": "system", "reason": "bundle_import"}
            if not isinstance(raw_meta, dict):
                raise _sec_invalid(f"Invalid revision metadata for '{r_kind}'.")
            if raw_meta.get("actor") not in ("human", "agent", "system"):
                raw_meta = {**raw_meta, "actor": "human"}
            meta_obj = RevisionMetadata.model_validate(raw_meta)
            r_key = str(env.get("rev_key", ""))
            rev_id = str(env.get("revision_id") or "") or make_revision_id(
                r_kind, r_key, payload_obj
            )
            if is_renamed_ir:
                recomputed_rev_hashes[rev_id] = sha256_jcs(payload_obj)
            elif expected_sha:
                recomputed_rev_hashes[rev_id] = str(expected_sha)

            raw_parent = env.get("parent_rev_id")
            parent_rev_id = str(raw_parent) if raw_parent is not None else None
            validated_revs.append((rev_id, r_kind, r_key, parent_rev_id, payload_obj, meta_obj))

        artifact_envelopes, artifact_rev_ids = _validate_artifacts_entries(
            entries, orig_pid, resolved_pid, recomputed_rev_hashes
        )
        rev_ids = {r[0] for r in validated_revs} | artifact_rev_ids
        source_ids = (
            {s.source_id for s in sources_list}
            | ({s.source_id for s in snapshot.sources} if snapshot is not None else set())
            | set(profiles_by_src)
            | set(source_digests)
            | {e.key for e in artifact_envelopes if e.kind == ArtifactKind.SOURCE_PROFILE}
        )
        waves, wave_pins = _validate_waves_and_pins(
            entries,
            rev_ids=rev_ids,
            source_ids=source_ids,
            artifact_envelopes=artifact_envelopes,
        )

        target_manifest: TargetManifest | None = None
        tm_entry = next(
            ((k, v) for k, v in entries.items() if k.lower() == TARGET_MANIFEST_ENTRY),
            None,
        )
        if tm_entry is not None:
            tm_name, tm_raw = tm_entry
            tm_obj = parse_json(tm_raw, None, tm_name)
            target_manifest = rewrite_target_manifest_for_rename(
                TargetManifest.model_validate(tm_obj), orig_pid, resolved_pid
            )

        mcp_receipts = [
            ExternalMcpReceipt.model_validate(r)
            for r in parse_jsonl(
                entries.get("external_mcp_receipts.jsonl"), "external_mcp_receipts.jsonl"
            )
        ]
        ocr_receipts = [
            OcrPageReceipt.model_validate(r)
            for r in parse_jsonl(entries.get("ocr_receipts.jsonl"), "ocr_receipts.jsonl")
        ]
        grounding_receipts = [
            GroundingReceipt.model_validate(r)
            for r in parse_jsonl(
                entries.get("grounding_receipts.jsonl"), "grounding_receipts.jsonl"
            )
        ]
        audit_records = [
            AuditLogRecord.model_validate(r)
            for r in parse_jsonl(entries.get("audit.jsonl"), "audit.jsonl")
        ]
        explicit_dm_revs_by_doc = _merge_artifact_derived_records(
            artifact_envelopes,
            profiles_by_src,
            doc_maps_by_id,
            mcp_receipts,
            ocr_receipts,
            grounding_receipts,
        )
    except (ValidationError, CanonicalizationError) as exc:
        raise _sec_invalid(f"Invalid bundle metadata or revision payload: {exc}") from exc

    return PrevalidatedBundle(
        profiles_by_src=profiles_by_src,
        tables_by_src=tables_by_src,
        doc_maps_by_id=doc_maps_by_id,
        source_digests=source_digests,
        validated_revs=validated_revs,
        mcp_receipts=mcp_receipts,
        ocr_receipts=ocr_receipts,
        grounding_receipts=grounding_receipts,
        audit_records=audit_records,
        sources=sources_list,
        waves=waves,
        wave_pins=wave_pins,
        target_manifest=target_manifest,
        recomputed_rev_hashes=recomputed_rev_hashes,
        artifact_envelopes=artifact_envelopes,
        explicit_dm_revs_by_doc=explicit_dm_revs_by_doc,
    )


__all__ = [
    "PrevalidatedBundle",
    "SourceDigestEntry",
    "coerce_payload_dict",
    "make_revision_id",
    "parse_json",
    "parse_json_list",
    "parse_jsonl",
    "prevalidate_bundle_entries",
    "validate_source_digests",
]

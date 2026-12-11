"""Pre-validation helpers and strict v2 schemas for .opendv.zip bundle imports."""

from __future__ import annotations

from pydantic import ValidationError

from opendv.models.events import ExternalMcpReceipt, GroundingReceipt, OcrPageReceipt
from opendv.models.grounding_ext import CatalogDescriptionBundle, PinnedGlossaryRevision
from opendv.models.json_hasher import CanonicalizationError
from opendv.models.modeling_decisions import ProjectModelingDecision
from opendv.models.pii_tokenizer import REDACTED_LEAK_RE, detect_pii_in_value
from opendv.models.project import BundleProjectSnapshot, TargetManifest
from opendv.models.project_spi import (
    ARTIFACT_KIND_POLICIES,
    ArtifactEnvelope,
    ArtifactKind,
    WavePinOp,
    WaveRecord,
)
from opendv.models.sources import DocumentMap, SourceProfile, SourceSummary
from opendv.service.bundles._bundle_artifacts import (
    make_revision_id,
    rename_artifact_envelope,
    rewrite_target_manifest_for_rename,
)
from opendv.service.bundles._bundle_schema import (
    PrevalidatedBundle,
    SourceDigestEntry,
    _sec_invalid,
    _validate_pinned_glossary_obj,
    _verify_jcs_digest,
    parse_json,
    parse_json_list,
    parse_jsonl,
)
from opendv.service.bundles.zip_guard import TARGET_MANIFEST_ENTRY


def _validate_modeling_decision_payload(
    decision: ProjectModelingDecision,
    label: str,
) -> None:
    fields: list[tuple[str, str | None]] = [
        ("title", decision.title),
        ("selected_option_label", decision.selected_option_label),
        ("custom_direction", decision.custom_direction),
        ("rationale", decision.rationale),
        ("dedup_key", decision.dedup_key),
        *(("scope_entities", v) for v in decision.scope_entities),
        *(("scope_tables", v) for v in decision.scope_tables),
        *(("scope_concepts", v) for v in decision.scope_concepts),
    ]
    for field_name, val in fields:
        if not val:
            continue
        if REDACTED_LEAK_RE.search(val):
            raise _sec_invalid(
                f"Modeling decision '{decision.decision_id}' in '{label}' "
                f"contains forbidden redaction placeholder in '{field_name}'."
            )
        pii_tags = detect_pii_in_value(val, exempt_high_entropy=True)
        if pii_tags:
            raise _sec_invalid(
                f"Modeling decision '{decision.decision_id}' in '{label}' "
                f"contains raw PII ({','.join(pii_tags)}) in '{field_name}'."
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
            if policy.export_policy == "never":
                raise _sec_invalid(
                    f"Non-exportable artifact kind '{art.kind}' is forbidden in '{name}'."
                )
            if not policy.is_binary:
                if art.payload is None:
                    raise _sec_invalid(
                        f"Non-binary artifact '{art.revision_id}' in '{name}' missing payload."
                    )
                _verify_jcs_digest(item.get("payload"), art.content_sha256, name)
            if art.kind == ArtifactKind.TARGET_MANIFEST and art.payload is not None:
                TargetManifest.model_validate(art.payload)
            elif art.kind == ArtifactKind.PROJECT_GLOSSARY and art.payload is not None:
                _validate_pinned_glossary_obj(
                    PinnedGlossaryRevision.model_validate(art.payload), art.key
                )
            elif art.kind == ArtifactKind.CATALOG_DESCRIPTIONS and art.payload is not None:
                CatalogDescriptionBundle.model_validate(art.payload)
            elif art.kind == ArtifactKind.MODELING_DECISION and art.payload is not None:
                _validate_modeling_decision_payload(
                    ProjectModelingDecision.model_validate(art.payload), name
                )
            if art.revision_id in artifact_rev_ids:
                continue
            renamed_art = rename_artifact_envelope(art, orig_pid, resolved_pid)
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
                raise _sec_invalid(f"Duplicate wave_number '{wave.wave_number}' in 'waves.json'.")
            if wave.status == "OPEN":
                open_count += 1
                if open_count > 1:
                    raise _sec_invalid("Bundle 'waves.json' contains multiple OPEN waves.")
            elif wave.certification_status != "CERTIFIED":
                raise _sec_invalid(
                    f"Sealed wave '{wave.wave_id}' in 'waves.json' must be CERTIFIED."
                )
            wave_ids.add(wave.wave_id)
            wave_numbers.add(wave.wave_number)
            waves.append(wave)

    pins: list[WavePinOp] = []
    if "wave_pinned_revisions.json" in entries:
        raw_pins = parse_json_list(
            entries["wave_pinned_revisions.json"], "wave_pinned_revisions.json"
        )
        if raw_pins and not wave_ids:
            raise _sec_invalid(
                "Bundle has 'wave_pinned_revisions.json' entries without 'waves.json'."
            )
        for item in raw_pins:
            pin = WavePinOp.model_validate(item)
            if pin.wave_id not in wave_ids:
                raise _sec_invalid(f"Wave pin references unknown wave '{pin.wave_id}'.")
            if pin.revision_id not in rev_ids:
                raise _sec_invalid(
                    f"Wave pin references missing revision '{pin.revision_id}'."
                )
            if pin.source_id is not None and source_ids and pin.source_id not in source_ids:
                raise _sec_invalid(
                    f"Wave pin references unknown source '{pin.source_id}'."
                )
            pins.append(pin)

    if artifact_envelopes and not wave_ids:
        for env in artifact_envelopes:
            if env.wave_id is not None:
                wave_ids.add(env.wave_id)

    return waves, pins


def _merge_artifact_derived_records(
    artifact_envelopes: list[ArtifactEnvelope],
) -> tuple[
    dict[str, SourceProfile],
    dict[str, DocumentMap],
    list[ExternalMcpReceipt],
    list[OcrPageReceipt],
    list[GroundingReceipt],
    dict[str, set[str]],
]:
    profiles_by_src: dict[str, SourceProfile] = {}
    doc_maps_by_id: dict[str, DocumentMap] = {}
    mcp_receipts: list[ExternalMcpReceipt] = []
    ocr_receipts: list[OcrPageReceipt] = []
    grounding_receipts: list[GroundingReceipt] = []
    explicit_dm_revs_by_doc: dict[str, set[str]] = {}
    seen_mcp: set[str] = set()
    seen_ocr: set[str] = set()
    seen_grounding: set[str] = set()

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

    return (
        profiles_by_src,
        doc_maps_by_id,
        mcp_receipts,
        ocr_receipts,
        grounding_receipts,
        explicit_dm_revs_by_doc,
    )


def prevalidate_bundle_entries(
    entries: dict[str, bytes],
    orig_pid: str,
    resolved_pid: str,
    *,
    snapshot: BundleProjectSnapshot | None = None,
) -> PrevalidatedBundle:
    """Validate canonical v2 bundle entries before disk or DB writes."""
    try:
        sources_list = _validate_sources_json(entries, snapshot)
        source_digests = validate_source_digests(entries.get("source_digests.json"))
        artifact_envelopes, rev_ids = _validate_artifacts_entries(entries, orig_pid, resolved_pid)
        (
            profiles_by_src,
            doc_maps_by_id,
            mcp_receipts,
            ocr_receipts,
            grounding_receipts,
            explicit_dm_revs_by_doc,
        ) = _merge_artifact_derived_records(artifact_envelopes)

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
    except (ValidationError, CanonicalizationError) as exc:
        raise _sec_invalid(f"Invalid bundle metadata or artifact payload: {exc}") from exc

    return PrevalidatedBundle(
        profiles_by_src=profiles_by_src,
        doc_maps_by_id=doc_maps_by_id,
        source_digests=source_digests,
        mcp_receipts=mcp_receipts,
        ocr_receipts=ocr_receipts,
        grounding_receipts=grounding_receipts,
        sources=sources_list,
        waves=waves,
        wave_pins=wave_pins,
        target_manifest=target_manifest,
        artifact_envelopes=artifact_envelopes,
        explicit_dm_revs_by_doc=explicit_dm_revs_by_doc,
    )


__all__ = [
    "PrevalidatedBundle",
    "SourceDigestEntry",
    "make_revision_id",
    "parse_json",
    "parse_json_list",
    "parse_jsonl",
    "prevalidate_bundle_entries",
    "validate_source_digests",
]

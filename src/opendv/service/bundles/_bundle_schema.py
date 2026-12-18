"""Bundle import schema models, JSON/JSONL parsers, and JCS/glossary helpers."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from opendv.grounding.providers.glossary.loader import (
    load_glossary,
    validate_glossary_references,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import ExternalMcpReceipt, GroundingReceipt, OcrPageReceipt
from opendv.models.grounding_ext import (
    CatalogDescriptionBundle,
    PinnedGlossaryRevision,
    RawDescriptionEntry,
)
from opendv.models.json_hasher import CanonicalizationError, loads_jcs, sha256_jcs
from opendv.models.merkle import (
    CatalogDescriptionSlice,
    MerkleArtifactManifest,
    TableOverlapSlice,
)
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.project import TargetManifest
from opendv.models.project_spi import ArtifactEnvelope, ArtifactKind, WavePinOp, WaveRecord
from opendv.models.sources import DocumentMap, SourceProfile, SourceSummary, TableProfile
from opendv.service.bundles._streaming_jsonl import (
    KIND_ALLOWED_LEAF_KINDS,
    LOGICAL_SHA_KEY,
    MANIFEST_SHA_KEY,
    compute_manifest_self_sha256,
)
from opendv.service.bundles.zip_guard import (
    MAX_JSON_NESTING_DEPTH,
    MAX_JSON_OBJECT_BYTES,
    parse_json_bounded,
    parse_jsonl_bounded,
)
from opendv.sources.clustering import build_table_index_entries

_MERKLE_HEADER_META_KEYS: frozenset[str] = frozenset(
    {"_merkle_order", LOGICAL_SHA_KEY, MANIFEST_SHA_KEY}
)


def _validate_pinned_glossary_obj(payload_obj: PinnedGlossaryRevision, label_key: str) -> None:
    if not payload_obj.active:
        return
    yaml_sha = hashlib.sha256(payload_obj.yaml_text.encode("utf-8")).hexdigest()
    if yaml_sha.lower() != payload_obj.glossary_sha256.lower():
        raise OpenDVError(
            f"PinnedGlossaryRevision '{label_key}' glossary_sha256 mismatch.",
            error_code=ErrorCode.BUNDLE_HASH_MISMATCH,
        )
    try:
        loaded_glossary = load_glossary(glossary_text=payload_obj.yaml_text)
        validate_glossary_references(loaded_glossary.document)
    except OpenDVError as exc:
        raise OpenDVError(
            f"Invalid pinned glossary '{label_key}' in bundle: {exc}",
            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        ) from exc


class SourceDigestEntry(BaseModel):
    """Strict schema for a single source entry in source_digests.json."""

    model_config = ConfigDict(strict=True, extra="ignore")

    binary_sha256: str | None = None
    approved_scan_pages: list[int] = Field(default_factory=list)


@dataclass(frozen=True, slots=True)
class PrevalidatedBundle:
    """Validated in-memory v2 bundle models prior to any disk or DB mutation."""

    profiles_by_src: dict[str, SourceProfile]
    doc_maps_by_id: dict[str, DocumentMap]
    source_digests: dict[str, SourceDigestEntry]
    mcp_receipts: list[ExternalMcpReceipt]
    ocr_receipts: list[OcrPageReceipt]
    grounding_receipts: list[GroundingReceipt]
    sources: list[SourceSummary] = field(default_factory=list)
    waves: list[WaveRecord] = field(default_factory=list)
    wave_pins: list[WavePinOp] = field(default_factory=list)
    target_manifest: TargetManifest | None = None
    artifact_envelopes: list[ArtifactEnvelope] = field(default_factory=list)
    explicit_dm_revs_by_doc: dict[str, set[str]] = field(default_factory=dict)
    table_fp_map: dict[str, str] = field(default_factory=dict)
    merkle_rev_remap: dict[str, str] = field(default_factory=dict)
    active_src_by_table_sha: dict[str, list[str]] = field(default_factory=dict)
    active_src_by_overlap_sha: dict[str, list[str]] = field(default_factory=dict)
    source_profile_blob_shas: frozenset[str] = field(default_factory=frozenset)
    catalog_blob_shas: frozenset[str] = field(default_factory=frozenset)
    has_merkle_source_profiles: bool = False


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
    if raw:
        return parse_jsonl_bounded(
            raw,
            max_line_bytes=MAX_JSON_OBJECT_BYTES,
            max_depth=MAX_JSON_NESTING_DEPTH,
            label=label,
        )
    return []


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


def validate_merkle_artifact_envelope(
    art: ArtifactEnvelope,
    label: str,
    verified_blob_kinds: Mapping[str, str] | None,
) -> MerkleArtifactManifest:
    """Validate a `merkle_v1` manifest envelope, digests, allowed leaf kinds, and blob refs."""
    manifest = MerkleArtifactManifest.model_validate(art.payload)
    if manifest.artifact_kind != art.kind:
        raise _sec_invalid(
            f"Merkle manifest kind '{manifest.artifact_kind}' != '{art.kind}' in '{label}'."
        )
    allowed_kinds = KIND_ALLOWED_LEAF_KINDS.get(art.kind, frozenset())
    extra_kinds = set(manifest.sorted_leaves) - allowed_kinds
    if extra_kinds:
        raise _sec_invalid(
            f"Unexpected Merkle leaf kind(s) {sorted(extra_kinds)} for '{art.kind}' in '{label}'."
        )
    rec_self = manifest.header.get(MANIFEST_SHA_KEY)
    calc_self = compute_manifest_self_sha256(
        manifest.artifact_kind, manifest.header, manifest.sorted_leaves
    )
    if not isinstance(rec_self, str) or rec_self != calc_self:
        raise OpenDVError(
            f"Merkle manifest self-digest mismatch for '{art.revision_id}' in '{label}'.",
            error_code=ErrorCode.BUNDLE_HASH_MISMATCH,
        )
    rec_logical = manifest.header.get(LOGICAL_SHA_KEY)
    if not isinstance(rec_logical, str) or rec_logical != art.content_sha256:
        raise OpenDVError(
            f"Logical SHA mismatch in manifest '{art.revision_id}' ({label}).",
            error_code=ErrorCode.BUNDLE_HASH_MISMATCH,
        )
    if verified_blob_kinds is not None:
        for ekind, mapping in manifest.sorted_leaves.items():
            for ekey, esha in mapping.items():
                actual_kind = verified_blob_kinds.get(esha)
                if actual_kind is None:
                    raise OpenDVError(
                        f"Missing Merkle blob '{ekind}:{ekey}' ({esha}) for '{art.revision_id}'.",
                        error_code=ErrorCode.BUNDLE_HASH_MISMATCH,
                    )
                if actual_kind != ekind:
                    raise _sec_invalid(
                        f"Blob kind mismatch '{ekind}:{ekey}' ({esha}): got '{actual_kind}'."
                    )
    clean_hdr = {k: v for k, v in manifest.header.items() if k not in _MERKLE_HEADER_META_KEYS}
    if art.kind == ArtifactKind.SOURCE_PROFILE:
        clean_hdr.setdefault("tables", [])
        clean_hdr.setdefault("pk_containment_overlaps", [])
        SourceProfile.model_validate(clean_hdr)
    elif art.kind == ArtifactKind.CATALOG_DESCRIPTIONS:
        clean_hdr.setdefault("entries", [])
        CatalogDescriptionBundle.model_validate(clean_hdr)
    return manifest


def build_pass2_leaf_validator(
    prevalidated: PrevalidatedBundle,
) -> tuple[
    Callable[[str, str, str, dict[str, Any]], None],
    Callable[[], dict[str, list[dict[str, Any]]]],
]:
    """Build Pass-2 `.jsonl` leaf validator and compact `tables_index` collector."""
    clustered_by_src: dict[str, list[dict[str, Any]]] = {}
    unclustered_by_src: dict[str, list[TableProfile]] = {}
    overlaps_by_src: dict[str, list[PkContainmentOverlap]] = {}
    seen_blob_keys: set[tuple[str, str]] = set()
    active_map = prevalidated.active_src_by_table_sha
    overlap_src_map = prevalidated.active_src_by_overlap_sha
    sp_shas = prevalidated.source_profile_blob_shas
    cat_shas = prevalidated.catalog_blob_shas

    def _on_leaf(sha: str, ekind: str, _ekey: str, leaf: dict[str, Any]) -> None:
        blob_key = (sha, ekind)
        if blob_key in seen_blob_keys:
            return
        seen_blob_keys.add(blob_key)
        try:
            if ekind == "catalog_description_slice" and sha in cat_shas:
                slc = CatalogDescriptionSlice.model_validate(leaf)
                for raw_entry in slc.column_descriptions.values():
                    RawDescriptionEntry.model_validate(loads_jcs(raw_entry))
            elif ekind == "table_overlap_slice" and sha in sp_shas:
                ov_slice = TableOverlapSlice.model_validate(leaf)
                if ov_slice.overlaps:
                    for src_id in overlap_src_map.get(sha, ()):
                        overlaps_by_src.setdefault(src_id, []).extend(ov_slice.overlaps)
            elif ekind == "table_profile" and sha in sp_shas:
                tbl = TableProfile.model_validate(leaf)
                src_ids = active_map.get(sha)
                if not src_ids:
                    return
                for src_id in src_ids:
                    if tbl.cluster_id:
                        entry = build_table_index_entries(
                            [tbl], src_id, precomputed_clusters={tbl.table_id: tbl.cluster_id}
                        )[0]
                        clustered_by_src.setdefault(src_id, []).append(
                            entry.model_dump(mode="json")
                        )
                    else:
                        unclustered_by_src.setdefault(src_id, []).append(tbl)
        except (ValidationError, CanonicalizationError, ValueError, TypeError) as exc:
            raise _sec_invalid(f"Invalid Merkle leaf '{ekind}' ({sha}): {exc}") from exc

    def _finalize() -> dict[str, list[dict[str, Any]]]:
        out: dict[str, list[dict[str, Any]]] = {}
        for src_id in set(clustered_by_src) | set(unclustered_by_src):
            rows = list(clustered_by_src.get(src_id, ()))
            pending = unclustered_by_src.get(src_id)
            if pending:
                rows.extend(
                    e.model_dump(mode="json")
                    for e in build_table_index_entries(
                        pending,
                        src_id,
                        containment_overlaps=overlaps_by_src.get(src_id, ()),
                    )
                )
            rows.sort(key=lambda r: str(r.get("table_name", "")))
            out[src_id] = rows
        return out

    return _on_leaf, _finalize


__all__ = [
    "PrevalidatedBundle",
    "SourceDigestEntry",
    "_sec_invalid",
    "_validate_pinned_glossary_obj",
    "_verify_jcs_digest",
    "build_pass2_leaf_validator",
    "parse_json",
    "parse_json_list",
    "parse_jsonl",
    "validate_merkle_artifact_envelope",
]

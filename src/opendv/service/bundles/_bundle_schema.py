"""Bundle import schema models, JSON/JSONL parsers, and JCS/glossary helpers."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from opendv.grounding.providers.glossary.loader import (
    load_glossary,
    validate_glossary_references,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import ExternalMcpReceipt, GroundingReceipt, OcrPageReceipt
from opendv.models.grounding_ext import PinnedGlossaryRevision
from opendv.models.json_hasher import CanonicalizationError, sha256_jcs
from opendv.models.project import TargetManifest
from opendv.models.project_spi import ArtifactEnvelope, WavePinOp, WaveRecord
from opendv.models.sources import DocumentMap, SourceProfile, SourceSummary
from opendv.service.bundles.zip_guard import (
    MAX_JSON_NESTING_DEPTH,
    MAX_JSON_OBJECT_BYTES,
    parse_json_bounded,
    parse_jsonl_bounded,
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


__all__ = [
    "PrevalidatedBundle",
    "SourceDigestEntry",
    "_sec_invalid",
    "_validate_pinned_glossary_obj",
    "_verify_jcs_digest",
    "parse_json",
    "parse_json_list",
    "parse_jsonl",
]

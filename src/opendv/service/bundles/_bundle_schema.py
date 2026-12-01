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
from opendv.models.diagnostics import AntiPatternJustification
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import (
    AuditLogRecord,
    ExternalMcpReceipt,
    GroundingReceipt,
    OcrPageReceipt,
)
from opendv.models.grounding_ext import CatalogDescriptionBundle, PinnedGlossaryRevision
from opendv.models.json_hasher import CanonicalizationError, sha256_jcs
from opendv.models.ontology import GraphAOntology
from opendv.models.project import (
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
    ArtifactEnvelope,
    WavePinOp,
    WaveRecord,
)
from opendv.models.sources import DocumentMap, SourceProfile, SourceSummary, TableIndexEntry
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.service.bundles.zip_guard import (
    MAX_JSON_NESTING_DEPTH,
    MAX_JSON_OBJECT_BYTES,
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
    "pinned_glossary": PinnedGlossaryRevision,
    "catalog_descriptions": CatalogDescriptionBundle,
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
    ("pinned_glossaries.json", "pinned_glossary"),
    ("catalog_descriptions.json", "catalog_descriptions"),
)


def _validate_pinned_glossary_obj(payload_obj: PinnedGlossaryRevision, label_key: str) -> None:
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

"""Shared receipt verification, document map resolution, and glossary digest helpers."""

from __future__ import annotations

from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from typing import Any

from opendv.grounding.providers.pack.loader import get_bundled_reference_pack_digests
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import GroundingReceipt
from opendv.models.grounding_ext import PinnedGlossaryRevision
from opendv.models.ontology import CanonicalBusinessConcept, ExternalMapping
from opendv.models.project_spi import ArtifactKind
from opendv.models.sources import DocumentMap
from opendv.project.core.service import ProjectService
from opendv.service._mcp_ports import list_all_project_artifacts
from opendv.service._project_glossary import get_active_glossary

_FIBO_PACK_ID_ALIASES: frozenset[str] = frozenset({"fibo-core", "fibo_v2", "fibo"})


def resolve_document_map(source_row: Mapping[str, Any]) -> DocumentMap | None:
    """Resolve parsed DocumentMap from a hydrated mapping carrying `document_map` or JSON."""
    doc_map = source_row.get("document_map")
    if isinstance(doc_map, DocumentMap):
        return doc_map
    if doc_map is not None:
        return DocumentMap.model_validate(doc_map)
    raw_json = source_row.get("document_map_json")
    if isinstance(raw_json, str) and raw_json.strip():
        return DocumentMap.model_validate_json(raw_json)
    return None


def build_doc_maps_by_id(
    project_service: ProjectService,
    project_id: str,
) -> tuple[dict[str, DocumentMap], frozenset[str]]:
    """Index all source DocumentMaps by source_id and doc_id, tracking absent binaries."""
    view = project_service.get_project_view(project_id)
    by_source = {
        art.key: art
        for art in list_all_project_artifacts(
            project_service,
            project_id,
            kind=ArtifactKind.DOCUMENT_MAP,
            is_active_only=True,
            include_payload=True,
        )
        if art.payload is not None
    }
    doc_maps: dict[str, DocumentMap] = {}
    absent: set[str] = set()
    for src in view.sources:
        art = by_source.get(src.source_id)
        if art is None or art.payload is None:
            continue
        dmap = DocumentMap.model_validate(art.payload)
        doc_maps[src.source_id] = dmap
        doc_maps[dmap.doc_id] = dmap
        if src.status == "METADATA_ONLY_BINARY_ABSENT":
            absent.add(src.source_id)
            absent.add(dmap.doc_id)
    return doc_maps, frozenset(absent)


def collect_active_glossary_digests(
    project_service: ProjectService,
    project_id: str,
    *,
    include_historical: bool = False,
) -> frozenset[str]:
    """Collect active persisted glossary SHA-256 digests from `core.project_glossary`."""
    if not include_historical:
        pin = get_active_glossary(project_service, project_id)
        if (
            pin is not None
            and pin.provenance != "imported_unverified"
            and pin.glossary_sha256.strip()
        ):
            return frozenset({pin.glossary_sha256.strip().lower()})
        return frozenset()

    digests: set[str] = set()
    for art in list_all_project_artifacts(
        project_service,
        project_id,
        kind=ArtifactKind.PROJECT_GLOSSARY,
        include_payload=True,
    ):
        if art.payload is None:
            continue
        pin_item = PinnedGlossaryRevision.model_validate(art.payload)
        if (
            pin_item.active
            and pin_item.glossary_sha256.strip()
        ):
            digests.add(pin_item.glossary_sha256.strip().lower())
    return frozenset(digests)


def verify_pack_digest(
    receipt: GroundingReceipt,
    *,
    expected_fibo_sha256: str | None = None,
    allowed_glossary_digests: AbstractSet[str] = frozenset(),
    allowed_reference_pack_digests: Mapping[str, str] | None = None,
) -> bool:
    """Verify receipt.reference_pack_sha256 strictly scoped by reference_pack_id."""
    got = receipt.reference_pack_sha256.strip().lower()
    if receipt.reference_pack_id == "glossary":
        return got in allowed_glossary_digests
    is_fibo_alias = receipt.reference_pack_id in _FIBO_PACK_ID_ALIASES
    if is_fibo_alias and expected_fibo_sha256 is not None:
        return got == expected_fibo_sha256.strip().lower()
    ref_digests = (
        allowed_reference_pack_digests
        if allowed_reference_pack_digests is not None
        else get_bundled_reference_pack_digests()
    )
    expected_pack_sha = ref_digests.get(receipt.reference_pack_id)
    if expected_pack_sha is None and is_fibo_alias:
        expected_pack_sha = ref_digests.get("fibo-core")
    if expected_pack_sha is not None:
        return got == expected_pack_sha.strip().lower()
    return False


def verify_receipt_target_scope(
    receipt: GroundingReceipt,
    concept: CanonicalBusinessConcept | None = None,
    *,
    table_fp_map: Mapping[str, str] | None = None,
    doc_maps_by_id: Mapping[str, DocumentMap] | None = None,
    absent_doc_ids: AbstractSet[str] = frozenset(),
) -> bool:
    """Verify receipt target coordinates, schema/page digests, and optional concept scope."""
    if receipt.target_kind in ("table_anchor", "column"):
        if receipt.table_id is None:
            return False
        if (
            table_fp_map is not None
            and table_fp_map.get(receipt.table_id) != receipt.schema_fingerprint
        ):
            return False
        if concept is None:
            return True
        return any(
            b.table_id == receipt.table_id
            and (receipt.target_kind == "table_anchor" or b.col_name == receipt.source_column)
            for b in concept.table_bindings
        )

    if receipt.doc_id is None or receipt.page_number is None or receipt.doc_sha256 is None:
        return False
    if receipt.doc_id in absent_doc_ids:
        return False
    canonical_doc_ids = {receipt.doc_id}
    if doc_maps_by_id is not None:
        dmap = doc_maps_by_id.get(receipt.doc_id)
        if dmap is None or dmap.doc_id in absent_doc_ids:
            return False
        canonical_doc_ids.add(dmap.doc_id)
        page_spec = next((p for p in dmap.pages if p.page_number == receipt.page_number), None)
        if page_spec is None or page_spec.canonical_text_sha256 != receipt.doc_sha256:
            return False
    if concept is None:
        return True
    return any(
        c.doc_id in canonical_doc_ids
        and c.page_number == receipt.page_number
        and (c.content_sha256 is None or c.content_sha256 == receipt.doc_sha256)
        for c in concept.source_citations
    )


def verify_grounding_receipt_binding(
    mapping: ExternalMapping,
    concept: CanonicalBusinessConcept,
    *,
    actor: str,
    receipts_by_id: Mapping[str, GroundingReceipt] | None,
    table_fp_map: Mapping[str, str],
    doc_maps_by_id: Mapping[str, DocumentMap] | None = None,
    active_glossary_digests: AbstractSet[str] = frozenset(),
    expected_fibo_sha256: str | None = None,
    allowed_reference_pack_digests: Mapping[str, str] | None = None,
) -> None:
    """Fail closed unless a non-null grounding_receipt_id matches server receipt + scope."""
    rid = mapping.grounding_receipt_id
    if rid is None:
        return
    rcpt = (receipts_by_id or {}).get(rid)
    if (
        rcpt is None
        or rcpt.provenance != "server_verified"
        or rcpt.mapping_type == "skos:relatedMatch"
    ):
        raise OpenDVError(
            f"Invalid grounding_receipt_id '{rid}' on '{concept.concept_uri}'.",
            error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
        )
    pred_ok = (
        rcpt.mapping_type == mapping.mapping_type
        if actor == "agent"
        else {rcpt.mapping_type, mapping.mapping_type} <= {"skos:exactMatch", "skos:closeMatch"}
    )
    if (
        not pred_ok
        or rcpt.standard_uri != mapping.standard_uri
        or rcpt.reference_pack_id != mapping.reference_pack_id
        or rcpt.reference_pack_sha256 != mapping.reference_pack_sha256
        or rcpt.confidence != mapping.confidence
    ):
        raise OpenDVError(
            f"Grounding receipt '{rid}' mismatch on '{concept.concept_uri}'.",
            error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
        )
    bundled_digests = get_bundled_reference_pack_digests()
    should_check_digest = (
        rcpt.reference_pack_id == "glossary"
        or expected_fibo_sha256 is not None
        or allowed_reference_pack_digests is not None
        or (rcpt.reference_pack_id != "fibo-core" and rcpt.reference_pack_id in bundled_digests)
    )
    if should_check_digest and not verify_pack_digest(
        rcpt,
        expected_fibo_sha256=expected_fibo_sha256,
        allowed_glossary_digests=active_glossary_digests,
        allowed_reference_pack_digests=(
            allowed_reference_pack_digests
            if allowed_reference_pack_digests is not None
            else bundled_digests
        ),
    ):
        kind_label = "Glossary" if rcpt.reference_pack_id == "glossary" else "Reference pack"
        raise OpenDVError(
            f"{kind_label} grounding receipt '{rid}' SHA mismatch on '{concept.concept_uri}'.",
            error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
        )
    if not verify_receipt_target_scope(
        rcpt,
        concept,
        table_fp_map=table_fp_map,
        doc_maps_by_id=doc_maps_by_id,
    ):
        raise OpenDVError(
            f"Grounding receipt '{rid}' scope mismatch on '{concept.concept_uri}'.",
            error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
        )


__all__ = [
    "build_doc_maps_by_id",
    "collect_active_glossary_digests",
    "resolve_document_map",
    "verify_grounding_receipt_binding",
    "verify_pack_digest",
    "verify_receipt_target_scope",
]

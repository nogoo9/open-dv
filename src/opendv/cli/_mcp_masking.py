"""Layer-5 MCP PII, secret, and scan-consent masking helpers (split from `_mcp_resources.py`)."""

from __future__ import annotations

from typing import Any

from opendv.cli._mcp_redaction import _MCP_SQL_KEYS, _redact_dict_secrets
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import OcrPageReceipt
from opendv.models.merkle import DECOMPOSABLE_ARTIFACT_KINDS, MerkleArtifactManifest
from opendv.models.pii_tokenizer import (
    detect_pii_in_column_name,
    mask_cell_value,
    mask_pii_text,
    redact_pii_value_frequencies,
)
from opendv.models.project_spi import ArtifactEnvelope, ArtifactKind
from opendv.models.sources import DocumentMap, SourceProfile, TableProfile
from opendv.service import OpenDVService
from opendv.service._mcp_scout_tools import _mask_table_profile


def _approved_pages_for_doc(
    svc: OpenDVService,
    project_id: str,
    doc_id: str,
    env: ArtifactEnvelope,
    *,
    document_map_rev_id: str | None = None,
) -> set[int]:
    def _from_map(consent: dict[str, list[int]] | None) -> set[int]:
        mapping = consent or {}
        if env.key in mapping:
            return set(mapping[env.key])
        if doc_id in mapping:
            return set(mapping[doc_id])
        return set()

    def _from_sources() -> set[int]:
        sources = svc.list_sources(project_id)
        src = next((s for s in sources if s.source_id == env.key), None)
        if src is None:
            src = next((s for s in sources if s.source_id == doc_id), None)
        return set(src.approved_scan_pages) if src is not None else set()

    waves = svc.list_waves(project_id)
    if env.wave_id is not None:
        wave = next((w for w in waves if w.wave_id == env.wave_id), None)
        if wave is None:
            return set()
        if wave.status == "SEALED":
            return _from_map(wave.frozen_source_consent)
        return _from_sources()

    if document_map_rev_id is not None:
        try:
            dm_env = svc.get_artifact(project_id, revision_id=document_map_rev_id)
        except OpenDVError as exc:
            if exc.error_code != ErrorCode.RESOURCE_NOT_FOUND:
                raise
        else:
            if dm_env.wave_id is not None:
                dm_wave = next((w for w in waves if w.wave_id == dm_env.wave_id), None)
                if dm_wave is None:
                    return set()
                if dm_wave.status == "SEALED":
                    return _from_map(dm_wave.frozen_source_consent)
                return _from_sources()

    sealed_waves = [w for w in waves if w.status == "SEALED"]
    for sw in sealed_waves:
        pins = svc.get_wave_detail(project_id, sw.wave_id).pinned_revisions
        if any(p.revision_id == env.revision_id for p in pins):
            return _from_map(sw.frozen_source_consent)

    if any(w.status == "OPEN" for w in waves):
        return _from_sources()
    if sealed_waves:
        latest_sealed = max(sealed_waves, key=lambda w: w.wave_number)
        return _from_map(latest_sealed.frozen_source_consent)
    return set()


def _mask_single_table_profile(tbl: TableProfile) -> TableProfile:
    base_tbl = _mask_table_profile(tbl)
    masked_cols = []
    for orig, masked_col in zip(tbl.columns, base_tbl.columns, strict=True):
        pii_sup = orig.shape_stats is not None and orig.shape_stats.pii_suppressed
        name_tags = detect_pii_in_column_name(orig.col_name)
        is_pii = bool(orig.pii_tags) or pii_sup or bool(name_tags)
        eff_tags = list(orig.pii_tags) or name_tags or (["pii_suppressed"] if pii_sup else [])
        masked_cols.append(
            masked_col.model_copy(
                update={
                    "sample_values": [
                        mask_cell_value(v, col_name=orig.col_name, column_pii_tags=eff_tags)
                        for v in masked_col.sample_values[:5]
                    ],
                    "top_value_frequencies": redact_pii_value_frequencies(
                        orig.top_value_frequencies, is_pii_col=is_pii, col_name=orig.col_name
                    ),
                    "shape_stats": None,
                }
            )
        )
    return base_tbl.model_copy(update={"columns": masked_cols})


def _validate_merkle_manifest_for_kind(
    kind: ArtifactKind, payload: dict[str, Any]
) -> MerkleArtifactManifest:
    if kind not in DECOMPOSABLE_ARTIFACT_KINDS:
        raise OpenDVError(
            f"Artifact kind '{kind}' does not support merkle_v1 manifests.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            context={"artifact_kind": str(kind)},
        )
    manifest = MerkleArtifactManifest.model_validate(payload)
    if manifest.artifact_kind != kind:
        raise OpenDVError(
            f"Merkle manifest artifact_kind '{manifest.artifact_kind}' != '{kind}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            context={"artifact_kind": str(kind)},
        )
    return manifest


def _mask_source_profile_payload(payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("envelope_version") == "merkle_v1":
        manifest = _validate_merkle_manifest_for_kind(ArtifactKind.SOURCE_PROFILE, payload)
        hdr = dict(manifest.header)
        if isinstance(hdr.get("tables"), list):
            hdr["tables"] = [
                _mask_single_table_profile(TableProfile.model_validate(t)).model_dump(mode="json")
                for t in hdr["tables"]
            ]
        return manifest.model_copy(update={"header": hdr}).model_dump(mode="json")
    prof = SourceProfile.model_validate(payload)
    return prof.model_copy(
        update={"tables": [_mask_single_table_profile(t) for t in prof.tables]}
    ).model_dump(mode="json")


def _mask_document_map_payload(
    svc: OpenDVService, project_id: str, env: ArtifactEnvelope, payload: dict[str, Any]
) -> dict[str, Any]:
    dm = DocumentMap.model_validate(payload)
    approved = _approved_pages_for_doc(svc, project_id, dm.doc_id, env)
    masked_pages = [
        page.model_copy(update={"heading_preview": "", "table_headers": []})
        if page.is_scanned_or_low_density and page.page_number not in approved
        else page.model_copy(
            update={
                "heading_preview": mask_pii_text(page.heading_preview),
                "table_headers": [mask_pii_text(h) for h in page.table_headers],
            }
        )
        for page in dm.pages
    ]
    return dm.model_copy(
        update={"approved_scan_pages": sorted(approved), "pages": masked_pages}
    ).model_dump(mode="json")


def _mask_ocr_receipt_payload(
    svc: OpenDVService, project_id: str, env: ArtifactEnvelope, payload: dict[str, Any]
) -> dict[str, Any]:
    rec = OcrPageReceipt.model_validate(payload)
    approved = _approved_pages_for_doc(
        svc, project_id, rec.doc_id, env, document_map_rev_id=rec.document_map_rev_id
    )
    if rec.page_number not in approved:
        raise OpenDVError(
            f"OCR receipt '{rec.receipt_id}' for scanned page {rec.page_number} of "
            f"'{rec.doc_id}' requires explicit scan approval.",
            error_code=ErrorCode.UNREDACTED_SCAN_BLOCKED,
            context={"doc_id": rec.doc_id, "page_number": rec.page_number},
        )
    return rec.model_copy(
        update={"ocr_text_masked": mask_pii_text(rec.ocr_text_masked)}
    ).model_dump(mode="json")


def mask_artifact_envelope(
    svc: OpenDVService, project_id: str, env: ArtifactEnvelope
) -> ArtifactEnvelope:
    """Apply Layer-5 PII, secret, and scan-consent masking to an ArtifactEnvelope."""
    if env.payload is None:
        return env
    if env.kind in (ArtifactKind.SOURCE_ATTACHMENT, ArtifactKind.TARGET_CONFIG):
        return env.model_copy(update={"payload": None})
    if env.kind == ArtifactKind.SOURCE_PROFILE:
        masked: dict[str, Any] = _mask_source_profile_payload(env.payload)
    elif env.payload.get("envelope_version") == "merkle_v1":
        manifest = _validate_merkle_manifest_for_kind(env.kind, env.payload)
        masked = manifest.model_dump(mode="json")
    elif env.kind == ArtifactKind.DOCUMENT_MAP:
        masked = _mask_document_map_payload(svc, project_id, env, env.payload)
    elif env.kind == ArtifactKind.OCR_RECEIPT:
        masked = _mask_ocr_receipt_payload(svc, project_id, env, env.payload)
    elif env.kind == ArtifactKind.MCP_RECEIPT:
        masked = _redact_dict_secrets(env.payload, strip_keys=_MCP_SQL_KEYS)
        if isinstance(masked.get("masked_excerpt"), str):
            masked["masked_excerpt"] = mask_pii_text(masked["masked_excerpt"])
    else:
        return env
    return env.model_copy(update={"payload": masked})


__all__ = [
    "mask_artifact_envelope",
]

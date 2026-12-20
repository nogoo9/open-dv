"""Canonical FreshnessEnvelope projection and stateless raw dict readers for 10k scale."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from pydantic import BaseModel

from opendv.models.errors import PAYLOAD_INLINE_LIMIT_EXCEEDED, ErrorCode, OpenDVError
from opendv.models.json_hasher import sha256_jcs
from opendv.models.project_spi import ArtifactEnvelope, ArtifactKind, WaveRecord
from opendv.models.wire_dtos_visibility import (
    FreshnessEnvelope,
    PageMeta,
    SourceOriginKind,
    UiConfidenceTier,
)
from opendv.project.core.service import ProjectService
from opendv.service._mcp_ports import list_all_project_artifacts
from opendv.service._wave_doc_resolve import resolve_sealed_wave_pin
from opendv.service.workflows._discovery_wave_ops import resolve_wave_record
from opendv.service.workflows._run_adapters import validate_project_id_or_error
from opendv.service.workflows._vault_provenance import compute_wave_input_provenance


def prepare_vault_read_context(
    project_service: ProjectService,
    project_id: str,
    *,
    wave_id: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[str, int, int, WaveRecord | None, ArtifactEnvelope, FreshnessEnvelope]:
    """Resolve validated project_id, page bounds, active IR envelope, and freshness."""
    clean_pid = validate_project_id_or_error(project_id)
    eff_limit, eff_offset = validate_page_bounds(limit, offset)
    _, target_wave, ir_env, _ = resolve_wave_and_ir_envelope(
        project_service, clean_pid, wave_id=wave_id
    )
    if ir_env is None or not isinstance(ir_env.payload, dict):
        raise OpenDVError(
            f"Project '{clean_pid}' has no active certified Vault IR.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    eff_wave_id = target_wave.wave_id if target_wave else wave_id
    freshness = compute_freshness_envelope(project_service, clean_pid, wave_id=eff_wave_id)
    return clean_pid, eff_limit, eff_offset, target_wave, ir_env, freshness


DEFAULT_MAX_INLINE_BYTES = 262_144
MIN_INLINE_BYTES_LOWER = 1024
MAX_INLINE_BYTES_UPPER = 16_777_204


def enforce_max_inline_bytes(model: BaseModel, max_inline_bytes: int | None) -> None:
    """Enforce inline JSON payload limit, raising 413 ARCHIVE_SIZE_LIMIT_EXCEEDED if exceeded."""
    if max_inline_bytes is None:
        return
    if max_inline_bytes < MIN_INLINE_BYTES_LOWER or max_inline_bytes > MAX_INLINE_BYTES_UPPER:
        raise OpenDVError(
            f"Invalid max_inline_bytes={max_inline_bytes} "
            f"(expected {MIN_INLINE_BYTES_LOWER}..{MAX_INLINE_BYTES_UPPER}).",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    payload_bytes = len(model.model_dump_json().encode("utf-8"))
    if payload_bytes > max_inline_bytes:
        raise OpenDVError(
            f"Inline JSON response ({payload_bytes} bytes) exceeds "
            f"max_inline_bytes={max_inline_bytes}.",
            error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
            context={
                "reason": PAYLOAD_INLINE_LIMIT_EXCEEDED,
                "payload_bytes": payload_bytes,
                "max_inline_bytes": max_inline_bytes,
            },
        )


def validate_page_bounds(limit: int, offset: int) -> tuple[int, int]:
    """Validate API pagination cursor bounds (1 <= limit <= 200, offset >= 0)."""
    if limit < 1 or limit > 200 or offset < 0:
        raise OpenDVError(
            f"Invalid pagination parameters limit={limit} (1..200), offset={offset} (>=0).",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    return limit, offset


def build_page_meta[T](
    items: Sequence[T],
    *,
    limit: int,
    offset: int,
    facets: dict[str, dict[str, int]] | None = None,
) -> tuple[PageMeta, list[T]]:
    """Slice validated items cleanly and construct PageMeta."""
    total = len(items)
    sliced = list(items[offset : offset + limit])
    page = PageMeta(
        total=total,
        limit=limit,
        offset=offset,
        has_more=(offset + len(sliced)) < total,
        facets=facets or {},
    )
    return page, sliced


def resolve_wave_and_ir_envelope(
    project_service: ProjectService,
    project_id: str,
    *,
    wave_id: str | None = None,
) -> tuple[Any, WaveRecord | None, ArtifactEnvelope | None, bool]:
    """Return (ProjectView, target_wave, ir_envelope_or_none, is_sealed_fallback)."""
    clean_pid = validate_project_id_or_error(project_id)
    view = project_service.get_project_view(clean_pid)
    open_wave = resolve_wave_record(view, view.open_wave_id) if view.open_wave_id else None
    sealed_wave = (
        resolve_wave_record(view, view.latest_sealed_wave_id)
        if view.latest_sealed_wave_id
        else None
    )
    target_wave = (
        resolve_wave_record(view, wave_id) if wave_id is not None else (open_wave or sealed_wave)
    )

    rev_id: str | None = target_wave.active_vault_ir_rev_id if target_wave is not None else None
    is_fallback = False
    if rev_id is None and target_wave is not None and target_wave.status == "SEALED":
        pin = resolve_sealed_wave_pin(
            project_service, clean_pid, target_wave.wave_id, role="vault_ir"
        )
        rev_id = pin.revision_id if pin is not None else None
    if (
        rev_id is None
        and target_wave is not None
        and target_wave.status == "OPEN"
        and sealed_wave is not None
    ):
        rev_id = sealed_wave.active_vault_ir_rev_id
        if rev_id is None:
            pin = resolve_sealed_wave_pin(
                project_service, clean_pid, sealed_wave.wave_id, role="vault_ir"
            )
            rev_id = pin.revision_id if pin is not None else None
        is_fallback = rev_id is not None
    if rev_id is None and wave_id is None:
        rev_id = view.active_vault_ir_rev_id

    ir_env = (
        project_service.get_artifact(clean_pid, revision_id=rev_id, include_payload=True)
        if rev_id is not None
        else None
    )
    return view, target_wave, ir_env, is_fallback


def load_active_ontology_raw(
    project_service: ProjectService, project_id: str
) -> tuple[str | None, dict[str, Any] | None]:
    """Return (ontology_rev_id, raw dict payload) without validating every concept at once."""
    clean_pid = validate_project_id_or_error(project_id)
    view = project_service.get_project_view(clean_pid)
    rev_id = view.active_ontology_rev_id
    if rev_id is None:
        envs = list_all_project_artifacts(
            project_service,
            clean_pid,
            kind=ArtifactKind.ONTOLOGY,
            is_active_only=True,
            include_payload=True,
        )
        if not envs:
            return None, None
        env = envs[-1]
        return env.revision_id, (env.payload if isinstance(env.payload, dict) else None)
    env = project_service.get_artifact(clean_pid, revision_id=rev_id, include_payload=True)
    return env.revision_id, (env.payload if isinstance(env.payload, dict) else None)


def compute_freshness_envelope(
    project_service: ProjectService,
    project_id: str,
    *,
    wave_id: str | None = None,
    elapsed_ms: int = 0,
) -> FreshnessEnvelope:
    """Compute canonical FreshnessEnvelope matching waves.build_input_provenance()."""
    clean_pid = validate_project_id_or_error(project_id)
    view, target_wave, ir_env, is_fallback = resolve_wave_and_ir_envelope(
        project_service, clean_pid, wave_id=wave_id
    )
    eff_wave_id = (
        target_wave.wave_id if target_wave is not None else (view.open_wave_id or "wave-001")
    )
    wave_status = target_wave.status if target_wave is not None else "OPEN"
    live_prov = compute_wave_input_provenance(project_service, view, eff_wave_id)
    fp = sha256_jcs(
        {
            "sources": sorted(s.source_id for s in view.sources),
            "profiles": live_prov.source_profile_rev_ids,
            "docs": live_prov.document_map_rev_ids,
            "scans": live_prov.approved_scan_pages_hashes,
        }
    )

    reasons: list[str] = []
    unmodeled_ids: list[str] = []
    ir_prov = ir_env.input_provenance if ir_env is not None else None
    all_sids = sorted(s.source_id for s in view.sources)
    if ir_env is None:
        unmodeled_ids = all_sids
        if all_sids:
            reasons.append("NO_VAULT_IR")
    elif is_fallback:
        reasons.append("OPEN_WAVE_UNMODELED_FALLBACK")
        unmodeled_ids = all_sids
    else:
        if ir_prov is not None:
            ir_sids = set(ir_prov.source_profile_rev_ids) | set(ir_prov.document_map_rev_ids)
            unmodeled_ids = sorted(set(all_sids) - ir_sids)
            for sid in all_sids:
                if sid in unmodeled_ids:
                    continue
                if ir_prov.source_profile_rev_ids.get(sid) != live_prov.source_profile_rev_ids.get(
                    sid
                ) or ir_prov.document_map_rev_ids.get(sid) != live_prov.document_map_rev_ids.get(
                    sid
                ):
                    unmodeled_ids.append(sid)
            unmodeled_ids = sorted(set(unmodeled_ids))
            if unmodeled_ids:
                reasons.append("UNMODELED_SOURCES")
            if ir_prov != live_prov:
                reasons.append("INPUT_PROVENANCE_DRIFT")
        if (
            target_wave is not None
            and target_wave.status == "OPEN"
            and target_wave.certification_status is None
        ):
            reasons.append("UNVERIFIED_OPEN_WAVE")

    last_cert = (
        target_wave.sealed_at
        if target_wave is not None and target_wave.sealed_at
        else (ir_env.created_at if ir_env is not None else None)
    )
    return FreshnessEnvelope(
        project_id=clean_pid,
        wave_id=eff_wave_id,
        wave_status=wave_status,
        ontology_rev_id=live_prov.ontology_rev_id or view.active_ontology_rev_id,
        vault_ir_rev_id=ir_env.revision_id if ir_env is not None else None,
        vault_ir_sha256=ir_env.content_sha256 if ir_env is not None else None,
        sources_fingerprint=fp,
        unmodeled_source_ids=unmodeled_ids,
        last_certified_at=last_cert,
        is_stale=bool(reasons),
        stale_reasons=reasons,
        elapsed_ms=max(0, elapsed_ms),
    )


def derive_concept_cluster(concept: Mapping[str, Any]) -> str:
    """Derive deterministic business domain cluster for an ontology concept."""
    meta = concept.get("domain_pack_module") or concept.get("fibo_module")
    if isinstance(meta, str) and meta.strip():
        return meta.strip().split("/")[-1].replace("-", " ").title()
    uri = str(concept.get("concept_uri") or "")
    if uri.startswith("urn:") and uri.count(":") >= 2:
        ns = uri.split(":")[1].strip()
        if ns and ns not in ("opendv", "local", "core", "domain"):
            return ns.replace("_", " ").replace("-", " ").title()
    for tb in concept.get("table_bindings") or ():
        if isinstance(tb, Mapping):
            tid = str(tb.get("table_id") or "")
            if ":" in tid:
                prefix = tid.split(":", 1)[1].split(".")[0]
                if prefix and prefix != tid:
                    return prefix.replace("_", " ").title()
    return "Core Domain"


def derive_source_origin(
    table_bindings: Iterable[Any], doc_citations: Iterable[Any]
) -> SourceOriginKind:
    has_struct = any(True for _ in table_bindings)
    has_unstruct = any(True for _ in doc_citations)
    if has_struct and has_unstruct:
        return "mixed"
    if has_unstruct:
        return "unstructured"
    return "structured"


def map_confidence_tier(raw: Any) -> UiConfidenceTier | None:
    if raw is None:
        return None
    s = str(raw).strip().upper()
    if s in ("HIGH_CONFIDENCE", "NEEDS_REVIEW", "CUSTOM_CONCEPT", "QUARANTINED"):
        return s  # type: ignore[return-value]
    if s in ("PATH_A1", "EXACT", "HIGH"):
        return "HIGH_CONFIDENCE"
    if s in ("PATH_A2", "PATH_B1", "PATH_B2", "FUZZY", "MEDIUM", "LOW"):
        return "NEEDS_REVIEW"
    if s in ("PATH_C", "CUSTOM"):
        return "CUSTOM_CONCEPT"
    return "QUARANTINED"

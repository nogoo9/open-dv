"""Stateless Mode-1 ontology spec, glossary, grounding, and projection facades (0 SQLite writes)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from opendv.agents.ports import AgentHarnessPort
from opendv.grounding.providers.fibo.knowledge_source import FiboKnowledgeSource
from opendv.grounding.providers.glossary.knowledge_source import GlossaryKnowledgeSource
from opendv.grounding.spi import KnowledgeSource
from opendv.grounding.structured.engine import ColumnGroundingEngine
from opendv.models.enrichment import (
    DocumentBrowseResp,
    EnrichmentDeltaBatch,
    EnrichmentProjectionResult,
    RetrievedDocumentBlock,
    StewardControlLevel,
    StructuredEnrichmentPacket,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding import GroundingPolicy, GroundingRequest, GroundingResponse
from opendv.models.grounding_ext import (
    CatalogDescriptionBundle,
    GlossaryDocument,
    GlossaryDraftBundle,
    GlossaryPatchProposal,
    PinnedGlossaryRevision,
    SidecarMatchReport,
)
from opendv.models.grounding_packets import (
    BootstrapDraftOutput,
    ContainmentDiagnostics,
    GlossaryBootstrapPacketBundle,
    RerankPacketBundle,
    RerankResultBundle,
)
from opendv.models.grounding_spi import TableRerankAssignment, TableRerankResult
from opendv.models.json_hasher import sha256_jcs
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.ontology import GraphAOntology
from opendv.models.policy import STEP4_DEFAULT_BUDGET
from opendv.models.project import EvolutionLockSpec, OntologyWaiverSpec
from opendv.models.wire_dtos_vault import ProfileBundle
from opendv.service.workflows._docs_browse_stateless import browse_docs_stateless
from opendv.service.workflows._glossary_approval import (
    dump_glossary_yaml,
    preview_glossary_coverage,
    validate_glossary_text_for_pin,
)
from opendv.service.workflows._glossary_bootstrap import build_bootstrap_packets
from opendv.service.workflows._grounding_orchestrator import (
    ground_columns_orchestrated,
    pack_multi_table_rerank_batches,
    unpack_batch_result_into_assignments,
)
from opendv.service.workflows._grounding_projection import GroundingProjectionResult
from opendv.service.workflows.grounding_stateless import (
    build_stateless_enrichment_packets,
    project_stateless_ontology,
)
from opendv.sources.grounding_adapter import profile_bundle_to_grounding_request

_MAX_LOCAL_GLOSSARY_READ = 8 * 1024 * 1024 + 1


def spec_stateless(
    part: Literal[
        "all", "glossary", "packets", "descriptions", "containment", "enrichment"
    ] = "all",
) -> dict[str, Any]:
    """Return Layer-1 JSON schemas and minimal examples for Mode-1 external agents."""
    schema_groups: dict[str, dict[str, Any]] = {
        "glossary": {
            "GlossaryDocument": GlossaryDocument.model_json_schema(),
            "GlossaryDraftBundle": GlossaryDraftBundle.model_json_schema(),
            "GlossaryPatchProposal": GlossaryPatchProposal.model_json_schema(),
            "PinnedGlossaryRevision": PinnedGlossaryRevision.model_json_schema(),
        },
        "packets": {
            "BootstrapDraftOutput": BootstrapDraftOutput.model_json_schema(),
            "GlossaryBootstrapPacketBundle": GlossaryBootstrapPacketBundle.model_json_schema(),
            "RerankPacketBundle": RerankPacketBundle.model_json_schema(),
            "RerankResultBundle": RerankResultBundle.model_json_schema(),
        },
        "descriptions": {
            "CatalogDescriptionBundle": CatalogDescriptionBundle.model_json_schema(),
            "SidecarMatchReport": SidecarMatchReport.model_json_schema(),
        },
        "containment": {
            "ContainmentDiagnostics": ContainmentDiagnostics.model_json_schema(),
            "PkContainmentOverlap": PkContainmentOverlap.model_json_schema(),
        },
        "enrichment": {
            "EnrichmentDeltaBatch": EnrichmentDeltaBatch.model_json_schema(),
            "StructuredEnrichmentPacket": StructuredEnrichmentPacket.model_json_schema(),
            "EnrichmentProjectionResult": EnrichmentProjectionResult.model_json_schema(),
            "DocumentBrowseResp": DocumentBrowseResp.model_json_schema(),
        },
    }
    examples: dict[str, Any] = {
        "glossary": {
            "version": 1,
            "terms": {
                "customer": {
                    "label": "Customer",
                    "definition": "Purchasing account entity.",
                    "kind": "entity",
                }
            },
        },
        "packets": {
            "BootstrapDraftOutput": {
                "terms": [
                    {
                        "term_id": "customer",
                        "label": "Customer",
                        "definition": "Purchasing account entity.",
                        "kind": "entity",
                    }
                ]
            },
            "RerankResultBundle": {
                "schema_version": 1,
                "request_sha256": "0" * 64,
                "knowledge_source_sha256": "0" * 64,
                "batch_results": {
                    "batch_0000": {
                        "assignments": [
                            {
                                "table_id": "src:orders",
                                "signature_id": "sig_000000000000",
                                "column_name": "customer_id",
                                "selected_index": 0,
                                "abstain": False,
                                "confidence": 0.9,
                                "rationale": "Exact domain match",
                            }
                        ]
                    }
                },
            },
        },
    }
    if part == "all":
        schemas: dict[str, Any] = {}
        for grp in schema_groups.values():
            schemas.update(grp)
        return {"part": "all", "schemas": schemas, "examples": examples}
    if part not in schema_groups:
        raise OpenDVError(
            f"Unknown spec part '{part}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    return {
        "part": part,
        "schemas": schema_groups[part],
        "examples": examples.get(part, {}),
    }


def emit_bootstrap_packets_stateless(
    profile_bundle: ProfileBundle,
    *,
    existing_glossary_yaml: str | None = None,
    max_tables_per_shard: int = 40,
    max_cols_per_shard: int = 300,
) -> GlossaryBootstrapPacketBundle:
    """Emit cluster-sharded GlossaryBootstrapPacketBundle from ProfileBundle without SQLite."""
    table_profiles = [t for p in profile_bundle.profiles for t in p.tables]
    overlaps = profile_bundle.pk_containment_overlaps or [
        ov for p in profile_bundle.profiles for ov in p.pk_containment_overlaps
    ]
    labels: frozenset[str] = frozenset()
    term_ids: list[str] = []
    mode: Literal["cold_start", "additive_patch"] = "cold_start"
    if existing_glossary_yaml is not None and existing_glossary_yaml.strip():
        loaded = validate_glossary_text_for_pin(existing_glossary_yaml)
        labels = frozenset(s.label for s in loaded.document.terms.values() if s.label)
        term_ids = sorted(loaded.document.terms)
        mode = "additive_patch"
    return build_bootstrap_packets(
        table_profiles,
        catalog_metadata=profile_bundle.catalog_metadata,
        containment_overlaps=overlaps,
        existing_glossary_labels=labels,
        existing_glossary_term_ids=term_ids,
        mode=mode,
        max_tables_per_shard=max_tables_per_shard,
        max_cols_per_shard=max_cols_per_shard,
    )


def extract_yaml_from_draft_input(draft_text: str) -> str:
    """Extract glossary YAML from raw YAML text or a GlossaryDraftBundle JSON payload."""
    stripped = draft_text.strip()
    if stripped.startswith("{"):
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise OpenDVError(
                f"Invalid JSON glossary draft input: {exc}",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            ) from exc
        if isinstance(obj, dict) and "draft_glossary_yaml" in obj:
            bundle = GlossaryDraftBundle.model_validate(obj)
            return bundle.draft_glossary_yaml
    return draft_text


def validate_glossary_draft_stateless(
    draft_text: str,
    *,
    profile_bundle: ProfileBundle | None = None,
) -> dict[str, Any]:
    """Validate raw GlossaryDocument YAML or GlossaryDraftBundle JSON and preview coverage."""
    yaml_text = extract_yaml_from_draft_input(draft_text)
    loaded = validate_glossary_text_for_pin(yaml_text)
    draft_sha256 = hashlib.sha256(yaml_text.encode("utf-8")).hexdigest()
    coverage = None
    if profile_bundle is not None:
        table_profiles = [t for p in profile_bundle.profiles for t in p.tables]
        overlaps = profile_bundle.pk_containment_overlaps or [
            ov for p in profile_bundle.profiles for ov in p.pk_containment_overlaps
        ]
        coverage = preview_glossary_coverage(
            yaml_text,
            table_profiles,
            catalog_metadata=profile_bundle.catalog_metadata,
            containment_overlaps=overlaps,
            source_profiles=profile_bundle.profiles,
        )
    return {
        "valid": True,
        "draft_sha256": draft_sha256,
        "term_count": len(loaded.document.terms),
        "coverage_preview": coverage.model_dump(mode="json") if coverage is not None else None,
    }


def approve_glossary_draft_stateless(
    draft_text: str,
    *,
    approved_by: str,
    edited_yaml: str | None = None,
    version_label: str = "v0001",
) -> tuple[PinnedGlossaryRevision, str]:
    """Validate draft/edited glossary YAML and return (PinnedGlossaryRevision, canonical_yaml)."""
    actor = approved_by.strip()
    if not actor:
        raise OpenDVError(
            "approved_by must not be blank.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    yaml_text = (
        edited_yaml if edited_yaml is not None else extract_yaml_from_draft_input(draft_text)
    )
    loaded = validate_glossary_text_for_pin(yaml_text)
    canonical_yaml = dump_glossary_yaml(loaded.document)
    canonical_sha = hashlib.sha256(canonical_yaml.encode("utf-8")).hexdigest()
    pinned = PinnedGlossaryRevision(
        rev_key=version_label,
        glossary_sha256=canonical_sha,
        parent_sha256=None,
        approved_by=actor,
        approved_at_utc=datetime.now(tz=UTC).isoformat(),
        provenance="local_steward_pinned",
        yaml_text=canonical_yaml,
        term_count=len(loaded.document.terms),
    )
    return pinned, canonical_yaml


def _ensure_not_draft_bundle_bytes(raw_bytes: bytes) -> None:
    try:
        text = raw_bytes.decode("utf-8").lstrip()
    except UnicodeDecodeError:
        return
    if not text.startswith("{"):
        return
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        return
    if isinstance(obj, dict) and ("draft_glossary_yaml" in obj or "approval_status" in obj):
        raise OpenDVError(
            "Unapproved GlossaryDraftBundle JSON cannot be passed to ground --glossary.",
            error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
        )


def _read_glossary_bytes(
    *, glossary_path: Path | None, glossary_bytes: bytes | None
) -> bytes | None:
    if glossary_bytes is not None:
        _ensure_not_draft_bundle_bytes(glossary_bytes)
        return glossary_bytes
    if glossary_path is not None:
        if not glossary_path.is_file():
            raise OpenDVError(
                f"Glossary file not found: {glossary_path}",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        raw = glossary_path.read_bytes()[:_MAX_LOCAL_GLOSSARY_READ]
        _ensure_not_draft_bundle_bytes(raw)
        return raw
    return None


async def ground_stateless(
    profile_or_request: ProfileBundle | GroundingRequest,
    *,
    knowledge_source: Literal["fibo", "glossary", "auto"] = "auto",
    glossary_path: Path | None = None,
    glossary_bytes: bytes | None = None,
    fibo_pack_path: Path | None = None,
    policy: GroundingPolicy | None = None,
    emit_rerank_packets: bool = False,
    rerank_results: RerankResultBundle | None = None,
    harness: AgentHarnessPort | None = None,
    doc_paths: Sequence[str | Path] = (),
    approved_scan_pages: Mapping[str, Collection[int]] | None = None,
    extra_query_terms: Sequence[str] = (),
) -> GroundingResponse | RerankPacketBundle:
    """Run Mode-1 stateless grounding, rerank-packet emission, or packet-resume finalization."""
    if emit_rerank_packets and rerank_results is not None:
        raise OpenDVError(
            "Specify at most one of emit_rerank_packets or rerank_results.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    raw_glossary = _read_glossary_bytes(glossary_path=glossary_path, glossary_bytes=glossary_bytes)
    if knowledge_source == "glossary" and raw_glossary is None:
        raise OpenDVError(
            "knowledge_source='glossary' requires glossary_path or glossary_bytes.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )

    source: KnowledgeSource
    if knowledge_source == "fibo":
        source = FiboKnowledgeSource(pack_path=fibo_pack_path)
    elif knowledge_source == "glossary" or (
        knowledge_source == "auto" and raw_glossary is not None
    ):
        source = GlossaryKnowledgeSource(
            glossary_bytes=raw_glossary,
            source_id="glossary",
            approval_state="approved",
            origin_kind="reference_standard",
        )
    else:
        source = FiboKnowledgeSource(pack_path=fibo_pack_path)

    if isinstance(profile_or_request, ProfileBundle):
        request = profile_bundle_to_grounding_request(
            profile_or_request,
            policy=policy,
            max_tables=1000,
            max_columns=20000,
        )
    else:
        request = (
            profile_or_request.model_copy(update={"policy": policy})
            if policy is not None
            else profile_or_request
        )

    engine = ColumnGroundingEngine(source)
    req_sha = sha256_jcs(request)
    src_sha = source.metadata.sha256

    if emit_rerank_packets:
        draft = engine.ground_symbolic(request)
        batches = pack_multi_table_rerank_batches(request, draft)
        return RerankPacketBundle(
            request_sha256=req_sha,
            knowledge_source_sha256=src_sha,
            batches=batches,
        )

    if rerank_results is not None:
        if (
            rerank_results.request_sha256 != req_sha
            or rerank_results.knowledge_source_sha256 != src_sha
        ):
            raise OpenDVError(
                "RerankResultBundle request_sha256 or knowledge_source_sha256 mismatch.",
                error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
            )
        draft = engine.ground_symbolic(request)
        batches = pack_multi_table_rerank_batches(request, draft)
        assignments_by_table: dict[str, dict[str, TableRerankAssignment]] = {}
        for batch in batches:
            batch_res = rerank_results.batch_results.get(batch.batch_id)
            if batch_res is not None:
                unpack_batch_result_into_assignments(batch, batch_res, assignments_by_table)
        final_rerank = {
            tkey: TableRerankResult(assignments=list(amap.values()))
            for tkey, amap in assignments_by_table.items()
        }
        resp = engine.finalize(request, draft, rerank_results=final_rerank)
    elif request.policy.mode == "deterministic_only" or harness is None:
        resp = engine.ground(request)
    else:
        resp = await ground_columns_orchestrated(
            request,
            source=source,
            harness=harness,
            budget=STEP4_DEFAULT_BUDGET,
        )

    if doc_paths and isinstance(profile_or_request, ProfileBundle):
        cc_blocks: list[RetrievedDocumentBlock] = []
        pkts, metrics = build_stateless_enrichment_packets(
            profile_or_request,
            resp,
            doc_paths=doc_paths,
            approved_scan_pages=approved_scan_pages,
            source=source,
            extra_query_terms=extra_query_terms,
            cross_cutting_out=cc_blocks,
        )
        resp = resp.model_copy(
            update={
                "enrichment_packets": pkts,
                "enrichment_metrics": metrics,
                "cross_cutting_blocks": cc_blocks,
            }
        )
    return resp


def project_stateless(
    response: GroundingResponse | None = None,
    profile_bundle: ProfileBundle | None = None,
    *,
    existing_ontology: GraphAOntology | None = None,
    glossary_bytes: bytes | None = None,
    glossary_path: str | Path | None = None,
    fibo_pack_path: str | Path | None = None,
    doc_paths: Sequence[str | Path] = (),
    approved_scan_pages: Mapping[str, Collection[int]] | None = None,
    enrichment_deltas: EnrichmentDeltaBatch | None = None,
    steward_control: StewardControlLevel = "structural",
    evolution_locks: Sequence[EvolutionLockSpec] = (),
    ontology_waivers: Sequence[OntologyWaiverSpec] = (),
) -> tuple[GraphAOntology, GroundingProjectionResult]:
    """Project GroundingResponse and/or EnrichmentDeltaBatch into GraphAOntology."""
    if profile_bundle is None:
        raise OpenDVError(
            "profile_bundle is required for project_stateless.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    g_path = Path(glossary_path) if glossary_path is not None else None
    raw_glossary = _read_glossary_bytes(glossary_path=g_path, glossary_bytes=glossary_bytes)
    return project_stateless_ontology(
        response,
        profile_bundle,
        existing_ontology=existing_ontology,
        raw_glossary_bytes=raw_glossary,
        has_glossary=(glossary_bytes is not None or g_path is not None),
        fibo_pack_path=Path(fibo_pack_path) if fibo_pack_path is not None else None,
        doc_paths=doc_paths,
        approved_scan_pages=approved_scan_pages,
        enrichment_deltas=enrichment_deltas,
        steward_control=steward_control,
        evolution_locks=evolution_locks,
        ontology_waivers=ontology_waivers,
    )


__all__ = [
    "approve_glossary_draft_stateless",
    "browse_docs_stateless",
    "emit_bootstrap_packets_stateless",
    "extract_yaml_from_draft_input",
    "ground_stateless",
    "project_stateless",
    "spec_stateless",
    "validate_glossary_draft_stateless",
]

"""Extracted helpers for Stage-2 `document_scan`, Phase-A/B doc wiring, and Step-4 turn setup."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any, Final

from opendv.grounding.spi import KnowledgeSource
from opendv.grounding.structured.engine import ColumnGroundingEngine
from opendv.grounding.unstructured import (
    DocumentBlockIndex,
    list_index_sections,
    read_index_section,
)
from opendv.grounding.unstructured._anchors import _extract_subtokens
from opendv.models.document_ir import DOC_SOURCE_KINDS, SourceBlob
from opendv.models.enrichment import (
    DocumentScanDecodeResp,
    DocumentScanTableDecode,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding import GroundingPolicy
from opendv.models.grounding_ext import CatalogDescriptionBundle
from opendv.models.json_hasher import sha256_jcs
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.ontology import GraphAOntology
from opendv.models.sources import SourceProfile, TableProfile
from opendv.models.wire_dtos_vault import DocumentScanPoolManifest
from opendv.project.core.service import ProjectService
from opendv.service._mcp_ports import resolve_doc_source_path_or_bytes
from opendv.service.parsing_svc import ParsingService
from opendv.service.workflows._discovery_wave_ops import load_doc_map_for_source
from opendv.service.workflows._doc_enrichment import EnrichmentDocInput
from opendv.service.workflows._glossary_packets import _clean_descriptions_by_col
from opendv.service.workflows._grounding_reranker_helpers import scrub_jargon_and_pii
from opendv.service.workflows._ocr_hydration import hydrate_ir_with_receipts_digest
from opendv.sources.grounding_adapter import source_profiles_to_grounding_request

_KNOWLEDGE_CONF_FLOOR: Final[Decimal] = Decimal("0.6500")
_SCAN_LEAD_MAX_BYTES: Final[int] = 16_384


def compute_document_scan_cache_key(
    *,
    sources_fingerprint: str,
    enr_inputs: Sequence[EnrichmentDocInput],
    active_ontology_rev_id: str | None,
    knowledge_source_sha256: str,
    catalog_descriptions_sha256: str,
    discovery_mode: str,
    domain_mode: str,
    containment_overlaps_sha256: str,
    model_overrides: Mapping[str, str],
) -> str:
    """Compute canonical JCS SHA-256 key across all 11 document_scan invalidation inputs."""
    sorted_docs = sorted(enr_inputs, key=lambda d: d.doc_id)
    payload = {
        "sources_fingerprint": sources_fingerprint,
        "docs_sha256": [[d.doc_id, d.binary_sha256] for d in sorted_docs],
        "approved_scan_pages": {
            d.doc_id: sorted(set(d.approved_scan_pages)) for d in sorted_docs
        },
        "ocr_receipts_sha256": {d.doc_id: d.ocr_receipts_sha256 for d in sorted_docs},
        "active_ontology_rev_id": active_ontology_rev_id,
        "knowledge_source_sha256": knowledge_source_sha256,
        "catalog_descriptions_sha256": catalog_descriptions_sha256,
        "discovery_mode": discovery_mode,
        "domain_mode": domain_mode,
        "containment_overlaps_sha256": containment_overlaps_sha256,
        "model_overrides": [[str(k), str(model_overrides[k])] for k in sorted(model_overrides)],
    }
    return sha256_jcs(payload)


def load_project_enrichment_doc_inputs(
    project_service: ProjectService,
    project_id: str,
    *,
    parsing_service: ParsingService | None = None,
    wave_id: str | None = None,
) -> tuple[list[EnrichmentDocInput], int]:
    """Load OCR-hydrated EnrichmentDocInputs and total page count for attached documents."""
    view = project_service.get_project_view(project_id)
    enr_inputs: list[EnrichmentDocInput] = []
    total_pages = 0
    for src in view.sources:
        if src.kind not in DOC_SOURCE_KINDS or src.status == "METADATA_ONLY_BINARY_ABSENT":
            continue
        try:
            dmap, _ = load_doc_map_for_source(project_service, view, src, wave_id=wave_id)
        except OpenDVError as exc:
            if exc.error_code == ErrorCode.RESOURCE_NOT_FOUND:
                continue
            raise
        src_path, raw_bytes = resolve_doc_source_path_or_bytes(
            project_service, project_id, src, wave_id=wave_id
        )
        if (src_path is None or not src_path.is_file()) and raw_bytes is None:
            continue
        blob_ctx = (
            SourceBlob.from_path(src_path)
            if src_path is not None
            else SourceBlob.from_bytes(raw_bytes or b"", filename_hint=dmap.filename or "doc")
        )
        with blob_ctx as blob:
            psvc = parsing_service or ParsingService(allowed_roots=[blob.path.parent])
            ir = psvc.parse_document(
                blob, options=None, sink_class="LOCAL_HUMAN_IO", redaction="off"
            )
        hydrated, ocr_sha = hydrate_ir_with_receipts_digest(
            project_service, project_id, ir,
            source_id=src.source_id, dmap=dmap, wave_id=wave_id,
        )
        approved = tuple(sorted(set(src.approved_scan_pages) | set(dmap.approved_scan_pages)))
        total_pages += len(hydrated.pages)
        enr_inputs.append(
            EnrichmentDocInput(
                doc_id=dmap.doc_id,
                filename=dmap.filename,
                binary_sha256=hydrated.provenance.binary_sha256,
                parsed_ir=hydrated,
                approved_scan_pages=approved,
                ocr_receipts_sha256=ocr_sha,
            )
        )
    return enr_inputs, total_pages


def collect_doc_section_digests_and_leads(
    doc_index: DocumentBlockIndex,
) -> tuple[list[str], list[dict[str, Any]]]:
    """Collect sanitized section digests and <= 16 KiB extractive document leads."""
    sec_resp = list_index_sections(doc_index, limit=100)
    digests: list[str] = []
    leads: list[dict[str, Any]] = []
    used_bytes = 2
    for sec in sec_resp.sections:
        clean_title = scrub_jargon_and_pii(sec.title)[:120]
        digests.append(f"{sec.doc_id}:{sec.section_key}:{clean_title}")
        read_resp = read_index_section(
            doc_index, sec.section_key, limit=2, max_chars_per_block=400
        )
        excerpts = [h.text_sanitized[:400] for h in read_resp.hits if h.text_sanitized.strip()]
        entry = {
            "section_key": sec.section_key,
            "title": clean_title,
            "pages": f"{sec.page_start}-{sec.page_end}",
            "excerpts": excerpts,
        }
        entry_bytes = len(json.dumps(entry, separators=(",", ":"), ensure_ascii=False))
        if used_bytes + entry_bytes <= _SCAN_LEAD_MAX_BYTES:
            leads.append(entry)
            used_bytes += entry_bytes + 1
    return digests, leads


def parse_decode_output(raw_out: object, text_out: str) -> DocumentScanDecodeResp:
    """Validate structured or JSON-text DocumentScanDecodeResp from worker turn."""
    if isinstance(raw_out, DocumentScanDecodeResp):
        return raw_out
    if isinstance(raw_out, dict):
        return DocumentScanDecodeResp.model_validate(raw_out)
    cleaned = text_out.strip()
    if cleaned.startswith("{"):
        return DocumentScanDecodeResp.model_validate_json(cleaned)
    raise OpenDVError(
        "document_scan worker returned empty or non-JSON output.",
        error_code=ErrorCode.AGENT_EXECUTION_FAILED,
    )


def lexical_fallback_guess(
    tbl: TableProfile,
    doc_index: DocumentBlockIndex,
) -> DocumentScanTableDecode:
    """Construct deterministic lexical/abbreviation DocumentScanTableDecode fallback."""
    toks = _extract_subtokens(tbl.table_name)
    for col in tbl.columns[:8]:
        for ct in _extract_subtokens(col.col_name):
            if ct not in toks:
                toks.append(ct)
    abbrs = doc_index.mined_abbreviations
    extra: list[str] = []
    for tok in list(toks):
        for exp_text, _doc_id in abbrs.get(tok.lower(), ())[:2]:
            for et in _extract_subtokens(exp_text):
                if et not in toks and et not in extra:
                    extra.append(et)
    terms = [*toks[:10], *extra[:6]]
    meaning = " ".join(toks[:6]) or tbl.table_name
    return DocumentScanTableDecode(
        table_id=tbl.table_id,
        plain_english_meaning=f"Table {tbl.table_name} ({meaning})",
        query_terms=terms,
        cross_cutting_topics=[],
        confidence=0.35,
    )


def resolve_deterministic_guesses(
    *,
    table_profiles: Sequence[TableProfile],
    ontology: GraphAOntology | None,
    base_src: KnowledgeSource,
    profiles: Sequence[SourceProfile],
    catalog_bundles: Mapping[str, CatalogDescriptionBundle],
    overlaps: Sequence[PkContainmentOverlap],
    active_labels: frozenset[str],
    doc_index: DocumentBlockIndex,
) -> tuple[dict[str, DocumentScanTableDecode], list[TableProfile], dict[str, int]]:
    """Resolve table meanings via ontology, >= 0.65 knowledge match, and catalog metadata."""
    gating = {
        "ontology_resolved": 0,
        "knowledge_resolved": 0,
        "catalog_resolved": 0,
        "llm_decode": 0,
        "lexical_fallback": 0,
    }
    guesses: dict[str, DocumentScanTableDecode] = {}
    bound_by_tid: dict[str, list[str]] = {}
    if ontology is not None:
        for c in ontology.concepts:
            for tb in c.table_bindings:
                bound_by_tid.setdefault(tb.table_id, []).append(c.concept_name)

    for tbl in table_profiles:
        cnames = bound_by_tid.get(tbl.table_id)
        if cnames:
            terms = list(dict.fromkeys([*cnames, *_extract_subtokens(tbl.table_name)]))[:12]
            guesses[tbl.table_id] = DocumentScanTableDecode(
                table_id=tbl.table_id,
                plain_english_meaning=f"Bound ontology concepts: {', '.join(cnames[:3])}",
                query_terms=terms,
                cross_cutting_topics=[],
                confidence=1.0,
            )
            gating["ontology_resolved"] += 1

    remaining = [t for t in table_profiles if t.table_id not in guesses]
    if remaining:
        req = source_profiles_to_grounding_request(
            profiles,
            project_state=None,
            catalog_metadata=catalog_bundles,
            containment_overlaps=overlaps,
            policy=GroundingPolicy(mode="deterministic_only", skip_reason="document_scan_probe"),
        )
        draft = ColumnGroundingEngine(base_src).ground_symbolic(req)
        expand_fn = getattr(base_src, "expand_query_terms", None)
        for tbl in remaining:
            td = next(
                (
                    d
                    for d in draft.table_drafts.values()
                    if d.table_id == tbl.table_id or d.table_name == tbl.table_name
                ),
                None,
            )
            if td is None:
                continue
            strong = [
                a for a in td.anchors if a.to_quantized_confidence() >= _KNOWLEDGE_CONF_FLOOR
            ]
            if not strong:
                continue
            top = max(strong, key=lambda a: a.to_quantized_confidence())
            label_toks = _extract_subtokens(top.label)
            extra = list(expand_fn(label_toks or [top.label])) if callable(expand_fn) else []
            terms = list(
                dict.fromkeys([top.label, *label_toks, *extra[:6]])
            )[:12]
            guesses[tbl.table_id] = DocumentScanTableDecode(
                table_id=tbl.table_id,
                plain_english_meaning=f"Knowledge match '{top.label}' for {tbl.table_name}",
                query_terms=terms,
                cross_cutting_topics=[],
                confidence=float(top.to_quantized_confidence()),
            )
            gating["knowledge_resolved"] += 1

    remaining = [t for t in table_profiles if t.table_id not in guesses]
    if remaining:
        tbl_descs, col_descs = _clean_descriptions_by_col(
            table_profiles, catalog_bundles, active_labels
        )
        abbrs = doc_index.mined_abbreviations
        still_unmapped: list[TableProfile] = []
        for tbl in remaining:
            tdesc = tbl_descs.get(tbl.table_id, "")
            cdesc_count = sum(1 for c in tbl.columns if (tbl.table_id, c.col_name) in col_descs)
            if tdesc or cdesc_count >= 2:
                toks = _extract_subtokens(tdesc or tbl.table_name)
                for col in tbl.columns[:8]:
                    cd = col_descs.get((tbl.table_id, col.col_name), "")
                    for tok in _extract_subtokens(cd):
                        if tok not in toks:
                            toks.append(tok)
                    for exp_text, _doc_id in abbrs.get(col.col_name.lower(), ())[:2]:
                        for tok in _extract_subtokens(exp_text):
                            if tok not in toks:
                                toks.append(tok)
                guesses[tbl.table_id] = DocumentScanTableDecode(
                    table_id=tbl.table_id,
                    plain_english_meaning=(tdesc or f"Catalog-documented {tbl.table_name}")[:160],
                    query_terms=toks[:12],
                    cross_cutting_topics=[],
                    confidence=0.75 if tdesc else 0.70,
                )
                gating["catalog_resolved"] += 1
            else:
                still_unmapped.append(tbl)
        remaining = still_unmapped

    return guesses, remaining, gating


def extract_phase_a_doc_excerpts_by_cluster(
    manifest: DocumentScanPoolManifest,
    doc_index: DocumentBlockIndex,
    *,
    max_excerpts_per_cluster: int = 4,
    max_chars_per_excerpt: int = 600,
) -> dict[str, list[str]]:
    """Project pooled blocks per cluster into <= 4 x <= 600-char sanitized Phase-A excerpts."""
    read_cache: dict[str, str] = {}
    all_sections = list_index_sections(doc_index, limit=200)
    sec_by_key = {s.section_key: s for s in all_sections.sections}
    global_block_texts: list[str] = []
    for skey in manifest.global_policy_section_keys[:4]:
        if skey not in sec_by_key:
            continue
        resp = read_index_section(
            doc_index, skey, limit=2, max_chars_per_block=max_chars_per_excerpt
        )
        for h in resp.hits:
            if h.text_sanitized.strip():
                read_cache[h.block_id] = h.text_sanitized[:max_chars_per_excerpt].strip()
                global_block_texts.append(read_cache[h.block_id])

    for rec in doc_index._records:
        if rec.block.block_id not in read_cache:
            resp = read_index_section(
                doc_index, rec.section_key, limit=12, max_chars_per_block=max_chars_per_excerpt
            )
            for h in resp.hits:
                if h.text_sanitized.strip():
                    read_cache[h.block_id] = h.text_sanitized[:max_chars_per_excerpt].strip()

    out: dict[str, list[str]] = {}
    for cid, block_ids in manifest.cluster_pools.items():
        excerpts: list[str] = []
        for bid in block_ids:
            txt = read_cache.get(bid)
            if txt and txt not in excerpts:
                excerpts.append(txt[:max_chars_per_excerpt])
            if len(excerpts) >= max_excerpts_per_cluster:
                break
        for gtxt in global_block_texts:
            if len(excerpts) >= max_excerpts_per_cluster:
                break
            if gtxt not in excerpts:
                excerpts.append(gtxt[:max_chars_per_excerpt])
        if excerpts:
            out[cid] = excerpts
    return out


__all__ = [
    "collect_doc_section_digests_and_leads",
    "compute_document_scan_cache_key",
    "extract_phase_a_doc_excerpts_by_cluster",
    "lexical_fallback_guess",
    "load_project_enrichment_doc_inputs",
    "parse_decode_output",
    "resolve_deterministic_guesses",
]

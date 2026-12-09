"""Layer-4 orchestration helpers for structured-anchored document enrichment."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Collection, Mapping, MutableMapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Any, Final

from opendv.grounding.kernel.pii_core import (
    REDACTED_LEAK_RE,
    find_pii_spans,
    format_untrusted_document_evidence,
)
from opendv.grounding.unstructured import DocumentBlockIndex, retrieve_for_cluster
from opendv.grounding.unstructured._anchors import split_identifier_tokens
from opendv.models.document_ir import ParsedDocumentIR, SourceBlob
from opendv.models.enrichment import (
    BlindSpotSignal,
    ClusterAnchorInventory,
    CrossClusterTableStub,
    EnrichmentRetrievalMetrics,
    RetrievedDocumentBlock,
    StructuredEnrichmentPacket,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding import GroundingResponse
from opendv.models.grounding_ext import CatalogDescriptionBundle
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.ontology import GraphAOntology
from opendv.models.sources import SourceProfile, TableProfile
from opendv.service._mcp_grounding_helpers import build_clean_cluster_descriptions
from opendv.service.workflows._glossary_packets import _is_audit_or_surrogate_pruned
from opendv.sources.clustering import cluster_tables

ENRICHMENT_PACKET_MAX_BYTES: Final[int] = 49_152
ENRICHMENT_CLIP_TEXT_CHARS: Final[int] = 600

_ENUM_LIT_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9_\-./]+$")
_BK_ID_STEMS: Final[frozenset[str]] = frozenset(
    {"isin", "cusip", "lei", "cik", "sedol", "figi", "ticker", "tkr"}
)

DocEntryCacheKey = tuple[str, str, tuple[int, ...]]
DocBlockIndexCacheKey = tuple[DocEntryCacheKey, ...]


@dataclass(frozen=True, slots=True)
class EnrichmentDocInput:
    """Normalized document input descriptor for single-pass block indexing."""

    doc_id: str
    filename: str
    binary_sha256: str
    parsed_ir: ParsedDocumentIR | None = None
    approved_scan_pages: tuple[int, ...] = ()
    ir_loader: Callable[[], ParsedDocumentIR] | None = None


def stateless_doc_id(blob: SourceBlob) -> str:
    """Return content-addressed stateless doc_id shared across ground and project."""
    return f"doc-{blob.binary_sha256[:12]}"


def _derive_table_blind_spots(
    tbl: TableProfile,
    *,
    overlap_tids: AbstractSet[str],
) -> list[BlindSpotSignal]:
    signals: list[BlindSpotSignal] = []
    kept_cols = [
        c for c in tbl.columns if not _is_audit_or_surrogate_pruned(c, tbl, protected_cols=set())
    ] or list(tbl.columns)
    if len(tbl.columns) >= 10:
        signals.append(
            BlindSpotSignal(
                kind="wide_table",
                table_id=tbl.table_id,
                col_names=[c.col_name for c in kept_cols],
                hint_terms=["entity definition", "split", "issuer", "security"],
            )
        )
    if not any(c.fk_ref for c in tbl.columns) and tbl.table_id not in overlap_tids:
        signals.append(
            BlindSpotSignal(
                kind="fk_less_table",
                table_id=tbl.table_id,
                col_names=[c.col_name for c in kept_cols if not c.is_pk][:6],
                hint_terms=["relationship", "links", "collateral", "issuer", "filer"],
            )
        )
    unique_non_surrogate = [
        c.col_name
        for c in kept_cols
        if tbl.row_count_est > 0
        and c.distinct_count_est >= tbl.row_count_est
        and not c.is_pk
        and not c.pii_tags
    ]
    bk_id_cols = [
        c.col_name
        for c in kept_cols
        if not c.pii_tags
        and (
            c.is_pk
            or c.col_name == tbl.best_non_surrogate_bk_candidate_col
            or any(tok in _BK_ID_STEMS for tok in split_identifier_tokens(c.col_name))
        )
    ]
    if len(unique_non_surrogate) >= 2 or len(bk_id_cols) >= 2:
        signals.append(
            BlindSpotSignal(
                kind="competing_bks",
                table_id=tbl.table_id,
                col_names=unique_non_surrogate if len(unique_non_surrogate) >= 2 else bk_id_cols,
                hint_terms=["canonical", "primary", "identifier", "authority", "hierarchy"],
            )
        )
    coded_cols = [
        c.col_name
        for c in kept_cols
        if c.shape_stats is not None
        and c.shape_stats.looks_like_enum
        and not c.shape_stats.pii_suppressed
        and not c.pii_tags
    ]
    if coded_cols:
        signals.append(
            BlindSpotSignal(
                kind="coded_column",
                table_id=tbl.table_id,
                col_names=coded_cols,
                hint_terms=["enumeration", "code", "tier", "category", "severity"],
            )
        )
    cryptic_cols = [c.col_name for c in kept_cols if "_" in c.col_name or len(c.col_name) <= 5]
    if cryptic_cols:
        signals.append(
            BlindSpotSignal(
                kind="cryptic_unmapped",
                table_id=tbl.table_id,
                col_names=cryptic_cols,
                hint_terms=[],
            )
        )
    return signals


def _collect_safe_enums(tables: Sequence[TableProfile]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for tbl in tables:
        for col in tbl.columns:
            ss = col.shape_stats
            if ss is None or not ss.looks_like_enum or ss.pii_suppressed or col.pii_tags:
                continue
            vals = list(
                dict.fromkeys(
                    [*ss.observed_enum_values, *(vf.value for vf in col.top_value_frequencies)]
                )
            )
            safe = [
                v
                for v in vals
                if 2 <= len(v) <= 24
                and bool(_ENUM_LIT_RE.fullmatch(v))
                and not find_pii_spans(v, include_redacted_leaks=True)
                and not REDACTED_LEAK_RE.search(v)
            ]
            if safe:
                out[f"{tbl.table_id}.{col.col_name}"] = safe
    return out


def build_cluster_anchor_inventories(
    source_profiles: Sequence[SourceProfile],
    *,
    catalog_metadata: Mapping[str, CatalogDescriptionBundle] | None = None,
    containment_overlaps: Sequence[PkContainmentOverlap] = (),
    grounding_response: GroundingResponse | None = None,
    existing_ontology: GraphAOntology | None = None,
    active_glossary_labels: AbstractSet[str] = frozenset(),
    cluster_shards: Sequence[tuple[str, Sequence[str]]] | None = None,
    cluster_id: str | None = None,
    table_ids: Collection[str] | None = None,
) -> list[ClusterAnchorInventory]:
    """Build per-cluster structured anchor inventories with blind spots and cross-stubs."""
    all_tables = [tbl for prof in source_profiles for tbl in prof.tables]
    if not all_tables:
        return []
    table_by_id = {t.table_id: t for t in all_tables}

    if cluster_shards is not None:
        shards: list[tuple[str, list[str]]] = [
            (cid, [tid for tid in tids if tid in table_by_id])
            for cid, tids in cluster_shards
        ]
    else:
        if len(source_profiles) == 1 and all(t.cluster_id for t in all_tables):
            cmap = {t.table_id: t.cluster_id or "cluster_001" for t in all_tables}
        else:
            cmap = cluster_tables(all_tables).table_to_cluster
        groups: dict[str, list[str]] = {}
        for t in all_tables:
            groups.setdefault(cmap.get(t.table_id, "cluster_001"), []).append(t.table_id)
        shards = [(cid, sorted(tids)) for cid, tids in sorted(groups.items())]

    if cluster_id is not None:
        shards = [(cid, tids) for cid, tids in shards if cid == cluster_id]
    if table_ids is not None:
        wanted_filter = set(table_ids)
        filtered: list[tuple[str, list[str]]] = []
        for cid, tids in shards:
            kept_tids = [
                tid
                for tid in tids
                if tid in wanted_filter or table_by_id[tid].table_name in wanted_filter
            ]
            if kept_tids:
                filtered.append((cid, kept_tids))
        shards = filtered

    overlap_tids: set[str] = set()
    for ov in containment_overlaps:
        if ov.confidence_tier != "LOW_SUPPRESSED":
            overlap_tids.update((ov.left_table_id, ov.right_table_id))

    concepts_by_tid: dict[str, list[str]] = {}
    if existing_ontology is not None:
        for concept in existing_ontology.concepts:
            for tb in concept.table_bindings:
                bucket = concepts_by_tid.setdefault(tb.table_id, [])
                if concept.concept_name not in bucket:
                    bucket.append(concept.concept_name)
                for syn in concept.synonyms[:3]:
                    if syn not in bucket:
                        bucket.append(syn)
    if grounding_response is not None:
        for tres in grounding_response.tables:
            key = tres.table_id or tres.table_name
            bucket = concepts_by_tid.setdefault(key, [])
            for anc in tres.inferred_table_anchors:
                if anc.label not in bucket:
                    bucket.append(anc.label)
            for cres in tres.columns:
                if cres.choices and cres.choices[0].label not in bucket:
                    bucket.append(cres.choices[0].label)

    inventories: list[ClusterAnchorInventory] = []
    for cid, shard_tids in shards:
        shard_tables = [table_by_id[tid] for tid in shard_tids if tid in table_by_id]
        if not shard_tables:
            continue
        wanted_tids = {t.table_id for t in shard_tables}
        wanted_names = {t.table_name for t in shard_tables}

        descs, _ = build_clean_cluster_descriptions(
            source_profiles,
            catalog_metadata or {},
            wanted_tids,
            active_glossary_labels,
        )

        prelim: dict[str, None] = {}
        shard_toks: set[str] = set()
        blind_spots: list[BlindSpotSignal] = []
        for tbl in shard_tables:
            shard_toks.update(split_identifier_tokens(tbl.table_name))
            for col in tbl.columns:
                shard_toks.update(split_identifier_tokens(col.col_name))
            for key in (tbl.table_id, tbl.table_name):
                for cname in concepts_by_tid.get(key, ()):
                    prelim.setdefault(cname, None)
            blind_spots.extend(_derive_table_blind_spots(tbl, overlap_tids=overlap_tids))

        if active_glossary_labels:
            for lbl in sorted(active_glossary_labels):
                ltoks = set(split_identifier_tokens(lbl))
                if ltoks & shard_toks:
                    prelim.setdefault(lbl, None)

        stubs = [
            CrossClusterTableStub(
                table_id=other.table_id,
                table_name=other.table_name,
                pk_cols=[c.col_name for c in other.columns if c.is_pk],
                concept_names=list(
                    dict.fromkeys(
                        [
                            *concepts_by_tid.get(other.table_id, ()),
                            *concepts_by_tid.get(other.table_name, ()),
                        ]
                    )
                )[:6],
            )
            for other in all_tables
            if other.table_id not in wanted_tids and other.table_name not in wanted_names
        ]

        inventories.append(
            ClusterAnchorInventory(
                cluster_id=cid,
                tables=shard_tables,
                descriptions_by_table=descs,
                preliminary_concepts=list(prelim),
                blind_spots=blind_spots,
                cross_cluster_stubs=stubs,
                safe_enum_literals=_collect_safe_enums(shard_tables),
            )
        )
    return inventories


def get_or_build_doc_block_index(
    docs: Sequence[EnrichmentDocInput],
    *,
    cache: MutableMapping[DocBlockIndexCacheKey, DocumentBlockIndex] | None = None,
) -> DocumentBlockIndex:
    """Return a cached DocumentBlockIndex keyed by (doc_id, sha256, approved_scan_pages)."""
    cache_key: DocBlockIndexCacheKey = tuple(
        sorted(
            (doc.doc_id, doc.binary_sha256, tuple(sorted(set(doc.approved_scan_pages))))
            for doc in docs
        )
    )
    if cache is not None and cache_key in cache:
        return cache[cache_key]

    parsed_entries: list[tuple[str, str, ParsedDocumentIR]] = []
    approved_map: dict[str, tuple[int, ...]] = {}
    for doc in docs:
        ir = doc.parsed_ir
        if ir is None:
            if doc.ir_loader is None:
                raise OpenDVError(
                    f"Missing parsed_ir and ir_loader for '{doc.doc_id}'.",
                    error_code=ErrorCode.SOURCE_BINARY_ABSENT,
                )
            ir = doc.ir_loader()
        parsed_entries.append((doc.doc_id, doc.filename, ir))
        approved_map[doc.doc_id] = tuple(sorted(set(doc.approved_scan_pages)))

    idx = DocumentBlockIndex.build(parsed_entries, approved_scan_pages=approved_map)
    if cache is not None:
        cache[cache_key] = idx
    return idx


def aggregate_retrieval_metrics(
    packets: Sequence[StructuredEnrichmentPacket],
    *,
    index: DocumentBlockIndex | None = None,
) -> EnrichmentRetrievalMetrics:
    """Aggregate document block retrieval and PII/OCR gating telemetry across packets."""
    if not packets:
        return EnrichmentRetrievalMetrics(
            docs_indexed=index.docs_indexed if index is not None else 0,
            blocks_scanned=index.blocks_scanned if index is not None else 0,
            blocks_returned=0,
            blocks_dropped_pii=0,
            pages_skipped_unapproved_scan=(
                index.pages_skipped_unapproved_scan if index is not None else 0
            ),
        )
    return EnrichmentRetrievalMetrics(
        docs_indexed=(
            index.docs_indexed
            if index is not None
            else max(p.metrics.docs_indexed for p in packets)
        ),
        blocks_scanned=(
            index.blocks_scanned
            if index is not None
            else max(p.metrics.blocks_scanned for p in packets)
        ),
        blocks_returned=sum(len(p.blocks) for p in packets),
        blocks_dropped_pii=sum(p.metrics.blocks_dropped_pii for p in packets),
        pages_skipped_unapproved_scan=(
            index.pages_skipped_unapproved_scan
            if index is not None
            else max(p.metrics.pages_skipped_unapproved_scan for p in packets)
        ),
    )


def _packets_json_size(packets: Sequence[StructuredEnrichmentPacket]) -> int:
    return len(json.dumps([p.model_dump(mode="json") for p in packets]).encode("utf-8"))


def _with_updated_blocks(
    pkt: StructuredEnrichmentPacket, blocks: list[RetrievedDocumentBlock]
) -> StructuredEnrichmentPacket:
    return pkt.model_copy(
        update={
            "blocks": blocks,
            "metrics": pkt.metrics.model_copy(update={"blocks_returned": len(blocks)}),
        }
    )


def trim_enrichment_packets_to_budget(
    packets: Sequence[StructuredEnrichmentPacket],
    *,
    max_bytes: int = ENRICHMENT_PACKET_MAX_BYTES,
    clip_text_chars: int = ENRICHMENT_CLIP_TEXT_CHARS,
) -> list[StructuredEnrichmentPacket]:
    """Deterministically trim enrichment packets to fit within `max_bytes` (<= 48 KiB)."""
    cur = [
        _with_updated_blocks(
            p,
            sorted(
                p.blocks,
                key=lambda b: (-b.score, b.doc_id, b.page_number, b.block_id),
            ),
        )
        for p in packets
    ]
    if _packets_json_size(cur) <= max_bytes:
        return cur

    def _drop_lowest_block(*, keep_at_least_one_per_pkt: bool) -> bool:
        min_len = 1 if keep_at_least_one_per_pkt else 0
        candidates = [
            (pkt.blocks[-1].score, -p_idx, p_idx)
            for p_idx, pkt in enumerate(cur)
            if len(pkt.blocks) > min_len
        ]
        if not candidates:
            return False
        _, _, victim_idx = min(candidates)
        cur[victim_idx] = _with_updated_blocks(cur[victim_idx], cur[victim_idx].blocks[:-1])
        return True

    while _packets_json_size(cur) > max_bytes and _drop_lowest_block(
        keep_at_least_one_per_pkt=True
    ):
        pass

    if _packets_json_size(cur) > max_bytes:
        cur = [
            _with_updated_blocks(
                p,
                [
                    b.model_copy(
                        update={"text_sanitized": b.text_sanitized[:clip_text_chars].rstrip()}
                    )
                    if len(b.text_sanitized) > clip_text_chars
                    else b
                    for b in p.blocks
                ],
            )
            for p in cur
        ]

    while _packets_json_size(cur) > max_bytes and _drop_lowest_block(
        keep_at_least_one_per_pkt=False
    ):
        pass

    return cur


def summarize_blind_spot_hints(
    packets: Sequence[StructuredEnrichmentPacket],
    *,
    max_items: int = 12,
    max_blocks_per_pkt: int = 8,
) -> list[dict[str, Any]]:
    """Build compact PII-safe blind-spot hints for `build_post_pin_projection_digest`."""
    kind_rank = {"wide_table": 0, "coded_column": 1, "competing_bks": 2, "fk_less_table": 3}
    hints: list[dict[str, Any]] = []
    for pkt in packets:
        ranked = [
            bs
            for _, bs in sorted(
                enumerate(pkt.blind_spots),
                key=lambda item: (kind_rank.get(item[1].kind, 9), item[0]),
            )
        ]
        seen_tables: set[str] = set()
        ordered: list[BlindSpotSignal] = []
        for bs in ranked:
            if bs.table_id not in seen_tables:
                ordered.append(bs)
                seen_tables.add(bs.table_id)
        for bs in ranked:
            if bs not in ordered:
                ordered.append(bs)
        block_dicts = [
            {
                "doc_id": b.doc_id,
                "page_number": b.page_number,
                "block_id": b.block_id,
                "text_sanitized": b.text_sanitized[:ENRICHMENT_CLIP_TEXT_CHARS],
            }
            for b in pkt.blocks[:max_blocks_per_pkt]
        ]
        compact_refs = [
            {"doc_id": bd["doc_id"], "page_number": bd["page_number"], "block_id": bd["block_id"]}
            for bd in block_dicts[:2]
        ]
        for idx_bs, bs in enumerate(ordered):
            hints.append(
                {
                    "cluster_id": pkt.cluster_id,
                    "kind": bs.kind,
                    "table_id": bs.table_id,
                    "col_names": list(bs.col_names[:6]),
                    "matched_blocks": block_dicts if idx_bs == 0 else compact_refs,
                }
            )
            if len(hints) >= max_items:
                return hints
    return hints


def format_enrichment_evidence_block(block: RetrievedDocumentBlock) -> str:
    """Wrap sanitized document block text inside untrusted-evidence XML delimiters."""
    return format_untrusted_document_evidence(
        block.doc_id, block.page_number, block.block_id, block.text_sanitized
    )


def retrieve_trimmed_enrichment_packets(
    enr_inputs: Sequence[EnrichmentDocInput],
    *,
    source_profiles: Sequence[SourceProfile],
    catalog_metadata: Mapping[str, CatalogDescriptionBundle],
    containment_overlaps: Sequence[PkContainmentOverlap],
    grounding_response: GroundingResponse | None,
    existing_ontology: GraphAOntology | None,
    active_glossary_labels: AbstractSet[str],
    cluster_shards: Sequence[tuple[str, Sequence[str]]] | None = None,
    cluster_id: str | None = None,
    table_ids: Sequence[str] | None = None,
    seen_block_keys: set[tuple[str, int, str]] | None = None,
    cache: MutableMapping[DocBlockIndexCacheKey, DocumentBlockIndex] | None = None,
    max_bytes: int = ENRICHMENT_PACKET_MAX_BYTES,
) -> tuple[list[StructuredEnrichmentPacket], EnrichmentRetrievalMetrics, DocumentBlockIndex]:
    """Build/cache DocumentBlockIndex and retrieve <= max_bytes trimmed enrichment packets."""
    idx = get_or_build_doc_block_index(enr_inputs, cache=cache)
    inventories = build_cluster_anchor_inventories(
        source_profiles,
        catalog_metadata=catalog_metadata,
        containment_overlaps=containment_overlaps,
        grounding_response=grounding_response,
        existing_ontology=existing_ontology,
        active_glossary_labels=active_glossary_labels,
        cluster_shards=cluster_shards,
        cluster_id=cluster_id,
        table_ids=table_ids,
    )
    raw_pkts = [
        retrieve_for_cluster(idx, inv, seen_block_keys=seen_block_keys) for inv in inventories
    ]
    trimmed = trim_enrichment_packets_to_budget(raw_pkts, max_bytes=max_bytes)
    return trimmed, aggregate_retrieval_metrics(trimmed, index=idx), idx


__all__ = [
    "ENRICHMENT_CLIP_TEXT_CHARS",
    "ENRICHMENT_PACKET_MAX_BYTES",
    "DocBlockIndexCacheKey",
    "DocEntryCacheKey",
    "EnrichmentDocInput",
    "aggregate_retrieval_metrics",
    "build_cluster_anchor_inventories",
    "format_enrichment_evidence_block",
    "get_or_build_doc_block_index",
    "retrieve_trimmed_enrichment_packets",
    "stateless_doc_id",
    "summarize_blind_spot_hints",
    "trim_enrichment_packets_to_budget",
]

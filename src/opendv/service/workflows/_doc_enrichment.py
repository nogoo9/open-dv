"""Layer-4 orchestration helpers for structured-anchored document enrichment."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, MutableMapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Any, Final

from opendv.grounding.kernel.pii_core import (
    format_untrusted_document_evidence,
)
from opendv.grounding.unstructured import DocumentBlockIndex, retrieve_for_cluster
from opendv.grounding.unstructured._anchors import (
    ExpandQueryFn,
    collect_safe_enum_literals,
    derive_table_blind_spots,
    split_identifier_tokens,
)
from opendv.models.document_ir import ParsedDocumentIR, SourceBlob
from opendv.models.enrichment import (
    BlindSpotSignal,
    ClusterAnchorInventory,
    CrossClusterTableStub,
    EnrichmentRetrievalMetrics,
    RetrievedDocumentBlock,
    StructuredEnrichmentPacket,
)
from opendv.models.enrichment import (
    aggregate_retrieval_metrics as _merge_retrieval_metrics,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding import GroundingResponse
from opendv.models.grounding_ext import CatalogDescriptionBundle
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.ontology import GraphAOntology
from opendv.models.sources import SourceProfile
from opendv.service._mcp_grounding_helpers import build_clean_cluster_descriptions
from opendv.service.workflows._glossary_packets import _is_audit_or_surrogate_pruned
from opendv.sources.clustering import cluster_tables

ENRICHMENT_PACKET_MAX_BYTES: Final[int] = 49_152
ENRICHMENT_CLIP_TEXT_CHARS: Final[int] = 600

DocEntryCacheKey = tuple[str, str, tuple[int, ...], str]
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
    ocr_receipts_sha256: str = ""


def stateless_doc_id(blob: SourceBlob) -> str:
    """Return content-addressed stateless doc_id shared across ground and project."""
    return f"doc-{blob.binary_sha256[:12]}"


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
            eff_ovs = list(containment_overlaps) or [
                o for p in source_profiles for o in p.pk_containment_overlaps
            ]
            cmap = cluster_tables(all_tables, containment_overlaps=eff_ovs).table_to_cluster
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
            kept_cols = [
                c for c in tbl.columns
                if not _is_audit_or_surrogate_pruned(c, tbl, protected_cols=set())
            ] or list(tbl.columns)
            blind_spots.extend(
                derive_table_blind_spots(tbl, overlap_tids=overlap_tids, kept_cols=kept_cols)
            )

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
                safe_enum_literals=collect_safe_enum_literals(shard_tables),
            )
        )
    return inventories


def get_or_build_doc_block_index(
    docs: Sequence[EnrichmentDocInput],
    *,
    cache: MutableMapping[DocBlockIndexCacheKey, DocumentBlockIndex] | None = None,
) -> DocumentBlockIndex:
    """Return cached DocumentBlockIndex keyed by (doc_id, sha256, approved_scans, ocr_sha256)."""
    cache_key: DocBlockIndexCacheKey = tuple(
        sorted(
            (
                doc.doc_id,
                doc.binary_sha256,
                tuple(sorted(set(doc.approved_scan_pages))),
                doc.ocr_receipts_sha256,
            )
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
    merged = _merge_retrieval_metrics([p.metrics for p in packets])
    zero_cids = sorted(
        {p.cluster_id for p in packets if not p.blocks} | set(merged.zero_match_clusters)
    )
    if index is None:
        return merged.model_copy(
            update={
                "blocks_returned": sum(len(p.blocks) for p in packets),
                "zero_match_clusters": zero_cids,
            }
        )
    return merged.model_copy(
        update={
            "docs_indexed": index.docs_indexed,
            "blocks_scanned": index.blocks_scanned,
            "blocks_returned": sum(len(p.blocks) for p in packets),
            "pages_skipped_unapproved_scan": index.pages_skipped_unapproved_scan,
            "blocks_stripped_boilerplate": index.blocks_stripped_boilerplate,
            "windows_synthesized": index.windows_synthesized,
            "abbreviations_mined_count": index.abbreviations_mined_count,
            "ocr_pages_hydrated": index.ocr_pages_hydrated,
            "ocr_pages_approved_missing_receipt": index.ocr_pages_approved_missing_receipt,
            "zero_match_clusters": zero_cids,
        }
    )


def _packets_json_size(packets: Sequence[StructuredEnrichmentPacket]) -> int:
    return sum(len(p.model_dump_json()) for p in packets) + max(0, len(packets) * 2)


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

    def _drop_lowest_block(*, reserve_slots: bool) -> bool:
        candidates: list[tuple[int, float, int, int]] = []
        for p_idx, pkt in enumerate(cur):
            min_keep = (2 if pkt.blind_spots else 1) if reserve_slots else 0
            if len(pkt.blocks) > min_keep:
                prio = 1 if pkt.blind_spots else 0
                candidates.append((prio, pkt.blocks[-1].score, -p_idx, p_idx))
        if not candidates:
            return False
        _, _, _, victim_idx = min(candidates)
        cur[victim_idx] = _with_updated_blocks(cur[victim_idx], cur[victim_idx].blocks[:-1])
        return True

    before_counts = [len(p.blocks) for p in cur]
    while _packets_json_size(cur) > max_bytes and _drop_lowest_block(reserve_slots=True):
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

    while _packets_json_size(cur) > max_bytes and _drop_lowest_block(reserve_slots=False):
        pass

    return [
        p.model_copy(
            update={
                "metrics": p.metrics.model_copy(
                    update={"blocks_trimmed_budget": max(0, prev_len - len(p.blocks))}
                )
            }
        )
        for p, prev_len in zip(cur, before_counts, strict=True)
    ]


def summarize_blind_spot_hints(
    packets: Sequence[StructuredEnrichmentPacket],
    *,
    max_items: int = 12,
    max_blocks_per_pkt: int = 8,
) -> list[dict[str, Any]]:
    """Build compact PII-safe hints (blind spots prioritized, reserving slots for clean tables)."""
    kind_rank = {"wide_table": 0, "coded_column": 1, "competing_bks": 2, "fk_less_table": 3}
    hints: list[dict[str, Any]] = []
    clean_fallback: list[dict[str, Any]] = []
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
        if not ordered:
            if block_dicts:
                clean_fallback.append(
                    {
                        "cluster_id": pkt.cluster_id,
                        "kind": "clean_table_context",
                        "table_id": pkt.cluster_id,
                        "col_names": [],
                        "matched_blocks": block_dicts[:2],
                    }
                )
            continue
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
    if len(hints) < max_items and clean_fallback:
        hints.extend(clean_fallback[: max_items - len(hints)])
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
    cross_cutting_out: list[RetrievedDocumentBlock] | None = None,
    domain_expansions: Mapping[str, Sequence[str]] | None = None,
    extra_query_terms: Sequence[str] = (),
    extra_expand_fn: ExpandQueryFn | None = None,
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
        retrieve_for_cluster(
            idx,
            inv,
            seen_block_keys=seen_block_keys,
            domain_expansions=domain_expansions,
            extra_query_terms=extra_query_terms,
            extra_expand_fn=extra_expand_fn,
        )
        for inv in inventories
    ]
    trimmed = trim_enrichment_packets_to_budget(raw_pkts, max_bytes=max_bytes)

    key_clusters: dict[tuple[str, int, str], set[str]] = {}
    best_blocks: dict[tuple[str, int, str], RetrievedDocumentBlock] = {}
    for pkt in trimmed:
        for blk in pkt.blocks:
            bkey = (blk.doc_id, blk.page_number, blk.block_id)
            key_clusters.setdefault(bkey, set()).add(pkt.cluster_id)
            prev = best_blocks.get(bkey)
            if prev is None or blk.score > prev.score:
                best_blocks[bkey] = blk
    cc_keys = {
        bkey
        for bkey, cids in key_clusters.items()
        if len(cids) >= 2 or best_blocks[bkey].pool_source == "cross_cutting_policy"
    }
    if cc_keys:
        if cross_cutting_out is not None:
            existing_cc = {(b.doc_id, b.page_number, b.block_id) for b in cross_cutting_out}
            for bkey in sorted(
                cc_keys,
                key=lambda k: (-best_blocks[k].score, k[0], k[1], k[2]),
            ):
                if bkey not in existing_cc:
                    cross_cutting_out.append(best_blocks[bkey])
                    existing_cc.add(bkey)
        trimmed = [
            pkt.model_copy(
                update={
                    "cross_cutting_block_ids": [
                        b.block_id
                        for b in pkt.blocks
                        if (b.doc_id, b.page_number, b.block_id) in cc_keys
                    ]
                }
            )
            for pkt in trimmed
        ]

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

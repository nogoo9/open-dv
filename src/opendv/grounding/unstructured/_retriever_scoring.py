"""Layer-2a scoring and sibling expansion helpers for DocumentBlockIndex retrieval."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

from opendv.grounding.unstructured._anchors import AnchorQueryBundle, _extract_subtokens
from opendv.grounding.unstructured._index_prep import get_mined_expansions
from opendv.models.enrichment import ClusterAnchorInventory
from opendv.models.pii_tokenizer import split_identifier_tokens

if TYPE_CHECKING:
    from opendv.grounding.unstructured._retriever import DocumentBlockIndex, _IndexedBlock


def score_bm25_channel(index: DocumentBlockIndex, bundle: AnchorQueryBundle) -> dict[str, float]:
    """Score indexed blocks via LexicalIndex BM25 primary and cross-cluster queries."""
    scores: dict[str, float] = {}
    if index.blocks_scanned == 0:
        return scores
    primary = " ".join((
        *bundle.raw_identifiers,
        *bundle.expanded_terms,
        *bundle.enum_literals,
        *bundle.semantic_terms,
        *bundle.blind_spot_terms,
    ))
    cross = " ".join(bundle.cross_cluster_terms)
    for query, min_k, weight, cap, rate in (
        (primary, 64, 1.0, 1.2, 0.04),
        (cross, 32, 0.35, 1.0, 0.03),
    ):
        if not query.strip():
            continue
        top_k = min(256, max(min_k, index.blocks_scanned))
        for hit, raw_bm25, _ in index._lexical.match_detailed(query, top_k=top_k):
            scores[hit.entry_id] = scores.get(hit.entry_id, 0.0) + weight * (
                float(hit.raw_score) + min(cap, float(raw_bm25) * rate)
            )
    return scores


def candidate_entry_ids(
    index: DocumentBlockIndex,
    bundle: AnchorQueryBundle,
    bm25_scores: Mapping[str, float],
) -> list[str]:
    """Collect exact-order candidate entry_ids via BM25 hits plus inverted posting maps."""
    cand_ids: set[str] = set(bm25_scores)
    for tok_group in (
        bundle.raw_identifiers,
        bundle.expanded_terms,
        bundle.semantic_terms,
        bundle.blind_spot_terms,
        bundle.cross_cluster_terms,
    ):
        for term in tok_group:
            low = term.lower().strip()
            if not low:
                continue
            cand_ids.update(index._post_ident_raw.get(low, ()))
            cand_ids.update(index._post_ident_sub.get(low, ()))
            for sub in _extract_subtokens(low):
                cand_ids.update(index._post_ident_sub.get(sub, ()))
                cand_ids.update(index._post_ident_raw.get(sub, ()))
    for code in bundle.enum_literals:
        cand_ids.update(index._post_upper.get(code, ()))
        cand_ids.update(index._post_literal.get(code, ()))
        cand_ids.update(index._post_ident_raw.get(code.lower(), ()))
    return [rec.entry_id for rec in index._records if rec.entry_id in cand_ids]


def _term_matches_block(term: str, rec: _IndexedBlock) -> bool:
    low = term.lower().strip()
    if not low:
        return False
    if " " in low:
        return low in rec.lower_text
    if low in rec.ident_raw_set or low in rec.ident_subtokens:
        return True
    subtoks = set(_extract_subtokens(term))
    return bool(subtoks and subtoks.issubset(rec.ident_subtokens))


def score_single_block(
    rec: _IndexedBlock,
    bundle: AnchorQueryBundle,
    bm25_score: float,
) -> tuple[float, list[str], list[str]]:
    """Score a block across identifier, enum, contextual 1-char, and semantic channels."""
    ident_score = 0.0
    code_score = 0.0
    anchors: dict[str, None] = {}
    channels: list[str] = []
    if bm25_score > 0.0:
        channels.append("bm25")

    for raw_id in bundle.raw_identifiers:
        if raw_id.lower() in rec.ident_raw_set:
            ident_score += 1.25
            anchors.setdefault(raw_id, None)

    for term in bundle.expanded_terms:
        low = term.lower()
        if " " in low:
            if low in rec.lower_text:
                ident_score += 1.1
                anchors.setdefault(term, None)
        elif low in rec.ident_raw_set or low in rec.ident_subtokens:
            ident_score += 0.65
            anchors.setdefault(term, None)

    for sem in bundle.semantic_terms:
        if _term_matches_block(sem, rec):
            ident_score += 0.9
            anchors.setdefault(sem, None)
        elif overlap := (set(_extract_subtokens(sem)) & rec.ident_subtokens):
            ident_score += 0.35 * len(overlap)
            anchors.setdefault(sem, None)

    for terms, weight in ((bundle.blind_spot_terms, 0.4), (bundle.cross_cluster_terms, 0.25)):
        for t in terms:
            if _term_matches_block(t, rec):
                ident_score += weight
                anchors.setdefault(t, None)
    if ident_score > 0.0:
        channels.append("ident")

    for code in bundle.enum_literals:
        matched = (
            code in rec.upper_codes
            if code.isupper()
            else (code in rec.literal_codes or code.lower() in rec.ident_raw_set)
        )
        if matched:
            code_score += 1.65
            anchors.setdefault(code, None)
    if code_score > 0.0:
        channels.append("enum")

    if bundle.one_char_enum_literals and (anchors or bm25_score > 0.0):
        one_char_hit = False
        for code in bundle.one_char_enum_literals:
            if code in rec.one_char_codes:
                code_score += 1.15
                anchors.setdefault(code, None)
                one_char_hit = True
        if one_char_hit:
            channels.append("one_char_enum")

    return bm25_score + ident_score + code_score, list(anchors), channels


def collect_sibling_expansions(
    index: DocumentBlockIndex,
    ranked_direct: Sequence[tuple[_IndexedBlock, float, list[str], list[str]]],
    *,
    max_seeds: int,
) -> dict[str, tuple[_IndexedBlock, float, list[str], list[str]]]:
    """Identify enclosing headings and adjacent same-section or same-window blocks."""
    expanded: dict[str, tuple[_IndexedBlock, float, list[str], list[str]]] = {}
    direct_ids = {rec.entry_id for rec, _, _, _ in ranked_direct}

    for rec, parent_score, parent_anchors, _ in ranked_direct[:max_seeds]:
        doc_recs = index._records_by_doc.get(rec.doc_id, [])
        if not doc_recs:
            continue
        parent_heading = rec.heading_path[-1] if rec.heading_path else None
        exp_score = min(0.15, round(0.1 * parent_score, 6))
        exp_anchors = list(parent_anchors[:3]) or ["sibling_expansion"]
        is_windowed = ":win_" in rec.section_key

        if parent_heading is not None:
            for cand in reversed(doc_recs[: rec.order_idx]):
                if (
                    cand.block.kind == "heading"
                    and cand.heading_path
                    and cand.heading_path[-1] == parent_heading
                ):
                    if cand.entry_id not in direct_ids and cand.entry_id not in expanded:
                        expanded[cand.entry_id] = (cand, exp_score, exp_anchors, ["sibling"])
                    break

        lo = max(0, rec.order_idx - 2)
        hi = min(len(doc_recs), rec.order_idx + 3)
        for cand in doc_recs[lo:hi]:
            if cand.entry_id == rec.entry_id or cand.entry_id in direct_ids:
                continue
            if cand.section_key != rec.section_key:
                continue
            if not is_windowed and cand.page_number != rec.page_number:
                continue
            if cand.block.kind in ("heading", "table", "list", "paragraph"):
                prev = expanded.get(cand.entry_id)
                if prev is None or exp_score > prev[1]:
                    expanded[cand.entry_id] = (cand, exp_score, exp_anchors, ["sibling"])

    return expanded


def merge_domain_expansions(
    index: DocumentBlockIndex,
    inventory: ClusterAnchorInventory,
    domain_expansions: Mapping[str, Sequence[str]] | None,
) -> dict[str, list[str]]:
    """Merge caller domain stems with mined corpus Full Term (ABBR) expansions."""
    merged: dict[str, list[str]] = {k: list(v) for k, v in (domain_expansions or {}).items()}
    if not index.mined_abbreviations:
        return merged
    cand_tokens: set[str] = set()
    for tbl in inventory.tables:
        cand_tokens.update(split_identifier_tokens(tbl.table_name, drop_stopwords=True))
        for col in tbl.columns:
            cand_tokens.update(split_identifier_tokens(col.col_name, drop_stopwords=True))
    for tok in cand_tokens:
        if mined := get_mined_expansions(tok, index.mined_abbreviations):
            bucket = merged.setdefault(tok, [])
            for phrase in mined:
                if phrase not in bucket:
                    bucket.append(phrase)
    return merged


__all__ = [
    "candidate_entry_ids",
    "collect_sibling_expansions",
    "merge_domain_expansions",
    "score_bm25_channel",
    "score_single_block",
]

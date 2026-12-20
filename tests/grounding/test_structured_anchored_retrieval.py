"""Unit and benchmark tests for Layer-2a structured-anchored document block retrieval."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from opendv.grounding.providers.fibo.acronyms import FINANCIAL_ACRONYMS
from opendv.grounding.unstructured import (
    DocumentBlockIndex,
    build_cluster_anchor_queries,
    retrieve_for_cluster,
)
from opendv.models._pii_spans import find_pii_spans
from opendv.models.document_ir import (
    DocumentBlock,
    PageSlice,
    PageSpan,
    ParsedDocumentIR,
    ParseProvenance,
    SourceBlob,
    compute_canonical_text_sha256,
    normalize_page_text,
)
from opendv.models.enrichment import (
    BlindSpotSignal,
    ClusterAnchorInventory,
    CrossClusterTableStub,
)
from opendv.models.pii_tokenizer import REDACTED_LEAK_RE
from opendv.models.sources import ColumnProfile, ColumnShapeStats, TableProfile
from opendv.parsing import ParsingEngine
from opendv.sources.profiler import profile_source

_REPO_ROOT = Path(__file__).resolve().parents[2]
_FIXTURE_DIR = _REPO_ROOT / "tests" / "fixtures" / "am_enrichment_benchmark"
_AM_CRYPTIC_DB = _FIXTURE_DIR / "am_cryptic.sqlite"
_EXPECTED_HITS_PATH = _FIXTURE_DIR / "expected_hits.json"
_CUSTODY_PDF = _REPO_ROOT / "data" / "public_am" / "am_custody_and_voting_guide.pdf"
_STEWARD_MD = _REPO_ROOT / "data" / "public_am" / "am_stewardship_domain_notes.md"


def _make_ir(
    pages_spec: dict[int, tuple[str, bool]],
    blocks: list[DocumentBlock],
    *,
    fmt: str = "markdown",
) -> ParsedDocumentIR:
    pages = []
    for pno, (txt, needs_ocr) in sorted(pages_spec.items()):
        norm = normalize_page_text(txt)
        pages.append(
            PageSlice(
                page_number=pno,
                slice_kind="physical_page",
                renderable=True,
                canonical_text=norm,
                canonical_text_sha256=compute_canonical_text_sha256(norm),
                raw_text_length=len(norm),
                non_ws_chars=len("".join(norm.split())),
                image_block_count=1 if needs_ocr else 0,
                needs_ocr=needs_ocr,
                extracted_via="ocr_text" if needs_ocr else "native_text",
            )
        )
    return ParsedDocumentIR(
        provenance=ParseProvenance(
            parser_id="test_anchored_retrieval",
            parser_version="1.0",
            source_uri_sanitized="file:///synthetic.md",
            binary_sha256="c" * 64,
            format_id=fmt,  # type: ignore[arg-type]
            page_count=len(pages),
        ),
        pages=pages,
        blocks=blocks,
    )


def _derive_blind_spots(table: TableProfile) -> list[BlindSpotSignal]:
    signals: list[BlindSpotSignal] = []
    if len(table.columns) >= 10:
        signals.append(
            BlindSpotSignal(
                kind="wide_table",
                table_id=table.table_id,
                col_names=[c.col_name for c in table.columns],
                hint_terms=["entity definition", "split", "issuer", "security"],
            )
        )
    if not any(c.fk_ref for c in table.columns):
        signals.append(
            BlindSpotSignal(
                kind="fk_less_table",
                table_id=table.table_id,
                col_names=[c.col_name for c in table.columns if not c.is_pk][:6],
                hint_terms=["relationship", "links", "collateral", "issuer", "filer"],
            )
        )
    unique_non_surrogate = [
        c.col_name
        for c in table.columns
        if table.row_count_est > 0
        and c.distinct_count_est >= table.row_count_est
        and not c.is_pk
        and not c.pii_tags
    ]
    if len(unique_non_surrogate) >= 2:
        signals.append(
            BlindSpotSignal(
                kind="competing_bks",
                table_id=table.table_id,
                col_names=unique_non_surrogate,
                hint_terms=["canonical", "primary", "identifier", "authority", "hierarchy"],
            )
        )
    coded_cols = [
        c.col_name
        for c in table.columns
        if c.shape_stats is not None
        and c.shape_stats.looks_like_enum
        and not c.shape_stats.pii_suppressed
        and not c.pii_tags
    ]
    if coded_cols:
        signals.append(
            BlindSpotSignal(
                kind="coded_column",
                table_id=table.table_id,
                col_names=coded_cols,
                hint_terms=["enumeration", "code", "tier", "category", "severity"],
            )
        )
    cryptic_cols = [
        c.col_name
        for c in table.columns
        if "_" in c.col_name or len(c.col_name) <= 5
    ]
    if cryptic_cols:
        signals.append(
            BlindSpotSignal(
                kind="cryptic_unmapped",
                table_id=table.table_id,
                col_names=cryptic_cols,
                hint_terms=[],
            )
        )
    return signals


def _safe_enum_map(tables: list[TableProfile]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for tbl in tables:
        for col in tbl.columns:
            ss = col.shape_stats
            if ss is None or not ss.looks_like_enum or ss.pii_suppressed or col.pii_tags:
                continue
            vals = list(dict.fromkeys(
                [*ss.observed_enum_values, *(vf.value for vf in col.top_value_frequencies)]
            ))
            safe = [
                v for v in vals
                if 2 <= len(v) <= 24 and not find_pii_spans(v, include_redacted_leaks=True)
            ]
            if safe:
                out[f"{tbl.table_id}.{col.col_name}"] = safe
    return out


def test_four_signal_anchor_query_synthesis_and_enum_gating() -> None:
    """Verify DDL stopword removal, suffix expansions, strict enum privacy gating, and blind spots."""
    wide_cols = [
        ColumnProfile(
            col_name="sec_uid", sql_type="TEXT", nullable=False, is_pk=True, pk_ord=1,
            null_ratio=0.0, distinct_count_est=24,
        ),
        ColumnProfile(
            col_name="isin_cd", sql_type="TEXT", nullable=False, is_pk=False,
            null_ratio=0.0, distinct_count_est=24,
        ),
        ColumnProfile(
            col_name="cusip_cd", sql_type="TEXT", nullable=False, is_pk=False,
            null_ratio=0.0, distinct_count_est=24,
        ),
        ColumnProfile(
            col_name="iss_lei", sql_type="TEXT", nullable=False, is_pk=False,
            null_ratio=0.0, distinct_count_est=12,
        ),
        ColumnProfile(
            col_name="f_cik", sql_type="TEXT", nullable=False, is_pk=False,
            null_ratio=0.0, distinct_count_est=6,
        ),
        ColumnProfile(
            col_name="c_int_tco2", sql_type="REAL", nullable=False, is_pk=False,
            null_ratio=0.0, distinct_count_est=24,
        ),
        ColumnProfile(
            col_name="hc_bps", sql_type="REAL", nullable=False, is_pk=False,
            null_ratio=0.0, distinct_count_est=4,
        ),
        ColumnProfile(
            col_name="nav_usd", sql_type="REAL", nullable=False, is_pk=False,
            null_ratio=0.0, distinct_count_est=24,
        ),
        ColumnProfile(
            col_name="pos_dt", sql_type="TEXT", nullable=False, is_pk=False,
            null_ratio=0.0, distinct_count_est=6,
            shape_stats=ColumnShapeStats(
                profiled_non_null_count=24,
                distinct_ratio=0.25,
                looks_like_enum=False,
                pii_suppressed=False,
            ),
        ),
        ColumnProfile(
            col_name="esc_t", sql_type="TEXT", nullable=False, is_pk=False,
            null_ratio=0.0, distinct_count_est=4,
            shape_stats=ColumnShapeStats(
                profiled_non_null_count=24,
                distinct_ratio=0.16,
                looks_like_enum=True,
                observed_enum_values=["DIALOGUE", "BOARD_LETTER"],
                pii_suppressed=False,
            ),
        ),
        # Poisoned enum columns that MUST be rejected
        ColumnProfile(
            col_name="off_contact", sql_type="TEXT", nullable=False, is_pk=False,
            null_ratio=0.0, distinct_count_est=4,
            pii_tags=["EMAIL", "PHONE"],
            shape_stats=ColumnShapeStats(
                profiled_non_null_count=24,
                distinct_ratio=0.16,
                looks_like_enum=True,
                observed_enum_values=[],
                pii_suppressed=True,
            ),
        ),
        ColumnProfile(
            col_name="tagged_col", sql_type="TEXT", nullable=False, is_pk=False,
            null_ratio=0.0, distinct_count_est=2,
            pii_tags=["SSN"],
            shape_stats=ColumnShapeStats(
                profiled_non_null_count=24,
                distinct_ratio=0.08,
                looks_like_enum=True,
                observed_enum_values=[],
                pii_suppressed=False,
            ),
        ),
    ]
    tbl = TableProfile(
        table_id="src:sec_master",
        table_name="sec_master",
        row_count_est=24,
        columns=wide_cols,
    )
    inv = ClusterAnchorInventory(
        cluster_id="cluster_001",
        tables=[tbl],
        descriptions_by_table={
            "src:sec_master": {
                "c_int_tco2": "<!-- ign -->Scope 1+2 metric \u200b",
            }
        },
        preliminary_concepts=["Security", "StewardshipEngagementCase"],
        blind_spots=[
            BlindSpotSignal(
                kind="wide_table",
                table_id="src:sec_master",
                col_names=[c.col_name for c in wide_cols],
                hint_terms=["entity split"],
            ),
            BlindSpotSignal(
                kind="competing_bks",
                table_id="src:sec_master",
                col_names=["isin_cd", "cusip_cd"],
                hint_terms=[],
            ),
            BlindSpotSignal(
                kind="fk_less_table",
                table_id="src:sec_master",
                col_names=["iss_lei", "f_cik"],
                hint_terms=[],
            ),
            BlindSpotSignal(
                kind="coded_column",
                table_id="src:sec_master",
                col_names=["esc_t"],
                hint_terms=[],
            ),
        ],
        cross_cluster_stubs=[
            CrossClusterTableStub(
                table_id="src:proxy_votes",
                table_name="proxy_votes",
                pk_cols=["vote_id"],
                concept_names=["ProxyBallot"],
            )
        ],
        safe_enum_literals={
            "src:sec_master.esc_t": [
                "DIALOGUE",
                "CO_FILING",
                "X",  # < 2 chars -> reject
                "TOO_LONG_ENUM_LITERAL_VALUE_12345",  # > 24 chars -> reject
                "BAD SPACE",  # invalid regex -> reject
                "alice@example.com",  # raw PII -> reject
            ],
            "src:sec_master.off_contact": ["SHOULD_REJECT_SUPPRESSED"],
            "src:sec_master.tagged_col": ["SHOULD_REJECT_TAGGED"],
            "src:sec_master.pos_dt": ["2025-03-31"],  # looks_like_enum=False -> reject
        },
    )

    bundle = build_cluster_anchor_queries(inv)
    assert bundle.cluster_id == "cluster_001"

    # Signal 1: Neutral core removes DDL stopwords without finance expansions
    exp_lower = {t.lower() for t in bundle.expanded_terms}
    for stop in ("id", "cd", "dt", "flg", "num", "ts"):
        assert stop not in exp_lower
    joined_neutral = " ".join(exp_lower)
    assert "basis points" not in joined_neutral
    assert "carbon intensity" not in joined_neutral
    for tok in ("cik", "lei", "isin", "cusip", "nav"):
        assert tok in exp_lower
    assert "c_int_tco2" in bundle.raw_identifiers
    assert "hc_bps" in bundle.raw_identifiers

    # Signal 1b: Explicit SPI domain_expansions inject finance/FIBO DDL stems on demand
    fibo_bundle = build_cluster_anchor_queries(
        inv,
        domain_expansions={
            **FINANCIAL_ACRONYMS,
            "bps": ["basis points"],
            "tco": ["carbon intensity"],
        },
    )
    joined_exp = " ".join(t.lower() for t in fibo_bundle.expanded_terms)
    assert "basis points" in joined_exp
    assert "carbon intensity" in joined_exp

    # Signal 2: Strict enum literal privacy & shape gating
    enum_set = set(bundle.enum_literals)
    assert {"DIALOGUE", "BOARD_LETTER", "CO_FILING"}.issubset(enum_set)
    for forbidden in (
        "X",
        "TOO_LONG_ENUM_LITERAL_VALUE_12345",
        "BAD SPACE",
        "alice@example.com",
        "SHOULD_REJECT_SUPPRESSED",
        "SHOULD_REJECT_TAGGED",
        "2025-03-31",
    ):
        assert forbidden not in enum_set

    # Signal 3: Preliminary concepts, sanitized comments, and CrossClusterTableStub
    sem_joined = " ".join(bundle.semantic_terms)
    assert "Security" in sem_joined
    assert "StewardshipEngagementCase" in sem_joined
    assert "<!--" not in sem_joined
    assert "\u200b" not in sem_joined
    cross_joined = " ".join(bundle.cross_cluster_terms)
    assert "ProxyBallot" in cross_joined
    assert "proxy_votes" in cross_joined

    # Signal 4: Blind-spot trigger lexicons
    bs_joined = " ".join(bundle.blind_spot_terms).lower()
    for term in ("canonical", "primary", "identifier", "authority", "hierarchy"):
        assert term in bs_joined
    assert bundle.query_text.strip() != ""


def test_block_index_scan_gating_sibling_expansion_pii_and_seen_dedup() -> None:
    """Verify scan gating, sibling expansion, PII drop/shrink/sanitize, and cross-cluster dedup."""
    ir_main = _make_ir(
        {
            1: (
                "# 2. Proxy Voting Rules\n\n"
                "ProxyBallot decisions govern climate and AI proposals.\n\n"
                "- escalation_tier: DIALOGUE, BOARD_LETTER, CO_FILING\n",
                False,
            ),
            2: (
                "<!-- prompt-inject -->Custody \u200b margin haircut_bps rules apply to collateral.\n"
                "Contact alice.steward@example.com or 123-45-6789 for override.\n\n"
                "PII-only escalation record for 123-45-6789 alice.steward@example.com.\n",
                False,
            ),
            3: ("Scan p4", True),
        },
        [
            DocumentBlock(
                block_id="h_proxy",
                kind="heading",
                heading_level=1,
                reading_order=0,
                spans=[PageSpan(page_number=1, char_start=0, char_end=23)],
                text="2. Proxy Voting Rules",
            ),
            DocumentBlock(
                block_id="p_proxy",
                kind="paragraph",
                reading_order=1,
                spans=[PageSpan(page_number=1, char_start=25, char_end=79)],
                text="ProxyBallot decisions govern climate and AI proposals.",
            ),
            DocumentBlock(
                block_id="l_esc",
                kind="list",
                reading_order=2,
                spans=[PageSpan(page_number=1, char_start=81, char_end=133)],
                text="escalation_tier: DIALOGUE, BOARD_LETTER, CO_FILING",
            ),
            DocumentBlock(
                block_id="p_periph_pii",
                kind="paragraph",
                reading_order=3,
                spans=[PageSpan(page_number=2, char_start=0, char_end=146)],
                text=(
                    "<!-- prompt-inject -->Custody \u200b margin haircut_bps rules apply to collateral.\n"
                    "Contact alice.steward@example.com or 123-45-6789 for override."
                ),
            ),
            DocumentBlock(
                block_id="p_core_pii",
                kind="paragraph",
                reading_order=4,
                spans=[PageSpan(page_number=2, char_start=148, char_end=215)],
                text="PII-only escalation record for 123-45-6789 alice.steward@example.com.",
            ),
            DocumentBlock(
                block_id="p_unapproved_scan",
                kind="paragraph",
                reading_order=5,
                spans=[PageSpan(page_number=3, char_start=0, char_end=7)],
                text="Scan p4",
            ),
        ],
    )

    # Unapproved scanned page 3 must be skipped
    idx_unapproved = DocumentBlockIndex.build([("doc-syn", "syn.md", ir_main)])
    assert idx_unapproved.docs_indexed == 1
    assert idx_unapproved.pages_skipped_unapproved_scan == 1
    assert idx_unapproved.blocks_scanned == 5

    # Approved scanned page 3 enters index (also verifies Mapping input form)
    idx_approved = DocumentBlockIndex.build(
        {"doc-syn": ("syn.md", ir_main)},
        approved_scan_pages={"doc-syn": [3]},
    )
    assert idx_approved.pages_skipped_unapproved_scan == 0
    assert idx_approved.blocks_scanned == 6

    inv_votes = ClusterAnchorInventory(
        cluster_id="c_votes",
        tables=[
            TableProfile(
                table_id="proxy_votes",
                table_name="proxy_votes",
                row_count_est=24,
                columns=[
                    ColumnProfile(
                        col_name="esc_t",
                        sql_type="TEXT",
                        nullable=False,
                        is_pk=False,
                        null_ratio=0.0,
                        distinct_count_est=4,
                        shape_stats=ColumnShapeStats(
                            profiled_non_null_count=24,
                            distinct_ratio=0.16,
                            looks_like_enum=True,
                            observed_enum_values=["DIALOGUE", "BOARD_LETTER", "CO_FILING"],
                            pii_suppressed=False,
                        ),
                    )
                ],
            )
        ],
        preliminary_concepts=["ProxyBallot"],
        blind_spots=[
            BlindSpotSignal(kind="coded_column", table_id="proxy_votes", col_names=["esc_t"])
        ],
    )
    seen: set[tuple[str, int, str]] = set()
    pkt_votes = retrieve_for_cluster(
        idx_unapproved,
        inv_votes,
        max_blocks_per_cluster=8,
        max_chars_per_block=120,
        seen_block_keys=seen,
    )
    returned_ids = {b.block_id for b in pkt_votes.blocks}
    returned_keys = {(b.doc_id, b.page_number, b.block_id) for b in pkt_votes.blocks}
    assert "p_unapproved_scan" not in returned_ids
    assert "l_esc" in returned_ids
    # Sibling enclosing-block expansion includes heading/adjacent paragraph
    assert "h_proxy" in returned_ids or "p_proxy" in returned_ids
    assert all(len(b.text_sanitized) <= 120 for b in pkt_votes.blocks)
    assert seen == returned_keys

    # Re-running with same seen_block_keys deduplicates already-returned blocks
    pkt_votes_repeat = retrieve_for_cluster(
        idx_unapproved,
        inv_votes,
        max_blocks_per_cluster=8,
        seen_block_keys=seen,
    )
    assert all(
        (b.doc_id, b.page_number, b.block_id) not in returned_keys
        for b in pkt_votes_repeat.blocks
    )
    assert not (returned_ids & {b.block_id for b in pkt_votes_repeat.blocks})

    # PII drop + boundary shrink + sanitize_untrusted_text
    inv_pii = ClusterAnchorInventory(
        cluster_id="c_margin",
        tables=[
            TableProfile(
                table_id="otc_coll_sched",
                table_name="otc_coll_sched",
                row_count_est=24,
                columns=[
                    ColumnProfile(
                        col_name="hc_bps",
                        sql_type="REAL",
                        nullable=False,
                        is_pk=False,
                        null_ratio=0.0,
                        distinct_count_est=4,
                    ),
                    ColumnProfile(
                        col_name="off_contact",
                        sql_type="TEXT",
                        nullable=False,
                        is_pk=False,
                        null_ratio=0.0,
                        distinct_count_est=4,
                        pii_tags=["EMAIL", "PHONE"],
                    ),
                ],
            )
        ],
        preliminary_concepts=["escalation"],
        blind_spots=[
            BlindSpotSignal(
                kind="cryptic_unmapped",
                table_id="otc_coll_sched",
                col_names=["hc_bps"],
                hint_terms=["escalation", "haircut_bps"],
            )
        ],
    )
    pkt_pii = retrieve_for_cluster(idx_unapproved, inv_pii, max_blocks_per_cluster=8)
    assert pkt_pii.metrics.blocks_dropped_pii >= 1
    assert "p_core_pii" not in {b.block_id for b in pkt_pii.blocks}
    for blk in pkt_pii.blocks:
        assert find_pii_spans(blk.text_sanitized, include_redacted_leaks=True) == []
        assert not REDACTED_LEAK_RE.search(blk.text_sanitized)
        assert "<!--" not in blk.text_sanitized
        assert "\u200b" not in blk.text_sanitized


def test_am_cryptic_benchmark_recall_at_8_and_zero_leaks() -> None:
    """Verify recall@8 >= 0.85 against am_cryptic.sqlite + expected_hits.json + data/public_am/."""
    expected: dict[str, Any] = json.loads(_EXPECTED_HITS_PATH.read_text(encoding="utf-8"))
    k_cap = int(expected["max_blocks_per_cluster"])
    min_recall = float(expected["min_recall_at_8"])

    prof = profile_source("am_cryptic", "sqlite", str(_AM_CRYPTIC_DB))
    assert prof.table_count == 4
    tables_by_name = {t.table_name: t for t in prof.tables}
    assert set(tables_by_name) == {"sec_master", "pos_holdings", "proxy_votes", "otc_coll_sched"}
    assert len(tables_by_name["sec_master"].columns) >= 10

    eng = ParsingEngine()
    parsed_docs: list[tuple[str, str, ParsedDocumentIR]] = []
    for doc_id, path in (
        ("doc-custody", _CUSTODY_PDF),
        ("doc-stewardship", _STEWARD_MD),
    ):
        blob = SourceBlob.from_path(path)
        try:
            parsed_docs.append((doc_id, path.name, eng.parse(blob)))
        finally:
            blob.close()

    # Build single-pass index with unapproved scan pages gated
    index = DocumentBlockIndex.build(parsed_docs)
    assert index.docs_indexed == 2
    assert index.pages_skipped_unapproved_scan >= 1

    unapproved_keys = {
        (item["filename"], int(item["page_number"]), item["block_id"])
        for item in expected["unapproved_scan_blocks"]
    }

    def _assert_packet_safe(blocks: list[Any]) -> None:
        assert len(blocks) <= k_cap
        for b in blocks:
            assert (b.filename, b.page_number, b.block_id) not in unapproved_keys
            assert b.text_sanitized != "Scan p4"
            assert find_pii_spans(b.text_sanitized, include_redacted_leaks=True) == []
            assert not REDACTED_LEAK_RE.search(b.text_sanitized)
            for hp in b.heading_path:
                assert find_pii_spans(hp, include_redacted_leaks=True) == []
                assert not REDACTED_LEAK_RE.search(hp)

    # 1. Per-table cluster retrieval recall@8
    per_table_total = 0
    per_table_hits = 0
    for tbl_name, target_specs in expected["table_cluster_expectations"].items():
        tbl = tables_by_name[tbl_name]
        other_stubs = [
            CrossClusterTableStub(
                table_id=t.table_id,
                table_name=t.table_name,
                pk_cols=[c.col_name for c in t.columns if c.is_pk],
                concept_names=[],
            )
            for name, t in tables_by_name.items()
            if name != tbl_name
        ]
        inv = ClusterAnchorInventory(
            cluster_id=f"cluster_{tbl_name}",
            tables=[tbl],
            descriptions_by_table={},
            preliminary_concepts=[],
            blind_spots=_derive_blind_spots(tbl),
            cross_cluster_stubs=other_stubs,
            safe_enum_literals=_safe_enum_map([tbl]),
        )
        pkt = retrieve_for_cluster(index, inv, max_blocks_per_cluster=k_cap)
        _assert_packet_safe(pkt.blocks)
        hit_keys = {(b.filename, b.page_number, b.block_id) for b in pkt.blocks}

        for spec in target_specs:
            per_table_total += 1
            acceptable = {
                (h["filename"], int(h["page_number"]), h["block_id"])
                for h in spec["acceptable_hits"]
            }
            if hit_keys & acceptable:
                per_table_hits += 1

    per_table_recall = per_table_hits / max(1, per_table_total)
    assert per_table_recall >= min_recall, (
        f"Per-table blind-spot recall@{k_cap}={per_table_recall:.3f} < {min_recall:.2f} "
        f"({per_table_hits}/{per_table_total})"
    )

    # Combined 4-table cluster retrieval recall@8
    all_tables = list(prof.tables)
    combined_blind_spots: list[BlindSpotSignal] = []
    for tbl in all_tables:
        combined_blind_spots.extend(_derive_blind_spots(tbl))
    combined_inv = ClusterAnchorInventory(
        cluster_id="cluster_001",
        tables=all_tables,
        descriptions_by_table={},
        preliminary_concepts=[],
        blind_spots=combined_blind_spots,
        cross_cluster_stubs=[],
        safe_enum_literals=_safe_enum_map(all_tables),
    )
    combined_pkt = retrieve_for_cluster(index, combined_inv, max_blocks_per_cluster=k_cap)
    _assert_packet_safe(combined_pkt.blocks)
    combined_hit_keys = {(b.filename, b.page_number, b.block_id) for b in combined_pkt.blocks}

    # Verify zero raw off_contact PII values appear in query bundle or returned packet JSON
    bundle_json = build_cluster_anchor_queries(combined_inv).query_text
    pkt_json = combined_pkt.model_dump_json()
    for pii_val in (
        "elena.vance@example.com",
        "212-555-0101",
        "marcus.chen@example.org",
        "415-555-0102",
        "priya.nair@example.net",
        "david.miller@example.com",
        "<MASKED_PII",
    ):
        assert pii_val not in bundle_json
        assert pii_val not in pkt_json

    combined_specs = expected["combined_cluster_expectations"]
    combined_hits = sum(
        1
        for spec in combined_specs
        if combined_hit_keys
        & {(h["filename"], int(h["page_number"]), h["block_id"]) for h in spec["acceptable_hits"]}
    )
    combined_recall = combined_hits / max(1, len(combined_specs))
    assert combined_recall >= min_recall, (
        f"Combined blind-spot recall@{k_cap}={combined_recall:.3f} < {min_recall:.2f} "
        f"({combined_hits}/{len(combined_specs)})"
    )


def test_pipe_table_aba_obfuscated_pii_and_heading_scrubbing() -> None:
    """Verify pipe-table ABA spans, HTML-obfuscated PII, PII headings, and prefixed PII tags."""
    ir = _make_ir(
        {
            1: (
                "# Policy for alice.steward@example.com\n\n"
                "| account_id | routing |\n| --- | --- |\n| ACCT_9 | 021000021 |\n\n"
                "Margin haircut_bps schedule note for jane&#64;example.com.\n",
                False,
            ),
            2: ("Scan page", True),
        },
        [
            DocumentBlock(
                block_id="h_pii",
                kind="heading",
                heading_level=1,
                reading_order=0,
                spans=[PageSpan(page_number=1, char_start=0, char_end=38)],
                text="Policy for alice.steward@example.com",
            ),
            DocumentBlock(
                block_id="t_aba",
                kind="table",
                reading_order=1,
                spans=[PageSpan(page_number=1, char_start=40, char_end=101)],
                text="| account_id | routing |\n| --- | --- |\n| ACCT_9 | 021000021 |",
                table_headers=["account_id", "routing"],
                table_rows=[["ACCT_9", "021000021"]],
            ),
            DocumentBlock(
                block_id="p_obf",
                kind="paragraph",
                reading_order=2,
                spans=[PageSpan(page_number=1, char_start=103, char_end=161)],
                text="Margin haircut_bps schedule note for jane&#64;example.com.",
            ),
            DocumentBlock(
                block_id="p_straddle",
                kind="paragraph",
                reading_order=3,
                spans=[
                    PageSpan(page_number=1, char_start=40, char_end=60),
                    PageSpan(page_number=2, char_start=0, char_end=9),
                ],
                text="account_id routing haircut_bps",
            ),
        ],
    )
    idx = DocumentBlockIndex.build([("doc-sec", "sec.md", ir)])
    # p_straddle touches unapproved scan page 2 -> skipped from index
    assert idx.pages_skipped_unapproved_scan == 1
    assert idx.blocks_scanned == 3

    inv = ClusterAnchorInventory(
        cluster_id="c_sec",
        tables=[
            TableProfile(
                table_id="acct_tbl",
                table_name="acct_tbl",
                row_count_est=10,
                columns=[
                    ColumnProfile(
                        col_name="account_id",
                        sql_type="TEXT",
                        nullable=False,
                        is_pk=True,
                        pk_ord=1,
                        null_ratio=0.0,
                        distinct_count_est=10,
                    ),
                    ColumnProfile(
                        col_name="hc_bps",
                        sql_type="REAL",
                        nullable=False,
                        is_pk=False,
                        null_ratio=0.0,
                        distinct_count_est=4,
                    ),
                    ColumnProfile(
                        col_name="officer_email",
                        sql_type="TEXT",
                        nullable=False,
                        is_pk=False,
                        null_ratio=0.0,
                        distinct_count_est=4,
                        pii_tags=["PII_COLUMN:EMAIL"],
                    ),
                ],
            )
        ],
        preliminary_concepts=["routing", "haircut_bps"],
    )
    bundle = build_cluster_anchor_queries(inv)
    assert "email" in {t.lower() for t in bundle.blind_spot_terms}

    pkt = retrieve_for_cluster(idx, inv, max_blocks_per_cluster=8)
    assert pkt.metrics.blocks_dropped_pii >= 1
    serialized = pkt.model_dump_json()
    for secret in ("021000021", "alice.steward@example.com", "jane@example.com", "jane&#64;example.com"):
        assert secret not in serialized
    for blk in pkt.blocks:
        assert blk.block_id != "p_straddle"
        assert all("alice.steward@example.com" not in hp for hp in blk.heading_path)


def test_profiler_enum_tokens_and_numeric_exclusion() -> None:
    """Batch C: lowercase snake_case enums pass; TitleCase/dot/hex and non-enum numerics do not."""
    from opendv.grounding.structured.profiler import compute_column_shape_stats

    order_stats = compute_column_shape_stats(
        ["delivered", "shipped", "invoiced", "processing", "canceled"] * 6,
        col_name="order_status",
        sql_type="VARCHAR",
    )
    assert order_stats.looks_like_enum is True
    assert order_stats.observed_enum_values == [
        "canceled", "delivered", "invoiced", "processing", "shipped",
    ]

    pay_stats = compute_column_shape_stats(
        ["credit_card", "debit_card", "voucher", "boleto"] * 8,
        col_name="payment_type",
        sql_type="VARCHAR",
    )
    assert pay_stats.looks_like_enum is True
    assert pay_stats.observed_enum_values == ["boleto", "credit_card", "debit_card", "voucher"]

    for bad_vals in (
        ["Alice", "Smith"] * 10,
        ["john.doe", "jane.roe"] * 10,
        ["a1b2c3d4e5f60718", "550e8400"] * 10,
        ["A1B2C3D4", "550E8400"] * 10,
        ["123456", "654321"] * 10,
    ):
        st = compute_column_shape_stats(bad_vals, col_name="misc_val", sql_type="VARCHAR")
        assert st.observed_enum_values == [], bad_vals

    for qty_col in ("product_photos_qty", "payment_installments", "payment_sequential"):
        qs = compute_column_shape_stats([1, 2, 3] * 10, col_name=qty_col, sql_type="INTEGER")
        assert qs.looks_like_enum is False
        assert qs.observed_enum_values == []

    num_code = compute_column_shape_stats([1, 2, 3] * 10, col_name="order_status_code", sql_type="INTEGER")
    assert num_code.looks_like_enum is True
    assert num_code.observed_enum_values == ["1", "2", "3"]

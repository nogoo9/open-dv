"""Layer-2a 4-signal structured anchor query synthesis for document block retrieval.

Imports ONLY stdlib, ``opendv.models.*``, and ``opendv.grounding.{spi, kernel}``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final

from opendv.grounding.kernel.pii_core import (
    REDACTED_LEAK_RE,
    find_pii_spans,
    sanitize_untrusted_text,
)
from opendv.models.enrichment import BlindSpotKind, ClusterAnchorInventory
from opendv.models.sources import ColumnProfile

DDL_STOPWORDS: Final[frozenset[str]] = frozenset({"id", "cd", "dt", "flg", "num", "ts"})

_ENUM_LITERAL_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9_\-./]+$")
_CAMEL_1_RE: Final[re.Pattern[str]] = re.compile(r"([a-z0-9])([A-Z])")
_CAMEL_2_RE: Final[re.Pattern[str]] = re.compile(r"([A-Z]+)([A-Z][a-z])")
_IDENT_SPLIT_RE: Final[re.Pattern[str]] = re.compile(r"[_\-./\s]+")

_DDL_STEM_EXPANSIONS: Final[dict[str, tuple[str, ...]]] = {
    "bps": ("basis points", "haircut"),
    "tco2": ("carbon intensity", "tco2e"),
    "cik": ("CIK", "filer"),
    "lei": ("LEI", "ISO 17442", "lei_code"),
    "isin": ("ISIN", "ISO 6166"),
    "cusip": ("CUSIP",),
    "nav": ("NAV", "net asset value"),
    "tkr": ("ticker",),
    "hc": ("haircut",),
    "coll": ("collateral",),
    "sched": ("schedule",),
    "iss": ("issuer",),
    "sec": ("security",),
    "pos": ("position",),
    "bch": ("breach",),
    "sev": ("severity",),
    "esc": ("escalation",),
    "prop": ("proposal",),
    "cat": ("category",),
    "cast": ("vote",),
    "ccy": ("currency",),
    "exch": ("exchange",),
    "ctry": ("country",),
    "cp": ("counterparty",),
    "off": ("officer",),
    "pb": ("prime broker",),
}

_BLIND_SPOT_LEXICONS: Final[dict[BlindSpotKind, tuple[str, ...]]] = {
    "wide_table": ("entity", "definition", "split", "issuer", "security", "canonical"),
    "competing_bks": (
        "canonical",
        "primary",
        "identifier",
        "authority",
        "hierarchy",
        "prioritizes",
    ),
    "fk_less_table": ("relationship", "links", "collateral", "issuer", "filer", "custody"),
    "coded_column": ("enumeration", "code", "tier", "category", "severity", "schedule"),
    "cryptic_unmapped": (),
}

_SAFE_PII_TAG_HINTS: Final[dict[str, tuple[str, ...]]] = {
    "EMAIL": ("email", "confidential", "PII", "satellite"),
    "PHONE": ("phone", "confidential", "PII", "satellite"),
    "SSN": ("ssn", "confidential", "PII", "satellite"),
    "TIN": ("tax", "confidential", "PII", "satellite"),
    "EIN": ("ein", "confidential", "PII", "satellite"),
    "IBAN": ("iban", "confidential", "PII", "satellite"),
    "ABA": ("routing", "confidential", "PII", "satellite"),
}


@dataclass(frozen=True, slots=True)
class AnchorQueryBundle:
    """Typed multi-signal query bundle synthesized from a ClusterAnchorInventory.

    Synthesizes four structured signals:
    1. ``raw_identifiers`` & ``expanded_terms``: table/column identifiers minus DDL
       stopwords (``id``, ``cd``, ``dt``, ``flg``, ``num``, ``ts``) plus compact DDL
       expansions (``_bps`` -> ``basis points``, ``_tco2`` -> ``carbon intensity``,
       ``_cik`` -> ``CIK``, ``_lei`` -> ``LEI``, ``_isin`` -> ``ISIN``,
       ``_cusip`` -> ``CUSIP``, ``_nav`` -> ``NAV``, etc.).
    2. ``enum_literals``: strictly gated non-PII low-cardinality literals where
       ``shape_stats.looks_like_enum is True``, ``shape_stats.pii_suppressed is False``,
       ``not col.pii_tags``, length ``2..24``, regex ``^[A-Za-z0-9_\\-./]+$``, and
       ``find_pii_spans(val, include_redacted_leaks=True) == []``.
    3. ``semantic_terms`` & ``cross_cluster_terms``: preliminary concept labels,
       FIBO/glossary hints, sanitized catalog/sidecar comments, and
       ``CrossClusterTableStub`` table/PK/concept names.
    4. ``blind_spot_terms``: trigger lexicons synthesized for ``wide_table``,
       ``competing_bks``, ``fk_less_table``, ``coded_column``, and ``cryptic_unmapped``
       blind spots.
    """

    cluster_id: str
    raw_identifiers: tuple[str, ...]
    expanded_terms: tuple[str, ...]
    enum_literals: tuple[str, ...]
    semantic_terms: tuple[str, ...]
    cross_cluster_terms: tuple[str, ...]
    blind_spot_terms: tuple[str, ...]
    query_text: str


def _dedup_add(bucket: dict[str, None], values: Iterable[str]) -> None:
    for val in values:
        clean = val.strip()
        if clean:
            bucket.setdefault(clean, None)


def split_identifier_tokens(identifier: str) -> list[str]:
    """Split snake_case / camelCase identifier into lowercased non-stopword tokens."""
    camel = _CAMEL_1_RE.sub(r"\1 \2", identifier)
    camel = _CAMEL_2_RE.sub(r"\1 \2", camel)
    parts = [p.strip().lower() for p in _IDENT_SPLIT_RE.split(camel) if p.strip()]
    return [p for p in parts if p not in DDL_STOPWORDS]


def _expand_identifier(identifier: str) -> list[str]:
    """Return filtered tokens and deterministic DDL stem/suffix expansions."""
    out: list[str] = []
    for tok in split_identifier_tokens(identifier):
        if len(tok) >= 2:
            out.append(tok)
        if expansions := _DDL_STEM_EXPANSIONS.get(tok):
            for exp in expansions:
                if exp.lower() not in DDL_STOPWORDS:
                    out.append(exp)
    return out


def _is_safe_enum_col(col: ColumnProfile) -> bool:
    ss = col.shape_stats
    return bool(
        ss is not None and ss.looks_like_enum and not ss.pii_suppressed and not col.pii_tags
    )


def _is_safe_enum_value(val: str) -> bool:
    return (
        2 <= len(val) <= 24
        and bool(_ENUM_LITERAL_RE.fullmatch(val))
        and not find_pii_spans(val, include_redacted_leaks=True)
        and not REDACTED_LEAK_RE.search(val)
    )


def _safe_clean_text(text: str, *, max_len: int = 240) -> str:
    cleaned = sanitize_untrusted_text(text, max_len=max_len)
    if not cleaned or find_pii_spans(cleaned, include_redacted_leaks=True):
        return ""
    return cleaned


def _collect_blind_spot_kinds(inventory: ClusterAnchorInventory) -> set[BlindSpotKind]:
    kinds: set[BlindSpotKind] = {bs.kind for bs in inventory.blind_spots}
    for tbl in inventory.tables:
        if len(tbl.columns) >= 10:
            kinds.add("wide_table")
        if not any(c.fk_ref for c in tbl.columns):
            kinds.add("fk_less_table")
        unique_bks = [
            c
            for c in tbl.columns
            if tbl.row_count_est > 0
            and c.distinct_count_est >= tbl.row_count_est
            and not c.is_pk
            and not c.pii_tags
        ]
        if len(unique_bks) >= 2:
            kinds.add("competing_bks")
        if any(_is_safe_enum_col(c) for c in tbl.columns):
            kinds.add("coded_column")
    return kinds


def build_cluster_anchor_queries(inventory: ClusterAnchorInventory) -> AnchorQueryBundle:
    """Synthesize a 4-signal AnchorQueryBundle from a cluster's structured inventory."""
    raw_ids: dict[str, None] = {}
    expanded: dict[str, None] = {}
    enum_lits: dict[str, None] = {}
    semantic: dict[str, None] = {}
    cross_cluster: dict[str, None] = {}
    blind_spots: dict[str, None] = {}

    col_by_key: dict[str, ColumnProfile] = {}

    # Signal 1: Physical identifiers + compact DDL expansion
    for tbl in inventory.tables:
        if safe_tbl := _safe_clean_text(tbl.table_name, max_len=120):
            _dedup_add(raw_ids, (safe_tbl,))
            _dedup_add(expanded, _expand_identifier(safe_tbl))
        for col in tbl.columns:
            col_by_key[f"{tbl.table_id}.{col.col_name}"] = col
            col_by_key.setdefault(f"{tbl.table_name}.{col.col_name}", col)
            if safe_col := _safe_clean_text(col.col_name, max_len=120):
                _dedup_add(raw_ids, (safe_col,))
                _dedup_add(expanded, _expand_identifier(safe_col))

            # Signal 2 (from TableProfile columns)
            if _is_safe_enum_col(col) and col.shape_stats is not None:
                candidates = [
                    *col.shape_stats.observed_enum_values,
                    *(vf.value for vf in col.top_value_frequencies),
                ]
                _dedup_add(enum_lits, (v for v in candidates if _is_safe_enum_value(v)))

            # Schema-level privacy hints for PII-tagged columns (zero raw values read)
            if col.pii_tags:
                _dedup_add(blind_spots, ("PII", "confidential", "satellite"))
                for tag in col.pii_tags:
                    tag_key = tag.split(":", 1)[-1].strip().upper()
                    if not tag_key or find_pii_spans(tag_key, include_redacted_leaks=True):
                        continue
                    hints = _SAFE_PII_TAG_HINTS.get(tag_key, (tag_key.lower(), "PII"))
                    _dedup_add(blind_spots, hints)
                if safe_col := _safe_clean_text(col.col_name, max_len=120):
                    _dedup_add(blind_spots, _expand_identifier(safe_col))

    # Signal 2 (from ClusterAnchorInventory.safe_enum_literals, strictly gated)
    for key, vals in inventory.safe_enum_literals.items():
        mapped_col = col_by_key.get(key)
        if mapped_col is None or not _is_safe_enum_col(mapped_col):
            continue
        _dedup_add(enum_lits, (v for v in vals if _is_safe_enum_value(v)))

    # Signal 3: Preliminary concepts, sanitized catalog comments, CrossClusterTableStubs
    for concept in inventory.preliminary_concepts:
        if clean := _safe_clean_text(concept, max_len=200):
            _dedup_add(semantic, (clean,))

    for _, col_map in sorted(inventory.descriptions_by_table.items()):
        for _, desc in sorted(col_map.items()):
            if clean := _safe_clean_text(desc, max_len=300):
                _dedup_add(semantic, (clean,))

    for stub in inventory.cross_cluster_stubs:
        for term in (stub.table_name, *stub.pk_cols, *stub.concept_names):
            if clean := _safe_clean_text(term, max_len=160):
                _dedup_add(cross_cluster, (clean,))
        _dedup_add(cross_cluster, _expand_identifier(stub.table_name))
        for pk_col in stub.pk_cols:
            _dedup_add(cross_cluster, _expand_identifier(pk_col))

    # Signal 4: Blind-spot trigger lexicons
    for kind in sorted(_collect_blind_spot_kinds(inventory)):
        _dedup_add(blind_spots, _BLIND_SPOT_LEXICONS.get(kind, ()))

    for bs in inventory.blind_spots:
        for col_name in bs.col_names:
            if safe_col := _safe_clean_text(col_name, max_len=120):
                _dedup_add(blind_spots, _expand_identifier(safe_col))
        for hint in bs.hint_terms:
            if clean := _safe_clean_text(hint, max_len=120):
                _dedup_add(blind_spots, (clean,))

    query_parts: dict[str, None] = {}
    for group in (raw_ids, expanded, enum_lits, semantic, blind_spots, cross_cluster):
        _dedup_add(query_parts, group)

    return AnchorQueryBundle(
        cluster_id=inventory.cluster_id,
        raw_identifiers=tuple(raw_ids),
        expanded_terms=tuple(expanded),
        enum_literals=tuple(enum_lits),
        semantic_terms=tuple(semantic),
        cross_cluster_terms=tuple(cross_cluster),
        blind_spot_terms=tuple(blind_spots),
        query_text=" ".join(query_parts),
    )


__all__ = [
    "DDL_STOPWORDS",
    "AnchorQueryBundle",
    "build_cluster_anchor_queries",
    "split_identifier_tokens",
]

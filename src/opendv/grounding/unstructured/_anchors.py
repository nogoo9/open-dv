"""Layer-2a 4-signal structured anchor query synthesis for document block retrieval.

Imports ONLY stdlib, ``opendv.models.*``, and ``opendv.grounding.{spi, kernel}``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Final, Protocol

from opendv.grounding.kernel.pii_core import (
    REDACTED_LEAK_RE,
    find_pii_spans,
    sanitize_untrusted_text,
)
from opendv.models.enrichment import BlindSpotKind, BlindSpotSignal, ClusterAnchorInventory
from opendv.models.pii_tokenizer import DDL_STOPWORDS, split_identifier_tokens
from opendv.models.sources import ColumnProfile, TableProfile

_ENUM_LITERAL_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9_\-./]+$")
_GENERIC_DDL_STEMS: Final[dict[str, tuple[str, ...]]] = {
    "acct": ("account",),
    "addr": ("address",),
    "amt": ("amount",),
    "cat": ("category",),
    "cust": ("customer",),
    "dept": ("department",),
    "desc": ("description",),
    "emp": ("employee",),
    "enc": ("encounter",),
    "flg": ("flag",),
    "inv": ("invoice",),
    "loc": ("location",),
    "lvl": ("level",),
    "nbr": ("number",),
    "nm": ("name",),
    "ord": ("order",),
    "pat": ("patient",),
    "prod": ("product",),
    "qty": ("quantity",),
    "rx": ("prescription",),
    "stat": ("status",),
    "sts": ("status",),
    "svc": ("service",),
    "txn": ("transaction",),
    "wh": ("warehouse",),
}
_GENERIC_BLIND_SPOTS: Final[dict[BlindSpotKind, tuple[str, ...]]] = {
    "wide_table": ("entity", "definition", "split", "canonical", "attribute", "grain"),
    "competing_bks": (
        "canonical",
        "primary",
        "identifier",
        "authority",
        "hierarchy",
        "prioritizes",
    ),
    "fk_less_table": ("relationship", "links", "reference", "association", "foreign", "parent"),
    "coded_column": ("enumeration", "code", "tier", "category", "status", "type"),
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
    """Typed multi-signal query bundle synthesized from a ClusterAnchorInventory."""

    cluster_id: str
    raw_identifiers: tuple[str, ...]
    expanded_terms: tuple[str, ...]
    enum_literals: tuple[str, ...]
    semantic_terms: tuple[str, ...]
    cross_cluster_terms: tuple[str, ...]
    blind_spot_terms: tuple[str, ...]
    query_text: str
    one_char_enum_literals: tuple[str, ...] = ()
    extra_query_terms: tuple[str, ...] = ()


def _dedup_add(bucket: dict[str, None], values: Iterable[str]) -> None:
    for val in values:
        clean = val.strip()
        if clean:
            bucket.setdefault(clean, None)


def _extract_subtokens(text: str) -> list[str]:
    """Return length >= 2 subtokens (with DDL stopwords dropped) for anchor matching."""
    return [tok for tok in split_identifier_tokens(text, drop_stopwords=True) if len(tok) >= 2]


class ExpandQueryFn(Protocol):
    """Protocol matching KnowledgeSource.expand_query_terms keyword-only context signature."""

    def __call__(
        self, tokens: Sequence[str], *, context_text: str | None = None
    ) -> Sequence[str]: ...


def _expand_identifier(
    identifier: str,
    *,
    domain_expansions: Mapping[str, Sequence[str]] | None = None,
    extra_expand_fn: ExpandQueryFn | None = None,
) -> list[str]:
    """Return stopword-filtered tokens plus generic/SPI stem expansions."""
    toks = split_identifier_tokens(identifier, drop_stopwords=True)
    out: list[str] = []
    for tok in toks:
        if len(tok) >= 2:
            out.append(tok)
        for source_map in (_GENERIC_DDL_STEMS, domain_expansions or {}):
            if expansions := source_map.get(tok):
                for exp in expansions:
                    if exp.lower() not in DDL_STOPWORDS:
                        out.append(exp)
    if extra_expand_fn is not None and toks:
        for exp in extra_expand_fn(toks, context_text=identifier):
            if exp.lower() not in DDL_STOPWORDS:
                out.append(exp)
    return out


def is_safe_enum_col(col: ColumnProfile) -> bool:
    """Return True if column is a non-PII low-cardinality enum column."""
    ss = col.shape_stats
    return bool(
        ss is not None and ss.looks_like_enum and not ss.pii_suppressed and not col.pii_tags
    )


def is_safe_enum_value(val: str) -> bool:
    """Return True for safe 2..24-char alphanumeric/code enum literals (fed to BM25)."""
    return (
        2 <= len(val) <= 24
        and bool(_ENUM_LITERAL_RE.fullmatch(val))
        and not find_pii_spans(val, include_redacted_leaks=True)
        and not REDACTED_LEAK_RE.search(val)
    )


def is_safe_one_char_enum_value(val: str) -> bool:
    """Return True for 1-char alphanumeric enum literals matched contextually outside BM25."""
    clean = val.strip()
    return len(clean) == 1 and clean.isalnum()


def collect_safe_enum_literals(
    tables: Sequence[TableProfile],
    *,
    include_one_char: bool = False,
) -> dict[str, list[str]]:
    """Collect safe non-PII enum literals keyed by 'table_id.col_name'."""
    out: dict[str, list[str]] = {}
    for tbl in tables:
        for col in tbl.columns:
            if not is_safe_enum_col(col) or col.shape_stats is None:
                continue
            vals = list(
                dict.fromkeys(
                    [
                        *col.shape_stats.observed_enum_values,
                        *(vf.value for vf in col.top_value_frequencies),
                    ]
                )
            )
            safe = [
                v
                for v in vals
                if is_safe_enum_value(v) or (include_one_char and is_safe_one_char_enum_value(v))
            ]
            if safe:
                out[f"{tbl.table_id}.{col.col_name}"] = safe
    return out


def _safe_clean_text(text: str, *, max_len: int = 240) -> str:
    cleaned = sanitize_untrusted_text(text, max_len=max_len)
    if not cleaned or find_pii_spans(cleaned, include_redacted_leaks=True):
        return ""
    return cleaned


def derive_table_blind_spots(
    tbl: TableProfile,
    *,
    overlap_tids: AbstractSet[str] = frozenset(),
    kept_cols: Sequence[ColumnProfile] | None = None,
    domain_id_stems: AbstractSet[str] = frozenset(),
) -> list[BlindSpotSignal]:
    """Derive structural blind spots for a TableProfile using domain-neutral shape/key signals."""
    cols = list(kept_cols) if kept_cols is not None else list(tbl.columns)
    signals: list[BlindSpotSignal] = []
    if len(tbl.columns) >= 10 or len(tbl.approx_fd_clusters) >= 2:
        wide_hints = ["entity definition", "split", "canonical", "attribute"]
        if tbl.approx_fd_clusters:
            det_terms = list(
                dict.fromkeys(d for fd in tbl.approx_fd_clusters for d in fd.determinant_cols)
            )
            wide_hints.extend([*det_terms, "sub-entity", "functional dependency"])
        signals.append(
            BlindSpotSignal(
                kind="wide_table",
                table_id=tbl.table_id,
                col_names=[c.col_name for c in cols],
                hint_terms=wide_hints,
            )
        )
    if not any(c.fk_ref for c in tbl.columns) and tbl.table_id not in overlap_tids:
        signals.append(
            BlindSpotSignal(
                kind="fk_less_table",
                table_id=tbl.table_id,
                col_names=[c.col_name for c in cols if not c.is_pk][:6],
                hint_terms=["relationship", "links", "reference", "association"],
            )
        )
    unique_non_surrogate = [
        c.col_name
        for c in cols
        if tbl.row_count_est > 0
        and c.distinct_count_est >= tbl.row_count_est
        and not c.is_pk
        and not c.pii_tags
    ]
    unary_fd_dets = {
        fd.determinant_cols[0]
        for fd in tbl.approx_fd_clusters
        if len(fd.determinant_cols) == 1
    }
    bk_id_cols = [
        c.col_name
        for c in cols
        if not c.pii_tags
        and (
            c.is_pk
            or c.col_name == tbl.best_non_surrogate_bk_candidate_col
            or c.col_name in unary_fd_dets
            or (
                (c.shape_stats is None or not c.shape_stats.looks_like_enum)
                and c.col_name.lower().endswith(
                    ("_id", "_uid", "_key", "_cd", "_code", "_no", "_nbr", "_num")
                )
            )
            or (
                domain_id_stems
                and any(
                    tok in domain_id_stems
                    for tok in split_identifier_tokens(c.col_name, drop_stopwords=True)
                )
            )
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
    coded_cols = [c.col_name for c in cols if is_safe_enum_col(c)]
    if coded_cols:
        signals.append(
            BlindSpotSignal(
                kind="coded_column",
                table_id=tbl.table_id,
                col_names=coded_cols,
                hint_terms=["enumeration", "code", "tier", "category", "status"],
            )
        )
    cryptic_cols = [c.col_name for c in cols if "_" in c.col_name or len(c.col_name) <= 5]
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


def _collect_blind_spot_kinds(inventory: ClusterAnchorInventory) -> set[BlindSpotKind]:
    kinds: set[BlindSpotKind] = {bs.kind for bs in inventory.blind_spots}
    for tbl in inventory.tables:
        if len(tbl.columns) >= 10 or len(tbl.approx_fd_clusters) >= 2:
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
        if any(is_safe_enum_col(c) for c in tbl.columns):
            kinds.add("coded_column")
    return kinds


def build_cluster_anchor_queries(
    inventory: ClusterAnchorInventory,
    *,
    domain_expansions: Mapping[str, Sequence[str]] | None = None,
    extra_query_terms: Sequence[str] = (),
    extra_expand_fn: ExpandQueryFn | None = None,
) -> AnchorQueryBundle:
    """Synthesize a multi-signal AnchorQueryBundle from a cluster's structured inventory."""
    raw_ids: dict[str, None] = {}
    expanded: dict[str, None] = {}
    enum_lits: dict[str, None] = {}
    one_char_lits: dict[str, None] = {}
    semantic: dict[str, None] = {}
    cross_cluster: dict[str, None] = {}
    blind_spots: dict[str, None] = {}
    extra_clean: dict[str, None] = {}

    col_by_key: dict[str, ColumnProfile] = {}

    for tbl in inventory.tables:
        if safe_tbl := _safe_clean_text(tbl.table_name, max_len=120):
            _dedup_add(raw_ids, (safe_tbl,))
            _dedup_add(
                expanded,
                _expand_identifier(
                    safe_tbl,
                    domain_expansions=domain_expansions,
                    extra_expand_fn=extra_expand_fn,
                ),
            )
        for col in tbl.columns:
            col_by_key[f"{tbl.table_id}.{col.col_name}"] = col
            col_by_key.setdefault(f"{tbl.table_name}.{col.col_name}", col)
            if safe_col := _safe_clean_text(col.col_name, max_len=120):
                _dedup_add(raw_ids, (safe_col,))
                _dedup_add(
                    expanded,
                    _expand_identifier(
                        safe_col,
                        domain_expansions=domain_expansions,
                        extra_expand_fn=extra_expand_fn,
                    ),
                )

            if is_safe_enum_col(col) and col.shape_stats is not None:
                candidates = [
                    *col.shape_stats.observed_enum_values,
                    *(vf.value for vf in col.top_value_frequencies),
                ]
                _dedup_add(enum_lits, (v for v in candidates if is_safe_enum_value(v)))
                _dedup_add(
                    one_char_lits,
                    (v.strip().upper() for v in candidates if is_safe_one_char_enum_value(v)),
                )

            if col.pii_tags:
                _dedup_add(blind_spots, ("PII", "confidential", "satellite"))
                for tag in col.pii_tags:
                    tag_key = tag.split(":", 1)[-1].strip().upper()
                    if not tag_key or find_pii_spans(tag_key, include_redacted_leaks=True):
                        continue
                    _dedup_add(
                        blind_spots, _SAFE_PII_TAG_HINTS.get(tag_key, (tag_key.lower(), "PII"))
                    )
                if safe_col := _safe_clean_text(col.col_name, max_len=120):
                    _dedup_add(
                        blind_spots,
                        _expand_identifier(safe_col, domain_expansions=domain_expansions),
                    )

    for key, vals in inventory.safe_enum_literals.items():
        mapped_col = col_by_key.get(key)
        if mapped_col is None or not is_safe_enum_col(mapped_col):
            continue
        _dedup_add(enum_lits, (v for v in vals if is_safe_enum_value(v)))
        _dedup_add(
            one_char_lits,
            (v.strip().upper() for v in vals if is_safe_one_char_enum_value(v)),
        )

    for concept in inventory.preliminary_concepts:
        if clean := _safe_clean_text(concept, max_len=200):
            _dedup_add(semantic, (clean,))

    for _, col_map in sorted(inventory.descriptions_by_table.items()):
        for _, desc in sorted(col_map.items()):
            if clean := _safe_clean_text(desc, max_len=300):
                _dedup_add(semantic, (clean,))

    for term in extra_query_terms:
        if clean := _safe_clean_text(term, max_len=160):
            _dedup_add(extra_clean, (clean,))
            _dedup_add(semantic, (clean,))

    for stub in inventory.cross_cluster_stubs:
        for term in (stub.table_name, *stub.pk_cols, *stub.concept_names):
            if clean := _safe_clean_text(term, max_len=160):
                _dedup_add(cross_cluster, (clean,))
        _dedup_add(
            cross_cluster,
            _expand_identifier(stub.table_name, domain_expansions=domain_expansions),
        )
        for pk_col in stub.pk_cols:
            _dedup_add(
                cross_cluster,
                _expand_identifier(pk_col, domain_expansions=domain_expansions),
            )

    for kind in sorted(_collect_blind_spot_kinds(inventory)):
        _dedup_add(blind_spots, _GENERIC_BLIND_SPOTS.get(kind, ()))

    for bs in inventory.blind_spots:
        for col_name in bs.col_names:
            if safe_col := _safe_clean_text(col_name, max_len=120):
                _dedup_add(
                    blind_spots,
                    _expand_identifier(safe_col, domain_expansions=domain_expansions),
                )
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
        one_char_enum_literals=tuple(one_char_lits),
        extra_query_terms=tuple(extra_clean),
    )


__all__ = [
    "DDL_STOPWORDS",
    "AnchorQueryBundle",
    "ExpandQueryFn",
    "build_cluster_anchor_queries",
    "collect_safe_enum_literals",
    "derive_table_blind_spots",
    "is_safe_enum_col",
    "is_safe_enum_value",
    "is_safe_one_char_enum_value",
    "split_identifier_tokens",
]

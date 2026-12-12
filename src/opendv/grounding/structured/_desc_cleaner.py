"""One-pass multi-word DF boilerplate cleaner for catalog/sidecar descriptions (Layer-2a)."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass

from opendv.grounding.kernel.pii_core import sanitize_untrusted_text
from opendv.models._ident_split import split_unicode_camel_and_script
from opendv.models.grounding import GroundingRequest, TableEvidence
from opendv.models.grounding_ext import CatalogDescriptionBundle

_WORD_SPAN_RE = re.compile(r"[^\W_]+")
_DF_MIN_TABLES = 2
_DF_MIN_DESCRIBED_COLS = 15
_DF_BOILERPLATE_RATIO = 0.35
_COL_DESC_MAX_LEN = 512
_TBL_DESC_MAX_LEN = 1024


@dataclass(frozen=True, slots=True)
class CleanedDescriptionResult:
    """Internal request-scoped DF-cleaned descriptions (never persisted externally)."""

    table_descriptions: dict[str, str | None]
    column_descriptions: dict[tuple[str, str], str | None]
    column_origins: dict[tuple[str, str], str]
    boilerplate_ngrams: frozenset[str]
    described_column_count: int
    described_table_count: int


def sanitize_description(
    text: str | None, *, col_name: str | None, max_len: int
) -> str | None:
    """Sanitize untrusted table/column description via unified pii_core helper."""
    if not text or not text.strip():
        return None
    out = sanitize_untrusted_text(
        text,
        col_name=col_name,
        max_len=max_len,
        strip_uris=False,
        context="ColumnDescription" if col_name is not None else "TableDescription",
    )
    return out or None


def _protected_ngram_set(
    table_names: Iterable[str], active_glossary_labels: Iterable[str]
) -> frozenset[str]:
    protected: set[str] = set()
    for lbl in (*table_names, *active_glossary_labels):
        if not lbl:
            continue
        norm_lbl = unicodedata.normalize("NFC", lbl)
        raw_toks = [m.group(0).lower() for m in _WORD_SPAN_RE.finditer(norm_lbl)]
        camel = split_unicode_camel_and_script(norm_lbl, split_digits=False)
        camel_toks = [m.group(0).lower() for m in _WORD_SPAN_RE.finditer(camel)]
        for toks in (raw_toks, camel_toks):
            for n in (2, 3):
                for i in range(len(toks) - n + 1):
                    protected.add(" ".join(toks[i : i + n]))
    return frozenset(protected)


def compute_boilerplate_stoplist(
    col_descs: Sequence[tuple[str, str]],
    *,
    protected_labels: AbstractSet[str] = frozenset(),
) -> tuple[frozenset[str], int, int]:
    """Build 2-3 word >35% DF boilerplate stoplist across >=2 tables and >=15 described cols."""
    n_cols = len(col_descs)
    n_tables = len({tk for tk, _ in col_descs})
    if n_tables < _DF_MIN_TABLES or n_cols < _DF_MIN_DESCRIBED_COLS:
        return (frozenset(), n_cols, n_tables)

    protected_ngrams = _protected_ngram_set(protected_labels, ())
    col_df: Counter[str] = Counter()
    tbl_df: dict[str, set[str]] = defaultdict(set)

    for tk, text in col_descs:
        words = [
            m.group(0).lower() for m in _WORD_SPAN_RE.finditer(unicodedata.normalize("NFC", text))
        ]
        seen: set[str] = set()
        for n in (2, 3):
            for i in range(len(words) - n + 1):
                seen.add(" ".join(words[i : i + n]))
        for ng in seen:
            col_df[ng] += 1
            tbl_df[ng].add(tk)

    stoplist = frozenset(
        ng
        for ng, cnt in col_df.items()
        if (cnt / n_cols) > _DF_BOILERPLATE_RATIO
        and len(tbl_df[ng]) >= _DF_MIN_TABLES
        and ng not in protected_ngrams
    )
    return (stoplist, n_cols, n_tables)


def compute_boilerplate_stoplist_from_bundles(
    bundles: Sequence[CatalogDescriptionBundle],
    *,
    table_names: AbstractSet[str] = frozenset(),
    active_glossary_labels: AbstractSet[str] = frozenset(),
) -> frozenset[str]:
    """Compute project-wide DF stoplist once over full CatalogDescriptionBundles."""
    by_col: dict[tuple[str, str], tuple[int, str]] = {}
    for bundle in bundles:
        for entry in bundle.entries:
            if entry.column_name is None:
                continue
            sanitized = sanitize_description(
                entry.raw_text, col_name=entry.column_name, max_len=_COL_DESC_MAX_LEN
            )
            if not sanitized:
                continue
            prio = 1 if entry.origin == "catalog_comment" else 2
            key = (entry.table_id, entry.column_name)
            prev = by_col.get(key)
            if prev is None or prio >= prev[0]:
                by_col[key] = (prio, sanitized)

    col_descs = [(tid, txt) for (tid, _), (_, txt) in by_col.items()]
    protected = set(table_names) | set(active_glossary_labels)
    stoplist, _, _ = compute_boilerplate_stoplist(col_descs, protected_labels=protected)
    return stoplist


def strip_boilerplate_spans(text: str | None, stoplist: AbstractSet[str]) -> str | None:
    """Remove overlapping 2-3 word boilerplate n-gram spans from text in a single pass."""
    if not text or not text.strip():
        return None
    text = unicodedata.normalize("NFC", text)
    if not stoplist:
        return text.strip() or None

    spans = [(m.start(), m.end(), m.group(0).lower()) for m in _WORD_SPAN_RE.finditer(text)]
    if len(spans) < 2:
        return text.strip() or None

    marked = [False] * len(spans)
    for n in (3, 2):
        for i in range(len(spans) - n + 1):
            if " ".join(spans[j][2] for j in range(i, i + n)) in stoplist:
                for j in range(i, i + n):
                    marked[j] = True

    if not any(marked):
        return text.strip() or None

    drops: list[tuple[int, int]] = []
    idx = 0
    while idx < len(spans):
        if not marked[idx]:
            idx += 1
            continue
        start_pos = spans[idx][0]
        while idx + 1 < len(spans) and marked[idx + 1]:
            idx += 1
        end_pos = spans[idx][1]
        if (
            end_pos < len(text)
            and text[end_pos] in ".,;:-"
            and (start_pos == 0 or text[start_pos - 1] in " \t\r\n.,;:-([")
        ):
            tail = re.match(r"[\s,;:\-.]+", text[end_pos:])
            if tail is not None:
                end_pos += tail.end()
        drops.append((start_pos, end_pos))
        idx += 1

    parts: list[str] = []
    cursor = 0
    for d_start, d_end in drops:
        if d_start > cursor:
            parts.append(text[cursor:d_start])
        cursor = max(cursor, d_end)
    if cursor < len(text):
        parts.append(text[cursor:])

    out = "".join(parts)
    out = re.sub(r"\(\s*\)|\[\s*\]", "", out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = out.strip(" \t\r\n.,;:-")
    return out or None


def clean_request_descriptions(
    request: GroundingRequest,
    *,
    active_glossary_labels: AbstractSet[str] = frozenset(),
    precomputed_stoplist: AbstractSet[str] | None = None,
    full_tables: Sequence[TableEvidence] | None = None,
) -> CleanedDescriptionResult:
    """Sanitize and DF-clean all table/column descriptions in a GroundingRequest."""
    sanitized_tables: dict[str, tuple[str | None, str | None]] = {}
    sanitized_cols: dict[tuple[str, str], tuple[str | None, str | None]] = {}

    def _sanitize_table(tbl: TableEvidence) -> str:
        tkey = tbl.table_id or tbl.table_name
        sanitized_tables[tkey] = (
            sanitize_description(tbl.sidecar_description, col_name=None, max_len=_TBL_DESC_MAX_LEN),
            sanitize_description(tbl.catalog_description, col_name=None, max_len=_TBL_DESC_MAX_LEN),
        )
        for col in tbl.columns:
            sanitized_cols[(tkey, col.column_name)] = (
                sanitize_description(
                    col.sidecar_description, col_name=col.column_name, max_len=_COL_DESC_MAX_LEN
                ),
                sanitize_description(
                    col.catalog_description, col_name=col.column_name, max_len=_COL_DESC_MAX_LEN
                ),
            )
        return tkey

    req_tkeys = [_sanitize_table(tbl) for tbl in request.tables]
    if full_tables is not None and precomputed_stoplist is None:
        corpus_tables = full_tables
        for tbl in full_tables:
            if (tbl.table_id or tbl.table_name) not in sanitized_tables:
                _sanitize_table(tbl)
    else:
        corpus_tables = request.tables

    req_col_descs: list[tuple[str, str]] = []
    for tkey, tbl in zip(req_tkeys, request.tables, strict=True):
        for col in tbl.columns:
            sidecar_s, catalog_s = sanitized_cols[(tkey, col.column_name)]
            if win := (sidecar_s or catalog_s):
                req_col_descs.append((tkey, win))

    if precomputed_stoplist is not None:
        stoplist = frozenset(precomputed_stoplist)
        n_cols = len(req_col_descs)
        n_tables = len({tk for tk, _ in req_col_descs})
    else:
        corpus_col_descs: list[tuple[str, str]] = []
        for tbl in corpus_tables:
            tkey = tbl.table_id or tbl.table_name
            for col in tbl.columns:
                sidecar_s, catalog_s = sanitized_cols[(tkey, col.column_name)]
                if win := (sidecar_s or catalog_s):
                    corpus_col_descs.append((tkey, win))
        protected = {t.table_name for t in corpus_tables} | set(active_glossary_labels)
        stoplist, n_cols, n_tables = compute_boilerplate_stoplist(
            corpus_col_descs, protected_labels=protected
        )

    table_descriptions: dict[str, str | None] = {}
    column_descriptions: dict[tuple[str, str], str | None] = {}
    column_origins: dict[tuple[str, str], str] = {}

    for tkey, tbl in zip(req_tkeys, request.tables, strict=True):
        t_side, t_cat = sanitized_tables[tkey]
        table_descriptions[tkey] = (
            strip_boilerplate_spans(t_side, stoplist)
            or strip_boilerplate_spans(t_cat, stoplist)
        )
        for col in tbl.columns:
            c_side, c_cat = sanitized_cols[(tkey, col.column_name)]
            cln_side = strip_boilerplate_spans(c_side, stoplist)
            cln_cat = strip_boilerplate_spans(c_cat, stoplist)
            ckey = (tkey, col.column_name)
            if cln_side is not None:
                column_descriptions[ckey] = cln_side
                column_origins[ckey] = "sidecar"
            elif cln_cat is not None:
                column_descriptions[ckey] = cln_cat
                column_origins[ckey] = "catalog"
            else:
                column_descriptions[ckey] = None

    return CleanedDescriptionResult(
        table_descriptions=table_descriptions,
        column_descriptions=column_descriptions,
        column_origins=column_origins,
        boilerplate_ngrams=stoplist,
        described_column_count=n_cols,
        described_table_count=n_tables,
    )


__all__ = [
    "CleanedDescriptionResult",
    "clean_request_descriptions",
    "compute_boilerplate_stoplist",
    "compute_boilerplate_stoplist_from_bundles",
    "sanitize_description",
    "strip_boilerplate_spans",
]

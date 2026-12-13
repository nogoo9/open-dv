"""Zero-dependency character n-gram subword RRF & optional DenseEmbedderPort recall."""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter, OrderedDict
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Final

from opendv.grounding.kernel.lexical import LexicalIndex
from opendv.grounding.spi import DenseEmbedderPort
from opendv.models.grounding import OriginKind
from opendv.models.grounding_spi import KnowledgeItem, RecallHit

RRF_RANK_CONSTANT: Final[int] = 60
SUBWORD_SCORE_CAP: Final[Decimal] = Decimal("0.6400")
DENSE_SCORE_CAP: Final[Decimal] = Decimal("0.4500")
MIN_SUBWORD_SIMILARITY: Final[float] = 0.20
STRONG_BM25_SUBWORD_MIN_SIM: Final[float] = 0.55
STRONG_BM25_CUTOFF: Final[Decimal] = Decimal("0.8500")
DEFAULT_DENSE_MIN_SIM: Final[float] = 0.25

_EMPTY_BM25_SIM: Final[float] = 0.35
_WEAK_BM25_SIM: Final[float] = 0.45
_MAX_RESCUES: Final[int] = 3
_CACHE_CAP: Final[int] = 1024
_FOUR_DP: Final[Decimal] = Decimal("0.0001")
_ZERO_DEC: Final[Decimal] = Decimal("0.0000")
_SUB_SCALE: Final[Decimal] = Decimal("0.85")
_VOWELS: Final[frozenset[str]] = frozenset("aeiou")

_CAMEL1_RE: Final[re.Pattern[str]] = re.compile(r"([a-z0-9])([A-Z])")
_CAMEL2_RE: Final[re.Pattern[str]] = re.compile(r"([A-Z]+)([A-Z][a-z])")
_ALNUM_RE: Final[re.Pattern[str]] = re.compile(r"[^\W_]+")


def _q4(val: Decimal) -> Decimal:
    return val.quantize(_FOUR_DP, rounding=ROUND_HALF_EVEN) + _ZERO_DEC


def _dedupe_items(
    items: Sequence[KnowledgeItem],
) -> tuple[dict[str, KnowledgeItem], list[KnowledgeItem]]:
    by_id = {it.entry_id: it for it in items}
    return by_id, list(by_id.values())


def _make_hit(it: KnowledgeItem, raw_score: Decimal, sid: str, okind: OriginKind) -> RecallHit:
    return RecallHit(
        entry_id=it.entry_id, label=it.label, entry_kind=it.entry_kind,
        raw_score=raw_score, origin_source_id=sid, origin_kind=okind,
    )


def _l2_normalize(vec: Sequence[float]) -> tuple[float, ...]:
    vals: list[float] = []
    sq = 0.0
    for raw in vec:
        v = float(raw)
        if not math.isfinite(v):
            return ()
        vals.append(v)
        sq += v * v
    norm = math.sqrt(sq)
    return () if (norm <= 0.0 or not math.isfinite(norm)) else tuple(v / norm for v in vals)


def _cosine(v1: tuple[float, ...], v2: tuple[float, ...]) -> float:
    if not v1 or not v2 or len(v1) != len(v2):
        return 0.0
    dot = sum(a * b for a, b in zip(v1, v2, strict=True))
    return 0.0 if not math.isfinite(dot) else min(1.0, max(0.0, dot))


def _add_ngrams(counts: Counter[str], s: str, sizes: tuple[int, ...]) -> None:
    n_len = len(s)
    for k in sizes:
        if k > 0 and n_len >= k:
            for i in range(n_len - k + 1):
                counts[s[i : i + k]] += 1


def extract_subword_ngrams(
    text: str,
    *,
    ngram_sizes: tuple[int, ...] = (3, 4),
) -> Counter[str]:
    """Extract boundary-padded character n-grams, consonant skeletons, and joined spans."""
    counts: Counter[str] = Counter()
    if not text:
        return counts
    spaced = _CAMEL2_RE.sub(r"\1 \2", _CAMEL1_RE.sub(r"\1 \2", unicodedata.normalize("NFC", text)))
    tokens = [t.lower() for t in _ALNUM_RE.findall(spaced) if len(t) >= 2]
    for tok in tokens:
        _add_ngrams(counts, f"^{tok}$", ngram_sizes)
        skel = tok[0] + "".join(ch for ch in tok[1:] if ch not in _VOWELS)
        if len(skel) >= 2:
            counts[f"#{skel[:3]}"] += 1
    if len(tokens) >= 2 and len(joined := "".join(tokens)) >= 5:
        _add_ngrams(counts, joined, ngram_sizes)
    return counts


@dataclass(frozen=True, slots=True)
class _SubwordScope:
    items: tuple[KnowledgeItem, ...]
    idfs: dict[str, float]
    postings: dict[str, tuple[tuple[int, float], ...]]


class CharNgramIndex:
    """Pure-stdlib class-scoped character 3/4-gram TF-IDF cosine recall index."""

    def __init__(self) -> None:
        self._items_by_id: dict[str, KnowledgeItem] = {}
        self._scopes: dict[str, _SubwordScope] = {}
        self._sid: str = ""
        self._okind: OriginKind = "reference_standard"

    def index_items(
        self,
        items: Sequence[KnowledgeItem],
        *,
        origin_source_id: str = "",
        origin_kind: OriginKind = "reference_standard",
    ) -> None:
        """Atomically index KnowledgeItems partitioned by entry_kind with smoothed IDF."""
        self._sid, self._okind = origin_source_id, origin_kind
        self._items_by_id, deduped = _dedupe_items(items)
        if not deduped:
            self._scopes = {}
            return
        by_kind: dict[str, list[KnowledgeItem]] = {}
        for it in deduped:
            by_kind.setdefault(it.entry_kind, []).append(it)

        scopes: dict[str, _SubwordScope] = {}
        for ek, kind_items in by_kind.items():
            n_docs = len(kind_items)
            df: Counter[str] = Counter()
            docs: list[tuple[Counter[str], Counter[str], Counter[str], set[str]]] = []
            for it in kind_items:
                fl = extract_subword_ngrams(it.label)
                fa: Counter[str] = Counter()
                for al in it.aliases:
                    fa.update(extract_subword_ngrams(al))
                fd = extract_subword_ngrams(it.definition)
                keys = set(fl) | set(fa) | set(fd)
                for g in keys:
                    df[g] += 1
                docs.append((fl, fa, fd, keys))

            idfs = {g: math.log(1.0 + (n_docs + 1.0) / (c + 1.0)) for g, c in df.items()}
            postings: dict[str, list[tuple[int, float]]] = {}
            for doc_idx, (fl, fa, fd, keys) in enumerate(docs):
                vec: dict[str, float] = {}
                sq = 0.0
                for g in keys:
                    tf_w = (
                        (2.0 * math.log1p(fl[g]) if fl[g] else 0.0)
                        + (1.5 * math.log1p(fa[g]) if fa[g] else 0.0)
                        + (0.35 * math.log1p(fd[g]) if fd[g] else 0.0)
                    )
                    w = tf_w * idfs[g]
                    if w > 0.0:
                        vec[g] = w
                        sq += w * w
                if (norm := math.sqrt(sq)) > 0.0:
                    for g, w in vec.items():
                        postings.setdefault(g, []).append((doc_idx, w / norm))
            scopes[ek] = _SubwordScope(
                tuple(kind_items), idfs, {g: tuple(pl) for g, pl in postings.items()}
            )
        self._scopes = scopes

    def match_with_cosine(
        self,
        query: str,
        *,
        top_k: int = 25,
        entry_kinds: AbstractSet[str] | None = None,
        min_similarity: float = MIN_SUBWORD_SIMILARITY,
    ) -> list[tuple[RecallHit, float]]:
        """Score query against indexed items and return (RecallHit, cos_sim) pairs."""
        if top_k <= 0 or not query.strip() or not self._scopes:
            return []
        if not (q_feats := extract_subword_ngrams(query)):
            return []

        out: list[tuple[RecallHit, float]] = []
        for ek, scope in self._scopes.items():
            if entry_kinds is not None and ek not in entry_kinds:
                continue
            qv: dict[str, float] = {}
            q_sq = 0.0
            for g, tf in q_feats.items():
                if (idf := scope.idfs.get(g)) is not None and (w := math.log1p(tf) * idf) > 0.0:
                    qv[g] = w
                    q_sq += w * w
            if (qn := math.sqrt(q_sq)) <= 0.0:
                continue

            dots: dict[int, float] = {}
            for g, qw in qv.items():
                qu = qw / qn
                for doc_idx, du in scope.postings.get(g, ()):
                    dots[doc_idx] = dots.get(doc_idx, 0.0) + qu * du

            for doc_idx, raw_cos in dots.items():
                if (sim := min(1.0, max(0.0, raw_cos))) < min_similarity:
                    continue
                raw = min(SUBWORD_SCORE_CAP, _q4(Decimal(str(sim)) * _SUB_SCALE))
                out.append((_make_hit(scope.items[doc_idx], raw, self._sid, self._okind), sim))

        out.sort(key=lambda pair: (-pair[1], pair[0].entry_id))
        return out[:top_k]


class DenseRecallIndex:
    """Optional DenseEmbedderPort vector cosine index with bounded query embedding cache."""

    def __init__(self, embedder: DenseEmbedderPort) -> None:
        self._embedder = embedder
        self._items_by_id: dict[str, KnowledgeItem] = {}
        self._vecs: dict[str, tuple[float, ...]] = {}
        self._sid: str = ""
        self._okind: OriginKind = "reference_standard"
        self._cache: OrderedDict[str, tuple[float, ...]] = OrderedDict()

    def index_items(
        self,
        items: Sequence[KnowledgeItem],
        *,
        origin_source_id: str = "",
        origin_kind: OriginKind = "reference_standard",
    ) -> None:
        """Batch-embed and L2-normalize items once for fast deterministic cosine scoring."""
        self._sid, self._okind = origin_source_id, origin_kind
        self._cache.clear()
        self._items_by_id, deduped = _dedupe_items(items)
        if not deduped:
            self._vecs = {}
            return
        texts = [f"{it.label}. {'; '.join(it.aliases)}. {it.definition}".strip() for it in deduped]
        raw_vecs = self._embedder(texts)
        if len(raw_vecs) != len(deduped):
            raise ValueError(
                f"DenseEmbedderPort returned {len(raw_vecs)} vectors for {len(deduped)} items"
            )
        self._vecs = {
            it.entry_id: nv
            for it, rv in zip(deduped, raw_vecs, strict=True)
            if (nv := _l2_normalize(rv))
        }

    def _embed_query(self, query: str) -> tuple[float, ...]:
        if (cached := self._cache.get(query)) is not None:
            self._cache.move_to_end(query)
            return cached
        raw = self._embedder([query])
        if not raw:
            return ()
        normed = _l2_normalize(raw[0])
        if len(self._cache) >= _CACHE_CAP:
            self._cache.popitem(last=False)
        self._cache[query] = normed
        return normed

    def score_cosine(self, query: str, entry_id: str) -> float | None:
        """Return cosine similarity in [0.0, 1.0] for (query, entry_id), or None if absent."""
        if (dv := self._vecs.get(entry_id)) is None or not query.strip():
            return None
        return _cosine(qv, dv) if (qv := self._embed_query(query)) else None

    def match_with_cosine(
        self,
        query: str,
        *,
        top_k: int = 25,
        entry_kinds: AbstractSet[str] | None = None,
        min_similarity: float = DEFAULT_DENSE_MIN_SIM,
    ) -> list[tuple[RecallHit, float]]:
        """Return top-k dense (RecallHit, cos_sim) pairs with raw_score <= DENSE_SCORE_CAP."""
        if top_k <= 0 or not query.strip() or not self._vecs:
            return []
        if not (qv := self._embed_query(query)):
            return []
        hits: list[tuple[RecallHit, float]] = []
        for eid, it in self._items_by_id.items():
            if entry_kinds is not None and it.entry_kind not in entry_kinds:
                continue
            if (dv := self._vecs.get(eid)) is None:
                continue
            if (sim := _cosine(qv, dv)) < min_similarity:
                continue
            raw = min(DENSE_SCORE_CAP, _q4(Decimal(str(sim)) * DENSE_SCORE_CAP))
            hits.append((_make_hit(it, raw, self._sid, self._okind), sim))
        hits.sort(key=lambda pair: (-pair[1], pair[0].entry_id))
        return hits[:top_k]


def fuse_recall_rankings_rrf(
    ranked_lists: Sequence[Sequence[RecallHit]],
    *,
    top_k: int = 25,
    rrf_k: int = RRF_RANK_CONSTANT,
    primary_bm25_scores: Mapping[str, Decimal] | None = None,
) -> list[tuple[RecallHit, float]]:
    """Fuse ranked RecallHit sequences via Reciprocal Rank Fusion 1 / (rrf_k + rank)."""
    if top_k <= 0 or not ranked_lists:
        return []
    eff_k = max(1, int(rrf_k))
    rrf: dict[str, float] = {}
    best: dict[str, RecallHit] = {}
    for ranked in ranked_lists:
        seen: set[str] = set()
        rank = 0
        for hit in ranked:
            eid = hit.entry_id
            if eid in seen:
                continue
            seen.add(eid)
            rank += 1
            rrf[eid] = rrf.get(eid, 0.0) + 1.0 / (eff_k + rank)
            if (prev := best.get(eid)) is None or hit.raw_score > prev.raw_score:
                best[eid] = hit

    fused: list[tuple[RecallHit, float]] = []
    for eid, rrf_val in rrf.items():
        hit = best[eid]
        if primary_bm25_scores is not None and eid in primary_bm25_scores:
            bm = primary_bm25_scores[eid]
            if hit.raw_score != bm:
                hit = hit.model_copy(update={"raw_score": bm})
        elif hit.raw_score > SUBWORD_SCORE_CAP:
            hit = hit.model_copy(update={"raw_score": SUBWORD_SCORE_CAP})
        fused.append((hit, rrf_val))
    fused.sort(key=lambda p: (-p[1], -p[0].raw_score, p[0].entry_id))
    return fused[:top_k]


class HybridRecallIndex:
    """Composes LexicalIndex BM25, CharNgramIndex subword RRF, and optional DenseRecallIndex."""

    def __init__(
        self,
        lexical_index: LexicalIndex,
        char_ngram_index: CharNgramIndex,
        dense_index: DenseRecallIndex | None = None,
    ) -> None:
        self.lexical_index = lexical_index
        self.char_ngram_index = char_ngram_index
        self.dense_index = dense_index

    @classmethod
    def from_items(
        cls,
        items: Sequence[KnowledgeItem],
        *,
        origin_source_id: str = "",
        origin_kind: OriginKind = "reference_standard",
        lexical_index: LexicalIndex | None = None,
        dense_embedder: DenseEmbedderPort | None = None,
    ) -> HybridRecallIndex:
        """Build a HybridRecallIndex from KnowledgeItems, reusing lexical_index if supplied."""
        if lexical_index is None:
            lex_idx = LexicalIndex()
            lex_idx.index_items(items, origin_source_id=origin_source_id, origin_kind=origin_kind)
        else:
            lex_idx = lexical_index
        ng_idx = CharNgramIndex()
        ng_idx.index_items(items, origin_source_id=origin_source_id, origin_kind=origin_kind)
        dense_idx: DenseRecallIndex | None = None
        if dense_embedder is not None:
            dense_idx = DenseRecallIndex(dense_embedder)
            dense_idx.index_items(items, origin_source_id=origin_source_id, origin_kind=origin_kind)
        return cls(lex_idx, ng_idx, dense_index=dense_idx)

    @property
    def has_dense_embedder(self) -> bool:
        """Return True when an optional DenseEmbedderPort index is attached."""
        return self.dense_index is not None

    def dense_score(self, query: str, entry_id: str) -> float | None:
        """Return dense cosine similarity for (query, entry_id) when dense_index is attached."""
        return None if self.dense_index is None else self.dense_index.score_cosine(query, entry_id)

    def recall_by_text(
        self,
        query: str,
        *,
        entry_kinds: AbstractSet[str] | None = None,
        top_k: int = 25,
    ) -> list[RecallHit]:
        """Execute BM25 + anti-diluted subword RRF + optional dense recall."""
        if top_k <= 0 or not query.strip():
            return []
        pool_k = max(top_k, 25)
        bm25_hits = self.lexical_index.match(query, top_k=pool_k, entry_kinds=entry_kinds)
        bm25_scores = {h.entry_id: h.raw_score for h in bm25_hits}
        dense_hits = (
            [h for h, _ in self.dense_index.match_with_cosine(
                query, top_k=pool_k, entry_kinds=entry_kinds
            )]
            if self.dense_index is not None else []
        )

        if not bm25_hits:
            ng_hits = [h for h, _ in self.char_ngram_index.match_with_cosine(
                query, top_k=pool_k, entry_kinds=entry_kinds, min_similarity=_EMPTY_BM25_SIM,
            )]
            lists = [lst for lst in (ng_hits, dense_hits) if lst]
            if not lists:
                return []
            if len(lists) == 1:
                return lists[0][:top_k]
            return [h for h, _ in fuse_recall_rankings_rrf(lists, top_k=top_k)]

        if bm25_hits[0].raw_score >= STRONG_BM25_CUTOFF:
            ng_cands = [h for h, _ in self.char_ngram_index.match_with_cosine(
                query, top_k=_MAX_RESCUES * 2, entry_kinds=entry_kinds,
                min_similarity=STRONG_BM25_SUBWORD_MIN_SIM,
            )]
            rescues: list[RecallHit] = []
            seen_ids = set(bm25_scores)
            for hit in (*ng_cands, *dense_hits):
                if hit.entry_id not in seen_ids:
                    rescues.append(hit)
                    seen_ids.add(hit.entry_id)
                    if len(rescues) >= _MAX_RESCUES:
                        break
            return (bm25_hits + rescues)[:top_k] if rescues else bm25_hits[:top_k]

        weak_ng = [h for h, _ in self.char_ngram_index.match_with_cosine(
            query, top_k=pool_k, entry_kinds=entry_kinds, min_similarity=_WEAK_BM25_SIM
        )]
        if not weak_ng and not dense_hits:
            return bm25_hits[:top_k]
        weak_lists = [lst for lst in (bm25_hits, weak_ng, dense_hits) if lst]
        return [
            h for h, _ in fuse_recall_rankings_rrf(
                weak_lists, top_k=top_k, primary_bm25_scores=bm25_scores
            )
        ]


__all__ = [
    "DEFAULT_DENSE_MIN_SIM",
    "DENSE_SCORE_CAP",
    "MIN_SUBWORD_SIMILARITY",
    "RRF_RANK_CONSTANT",
    "STRONG_BM25_CUTOFF",
    "STRONG_BM25_SUBWORD_MIN_SIM",
    "SUBWORD_SCORE_CAP",
    "CharNgramIndex",
    "DenseRecallIndex",
    "HybridRecallIndex",
    "extract_subword_ngrams",
    "fuse_recall_rankings_rrf",
]

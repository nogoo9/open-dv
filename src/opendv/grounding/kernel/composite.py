"""CompositeKnowledgeSource combining ordered KnowledgeSource providers (Layer-2a)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from decimal import Decimal
from typing import Final

from opendv.grounding.spi import KnowledgeSource
from opendv.models.grounding import ColumnEvidence, InferredValueProfile
from opendv.models.grounding_spi import (
    BackendReasoningResult,
    CalibrationParams,
    KnowledgeItem,
    KnowledgeSourceMetadata,
    RecallHit,
    TableReasoningContext,
)
from opendv.models.json_hasher import sha256_jcs

_ZERO_DEC: Final[Decimal] = Decimal("0.0000")


def _merge_prioritized_hits(
    source_hits: Iterable[tuple[int, Sequence[RecallHit]]],
    *,
    limit: int,
) -> list[RecallHit]:
    best: dict[str, tuple[int, RecallHit]] = {}
    for prio, hits in source_hits:
        for hit in hits:
            prev = best.get(hit.entry_id)
            if prev is None or hit.raw_score > prev[1].raw_score or (
                hit.raw_score == prev[1].raw_score and prio < prev[0]
            ):
                best[hit.entry_id] = (prio, hit)
    ordered = sorted(
        best.values(),
        key=lambda pair: (-pair[1].raw_score, pair[0], pair[1].entry_id),
    )
    return [hit for _, hit in ordered[:limit]]


class CompositeKnowledgeSource:
    """Priority-ordered composite KnowledgeSource with child-level provenance tracking."""

    def __init__(self, sources: Sequence[KnowledgeSource]) -> None:
        if not sources:
            raise ValueError("CompositeKnowledgeSource requires at least one KnowledgeSource")
        self._sources: tuple[KnowledgeSource, ...] = tuple(sources)

    @property
    def metadata(self) -> KnowledgeSourceMetadata:
        """Return deterministic composite identity and digest over ordered children."""
        metas = [s.metadata for s in self._sources]
        anchors: frozenset[str] = frozenset().union(*(m.anchor_entry_kinds for m in metas))
        digest = sha256_jcs([(m.source_id, m.version, m.sha256) for m in metas])
        return KnowledgeSourceMetadata(
            source_id="+".join(m.source_id for m in metas),
            version="+".join(m.version for m in metas),
            sha256=digest,
            anchor_entry_kinds=anchors,
            origin_kind=metas[0].origin_kind,
        )

    @property
    def calibration_params(self) -> CalibrationParams | None:
        """Prefer reference-pack calibration ('class' anchors) when present, else priority order."""
        for s in self._sources:
            if s.calibration_params and "class" in s.metadata.anchor_entry_kinds:
                return s.calibration_params
        return next((s.calibration_params for s in self._sources if s.calibration_params), None)

    @property
    def glossary_labels(self) -> frozenset[str]:
        """Return union of active glossary labels exposed by child sources."""
        out: set[str] = set()
        for s in self._sources:
            labels: object = getattr(s, "glossary_labels", ())
            if isinstance(labels, Sequence | AbstractSet) and not isinstance(labels, str | bytes):
                out.update(str(lbl) for lbl in labels)
        return frozenset(out)

    def resolve_entry_source(self, entry_id: str) -> KnowledgeSourceMetadata | None:
        """Return owning child KnowledgeSourceMetadata for entry_id, or None."""
        for src in self._sources:
            resolver = getattr(src, "resolve_entry_source", None)
            if callable(resolver):
                resolved = resolver(entry_id)
                if isinstance(resolved, KnowledgeSourceMetadata):
                    return resolved
            elif src.get_item(entry_id) is not None:
                return src.metadata
        return None

    def expand_query_terms(
        self,
        tokens: Sequence[str],
        *,
        context_text: str | None = None,
    ) -> list[str]:
        """Return deduplicated union of query expansions across child sources."""
        seen: dict[str, None] = {}
        for src in self._sources:
            for term in src.expand_query_terms(tokens, context_text=context_text):
                if term:
                    seen.setdefault(term, None)
        return list(seen)

    def recall_by_text(
        self,
        query: str,
        *,
        entry_kinds: AbstractSet[str] | None = None,
        top_k: int = 25,
    ) -> list[RecallHit]:
        """Recall and merge candidate hits across child sources with priority tie-break."""
        batches = (
            (i, s.recall_by_text(query, entry_kinds=entry_kinds, top_k=top_k))
            for i, s in enumerate(self._sources)
        )
        return _merge_prioritized_hits(batches, limit=max(0, top_k))

    def match_values_or_mentions(
        self,
        surface_forms: Sequence[str],
        *,
        pii_tags: Sequence[str] = (),
        context_hint: str | None = None,
        structural_patterns: Mapping[str, float] | None = None,
    ) -> list[RecallHit]:
        """Match surface values/mentions across child sources with priority tie-break."""
        batches = (
            (
                i,
                s.match_values_or_mentions(
                    surface_forms,
                    pii_tags=pii_tags,
                    context_hint=context_hint,
                    structural_patterns=structural_patterns,
                ),
            )
            for i, s in enumerate(self._sources)
        )
        return _merge_prioritized_hits(batches, limit=25)

    def get_item(self, entry_id: str) -> KnowledgeItem | None:
        """Return first non-None item across child sources in priority order."""
        return next(
            (item for s in self._sources if (item := s.get_item(entry_id)) is not None),
            None,
        )

    def get_ancestors(self, entry_id: str, *, max_depth: int = 8) -> list[str]:
        """Delegate ancestor lookup to the owning child source."""
        owner = next((s for s in self._sources if s.get_item(entry_id) is not None), None)
        return [] if owner is None else owner.get_ancestors(entry_id, max_depth=max_depth)

    def evaluate_structured_candidates(
        self,
        column: ColumnEvidence,
        profile: InferredValueProfile,
        candidates: Sequence[RecallHit],
        *,
        table_context: TableReasoningContext | None = None,
    ) -> list[BackendReasoningResult]:
        """Partition hits by owning child so children never evaluate foreign URIs."""
        buckets: dict[int, list[RecallHit]] = {}
        for hit in candidates:
            owner_idx = next(
                (i for i, s in enumerate(self._sources) if s.get_item(hit.entry_id) is not None),
                None,
            )
            if owner_idx is not None:
                buckets.setdefault(owner_idx, []).append(hit)
        by_id: dict[str, BackendReasoningResult] = {}
        for idx, bucket in buckets.items():
            for res in self._sources[idx].evaluate_structured_candidates(
                column, profile, bucket, table_context=table_context
            ):
                by_id[res.entry_id] = res
        return [by_id[h.entry_id] for h in candidates if h.entry_id in by_id]

    def score(self, query: str, entry_id: str) -> Decimal:
        """Delegate scoring to owning child, or return max score across children."""
        owner = next((s for s in self._sources if s.get_item(entry_id) is not None), None)
        if owner is not None:
            return owner.score(query, entry_id)
        return max((s.score(query, entry_id) for s in self._sources), default=_ZERO_DEC)

    @property
    def has_dense_embedder(self) -> bool:
        """Return True if any child KnowledgeSource has an attached DenseEmbedderPort."""
        return any(bool(getattr(s, "has_dense_embedder", False)) for s in self._sources)

    def dense_score(self, query: str, entry_id: str) -> float | None:
        """Delegate dense cosine scoring to owning child or max across dense children."""
        owner = next((s for s in self._sources if s.get_item(entry_id) is not None), None)
        if owner is not None:
            fn = getattr(owner, "dense_score", None)
            if callable(fn) and (res := fn(query, entry_id)) is not None:
                return float(res)
            return None
        scores: list[float] = []
        for s in self._sources:
            if (
                getattr(s, "has_dense_embedder", False)
                and callable(fn := getattr(s, "dense_score", None))
                and (res := fn(query, entry_id)) is not None
            ):
                scores.append(float(res))
        return max(scores) if scores else None

    def vocabulary_terms(self) -> tuple[str, ...]:
        """Return deduplicated union of vocabulary terms across child sources."""
        seen: dict[str, None] = {}
        for src in self._sources:
            for term in src.vocabulary_terms():
                seen.setdefault(term, None)
        return tuple(seen)


__all__ = ["CompositeKnowledgeSource"]

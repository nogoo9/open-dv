"""Domain-neutral YAML GlossaryKnowledgeSource implementing Layer-2a SPI."""

from __future__ import annotations

import hashlib
import re
from collections import deque
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from decimal import Decimal
from pathlib import Path
from typing import Final

from opendv.grounding.kernel.char_ngram import HybridRecallIndex
from opendv.grounding.kernel.lexical import LexicalIndex
from opendv.grounding.kernel.pii_core import (
    find_pii_spans,
    has_redacted_placeholder,
)
from opendv.grounding.providers.glossary._reasoning import (
    GlossaryReasoningIndex,
    build_glossary_calibration_params,
    build_glossary_reasoning_index,
    evaluate_glossary_candidates,
    match_glossary_values,
)
from opendv.grounding.providers.glossary.loader import (
    LoadedGlossary,
    load_glossary,
)
from opendv.grounding.spi import DenseEmbedderPort
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding import (
    ColumnEvidence,
    InferredValueProfile,
    OriginKind,
)
from opendv.models.grounding_ext import GlossaryDocument
from opendv.models.grounding_spi import (
    BackendReasoningResult,
    CalibrationParams,
    KnowledgeItem,
    KnowledgeSourceMetadata,
    RecallHit,
    TableReasoningContext,
)
from opendv.models.pii_tokenizer import DDL_STOPWORDS, split_identifier_tokens

_ZERO_DEC: Final[Decimal] = Decimal("0.0000")
_DRAFT_STATES: Final[frozenset[str]] = frozenset(
    {"draft", "pending_steward_approval", "rejected", "draft_glossary"}
)
_APPROVED_STATES: Final[frozenset[str]] = frozenset({"approved", "pinned", "reference_standard"})


class GlossaryKnowledgeSource:
    """Synchronous non-FIBO YAML Glossary KnowledgeSource."""

    def __init__(
        self,
        glossary_path: Path | str | None = None,
        *,
        glossary_bytes: bytes | None = None,
        glossary_text: str | None = None,
        source_id: str = "glossary",
        version: str = "1.0.0",
        config_path: Path | str | None = None,
        approval_state: str | None = None,
        origin_kind: OriginKind | None = None,
        _loaded: LoadedGlossary | None = None,
        dense_embedder: DenseEmbedderPort | None = None,
    ) -> None:
        derived_origin: OriginKind = "reference_standard"
        if approval_state is not None:
            norm_state = approval_state.strip().lower()
            if norm_state in _DRAFT_STATES:
                derived_origin = "draft_glossary"
            elif norm_state in _APPROVED_STATES:
                derived_origin = "reference_standard"
            else:
                raise OpenDVError(
                    f"Unsupported glossary approval_state '{approval_state}'.",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                )
        if origin_kind is not None and approval_state is not None and origin_kind != derived_origin:
            raise OpenDVError(
                f"Conflicting approval_state='{approval_state}' and origin_kind='{origin_kind}'.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        resolved_origin: OriginKind = origin_kind or derived_origin

        if _loaded is not None:
            if any(x is not None for x in (glossary_path, glossary_bytes, glossary_text)):
                raise OpenDVError(
                    "Cannot use _loaded with glossary_path, glossary_bytes, or glossary_text.",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                )
            loaded = _loaded
        else:
            loaded = load_glossary(
                glossary_path,
                glossary_bytes=glossary_bytes,
                glossary_text=glossary_text,
            )
        self._loaded = loaded
        self._source_id = source_id
        self._version = version
        self._origin_kind: OriginKind = resolved_origin
        self._approval_state: str = (
            approval_state
            if approval_state is not None
            else ("draft" if resolved_origin == "draft_glossary" else "approved")
        )

        terms = loaded.document.terms
        self._reasoning: GlossaryReasoningIndex = build_glossary_reasoning_index(
            terms, loaded.compiled_patterns
        )
        self._items: dict[str, KnowledgeItem] = self._reasoning.items
        self._patterns: dict[str, re.Pattern[str]] = self._reasoning.patterns
        self._allowed_sets: dict[str, frozenset[str]] = self._reasoning.allowed_sets
        self._has_anchors: bool = self._reasoning.has_anchors
        self._glossary_labels: frozenset[str] = self._reasoning.glossary_labels
        self._calibration_params: CalibrationParams = build_glossary_calibration_params(len(terms))

        self._lexical = LexicalIndex(config_path=config_path, acronyms=None)
        self._lexical.index_items(
            list(self._items.values()),
            origin_source_id=self._source_id,
            origin_kind=self._origin_kind,
        )
        self._hybrid = HybridRecallIndex.from_items(
            list(self._items.values()),
            origin_source_id=self._source_id,
            origin_kind=self._origin_kind,
            lexical_index=self._lexical,
            dense_embedder=dense_embedder,
        )
        self._metadata = KnowledgeSourceMetadata(
            source_id=self._source_id,
            version=self._version,
            sha256=self._loaded.sha256,
            anchor_entry_kinds=frozenset({"glossary_term"}) if self._has_anchors else frozenset(),
            origin_kind=self._origin_kind,
        )

    @classmethod
    def empty(
        cls,
        *,
        source_id: str = "glossary",
        version: str = "1.0.0",
        approval_state: str = "approved",
        origin_kind: OriginKind | None = None,
    ) -> GlossaryKnowledgeSource:
        """Return a zero-term GlossaryKnowledgeSource without loading the bundled example YAML."""
        empty_loaded = LoadedGlossary(
            document=GlossaryDocument.model_construct(version=1, terms={}),
            sha256=hashlib.sha256(b"").hexdigest(),
            compiled_patterns={},
        )
        return cls(
            source_id=source_id,
            version=version,
            approval_state=approval_state,
            origin_kind=origin_kind,
            _loaded=empty_loaded,
        )

    @property
    def metadata(self) -> KnowledgeSourceMetadata:
        return self._metadata

    @property
    def calibration_params(self) -> CalibrationParams | None:
        return self._calibration_params

    @property
    def pack_sha256(self) -> str:
        return self._loaded.sha256

    @property
    def approval_state(self) -> str:
        return self._approval_state

    @property
    def glossary_labels(self) -> frozenset[str]:
        return self._glossary_labels

    def expand_query_terms(
        self,
        tokens: Sequence[str],
        *,
        context_text: str | None = None,
    ) -> list[str]:
        """Expand query tokens with matched glossary labels, aliases, and allowed_values (<= 16)."""
        _ = context_text
        out: dict[str, None] = {}
        query_toks: set[str] = set()
        for t in tokens:
            low = t.strip().lower()
            if low and not has_redacted_placeholder(low) and not find_pii_spans(low):
                out.setdefault(low, None)
                query_toks.update(
                    split_identifier_tokens(low, drop_stopwords=True, stopwords=DDL_STOPWORDS)
                )
        if not query_toks:
            return list(out)[:16]

        for term_id, spec in sorted(self._loaded.document.terms.items()):
            candidates = (term_id, spec.label, *spec.aliases)
            matched = False
            for c in candidates:
                ctoks = set(
                    split_identifier_tokens(c, drop_stopwords=True, stopwords=DDL_STOPWORDS)
                )
                if ctoks and ctoks == query_toks:
                    matched = True
                    break
            if not matched:
                continue
            for cand in (spec.label, *spec.aliases, *spec.allowed_values):
                for tok in split_identifier_tokens(
                    cand, drop_stopwords=True, stopwords=DDL_STOPWORDS
                ):
                    if (
                        len(tok) >= 2
                        and not has_redacted_placeholder(tok)
                        and not find_pii_spans(tok)
                    ):
                        out.setdefault(tok, None)
                        if len(out) >= 16:
                            return list(out)[:16]
        return list(out)[:16]

    def recall_by_text(
        self,
        query: str,
        *,
        entry_kinds: AbstractSet[str] | None = None,
        top_k: int = 25,
    ) -> list[RecallHit]:
        return self._hybrid.recall_by_text(query, entry_kinds=entry_kinds, top_k=top_k)

    def match_values_or_mentions(
        self,
        surface_forms: Sequence[str],
        *,
        pii_tags: Sequence[str] = (),
        context_hint: str | None = None,
        structural_patterns: Mapping[str, float] | None = None,
    ) -> list[RecallHit]:
        return match_glossary_values(
            self._reasoning,
            surface_forms,
            source_id=self._source_id,
            origin_kind=self._origin_kind,
            pii_tags=pii_tags,
            context_hint=context_hint,
            structural_patterns=structural_patterns,
        )

    def get_item(self, entry_id: str) -> KnowledgeItem | None:
        return self._items.get(entry_id)

    def get_ancestors(self, entry_id: str, *, max_depth: int = 8) -> list[str]:
        if max_depth <= 0 or entry_id not in self._items:
            return []
        visited: set[str] = {entry_id}
        ancestors: list[str] = []
        queue: deque[tuple[str, int]] = deque([(entry_id, 0)])
        while queue and len(ancestors) < max_depth:
            curr, depth = queue.popleft()
            item = self._items.get(curr)
            if item is None:
                continue
            for pid in item.parent_ids:
                if pid in visited:
                    continue
                visited.add(pid)
                ancestors.append(pid)
                if len(ancestors) >= max_depth:
                    return ancestors
                if depth + 1 < max_depth:
                    queue.append((pid, depth + 1))
        return ancestors

    def evaluate_structured_candidates(
        self,
        column: ColumnEvidence,
        profile: InferredValueProfile,
        candidates: Sequence[RecallHit],
        *,
        table_context: TableReasoningContext | None = None,
    ) -> list[BackendReasoningResult]:
        return evaluate_glossary_candidates(
            self._reasoning,
            lambda eid, depth: self.get_ancestors(eid, max_depth=depth),
            column,
            profile,
            candidates,
            table_context=table_context,
        )

    def score(self, query: str, entry_id: str) -> Decimal:
        if entry_id not in self._items:
            return _ZERO_DEC
        return self._lexical.score(query, entry_id)

    @property
    def has_dense_embedder(self) -> bool:
        """Return True when a DenseEmbedderPort is attached to this glossary source."""
        return self._hybrid.has_dense_embedder

    def dense_score(self, query: str, entry_id: str) -> float | None:
        """Return dense cosine score for entry_id, or None when dense_embedder is unset."""
        return None if entry_id not in self._items else self._hybrid.dense_score(query, entry_id)

    def vocabulary_terms(self) -> tuple[str, ...]:
        return self._lexical.vocabulary_terms(entry_kinds=frozenset({"glossary_term"}))


__all__ = ["GlossaryKnowledgeSource"]

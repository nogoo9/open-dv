"""Domain-neutral YAML GlossaryKnowledgeSource implementing Layer-2a SPI."""

from __future__ import annotations

import hashlib
import re
from collections import deque
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import Final

from opendv.grounding.kernel.lexical import LexicalIndex
from opendv.grounding.kernel.pii_core import (
    MASKED_PII_TOKEN,
    find_pii_spans,
    has_redacted_placeholder,
)
from opendv.grounding.providers.glossary._ref_resolution import resolve_term_key
from opendv.grounding.providers.glossary.loader import (
    GlossaryKind,
    GlossaryTermSpec,
    LoadedGlossary,
    load_glossary,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding import (
    ArchetypeKind,
    ColumnEvidence,
    EntryKind,
    InferredValueProfile,
    OriginKind,
    SemanticContext,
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
from opendv.models.vault_ir import DecimalType

_ZERO_DEC: Final[Decimal] = Decimal("0.0000")
_FOUR_PLACES: Final[Decimal] = Decimal("0.0001")
_MAX_ALLOWED_DEC: Final[Decimal] = Decimal("0.9800")
_BASE_ALLOWED_DEC: Final[Decimal] = Decimal("0.7200")
_ALLOWED_SPAN_DEC: Final[Decimal] = Decimal("0.2600")
_BASE_PAT_DEC: Final[Decimal] = Decimal("0.6800")
_PAT_SPAN_DEC: Final[Decimal] = Decimal("0.2000")
_MATCH_RATIO_CUTOFF: Final[float] = 0.50
_ANCHOR_KINDS: Final[frozenset[str]] = frozenset({"entity", "event", "party_role", "agreement"})
_DRAFT_STATES: Final[frozenset[str]] = frozenset(
    {"draft", "pending_steward_approval", "rejected", "draft_glossary"}
)
_APPROVED_STATES: Final[frozenset[str]] = frozenset({"approved", "pinned", "reference_standard"})
_GLOSSARY_CALIBRATION_PARAMS: Final[CalibrationParams] = CalibrationParams(
    calibration_mode="empirical_calibrated",
    T=0.5,
    s_null_base=-1.22,
    gamma_null=0.10,
    c_cal=2.95,
    beta_0=-1.2,
    channel_weights={
        "lex": 2.2,
        "surface": 2.4,
        "shape_range": 1.8,
        "anchor": 1.1,
        "agent": 2.0,
    },
)

_KIND_MAP: Final[dict[GlossaryKind | None, tuple[EntryKind, ArchetypeKind | None]]] = {
    None: ("glossary_term", None),
    "entity": ("glossary_term", "entity"),
    "party_role": ("glossary_term", "party_role"),
    "event": ("glossary_term", "event_occurrence"),
    "agreement": ("glossary_term", "agreement"),
    "identifier": ("glossary_term", "identifier"),
    "attribute": ("glossary_term", "value_object"),
    "code": ("glossary_term", "code_classifier"),
    "temporal": ("glossary_term", "temporal"),
    "quantity_measure": ("glossary_term", "quantity_measure"),
    "relationship": ("object_property", None),
}


def _term_uri(term_id: str) -> str:
    if "://" in term_id or term_id.startswith("urn:"):
        return term_id
    return f"urn:opendv:glossary:{term_id}"


def _resolve_ref(ref: str | None, all_terms: Mapping[str, GlossaryTermSpec]) -> str | None:
    if ref is None:
        return None
    key = resolve_term_key(ref, all_terms)
    return _term_uri(key) if key is not None else ref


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
        self._items: dict[str, KnowledgeItem] = {}
        self._patterns: dict[str, re.Pattern[str]] = {}
        self._allowed_sets: dict[str, frozenset[str]] = {}
        self._has_anchors = False

        terms = loaded.document.terms
        self._glossary_labels: frozenset[str] = frozenset(
            spec.label for spec in terms.values() if spec.label
        )
        for term_id in sorted(terms):
            spec = terms[term_id]
            if spec.kind in _ANCHOR_KINDS:
                self._has_anchors = True
            entry_kind, archetype = _KIND_MAP[spec.kind]
            uri = _term_uri(term_id)
            parent_uri = _resolve_ref(spec.parent, terms)
            domain_uri = _resolve_ref(spec.domain_entity, terms)
            target_uri = _resolve_ref(spec.target_entity, terms)
            ident_uri = _resolve_ref(spec.identifies, terms)
            played_by_uri = _resolve_ref(spec.played_by, terms)
            role_uri = (
                _resolve_ref(spec.role, terms)
                if spec.role is not None
                else (uri if spec.kind == "party_role" else None)
            )
            if spec.kind in _ANCHOR_KINDS and domain_uri is None:
                domain_uri = uri

            if term_id in loaded.compiled_patterns:
                self._patterns[uri] = loaded.compiled_patterns[term_id]
            if spec.allowed_values:
                self._allowed_sets[uri] = frozenset(
                    v.strip().casefold() for v in spec.allowed_values if v.strip()
                )

            self._items[uri] = KnowledgeItem(
                entry_id=uri,
                label=spec.label,
                entry_kind=entry_kind,
                definition=spec.definition,
                aliases=list(spec.aliases),
                parent_ids=[parent_uri] if parent_uri else [],
                neighborhood_links={
                    "domain": [domain_uri] if domain_uri else [],
                    "target": [target_uri] if target_uri else [],
                    "is_played_by": [played_by_uri] if played_by_uri else [],
                },
                semantic_context=SemanticContext(
                    archetype=archetype,
                    identified_entity_uri=ident_uri,
                    domain_entity_uri=domain_uri,
                    target_entity_uri=target_uri,
                    role_uri=role_uri,
                    played_by_uri=played_by_uri,
                    identifier_scope=spec.identifier_scope,
                    pii_category_hint=None
                    if spec.kind in _ANCHOR_KINDS
                    else spec.pii_category_hint,
                ),
                metadata={
                    "term_id": term_id,
                    "kind": spec.kind,
                    "expected_type": spec.expected_type,
                    "allowed_values": list(spec.allowed_values),
                    "pattern": spec.pattern,
                    "played_by": spec.played_by,
                    "role": spec.role,
                    "has_surface_rule": bool(spec.allowed_values or spec.pattern),
                },
            )

        self._lexical = LexicalIndex(config_path=config_path, acronyms=None)
        self._lexical.index_items(
            list(self._items.values()),
            origin_source_id=self._source_id,
            origin_kind=self._origin_kind,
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
        return _GLOSSARY_CALIBRATION_PARAMS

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
        return self._lexical.match(query, top_k=top_k, entry_kinds=entry_kinds)

    def match_values_or_mentions(
        self,
        surface_forms: Sequence[str],
        *,
        pii_tags: Sequence[str] = (),
        context_hint: str | None = None,
        structural_patterns: Mapping[str, float] | None = None,
    ) -> list[RecallHit]:
        _ = (context_hint, structural_patterns)
        if pii_tags:
            return []
        cleaned = [
            str(v).strip()
            for v in surface_forms
            if v is not None
            and str(v).strip()
            and str(v).strip() != MASKED_PII_TOKEN
            and not has_redacted_placeholder(str(v))
        ]
        if not cleaned:
            return []

        n_clean = float(len(cleaned))
        hits_by_id: dict[str, RecallHit] = {}

        def _record(uri: str, score: Decimal) -> None:
            item = self._items[uri]
            prev = hits_by_id.get(uri)
            if prev is None or score > prev.raw_score:
                hits_by_id[uri] = RecallHit(
                    entry_id=uri,
                    label=item.label,
                    entry_kind=item.entry_kind,
                    raw_score=score,
                    origin_source_id=self._source_id,
                    origin_kind=self._origin_kind,
                )

        for uri, allowed in self._allowed_sets.items():
            matched = sum(1 for v in cleaned if v.casefold() in allowed)
            ratio = matched / n_clean
            if ratio >= _MATCH_RATIO_CUTOFF:
                sc = min(
                    _MAX_ALLOWED_DEC,
                    _BASE_ALLOWED_DEC + _ALLOWED_SPAN_DEC * Decimal(str(round(ratio, 4))),
                ).quantize(_FOUR_PLACES, rounding=ROUND_HALF_EVEN)
                _record(uri, sc)

        for uri, pat in self._patterns.items():
            matched = sum(1 for v in cleaned if pat.fullmatch(v) is not None)
            ratio = matched / n_clean
            if ratio >= _MATCH_RATIO_CUTOFF:
                sc = (_BASE_PAT_DEC + _PAT_SPAN_DEC * Decimal(str(round(ratio, 4)))).quantize(
                    _FOUR_PLACES, rounding=ROUND_HALF_EVEN
                )
                _record(uri, sc)

        return sorted(hits_by_id.values(), key=lambda h: (-h.raw_score, h.entry_id))[:25]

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
        _ = table_context
        decl = profile.declared_logical_type
        inf = profile.inferred_logical_type
        is_temporal = decl in ("DATE32", "TIMESTAMP_UTC_US") or inf in (
            "DATE32",
            "TIMESTAMP_UTC_US",
        )
        is_bool = decl == "BOOLEAN" or inf == "BOOLEAN"
        is_num = (not is_temporal and not is_bool) and (
            decl in ("INT32", "INT64")
            or isinstance(decl, DecimalType)
            or inf in ("INT32", "INT64")
            or isinstance(inf, DecimalType)
        )
        is_float = isinstance(decl, DecimalType) or isinstance(inf, DecimalType)

        samples = (
            list(profile.shape.observed_enum_values)
            if profile.shape.observed_enum_values
            else [
                str(v).strip()
                for v in column.sample_values
                if v is not None
                and str(v).strip()
                and str(v).strip() != MASKED_PII_TOKEN
                and not has_redacted_placeholder(str(v))
            ]
        )

        results: list[BackendReasoningResult] = []
        for hit in candidates:
            item = self._items.get(hit.entry_id)
            if item is None:
                continue
            exp_type = item.metadata.get("expected_type")
            arch = item.semantic_context.archetype
            veto_reason: str | None = None
            if exp_type in ("date", "timestamp") and (is_num or is_bool):
                veto_reason = "expected_temporal_contradicts_numeric_or_boolean"
            elif exp_type == "boolean" and (is_num or is_temporal):
                veto_reason = "expected_boolean_contradicts_non_boolean"
            elif exp_type in ("integer", "number", "decimal") and (is_temporal or is_bool):
                veto_reason = "expected_numeric_contradicts_temporal_or_boolean"
            elif exp_type == "integer" and is_float:
                veto_reason = "expected_integer_contradicts_decimal"
            elif exp_type is None and arch == "temporal" and (is_num or is_bool):
                veto_reason = "temporal_archetype_contradicts_numeric_or_boolean"
            elif exp_type is None and arch == "quantity_measure" and (is_temporal or is_bool):
                veto_reason = "quantity_measure_contradicts_temporal_or_boolean"

            if veto_reason is not None:
                results.append(
                    BackendReasoningResult(
                        entry_id=hit.entry_id,
                        shape_range_score=-1.0,
                        hard_veto=True,
                        veto_reason=veto_reason,
                        semantic_context=item.semantic_context,
                    )
                )
                continue

            sr_score = 0.2
            notes: list[str] = []
            if exp_type in ("date", "timestamp") and is_temporal:
                sr_score = 0.9
                notes.append("expected_temporal_match")
            elif exp_type == "boolean" and is_bool:
                sr_score = 0.9
                notes.append("expected_boolean_match")
            elif exp_type in ("integer", "number", "decimal") and is_num:
                sr_score = 0.9
                notes.append("expected_numeric_match")
            elif (
                exp_type in ("number", "decimal", "integer")
                and decl == "UTF8_STRING"
                and profile.shape.numeric_min is None
            ):
                sr_score = -0.8
                notes.append("expected_numeric_string_mismatch")
            elif exp_type is None and arch == "temporal" and is_temporal:
                sr_score = 0.9
                notes.append("temporal_archetype_match")
            elif exp_type is None and arch == "quantity_measure" and is_num:
                sr_score = 0.9
                notes.append("quantity_measure_archetype_match")

            if samples and not profile.pii_tags:
                n_s = float(len(samples))
                allowed = self._allowed_sets.get(hit.entry_id)
                pat = self._patterns.get(hit.entry_id)
                if allowed is not None:
                    ratio = sum(1 for v in samples if v.casefold() in allowed) / n_s
                    if ratio >= _MATCH_RATIO_CUTOFF:
                        sr_score = max(sr_score, 0.95)
                        notes.append("allowed_values_match")
                    else:
                        sr_score = min(sr_score, -0.8)
                        notes.append("allowed_values_mismatch")
                elif pat is not None:
                    ratio = sum(1 for v in samples if pat.fullmatch(v) is not None) / n_s
                    if ratio >= _MATCH_RATIO_CUTOFF:
                        sr_score = max(sr_score, 0.85)
                        notes.append("pattern_match")
                    else:
                        sr_score = min(sr_score, -0.8)
                        notes.append("pattern_mismatch")

            results.append(
                BackendReasoningResult(
                    entry_id=hit.entry_id,
                    shape_range_score=sr_score,
                    hard_veto=False,
                    semantic_context=item.semantic_context,
                    support_detail=",".join(notes) or "glossary_term_match",
                )
            )
        return results

    def score(self, query: str, entry_id: str) -> Decimal:
        if entry_id not in self._items:
            return _ZERO_DEC
        return self._lexical.score(query, entry_id)

    def vocabulary_terms(self) -> tuple[str, ...]:
        return self._lexical.vocabulary_terms(entry_kinds=frozenset({"glossary_term"}))


__all__ = ["GlossaryKnowledgeSource"]

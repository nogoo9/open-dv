"""ConceptMatcher rescoring, receipt verification, and YAML ontology reconciliation."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

from opendv.grounding.providers.fibo.loader import FiboPackQueryAdapter
from opendv.grounding.providers.glossary.knowledge_source import GlossaryKnowledgeSource
from opendv.grounding.spi import KnowledgeSource
from opendv.models.events import GroundingReceipt
from opendv.models.grounding import ColumnEvidence, GroundingResponse, InferredValueProfile
from opendv.models.grounding_spi import (
    BackendReasoningResult,
    CalibrationParams,
    KnowledgeItem,
    KnowledgeSourceMetadata,
    RecallHit,
    TableReasoningContext,
)
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ExternalMapping,
    GraphAOntology,
)
from opendv.models.sources import SourceProfile
from opendv.service.workflows._receipt_verification import (
    verify_grounding_receipt_binding as verify_grounding_receipt_binding,
)

ConceptMatcher = KnowledgeSource | FiboPackQueryAdapter


def resolve_matcher_pack_sha256(matcher: ConceptMatcher) -> str:
    """Return authoritative pack SHA-256 for FiboPackQueryAdapter or KnowledgeSource."""
    if isinstance(matcher, FiboPackQueryAdapter):
        return matcher.pack_sha256
    return matcher.metadata.sha256


def matcher_replaces_uris(matcher: ConceptMatcher, standard_uri: str) -> list[str] | None:
    """Return replacement URIs for standard_uri from matcher, or None if absent."""
    if isinstance(matcher, FiboPackQueryAdapter):
        entry = matcher.lookup_concept(standard_uri)
        if entry is None:
            return None
        return [str(u) for u in entry.get("replaces_uris", ())]
    item = matcher.get_item(standard_uri)
    if item is None:
        return None
    return list(item.replaces_uris)


def rescore_mapping(
    concept: CanonicalBusinessConcept,
    mapping: ExternalMapping,
    matcher: ConceptMatcher,
    *,
    clear_receipt: bool = False,
) -> ExternalMapping:
    """Recompute lexical mapping confidence against FiboPackQueryAdapter or KnowledgeSource."""
    if mapping.grounding_receipt_id is not None and not clear_receipt:
        return mapping
    if clear_receipt and mapping.grounding_receipt_id is not None:
        mapping = mapping.model_copy(update={"grounding_receipt_id": None})
    if mapping.mapping_type not in {"skos:exactMatch", "skos:closeMatch"}:
        return mapping
    if (
        not isinstance(matcher, FiboPackQueryAdapter)
        and matcher.get_item(mapping.standard_uri) is None
    ):
        return mapping.model_copy(update={"confidence": Decimal("0.0000")})

    terms = [concept.concept_name, *concept.synonyms]
    best: Decimal | None = None
    for term in terms:
        if not term.strip():
            continue
        hit = matcher.score(term, mapping.standard_uri)
        if hit is not None and (best is None or hit > best):
            best = hit
    if best is None:
        return mapping.model_copy(update={"confidence": Decimal("0.0000")})
    return mapping.model_copy(
        update={
            "confidence": best,
            "reference_pack_sha256": (
                mapping.reference_pack_sha256 or resolve_matcher_pack_sha256(matcher)
            ),
        }
    )


def rescore_concept(
    concept: CanonicalBusinessConcept,
    matcher: ConceptMatcher,
    *,
    clear_receipts: bool = False,
) -> CanonicalBusinessConcept:
    """Rescore all external_mappings on concept using matcher."""
    if not concept.external_mappings:
        return concept
    return concept.model_copy(
        update={
            "external_mappings": [
                rescore_mapping(concept, m, matcher, clear_receipt=clear_receipts)
                for m in concept.external_mappings
            ]
        }
    )


def reconcile_yaml_ontology(
    base: GraphAOntology,
    candidate: GraphAOntology,
    matcher: ConceptMatcher,
    *,
    receipts_by_id: Mapping[str, GroundingReceipt],
    profiles: Sequence[SourceProfile],
) -> GraphAOntology:
    """Preserve unchanged committed mappings while verifying/rescoring new/edited mappings."""
    base_by_uri = {c.concept_uri: c for c in base.concepts}
    fp_map = {t.table_id: p.schema_fingerprint for p in profiles for t in p.tables}
    upd: list[CanonicalBusinessConcept] = []
    for c in candidate.concepts:
        bc = base_by_uri.get(c.concept_uri)
        id_ok = (
            bc is not None
            and c.concept_name == bc.concept_name
            and c.synonyms == bc.synonyms
            and all(b in c.table_bindings for b in bc.table_bindings)
        )
        bmaps = {m.standard_uri: m for m in bc.external_mappings} if bc else {}
        nmaps: list[ExternalMapping] = []
        for m in c.external_mappings:
            pm = bmaps.get(m.standard_uri)
            if pm is not None and m == pm:
                nmaps.append(m if id_ok else rescore_mapping(c, m, matcher, clear_receipt=True))
            elif m.grounding_receipt_id is not None:
                verify_grounding_receipt_binding(
                    m,
                    c,
                    actor="human",
                    receipts_by_id=receipts_by_id,
                    table_fp_map=fp_map,
                )
                nmaps.append(m)
            else:
                nmaps.append(rescore_mapping(c, m, matcher, clear_receipt=True))
        upd.append(c.model_copy(update={"external_mappings": nmaps}))
    return candidate.model_copy(update={"concepts": upd})


class ResponseBackedMatcher:
    """Minimal KnowledgeSource adapter preserving calibrated GroundingResponse scores."""

    def __init__(self, response: GroundingResponse) -> None:
        self._meta = KnowledgeSourceMetadata(
            source_id=response.knowledge_source_id,
            version=response.knowledge_source_version,
            sha256=response.knowledge_source_sha256,
            anchor_entry_kinds=frozenset(),
            origin_kind="reference_standard",
        )
        self._items: dict[str, KnowledgeItem] = {}
        self._scores: dict[str, Decimal] = {}
        for tbl in response.tables:
            for anc in tbl.inferred_table_anchors:
                self._items.setdefault(
                    anc.entry_id,
                    KnowledgeItem(
                        entry_id=anc.entry_id,
                        label=anc.label,
                        entry_kind="glossary_term",
                        definition=anc.label,
                    ),
                )
                conf = anc.to_quantized_confidence()
                if conf > self._scores.get(anc.entry_id, Decimal("0.0000")):
                    self._scores[anc.entry_id] = conf
            for col in tbl.columns:
                for ch in col.choices:
                    self._items.setdefault(
                        ch.entry_id,
                        KnowledgeItem(
                            entry_id=ch.entry_id,
                            label=ch.label,
                            entry_kind=ch.entry_kind,
                            definition=ch.label,
                            semantic_context=ch.semantic_context,
                        ),
                    )
                    conf = ch.to_quantized_confidence()
                    if conf > self._scores.get(ch.entry_id, Decimal("0.0000")):
                        self._scores[ch.entry_id] = conf

    @property
    def metadata(self) -> KnowledgeSourceMetadata:
        return self._meta

    @property
    def calibration_params(self) -> CalibrationParams | None:
        return None

    def expand_query_terms(
        self, tokens: Sequence[str], *, context_text: str | None = None
    ) -> list[str]:
        _ = context_text
        return list(tokens)

    def recall_by_text(
        self, query: str, *, entry_kinds: Any = None, top_k: int = 25
    ) -> list[RecallHit]:
        _ = (query, entry_kinds, top_k)
        return []

    def match_values_or_mentions(
        self,
        surface_forms: Sequence[str],
        *,
        pii_tags: Sequence[str] = (),
        context_hint: str | None = None,
        structural_patterns: Any = None,
    ) -> list[RecallHit]:
        _ = (surface_forms, pii_tags, context_hint, structural_patterns)
        return []

    def get_item(self, entry_id: str) -> KnowledgeItem | None:
        return self._items.get(entry_id)

    def get_ancestors(self, entry_id: str, *, max_depth: int = 8) -> list[str]:
        _ = (entry_id, max_depth)
        return []

    def evaluate_structured_candidates(
        self,
        column: ColumnEvidence,
        profile: InferredValueProfile,
        candidates: Sequence[RecallHit],
        *,
        table_context: TableReasoningContext | None = None,
    ) -> list[BackendReasoningResult]:
        _ = (column, profile, candidates, table_context)
        return []

    def score(self, query: str, entry_id: str) -> Decimal:
        _ = query
        return self._scores.get(entry_id, Decimal("0.0000"))

    def vocabulary_terms(self) -> tuple[str, ...]:
        """Return deduplicated surface terms exposed by the response items."""
        return tuple(sorted({it.label for it in self._items.values() if it.label}))


def resolve_stateless_matcher(
    response: GroundingResponse | None,
    *,
    glossary_bytes: bytes | None,
    has_glossary: bool = False,
    fibo_pack_path: Path | None,
) -> ConceptMatcher:
    """Resolve ConceptMatcher for stateless projection from response, glossary, or FIBO pack."""
    if response is not None and (
        has_glossary or glossary_bytes is not None or response.knowledge_source_id != "fibo"
    ):
        return ResponseBackedMatcher(response)
    if glossary_bytes is not None:
        return GlossaryKnowledgeSource(
            glossary_bytes=glossary_bytes,
            source_id="glossary",
            approval_state="approved",
            origin_kind="reference_standard",
        )
    return (
        FiboPackQueryAdapter(pack_path=fibo_pack_path)
        if fibo_pack_path is not None
        else FiboPackQueryAdapter()
    )


__all__ = [
    "ConceptMatcher",
    "ResponseBackedMatcher",
    "matcher_replaces_uris",
    "reconcile_yaml_ontology",
    "rescore_concept",
    "rescore_mapping",
    "resolve_matcher_pack_sha256",
    "resolve_stateless_matcher",
    "verify_grounding_receipt_binding",
]

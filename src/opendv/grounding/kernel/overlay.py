"""Multi-wave OverlayKnowledgeSource folding Wave-1 Graph A entries over a base source."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from decimal import Decimal
from typing import Final

from opendv.grounding.kernel._project_source import ProjectGraphASource, dedupe_str_list
from opendv.grounding.spi import DenseEmbedderPort, KnowledgeSource
from opendv.models.grounding import (
    ColumnEvidence,
    InferredValueProfile,
    TableAnchorCandidate,
)
from opendv.models.grounding_spi import (
    BackendReasoningResult,
    CalibrationParams,
    KnowledgeItem,
    KnowledgeSourceMetadata,
    RecallHit,
    TableReasoningContext,
)
from opendv.models.ontology import GraphAOntology
from opendv.models.project import ConceptMemorySpec, DiscoveryMode

_PINNED_MIN_SCORE: Final[Decimal] = Decimal("0.9200")
_ONE_DEC: Final[Decimal] = Decimal("1.0000")
_ZERO_DEC: Final[Decimal] = Decimal("0.0000")


def _call_dense(src: object, query: str, entry_id: str) -> float | None:
    fn = getattr(src, "dense_score", None)
    if not callable(fn):
        return None
    res = fn(query, entry_id)
    return float(res) if res is not None else None


def _merge_ontologies(
    base: GraphAOntology | None,
    extra: GraphAOntology | None,
) -> GraphAOntology | None:
    if base is None:
        return extra
    if extra is None:
        return base
    concepts = {c.concept_uri: c for c in base.concepts}
    for concept in extra.concepts:
        concepts[concept.concept_uri] = concept
    rels = {r.relationship_uri: r for r in base.relationships}
    for rel in extra.relationships:
        rels[rel.relationship_uri] = rel
    enums = {e.enum_uri: e for e in base.enumerations}
    for enum in extra.enumerations:
        enums[enum.enum_uri] = enum
    return base.model_copy(
        update={
            "concepts": list(concepts.values()),
            "relationships": list(rels.values()),
            "enumerations": list(enums.values()),
        }
    )


class OverlayKnowledgeSource:
    """Composite KnowledgeSource folding Wave-1 Graph A entries over a base source."""

    def __init__(
        self,
        base_source: KnowledgeSource,
        project_source: ProjectGraphASource | None = None,
        *,
        ontology: GraphAOntology | None = None,
        in_run_ontology: GraphAOntology | None = None,
        concept_memory: Sequence[ConceptMemorySpec] = (),
        steward_answers: Mapping[str, str] | Sequence[str] | None = None,
        discovery_mode: DiscoveryMode = "incremental_new",
        dense_embedder: DenseEmbedderPort | None = None,
    ) -> None:
        self.base_source = base_source
        has_in_run = in_run_ontology is not None
        if project_source is not None:
            self.project_source = project_source
        elif discovery_mode == "full_rebuild":
            self.project_source = ProjectGraphASource(
                ontology=in_run_ontology,
                concept_memory=(),
                steward_answers=None,
                dense_embedder=dense_embedder,
            )
        else:
            self.project_source = ProjectGraphASource(
                ontology=_merge_ontologies(ontology, in_run_ontology),
                concept_memory=concept_memory,
                steward_answers=steward_answers,
                dense_embedder=dense_embedder,
            )
        self.discovery_mode = discovery_mode
        self.is_bypassed: bool = discovery_mode == "full_rebuild" and not has_in_run

    @property
    def metadata(self) -> KnowledgeSourceMetadata:
        """Return base source metadata combined with project anchor kinds when active."""
        base_meta = self.base_source.metadata
        if self.is_bypassed:
            return base_meta
        return KnowledgeSourceMetadata(
            source_id=base_meta.source_id,
            version=base_meta.version,
            sha256=base_meta.sha256,
            anchor_entry_kinds=(
                base_meta.anchor_entry_kinds | self.project_source.metadata.anchor_entry_kinds
            ),
            origin_kind=base_meta.origin_kind,
        )

    @property
    def calibration_params(self) -> CalibrationParams | None:
        """Delegate calibration_params to base_source."""
        return self.base_source.calibration_params

    @property
    def steward_notes(self) -> tuple[str, ...]:
        """Return normalized free-text steward answers from the project source."""
        return () if self.is_bypassed else self.project_source.steward_notes

    @property
    def glossary_labels(self) -> frozenset[str]:
        """Forward active glossary labels when exposed by base_source."""
        labels: object = getattr(self.base_source, "glossary_labels", frozenset())
        if isinstance(labels, frozenset):
            return labels
        if isinstance(labels, Sequence | set) and not isinstance(labels, str | bytes):
            return frozenset(str(lbl) for lbl in labels)
        return frozenset()

    def expand_query_terms(
        self,
        tokens: Sequence[str],
        *,
        context_text: str | None = None,
    ) -> list[str]:
        """Combine query expansions from project_source and base_source."""
        if self.is_bypassed:
            return self.base_source.expand_query_terms(tokens, context_text=context_text)
        proj_exp = self.project_source.expand_query_terms(tokens, context_text=context_text)
        base_exp = self.base_source.expand_query_terms(tokens, context_text=context_text)
        return dedupe_str_list([*proj_exp, *base_exp])

    def _fold_and_merge_hits(
        self,
        proj_hits: Sequence[RecallHit],
        base_hits: Sequence[RecallHit],
        *,
        top_k: int = 25,
    ) -> list[RecallHit]:
        merged: dict[str, RecallHit] = {}
        std_to_proj = self.project_source.standard_to_project_uri
        base_is_draft = self.base_source.metadata.origin_kind == "draft_glossary"

        for hit in base_hits:
            if self.project_source.is_muted(hit.entry_id, hit.label):
                continue
            folded_id = std_to_proj.get(hit.entry_id, hit.entry_id)
            if self.project_source.is_muted(folded_id, hit.label):
                continue
            if folded_id != hit.entry_id:
                proj_item = self.project_source.get_item(folded_id)
                folded = RecallHit(
                    entry_id=folded_id,
                    label=proj_item.label if proj_item else hit.label,
                    entry_kind=proj_item.entry_kind if proj_item else hit.entry_kind,
                    raw_score=hit.raw_score,
                    origin_source_id=self.project_source.metadata.source_id,
                    origin_kind="project_graph_a",
                )
            else:
                folded = hit
            if self.project_source.is_muted(folded.entry_id, folded.label):
                continue
            if folded.entry_id in self.project_source.pinned_reference_uris:
                pinned_origin = (
                    "draft_glossary"
                    if (folded.origin_kind == "draft_glossary" or base_is_draft)
                    else "reference_standard"
                )
                folded = folded.model_copy(
                    update={
                        "origin_kind": pinned_origin,
                        "raw_score": min(_ONE_DEC, max(folded.raw_score, _PINNED_MIN_SCORE)),
                    }
                )
            elif folded.entry_id in self.project_source.pinned_project_terms:
                folded = folded.model_copy(
                    update={"raw_score": min(_ONE_DEC, max(folded.raw_score, _PINNED_MIN_SCORE))}
                )
            prev = merged.get(folded.entry_id)
            if prev is None or folded.raw_score > prev.raw_score:
                merged[folded.entry_id] = folded

        for hit in proj_hits:
            if self.project_source.is_muted(hit.entry_id, hit.label):
                continue
            adjusted = hit
            is_uncommitted_pin = hit.entry_id in self.project_source.pinned_reference_uris
            pin_origin = (
                "draft_glossary"
                if (hit.origin_kind == "draft_glossary" or base_is_draft)
                else "reference_standard"
            )
            if is_uncommitted_pin:
                base_item = self.base_source.get_item(hit.entry_id)
                adjusted = hit.model_copy(
                    update={
                        "label": base_item.label if base_item else hit.label,
                        "entry_kind": base_item.entry_kind if base_item else hit.entry_kind,
                        "origin_kind": pin_origin,
                    }
                )
            prev = merged.get(adjusted.entry_id)
            if prev is None:
                merged[adjusted.entry_id] = adjusted
            else:
                best_score = max(prev.raw_score, adjusted.raw_score)
                resolved_origin = pin_origin if is_uncommitted_pin else adjusted.origin_kind
                if prev.origin_kind == "draft_glossary" and resolved_origin == "reference_standard":
                    resolved_origin = "draft_glossary"
                merged[adjusted.entry_id] = prev.model_copy(
                    update={"raw_score": best_score, "origin_kind": resolved_origin}
                )

        ordered = sorted(merged.values(), key=lambda h: (-h.raw_score, h.entry_id))
        return ordered[:top_k]

    def recall_by_text(
        self,
        query: str,
        *,
        entry_kinds: AbstractSet[str] | None = None,
        top_k: int = 25,
    ) -> list[RecallHit]:
        """Recall merged and Wave-1-folded hits across project_source and base_source."""
        if self.is_bypassed:
            return self.base_source.recall_by_text(query, entry_kinds=entry_kinds, top_k=top_k)
        proj_hits = self.project_source.recall_by_text(
            query, entry_kinds=entry_kinds, top_k=max(top_k, 25)
        )
        base_hits = self.base_source.recall_by_text(
            query, entry_kinds=entry_kinds, top_k=max(top_k * 2, 25)
        )
        return self._fold_and_merge_hits(proj_hits, base_hits, top_k=top_k)

    def match_values_or_mentions(
        self,
        surface_forms: Sequence[str],
        *,
        pii_tags: Sequence[str] = (),
        context_hint: str | None = None,
        structural_patterns: Mapping[str, float] | None = None,
    ) -> list[RecallHit]:
        """Match surface values across project_source and base_source with Wave-1 folding."""
        if self.is_bypassed:
            return self.base_source.match_values_or_mentions(
                surface_forms,
                pii_tags=pii_tags,
                context_hint=context_hint,
                structural_patterns=structural_patterns,
            )
        proj_hits = self.project_source.match_values_or_mentions(
            surface_forms,
            pii_tags=pii_tags,
            context_hint=context_hint,
            structural_patterns=structural_patterns,
        )
        base_hits = self.base_source.match_values_or_mentions(
            surface_forms,
            pii_tags=pii_tags,
            context_hint=context_hint,
            structural_patterns=structural_patterns,
        )
        return self._fold_and_merge_hits(proj_hits, base_hits, top_k=25)

    def get_item(self, entry_id: str) -> KnowledgeItem | None:
        """Fetch project item enriched with mapped base_source item details, or base item."""
        if self.is_bypassed:
            return self.base_source.get_item(entry_id)
        proj_item = self.project_source.get_item(entry_id)
        if proj_item is None:
            base_item = self.base_source.get_item(entry_id)
            base_label = base_item.label if base_item is not None else ""
            if self.project_source.is_muted(entry_id, base_label):
                return None
            mapped_proj = self.project_source.standard_to_project_uri.get(entry_id)
            if mapped_proj is not None:
                mapped_item = self.project_source.get_item(mapped_proj)
                if mapped_item is not None and self.project_source.is_muted(
                    mapped_proj, mapped_item.label
                ):
                    return None
            return base_item
        if self.project_source.is_muted(entry_id, proj_item.label):
            return None

        mapped_stds = self.project_source.project_to_standard_uris.get(entry_id, ())
        for std_uri in mapped_stds:
            base_item = self.base_source.get_item(std_uri)
            if base_item is not None:
                return proj_item.model_copy(
                    update={
                        "aliases": dedupe_str_list([*proj_item.aliases, *base_item.aliases]),
                        "parent_ids": dedupe_str_list(
                            [*proj_item.parent_ids, *base_item.parent_ids]
                        ),
                        "replaces_uris": dedupe_str_list(
                            [*proj_item.replaces_uris, *base_item.replaces_uris]
                        ),
                    }
                )
        return proj_item

    def get_ancestors(self, entry_id: str, *, max_depth: int = 8) -> list[str]:
        """Combine project-ontology ancestors and mapped base-source ancestors."""
        if self.is_bypassed:
            return self.base_source.get_ancestors(entry_id, max_depth=max_depth)
        combined: list[str] = []
        combined.extend(self.project_source.get_ancestors(entry_id, max_depth=max_depth))
        for std_uri in self.project_source.project_to_standard_uris.get(entry_id, ()):
            combined.append(std_uri)
            combined.extend(self.base_source.get_ancestors(std_uri, max_depth=max_depth))
        combined.extend(self.base_source.get_ancestors(entry_id, max_depth=max_depth))
        deduped = [a for a in dedupe_str_list(combined) if a != entry_id]
        return deduped[:max_depth]

    def _translate_table_context(
        self,
        table_context: TableReasoningContext | None,
    ) -> TableReasoningContext | None:
        if table_context is None:
            return None
        proj_to_std = self.project_source.project_to_standard_uris
        base_is_draft = self.base_source.metadata.origin_kind == "draft_glossary"
        expanded_anchors: list[TableAnchorCandidate] = []
        seen_anchor_ids: set[str] = set()
        for anchor in table_context.anchor_hypotheses:
            if anchor.entry_id not in seen_anchor_ids:
                expanded_anchors.append(anchor)
                seen_anchor_ids.add(anchor.entry_id)
            for std_uri in proj_to_std.get(anchor.entry_id, ()):
                if std_uri not in seen_anchor_ids:
                    anchor_origin = (
                        "draft_glossary"
                        if (anchor.origin_kind == "draft_glossary" or base_is_draft)
                        else "reference_standard"
                    )
                    expanded_anchors.append(
                        anchor.model_copy(
                            update={
                                "entry_id": std_uri,
                                "origin_kind": anchor_origin,
                            }
                        )
                    )
                    seen_anchor_ids.add(std_uri)

        translated_fks: dict[str, str] = {}
        for col_name, target_uri in table_context.fk_targets.items():
            std_list = proj_to_std.get(target_uri, ())
            translated_fks[col_name] = std_list[0] if std_list else target_uri

        return table_context.model_copy(
            update={
                "anchor_hypotheses": expanded_anchors,
                "fk_targets": translated_fks,
            }
        )

    def evaluate_structured_candidates(
        self,
        column: ColumnEvidence,
        profile: InferredValueProfile,
        candidates: Sequence[RecallHit],
        *,
        table_context: TableReasoningContext | None = None,
    ) -> list[BackendReasoningResult]:
        """Evaluate candidates by forwarding Wave-1 mapped URIs to base_source."""
        if self.is_bypassed:
            return self.base_source.evaluate_structured_candidates(
                column, profile, candidates, table_context=table_context
            )

        translated_ctx = self._translate_table_context(table_context)
        proj_to_std = self.project_source.project_to_standard_uris
        base_is_draft = self.base_source.metadata.origin_kind == "draft_glossary"

        base_query_hits: list[RecallHit] = []
        std_to_orig_ids: dict[str, list[str]] = {}
        for hit in candidates:
            mapped_stds = proj_to_std.get(hit.entry_id, ())
            if mapped_stds:
                for std_uri in mapped_stds:
                    std_to_orig_ids.setdefault(std_uri, []).append(hit.entry_id)
                    eval_origin = (
                        "draft_glossary"
                        if (hit.origin_kind == "draft_glossary" or base_is_draft)
                        else "reference_standard"
                    )
                    base_query_hits.append(
                        hit.model_copy(
                            update={
                                "entry_id": std_uri,
                                "origin_kind": eval_origin,
                            }
                        )
                    )
            else:
                base_query_hits.append(hit)

        base_results = self.base_source.evaluate_structured_candidates(
            column, profile, base_query_hits, table_context=translated_ctx
        )
        proj_results = self.project_source.evaluate_structured_candidates(
            column, profile, candidates, table_context=table_context
        )

        by_entry: dict[str, BackendReasoningResult] = {res.entry_id: res for res in proj_results}
        for b_res in base_results:
            target_ids = std_to_orig_ids.get(b_res.entry_id, [b_res.entry_id])
            for orig_id in target_ids:
                existing = by_entry.get(orig_id)
                if existing is None:
                    by_entry[orig_id] = b_res.model_copy(update={"entry_id": orig_id})
                else:
                    merged_ctx = b_res.semantic_context or existing.semantic_context
                    by_entry[orig_id] = b_res.model_copy(
                        update={
                            "entry_id": orig_id,
                            "hard_veto": existing.hard_veto or b_res.hard_veto,
                            "semantic_context": merged_ctx,
                        }
                    )

        return [by_entry[h.entry_id] for h in candidates if h.entry_id in by_entry]

    def _is_entry_muted(self, entry_id: str) -> bool:
        item = self.project_source.get_item(entry_id)
        if item is not None and self.project_source.is_muted(entry_id, item.label):
            return True
        base_item = self.base_source.get_item(entry_id)
        base_label = base_item.label if base_item is not None else ""
        if self.project_source.is_muted(entry_id, base_label):
            return True
        mapped_proj = self.project_source.standard_to_project_uri.get(entry_id)
        if mapped_proj is not None:
            mapped_item = self.project_source.get_item(mapped_proj)
            if mapped_item is not None and self.project_source.is_muted(
                mapped_proj, mapped_item.label
            ):
                return True
        return False

    def score(self, query: str, entry_id: str) -> Decimal:
        """Return max normalized score across project_source and mapped base_source entries."""
        if self.is_bypassed:
            return self.base_source.score(query, entry_id)
        if self._is_entry_muted(entry_id):
            return _ZERO_DEC
        scores = [
            self.project_source.score(query, entry_id),
            self.base_source.score(query, entry_id),
        ]
        for std_uri in self.project_source.project_to_standard_uris.get(entry_id, ()):
            scores.append(self.base_source.score(query, std_uri))
        return max(scores)

    @property
    def has_dense_embedder(self) -> bool:
        """Return True if base_source or active project_source has a dense embedder."""
        return bool(
            getattr(self.base_source, "has_dense_embedder", False)
            or (
                not self.is_bypassed
                and getattr(self.project_source, "has_dense_embedder", False)
            )
        )

    def dense_score(self, query: str, entry_id: str) -> float | None:
        """Return max dense cosine score across project_source and mapped base_source entries."""
        if self.is_bypassed:
            return _call_dense(self.base_source, query, entry_id)
        if self._is_entry_muted(entry_id):
            return None
        scores: list[float] = []
        for src, eid in (
            (self.project_source, entry_id),
            (self.base_source, entry_id),
            *(
                (self.base_source, std_uri)
                for std_uri in self.project_source.project_to_standard_uris.get(entry_id, ())
            ),
        ):
            if (val := _call_dense(src, query, eid)) is not None:
                scores.append(val)
        return max(scores) if scores else None

    def resolve_entry_source(self, entry_id: str) -> KnowledgeSourceMetadata | None:
        """Resolve owning child metadata checking base_source recursively before project_source."""
        sources: tuple[KnowledgeSource, ...] = (
            (self.base_source,) if self.is_bypassed else (self.base_source, self.project_source)
        )
        for src in sources:
            resolver = getattr(src, "resolve_entry_source", None)
            if callable(resolver):
                resolved = resolver(entry_id)
                if isinstance(resolved, KnowledgeSourceMetadata):
                    return resolved
            elif src.get_item(entry_id) is not None:
                return src.metadata
        return None

    def vocabulary_terms(self) -> tuple[str, ...]:
        """Return unmuted union of project and base vocabulary surface terms."""
        base_terms = self.base_source.vocabulary_terms()
        if self.is_bypassed:
            return base_terms
        seen: dict[str, None] = dict.fromkeys(self.project_source.vocabulary_terms())
        for term in base_terms:
            if not self.project_source.is_muted("", term):
                seen.setdefault(term, None)
        return tuple(seen)


__all__ = [
    "OverlayKnowledgeSource",
    "ProjectGraphASource",
]

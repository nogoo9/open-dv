"""Layer-2a Module 1B synchronous unstructured document grounding engine."""

from __future__ import annotations

import re
from collections.abc import Sequence

from opendv.grounding.spi import KnowledgeSource
from opendv.grounding.unstructured.extract import (
    ExtractedMention,
    ExtractedTable,
    extract_document_candidates,
)
from opendv.models.grounding import (
    CandidateMapping,
    CandidatePredicate,
    ConfidenceInterval,
    DocumentGroundingResult,
    DocumentMentionGroundingResult,
    DocumentTableGroundingResult,
    EvidenceContribution,
    SelectionStatus,
    SemanticContext,
)
from opendv.models.grounding_spi import (
    DocumentCalibrationParams,
    DocumentGroundingInput,
    KnowledgeItem,
    RecallHit,
)

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _tok_set(text: str) -> set[str]:
    return set(_TOKEN_RE.findall(text.casefold()))


def _clamp01(val: float) -> float:
    return max(0.0, min(1.0, round(val, 6)))


def _pascalcased_label(raw: str) -> str | None:
    parts = [p for p in _TOKEN_RE.findall(raw) if p]
    if not parts:
        return None
    return "".join(p[:1].upper() + p[1:] for p in parts[:5])


class UnstructuredGroundingEngine:
    """Synchronous Layer-2a engine grounding document mentions and embedded tables."""

    def __init__(self, source: KnowledgeSource) -> None:
        self._source = source
        self._vocab: frozenset[str] = frozenset(source.vocabulary_terms())

    def _score_query_candidates(
        self,
        query: str,
        context_text: str,
        corroborations: int,
        cal: DocumentCalibrationParams,
        *,
        max_choices: int,
        ci_level: float,
    ) -> tuple[SelectionStatus, list[CandidateMapping]]:
        hits = self._source.recall_by_text(
            query,
            entry_kinds=frozenset({"class", "glossary_term"}),
            top_k=max(max_choices * 3, 10),
        )
        return self._rank_and_calibrate(
            hits,
            context_text,
            corroborations,
            cal,
            max_choices=max_choices,
            ci_level=ci_level,
        )

    def _rank_and_calibrate(
        self,
        hits: Sequence[RecallHit],
        context_text: str,
        corroborations: int,
        cal: DocumentCalibrationParams,
        *,
        max_choices: int,
        ci_level: float,
    ) -> tuple[SelectionStatus, list[CandidateMapping]]:
        if not hits:
            return "NO_MATCH", []
        ctx_tokens = _tok_set(context_text)
        scored_rows: list[tuple[float, float, float, RecallHit, KnowledgeItem | None]] = []
        for hit in hits:
            item = self._source.get_item(hit.entry_id)
            s_lex = float(hit.raw_score)
            item_tokens: set[str] = _tok_set(hit.label)
            if item is not None:
                item_tokens |= _tok_set(item.definition)
                for alias in item.aliases:
                    item_tokens |= _tok_set(alias)
            union_sz = len(ctx_tokens | item_tokens)
            s_ctx = (len(ctx_tokens & item_tokens) / union_sz) if (ctx_tokens and union_sz) else 0.0
            pre_score = (cal.w_lex * s_lex) + (cal.w_ctx * s_ctx)
            scored_rows.append((pre_score, s_lex, s_ctx, hit, item))

        scored_rows.sort(key=lambda r: (-r[0], -r[1], r[3].entry_id))
        top_pre, s_1, _, top_hit, _ = scored_rows[0]
        top_norm_label = " ".join(top_hit.label.split()).casefold()

        distinct_rows = [
            row
            for row in scored_rows[1:]
            if " ".join(row[3].label.split()).casefold() != top_norm_label
        ]
        s_alt = max((row[1] for row in distinct_rows), default=0.0)
        tied_distinct = any(abs(row[0] - top_pre) <= 1e-9 for row in distinct_rows)
        margin_1 = max(0.0, s_1 - s_alt)
        s_corr = min(1.0, max(0, corroborations - 1) / 2.0)

        mappings: list[CandidateMapping] = []
        for idx, (_, s_i, s_ctx_i, hit, item) in enumerate(scored_rows[:max_choices]):
            margin_i = margin_1 if idx == 0 else 0.0
            point = _clamp01(
                (cal.w_lex * s_i)
                + (cal.w_ctx * s_ctx_i)
                + (cal.w_corr * s_corr)
                + (cal.w_margin * margin_i)
            )
            half_w = max(
                0.05,
                cal.base_half_width
                - (cal.corroboration_shrink * min(3, max(0, corroborations - 1)))
                - (0.05 if margin_i >= 0.25 else 0.0),
            )
            lower = _clamp01(point - half_w)
            upper = _clamp01(point + half_w)
            pred: CandidatePredicate = "skos:relatedMatch"
            if (
                not (idx == 0 and tied_distinct)
                and point >= cal.matched_point_min
                and lower >= cal.matched_lower_min
            ):
                pred = (
                    "skos:exactMatch"
                    if point >= cal.exact_threshold and margin_i >= cal.exact_margin_min
                    else "skos:closeMatch"
                )
            sem_ctx = item.semantic_context if item is not None else SemanticContext()
            mappings.append(
                CandidateMapping(
                    rank=idx + 1,
                    entry_id=hit.entry_id,
                    label=hit.label,
                    entry_kind=hit.entry_kind,
                    origin_kind=hit.origin_kind,
                    confidence=ConfidenceInterval(
                        point=point,
                        lower=lower,
                        upper=upper,
                        level=ci_level,
                        calibration_mode="document_evidence",
                    ),
                    suggested_predicate=pred,
                    semantic_context=sem_ctx,
                    replaces_uris=list(item.replaces_uris) if item is not None else [],
                    evidence_contributions=[
                        EvidenceContribution(
                            channel="lex",
                            score=s_i,
                            weight=cal.w_lex,
                            detail=f"BM25/lexical recall ({hit.origin_source_id})",
                        ),
                        EvidenceContribution(
                            channel="ctx",
                            score=s_ctx_i,
                            weight=cal.w_ctx,
                            detail="Local context overlap",
                        ),
                        EvidenceContribution(
                            channel="corr",
                            score=s_corr,
                            weight=cal.w_corr,
                            detail=f"{corroborations} distinct section corroborations",
                        ),
                        EvidenceContribution(
                            channel="margin",
                            score=margin_i,
                            weight=cal.w_margin,
                            detail="Distinct-label rank margin",
                        ),
                    ],
                )
            )

        top_ci = mappings[0].confidence
        if (
            not tied_distinct
            and top_ci.point >= cal.matched_point_min
            and top_ci.lower >= cal.matched_lower_min
        ):
            status: SelectionStatus = "MATCHED"
        elif top_ci.point >= cal.ambiguous_point_min:
            status = "AMBIGUOUS"
        else:
            status = "NO_MATCH"
        return status, mappings

    def _ground_mentions(
        self,
        extracted: Sequence[ExtractedMention],
        cal: DocumentCalibrationParams,
        *,
        max_choices: int,
        ci_level: float,
    ) -> list[DocumentMentionGroundingResult]:
        groups: dict[str, list[ExtractedMention]] = {}
        for m in extracted:
            groups.setdefault(" ".join(m.surface_form.split()).casefold(), []).append(m)

        results: list[DocumentMentionGroundingResult] = []
        for items in groups.values():
            best = next((m for m in items if m.is_structural_anchor), items[0])
            sections = len({m.section_key for m in items})
            status, choices = self._score_query_candidates(
                best.surface_form,
                best.context_text,
                sections,
                cal,
                max_choices=max_choices,
                ci_level=ci_level,
            )
            existing_uri: str | None = None
            if (
                choices
                and choices[0].origin_kind == "project_graph_a"
                and status in ("MATCHED", "AMBIGUOUS")
            ):
                existing_uri = choices[0].entry_id
                is_scen04 = False
            else:
                is_scen04 = best.is_structural_anchor or sections >= cal.scen04_body_min_occurrences
            top_label = choices[0].label if choices else "no standard candidate"
            results.append(
                DocumentMentionGroundingResult(
                    status=status,
                    surface_form=best.surface_form,
                    section_heading_path=list(best.section_heading_path),
                    corroborating_occurrences=sections,
                    choices=choices,
                    citation=best.citation,
                    existing_concept_uri=existing_uri,
                    is_scen04_candidate=is_scen04,
                    steward_summary=f"{best.surface_form}: {status} ({top_label})",
                )
            )
        return results

    def _ground_tables(
        self,
        extracted: Sequence[ExtractedTable],
        cal: DocumentCalibrationParams,
        *,
        max_choices: int,
        ci_level: float,
    ) -> list[DocumentTableGroundingResult]:
        results: list[DocumentTableGroundingResult] = []
        for tbl in extracted:
            if tbl.table_caption:
                status, choices = self._score_query_candidates(
                    tbl.table_caption,
                    " ".join(tbl.headers),
                    1,
                    cal,
                    max_choices=max_choices,
                    ci_level=ci_level,
                )
            else:
                best_hits_by_id: dict[str, RecallHit] = {}
                for hdr in tbl.headers[:8]:
                    for hit in self._source.recall_by_text(
                        hdr,
                        entry_kinds=frozenset({"class", "glossary_term"}),
                        top_k=max(max_choices * 2, 6),
                    ):
                        prev = best_hits_by_id.get(hit.entry_id)
                        if prev is None or hit.raw_score > prev.raw_score:
                            best_hits_by_id[hit.entry_id] = hit
                ordered = sorted(best_hits_by_id.values(), key=lambda h: (-h.raw_score, h.entry_id))
                status, choices = self._rank_and_calibrate(
                    ordered[: max(max_choices * 3, 10)],
                    tbl.context_text,
                    1,
                    cal,
                    max_choices=max_choices,
                    ci_level=ci_level,
                )

            existing_uri: str | None = None
            if (
                choices
                and choices[0].origin_kind == "project_graph_a"
                and status in ("MATCHED", "AMBIGUOUS")
            ):
                existing_uri = choices[0].entry_id
                is_scen04 = False
            else:
                is_scen04 = True
            fallback_hdr = " ".join(tbl.headers[:2])
            suggested_name = _pascalcased_label(
                tbl.table_caption or (choices[0].label if choices else "") or fallback_hdr
            )
            results.append(
                DocumentTableGroundingResult(
                    status=status,
                    existing_concept_uri=existing_uri,
                    is_scen04_candidate=is_scen04,
                    table_caption=tbl.table_caption,
                    headers=list(tbl.headers),
                    concept_choices=choices,
                    suggested_concept_name=suggested_name,
                    citation=tbl.citation,
                )
            )
        return results

    def ground(
        self,
        documents: Sequence[DocumentGroundingInput],
        *,
        max_choices: int = 3,
        ci_level: float = 0.90,
        calibration: DocumentCalibrationParams | None = None,
    ) -> list[DocumentGroundingResult]:
        """Ground candidate mentions and embedded tables synchronously for all documents."""
        cal = calibration or DocumentCalibrationParams()
        outputs: list[DocumentGroundingResult] = []
        for doc_in in documents:
            readiness, unapproved, ext_mentions, ext_tables = extract_document_candidates(
                doc_in, self._vocab, cal
            )
            mentions = self._ground_mentions(
                ext_mentions, cal, max_choices=max_choices, ci_level=ci_level
            )
            tables = self._ground_tables(
                ext_tables, cal, max_choices=max_choices, ci_level=ci_level
            )
            outputs.append(
                DocumentGroundingResult(
                    doc_id=doc_in.doc_id,
                    filename=doc_in.filename,
                    readiness_status=readiness,
                    unapproved_scan_pages=unapproved,
                    mentions=mentions,
                    embedded_tables=tables,
                )
            )
        return outputs


__all__ = ["UnstructuredGroundingEngine"]

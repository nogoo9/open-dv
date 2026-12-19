"""Layer-4 conformance knowledge overlay, top-5 Hub reconciliation, and bulk Steward holds."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from decimal import Decimal

from opendv.grounding.kernel._lexical_config import load_conformance_hold_threshold
from opendv.grounding.kernel.calibration import CandidateChannelInputs, select_and_calibrate
from opendv.grounding.spi import KnowledgeSource
from opendv.grounding.structured import steward_context as sc
from opendv.grounding.structured._stage1_recall import (
    ConformanceHubCandidate,
    build_conformance_knowledge_items,
    collect_active_conformance_contracts,
    rank_conformance_hub_candidates,
    recall_conformance_hits,
)
from opendv.grounding.structured.engine import ColumnGroundingEngine, ColumnSymbolicDraft
from opendv.models import grounding as gm
from opendv.models.conformance import (
    EnterpriseConformancePack,
    LogicalPortContractSpec,
    MountedEntityContractSpec,
)
from opendv.models.diagnostics import ClarificationQuestion
from opendv.models.grounding_spi import (
    BackendReasoningResult,
    CalibrationParams,
    KnowledgeItem,
    KnowledgeSourceMetadata,
    RecallHit,
    RerankColumnPacket,
    TableReasoningContext,
)
from opendv.models.json_hasher import sha256_jcs
from opendv.service._guided_conformance import (
    CONFORMANCE_FALLBACK_TEMPLATES,
    CONFORMANCE_HOLD_OPTIONS,
)
from opendv.service._guided_errors import contains_forbidden_jargon, safe_entity_label


class _ConformanceOverlaySource:
    """KnowledgeSource wrapper surfacing active Enterprise Hubs and Logical Ports."""

    def __init__(
        self,
        base_source: KnowledgeSource,
        *,
        conformance_pack: EnterpriseConformancePack | None = None,
        mounted_contracts: Sequence[MountedEntityContractSpec] = (),
        logical_ports: Sequence[LogicalPortContractSpec] = (),
    ) -> None:
        self._base = base_source
        self._conf_items: dict[str, KnowledgeItem] = build_conformance_knowledge_items(
            conformance_pack, mounted_contracts, logical_ports
        )
        base_meta = base_source.metadata
        digest = sha256_jcs(
            [base_meta.sha256, sorted(self._conf_items.keys())]
        )
        self._meta = KnowledgeSourceMetadata(
            source_id=base_meta.source_id,
            version=base_meta.version,
            sha256=digest,
            anchor_entry_kinds=(
                base_meta.anchor_entry_kinds
                | (frozenset({"glossary_term"}) if self._conf_items else frozenset())
            ),
            origin_kind=base_meta.origin_kind,
        )

    @property
    def metadata(self) -> KnowledgeSourceMetadata:
        return self._meta

    @property
    def calibration_params(self) -> CalibrationParams | None:
        return self._base.calibration_params

    @property
    def glossary_labels(self) -> frozenset[str]:
        raw_lbls: object = getattr(self._base, "glossary_labels", frozenset())
        base_lbls: frozenset[str] = (
            frozenset(str(x) for x in raw_lbls)
            if isinstance(raw_lbls, Sequence | AbstractSet)
            and not isinstance(raw_lbls, str | bytes)
            else frozenset()
        )
        extra = {it.label for it in self._conf_items.values() if it.label}
        return base_lbls | frozenset(extra)

    @property
    def steward_notes(self) -> tuple[str, ...]:
        notes = getattr(self._base, "steward_notes", ())
        return tuple(notes) if isinstance(notes, Sequence) else ()

    @property
    def has_dense_embedder(self) -> bool:
        return bool(getattr(self._base, "has_dense_embedder", False))

    def dense_score(self, query: str, entry_id: str) -> float | None:
        fn = getattr(self._base, "dense_score", None)
        return fn(query, entry_id) if callable(fn) else None

    def resolve_entry_source(self, entry_id: str) -> KnowledgeSourceMetadata | None:
        fn = getattr(self._base, "resolve_entry_source", None)
        if callable(fn) and (res := fn(entry_id)) is not None:
            return res  # type: ignore[no-any-return]
        if self._base.get_item(entry_id) is not None:
            return self._base.metadata
        if entry_id in self._conf_items:
            return self._meta
        return None

    def expand_query_terms(
        self, tokens: Sequence[str], *, context_text: str | None = None
    ) -> list[str]:
        return self._base.expand_query_terms(tokens, context_text=context_text)

    def recall_by_text(
        self,
        query: str,
        *,
        entry_kinds: AbstractSet[str] | None = None,
        top_k: int = 25,
    ) -> list[RecallHit]:
        base_hits = self._base.recall_by_text(query, entry_kinds=entry_kinds, top_k=top_k)
        conf_hits = recall_conformance_hits(
            query, self._conf_items, entry_kinds=entry_kinds, top_k=top_k
        )
        merged: dict[str, RecallHit] = {h.entry_id: h for h in base_hits}
        for ch in conf_hits:
            prev = merged.get(ch.entry_id)
            if prev is None or ch.raw_score > prev.raw_score:
                merged[ch.entry_id] = ch
        return sorted(merged.values(), key=lambda h: (-h.raw_score, h.entry_id))[: max(0, top_k)]

    def match_values_or_mentions(
        self,
        surface_forms: Sequence[str],
        *,
        pii_tags: Sequence[str] = (),
        context_hint: str | None = None,
        structural_patterns: Mapping[str, float] | None = None,
    ) -> list[RecallHit]:
        return self._base.match_values_or_mentions(
            surface_forms,
            pii_tags=pii_tags,
            context_hint=context_hint,
            structural_patterns=structural_patterns,
        )

    def get_item(self, entry_id: str) -> KnowledgeItem | None:
        base_it = self._base.get_item(entry_id)
        conf_it = self._conf_items.get(entry_id)
        if base_it is not None and conf_it is not None:
            merged_aliases = list(dict.fromkeys([*base_it.aliases, *conf_it.aliases]))
            if merged_aliases != base_it.aliases:
                return base_it.model_copy(update={"aliases": merged_aliases})
        return base_it or conf_it

    def get_ancestors(self, entry_id: str, *, max_depth: int = 8) -> list[str]:
        if self._base.get_item(entry_id) is not None:
            return self._base.get_ancestors(entry_id, max_depth=max_depth)
        return []

    def evaluate_structured_candidates(
        self,
        column: gm.ColumnEvidence,
        profile: gm.InferredValueProfile,
        candidates: Sequence[RecallHit],
        *,
        table_context: TableReasoningContext | None = None,
    ) -> list[BackendReasoningResult]:
        base_cands = [c for c in candidates if self._base.get_item(c.entry_id) is not None]
        by_id: dict[str, BackendReasoningResult] = {}
        if base_cands:
            for res in self._base.evaluate_structured_candidates(
                column, profile, base_cands, table_context=table_context
            ):
                by_id[res.entry_id] = res
        for c in candidates:
            if c.entry_id not in by_id and (it := self._conf_items.get(c.entry_id)) is not None:
                by_id[c.entry_id] = BackendReasoningResult(
                    entry_id=c.entry_id,
                    shape_range_score=0.5 if column.is_pk or column.fk_ref else 0.0,
                    hard_veto=False,
                    semantic_context=it.semantic_context,
                    support_detail="conformance_contract_candidate",
                )
        return [by_id[c.entry_id] for c in candidates if c.entry_id in by_id]

    def score(self, query: str, entry_id: str) -> Decimal:
        if self._base.get_item(entry_id) is not None:
            return self._base.score(query, entry_id)
        if (it := self._conf_items.get(entry_id)) is None:
            return Decimal("0.0000")
        q_toks = set(sc.split_ident_tokens(query))
        it_toks = set(sc.split_ident_tokens(" ".join([it.label, *it.aliases])))
        if not q_toks or not (overlap := q_toks & it_toks):
            return Decimal("0.0000")
        val = min(1.0, len(overlap) / max(1, len(q_toks | it_toks) * 0.6))
        return Decimal(f"{val:.4f}")

    def vocabulary_terms(self) -> tuple[str, ...]:
        seen: dict[str, None] = {t: None for t in self._base.vocabulary_terms()}
        for it in self._conf_items.values():
            if it.label:
                seen.setdefault(it.label, None)
            for a in it.aliases:
                if a:
                    seen.setdefault(a, None)
        return tuple(seen)


def wrap_conformance_knowledge_source(
    source: KnowledgeSource,
    *,
    conformance_pack: EnterpriseConformancePack | None = None,
    mounted_contracts: Sequence[MountedEntityContractSpec] = (),
    logical_ports: Sequence[LogicalPortContractSpec] = (),
) -> KnowledgeSource:
    """Wrap source to recall active Enterprise Hubs and Logical Ports when present."""
    if conformance_pack is None and not mounted_contracts and not logical_ports:
        return source
    has_active = collect_active_conformance_contracts(
        conformance_pack, mounted_contracts, logical_ports
    )
    if not has_active and not logical_ports:
        return source
    return _ConformanceOverlaySource(
        source,
        conformance_pack=conformance_pack,
        mounted_contracts=mounted_contracts,
        logical_ports=logical_ports,
    )


def _select_pk_fk_group(tbl: gm.TableEvidence) -> list[gm.ColumnEvidence]:
    pks = [c for c in tbl.columns if c.is_pk]
    if pks:
        return pks
    fks = [c for c in tbl.columns if c.fk_ref]
    if fks:
        return fks
    non_audit = [
        c for c in tbl.columns if sc.check_etl_prescreen(c, tbl.table_name)[0] is None
    ]
    return non_audit[:2]


def _surface_or_hold_anchors(
    anchors: list[gm.TableAnchorCandidate],
    top: ConformanceHubCandidate,
    group_cols: Sequence[gm.ColumnEvidence],
) -> list[gm.TableAnchorCandidate]:
    hold_dec = load_conformance_hold_threshold()
    hold_cutoff = float(hold_dec)
    cap_conf = max(0.0, float(hold_dec - Decimal("0.0100")))
    out = list(anchors)
    idx = next(
        (i for i, a in enumerate(out) if top.concept_uri and a.entry_id == top.concept_uri),
        None,
    )
    if not top.needs_steward_hold:
        if idx is not None:
            cur = out[idx]
            eff_conf = max(cur.confidence, top.score)
            pred: gm.CandidatePredicate = (
                "skos:exactMatch" if eff_conf >= hold_cutoff else "skos:closeMatch"
            )
            out[idx] = cur.model_copy(
                update={"confidence": eff_conf, "suggested_predicate": pred}
            )
        elif top.concept_uri:
            pred = "skos:exactMatch" if top.score >= hold_cutoff else "skos:closeMatch"
            out.append(
                gm.TableAnchorCandidate(
                    entry_id=top.concept_uri,
                    label=top.glossary_label,
                    archetype="entity",
                    origin_kind="reference_standard",
                    confidence=top.score,
                    suggested_predicate=pred,
                    supporting_columns=[c.column_name for c in group_cols],
                )
            )
        out.sort(key=lambda a: (-a.confidence, a.entry_id))
        return out[:5]

    if idx is not None and (
        out[idx].confidence >= hold_cutoff or out[idx].suggested_predicate == "skos:exactMatch"
    ):
        cur = out[idx]
        out[idx] = cur.model_copy(
            update={
                "confidence": min(cur.confidence, cap_conf),
                "suggested_predicate": "skos:closeMatch",
            }
        )
    elif idx is None and top.concept_uri and top.score >= 0.45:
        out.append(
            gm.TableAnchorCandidate(
                entry_id=top.concept_uri,
                label=top.glossary_label,
                archetype="entity",
                origin_kind="reference_standard",
                confidence=min(top.score, cap_conf),
                suggested_predicate="skos:closeMatch" if top.score >= 0.55 else "skos:relatedMatch",
                supporting_columns=[c.column_name for c in group_cols],
            )
        )
    out.sort(key=lambda a: (-a.confidence, a.entry_id))
    return out[:5]


def reconcile_conformance_grounding(
    request: gm.GroundingRequest,
    response: gm.GroundingResponse,
    *,
    source: KnowledgeSource,
    conformance_pack: EnterpriseConformancePack | None = None,
    mounted_contracts: Sequence[MountedEntityContractSpec] = (),
    logical_ports: Sequence[LogicalPortContractSpec] = (),
) -> tuple[gm.GroundingResponse, list[ClarificationQuestion]]:
    """Reconcile top-5 Enterprise Hub candidates and emit Pattern-Family bulk Steward Holds."""
    if not collect_active_conformance_contracts(conformance_pack, mounted_contracts, logical_ports):
        return response, []

    req_by_key = {(t.table_id or t.table_name): t for t in request.tables}
    held_groups: dict[tuple[tuple[str, ...], str], list[tuple[str, ConformanceHubCandidate]]] = {}
    new_tables: list[gm.TableGroundingResult] = []

    for tbl_res in response.tables:
        tkey = tbl_res.table_id or tbl_res.table_name
        tbl_ev = req_by_key.get(tkey) or req_by_key.get(tbl_res.table_name)
        if tbl_ev is None:
            new_tables.append(tbl_res)
            continue
        group_cols = _select_pk_fk_group(tbl_ev)
        profs = {c.column_name: sc.profile_column_evidence(c, tbl_ev)[0] for c in group_cols}
        anchor_uris = {a.entry_id for a in tbl_res.inferred_table_anchors}
        anchor_labels = {a.label.strip().lower() for a in tbl_res.inferred_table_anchors if a.label}
        cand_uris = {
            ch.entry_id for col in tbl_res.columns for ch in col.choices
        }
        ranked = rank_conformance_hub_candidates(
            tbl_ev,
            group_cols,
            profs,
            conformance_pack=conformance_pack,
            mounted_contracts=mounted_contracts,
            logical_ports=logical_ports,
            source=source,
            anchor_uris=anchor_uris,
            candidate_uris=cand_uris,
            anchor_labels=anchor_labels,
            top_k=5,
        )
        if not ranked:
            new_tables.append(tbl_res)
            continue
        top = ranked[0]
        updated_anchors = _surface_or_hold_anchors(
            tbl_res.inferred_table_anchors, top, group_cols
        )
        new_tables.append(tbl_res.model_copy(update={"inferred_table_anchors": updated_anchors}))
        if top.needs_steward_hold:
            gkey = (top.canonical_bk_types, top.hub_name)
            held_groups.setdefault(gkey, []).append((tkey, top))

    hold_questions: list[ClarificationQuestion] = []
    tpl = CONFORMANCE_FALLBACK_TEMPLATES["conformance_hold"]
    for (bk_types, target_hub), items in sorted(held_groups.items()):
        sample_cand = items[0][1]
        table_keys = sorted(dict.fromkeys(tk for tk, _ in items))
        ent_lbl = safe_entity_label(
            target_hub, fallback=sample_cand.glossary_label or "Shared Concept"
        )
        if contains_forbidden_jargon(ent_lbl):
            ent_lbl = "Shared Concept"
        has_hom = any(c.is_homonym_conflict for _, c in items)
        extra_cnt = f" (+{len(table_keys) - 3} more)" if len(table_keys) > 3 else ""
        tbl_preview = ", ".join(table_keys[:3]) + extra_cnt
        title = tpl["title"].format(entity_label=ent_lbl)
        prompt = (
            f"{tpl['summary'].format(entity_label=ent_lbl)} "
            f"Grouped {len(table_keys)} table(s) ({tbl_preview}) with matching key types "
            f"({', '.join(bk_types)})."
        )
        if contains_forbidden_jargon(prompt):
            prompt = tpl["summary"].format(entity_label=ent_lbl)
        hold_questions.append(
            ClarificationQuestion(
                question_id=f"q-conf-{sha256_jcs([list(bk_types), target_hub])[:12]}",
                concept_name=ent_lbl,
                title=title,
                prompt=prompt,
                sample_rows=[],
                impact_if_locked=tpl["why_it_matters"].format(entity_label=ent_lbl),
                recommended_answer="bridge_id_crosswalk" if has_hom else "conform_staging_key",
                options=list(CONFORMANCE_HOLD_OPTIONS),
                source_agent="survey",
                risk_category="conformance_pattern_family",
                reversibility="HIGH_LOCK_IN",
                scope_entities=[target_hub],
                scope_tables=table_keys,
                scope_concepts=[sample_cand.concept_uri] if sample_cand.concept_uri else [],
            )
        )
    return response.model_copy(update={"tables": new_tables}), hold_questions


def finalize_with_conformance(
    request: gm.GroundingRequest,
    response: gm.GroundingResponse,
    *,
    source: KnowledgeSource,
    conformance_pack: EnterpriseConformancePack | None = None,
    mounted_contracts: Sequence[MountedEntityContractSpec] = (),
    logical_ports: Sequence[LogicalPortContractSpec] = (),
    hold_questions_out: list[ClarificationQuestion] | None = None,
) -> gm.GroundingResponse:
    """Reconcile response against active conformance contracts and append bulk hold questions."""
    updated, holds = reconcile_conformance_grounding(
        request,
        response,
        source=source,
        conformance_pack=conformance_pack,
        mounted_contracts=mounted_contracts,
        logical_ports=logical_ports,
    )
    if hold_questions_out is not None and holds:
        hold_questions_out.extend(holds)
    return updated


def prepare_rescue_packet(
    col_draft: ColumnSymbolicDraft,
    tbl: gm.TableEvidence,
    new_hits: Sequence[RecallHit],
    *,
    source: KnowledgeSource,
    engine: ColumnGroundingEngine,
    query_text: str,
    anchors: list[gm.TableAnchorCandidate],
    paired_columns: list[gm.ColumnPair],
    steward_notes: list[str],
    request: gm.GroundingRequest,
    calibration: CalibrationParams,
) -> RerankColumnPacket:
    """Build rescue RerankColumnPacket after Pass-1 suggested search terms."""
    td_top = anchors[0].entry_id if anchors else None
    tctx = TableReasoningContext(
        table_name=tbl.table_name, table_id=tbl.table_id, anchor_hypotheses=anchors,
        sibling_summaries=[f"{c.column_name}:{c.data_type}" for c in tbl.columns[:50]],
        paired_columns=paired_columns, steward_notes=steward_notes,
    )
    hit_list = sorted(new_hits, key=lambda h: (-h.raw_score, h.entry_id))[:15]
    evl = source.evaluate_structured_candidates(
        col_draft.column, col_draft.profile, hit_list, table_context=tctx,
    )
    anc_set = set(source.get_ancestors(td_top, max_depth=8)) if td_top else set()
    new_cands: list[CandidateChannelInputs] = sc.build_candidate_channel_inputs(
        source, col_draft.column, col_draft.profile, hit_list,
        {h.entry_id: float(h.raw_score) for h in hit_list}, {}, {r.entry_id: r for r in evl},
        query_text, engine._aligns, anc_on=bool(anchors) and request.policy.enable_table_context,
        top_uri=td_top, top_ancs=anc_set, top_played=engine._played(td_top),
        has_chk=col_draft.base_ctx.has_checksum_pattern,
        has_nochk=col_draft.base_ctx.has_checksumless_pattern,
        is_bool=col_draft.is_boolean_datatype,
    )
    by_id: dict[str, CandidateChannelInputs] = {c.entry_id: c for c in col_draft.candidates}
    for cand in new_cands:
        by_id.setdefault(cand.entry_id, cand)
    col_draft.candidates = list(by_id.values())
    col_draft.symbolic_outcome = select_and_calibrate(
        col_draft.base_ctx, col_draft.candidates, calibration, request.policy,
    )
    pkt = engine._assign_packet(col_draft)
    col_draft.rerank_packet = pkt
    return pkt


__all__ = [
    "finalize_with_conformance",
    "prepare_rescue_packet",
    "reconcile_conformance_grounding",
    "wrap_conformance_knowledge_source",
]

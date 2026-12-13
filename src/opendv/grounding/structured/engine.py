"""Module 1A."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, replace
from typing import Final

from opendv.grounding.kernel import calibration as cal
from opendv.grounding.spi import KnowledgeSource
from opendv.grounding.structured import _desc_cleaner as dc
from opendv.grounding.structured import _stage1_recall as s1
from opendv.grounding.structured import steward_context as sc
from opendv.models import grounding as _g
from opendv.models import grounding_spi as gs
from opendv.models.domain_packs import get_non_pii_bk_validator_keys
from opendv.models.errors import ErrorCode, OpenDVError

_ANCHOR_ARCH: Final = frozenset({"entity", "agreement", "event_occurrence", "party_role"})
_SEQ_RE = re.compile(r"(?i)(?:^line_no$|^seq_no$|^item_idx$|_seq$|_line_no$)")


@dataclass(slots=True)
class ColumnSymbolicDraft:
    table_key: str
    table_name: str
    column: _g.ColumnEvidence
    profile: _g.InferredValueProfile
    base_ctx: cal.ColumnCalibrationContext
    candidates: list[cal.CandidateChannelInputs]
    symbolic_outcome: cal.CalibrationOutcome
    fast_path_eligible: bool
    clean_steward_note: str | None
    is_boolean_datatype: bool
    rerank_packet: gs.RerankColumnPacket | None = None
    table_id: str | None = None
    untrusted_description: str | None = None
    is_fk_hint: bool = False
    fk_neighbors: tuple[str, ...] = ()


@dataclass(slots=True)
class TableSymbolicDraft:
    table_key: str
    table_name: str
    table_id: str | None
    anchors: list[_g.TableAnchorCandidate]
    paired_columns: list[_g.ColumnPair]
    column_drafts: list[ColumnSymbolicDraft]
    steward_notes: list[str]


@dataclass(slots=True)
class SymbolicGroundingDraft:
    table_drafts: dict[str, TableSymbolicDraft]
    fast_path_mask: dict[str, set[str]]
    rerank_packets: dict[str, list[gs.RerankColumnPacket]]


class ColumnGroundingEngine:
    """Module 1A."""

    ENGINE_VERSION: Final = "2.0.0"

    def __init__(
        self, source: KnowledgeSource, *, calibration: gs.CalibrationParams | None = None
    ) -> None:
        self._source = source
        self._calibration = (
            calibration or source.calibration_params or gs.CalibrationParams.analytic_defaults()
        )

    _is_fk = staticmethod(s1.is_fk_column)

    def _aligns(self, u: str | None, t: str, ta: set[str], tp: set[str]) -> bool:
        if not u:
            return False
        if u == t or u in ta or u in tp:
            return True
        ua = set(self._source.get_ancestors(u, max_depth=8))
        return t in ua or bool(ua & tp)

    def _played(self, u: str | None) -> set[str]:
        if not u or (it := self._source.get_item(u)) is None:
            return set()
        out = set(it.neighborhood_links.get("is_played_by", ()))
        if it.semantic_context.played_by_uri:
            out.add(it.semantic_context.played_by_uri)
        return out

    def _recall_anchors(
        self, tbl: _g.TableEvidence, sctx: sc.StewardTableContext, kinds: frozenset[str]
    ) -> list[_g.TableAnchorCandidate]:
        rq, eq = sc.build_table_anchor_query(tbl, sctx, self._source)
        hits: dict[str, gs.RecallHit] = {}
        rq_scores: dict[str, float] = {}
        if rq.strip():
            rh = self._source.recall_by_text(rq, entry_kinds=kinds, top_k=10)
            s1.merge_recall_hits(hits, rh)
            rq_scores = {h.entry_id: float(h.raw_score) for h in rh}
        if eq.strip() and eq != rq:
            s1.merge_recall_hits(
                hits, self._source.recall_by_text(eq, entry_kinds=kinds, top_k=10)
            )
        rq_norm = " ".join(rq.lower().split())
        scored: list[tuple[bool, _g.TableAnchorCandidate]] = []
        for h in hits.values():
            if (it := self._source.get_item(h.entry_id)) and (
                arch := it.semantic_context.archetype
            ) in _ANCHOR_ARCH:
                cf = (
                    rq_scores[h.entry_id]
                    if h.entry_id in rq_scores
                    else 0.88 * float(h.raw_score)
                )
                lbl_sing = " ".join(
                    sc._singularize(t) for t in sc.split_ident_tokens(it.label)
                )
                exact_lbl = bool(rq_norm) and lbl_sing == rq_norm
                scored.append((
                    not exact_lbl,
                    _g.TableAnchorCandidate(
                        entry_id=h.entry_id, label=it.label, archetype=arch,
                        origin_kind=h.origin_kind, confidence=cf,
                        replaces_uris=list(it.replaces_uris), suggested_predicate=(
                            "skos:exactMatch" if cf >= 0.85
                            else ("skos:closeMatch" if cf >= 0.55 else "skos:relatedMatch")
                        ),
                    ),
                ))
        scored.sort(key=lambda item: (item[0], -item[1].confidence, item[1].entry_id))
        return [item[1] for item in scored[:5]]

    def _is_owner_bk(
        self, d: ColumnSymbolicDraft, tu: str | None, ta: set[str], tp: set[str]
    ) -> bool:
        c, sh = d.column, d.profile.shape
        if (
            d.base_ctx.prescreen_category
            or sh.surrogate_kind in ("monotonic_int", "random_uuid_v4") or d.profile.pii_tags
            or d.is_fk_hint or _SEQ_RE.search(c.column_name.strip())
        ):
            return False
        if c.is_pk:
            return True
        if sh.distinct_ratio < 0.90:
            return False
        if (ch := d.symbolic_outcome.choices) and ch[0].semantic_context.archetype == "identifier":
            u = ch[0].semantic_context.identified_entity_uri
            if u is None or tu is None or self._aligns(u, tu, ta, tp):
                return True
        return sh.surrogate_kind == "prefixed_operational_id" or any(
            sh.structural_patterns.get(k, 0.0) >= 0.90 for k in get_non_pii_bk_validator_keys()
        )

    def _reconcile_anchors(
        self, anchors: list[_g.TableAnchorCandidate], drafts: Sequence[ColumnSymbolicDraft]
    ) -> list[_g.TableAnchorCandidate]:
        act = [d for d in drafts if not d.base_ctx.prescreen_category]
        uok = any(
            not d.is_fk_hint and not d.profile.pii_tags
            and (d.column.is_pk or d.profile.shape.distinct_ratio >= 0.95)
            and d.symbolic_outcome.status in ("MATCHED", "AMBIGUOUS") for d in act
        )
        rec: list[tuple[bool, bool, _g.TableAnchorCandidate]] = []
        for a in anchors:
            aid = a.entry_id
            aset, play = set(self._source.get_ancestors(aid, max_depth=8)), self._played(aid)
            cols, probs, ok, fc = [], [], False, 0
            for d in act:
                if not (ch := d.symbolic_outcome.choices):
                    continue
                t, s = ch[0], ch[0].semantic_context
                if t.confidence.point < 0.35 or not (
                    t.entry_id == aid or self._aligns(s.domain_entity_uri, aid, aset, play)
                    or self._aligns(s.identified_entity_uri, aid, aset, play)
                ):
                    continue
                cols.append(d.column.column_name)
                probs.append(t.confidence.point)
                if d.is_fk_hint:
                    fc += 1
                elif d.column.is_pk or d.profile.shape.distinct_ratio >= 0.95:
                    ok = True
            cf = (
                max(0.0, min(1.0, 0.5 * a.confidence + 0.5 * sum(probs) / n - 0.25 * fc / n))
                if (n := len(probs))
                else (0.65 * a.confidence if uok else a.confidence)
            )
            if cf >= 0.55 and (ok or uok):
                rec.append((
                    not ok,
                    not bool(cols),
                    a.model_copy(update={
                        "confidence": cf,
                        "suggested_predicate": (
                            "skos:exactMatch" if cf >= 0.85 else "skos:closeMatch"
                        ),
                        "supporting_columns": cols,
                    }),
                ))
        rec.sort(key=lambda item: (item[0], item[1], -item[2].confidence, item[2].entry_id))
        return [item[2] for item in rec]

    def _assign_packet(self, d: ColumnSymbolicDraft) -> gs.RerankColumnPacket:
        return s1.assign_rerank_packet(self._source, d)

    def _ground_table(
        self, tbl: _g.TableEvidence, sctx: sc.StewardTableContext,
        anchors: list[_g.TableAnchorCandidate], abn: Mapping[str, str],
        req: _g.GroundingRequest, anc_on: bool, *,
        cleaned_descs: dc.CleanedDescriptionResult | None = None,
        fk_maps: dict[tuple[str, str], list[str]] | None = None,
    ) -> tuple[TableSymbolicDraft, set[str], list[gs.RerankColumnPacket]]:
        src, cp, pol = self._source, self._calibration, req.policy
        tn = tbl.table_name
        nbs = fk_maps if fk_maps is not None else s1.build_fk_neighbors(req.tables)
        st = s1.prepare_table_stage1(src, tbl, sctx, anchors, abn, self._played)
        drafts: list[ColumnSymbolicDraft] = []
        for col in tbl.columns:
            cn = col.column_name
            bc, cands, cnote, isb = s1.recall_column_stage1(
                src, col, sctx, st, self._aligns, anc_on=anc_on,
                enable_description_recall=pol.enable_description_recall,
                cleaned_descs=cleaned_descs,
            )
            out = cal.select_and_calibrate(bc, cands, cp, pol)
            drafts.append(ColumnSymbolicDraft(
                st.tkey, tn, col, st.profs[cn], bc, cands, out,
                bc.prescreen_category is None and out.fast_path_eligible,
                cnote, isb, None, tbl.table_id,
                cleaned_descs.column_descriptions.get((st.tkey, cn)) if cleaned_descs else None,
                self._is_fk(col, containment_hints=tbl.containment_hints, table_name=tn),
                tuple(nbs.get((st.tkey, cn.strip().lower()), ())),
            ))
        owners = {
            d.column.column_name for d in drafts
            if self._is_owner_bk(d, st.turi, st.tancs, st.tplay)
        }
        tmap, pmap, fps, pkts = {}, {}, set(), []
        for d in drafts:
            cn, bc = d.column.column_name, d.base_ctx
            if (
                bc.prescreen_category is None
                and d.profile.shape.surrogate_kind in ("monotonic_int", "random_uuid_v4")
                and not d.is_fk_hint and not _SEQ_RE.search(cn.strip()) and (owners - {cn})
            ):
                d.base_ctx = replace(
                    bc, prescreen_category="technical_surrogate",
                    prescreen_detail="Surrogate with natural key.",
                )
                d.symbolic_outcome = cal.select_and_calibrate(d.base_ctx, d.candidates, cp, pol)
                d.fast_path_eligible = False
            if ch := d.symbolic_outcome.choices:
                tmap[cn] = ch[0].entry_id
            if (pc := d.base_ctx.prescreen_category) is not None:
                pmap[cn] = pc
            elif d.fast_path_eligible:
                fps.add(cn)
            else:
                d.rerank_packet = self._assign_packet(d)
                pkts.append(d.rerank_packet)
        pairs = sc.detect_paired_columns(
            tbl, st.profs, tmap, pmap, include_sole_ccy=True, include_alt_keys=True,
        )
        ranc = self._reconcile_anchors(anchors, drafts) if anc_on else []
        return TableSymbolicDraft(
            st.tkey, tn, tbl.table_id, ranc, pairs, drafts, list(sctx.cleaned_table_notes),
        ), fps, pkts

    def ground_symbolic(
        self, request: _g.GroundingRequest, *,
        active_glossary_labels: AbstractSet[str] | None = None,
        boilerplate_stoplist: AbstractSet[str] | None = None,
    ) -> SymbolicGroundingDraft:
        """Stage 0-2."""
        src, kinds = self._source, self._source.metadata.anchor_entry_kinds
        anc_on = bool(kinds) and request.policy.enable_table_context
        labels = (
            active_glossary_labels if active_glossary_labels is not None
            else getattr(src, "glossary_labels", frozenset())
        )
        cd = dc.clean_request_descriptions(
            request, active_glossary_labels=labels, precomputed_stoplist=boilerplate_stoplist,
        )
        prep, abn = [], {}
        for tbl in request.tables:
            k = tbl.table_id or tbl.table_name
            ctx = sc.extract_steward_table_context(tbl, request, src)
            anc = self._recall_anchors(tbl, ctx, kinds) if anc_on else []
            if anc:
                tu = abn[tbl.table_name.strip().lower()] = anc[0].entry_id
                if tbl.table_id:
                    abn[tbl.table_id] = abn[tbl.table_id.strip().lower()] = tu
            prep.append((k, tbl, ctx, anc))
        fk_maps = s1.build_fk_neighbors(request.tables)
        tds, fpm, rrp = {}, {}, {}
        for k, tbl, ctx, anc in prep:
            tds[k], fpm[k], rrp[k] = self._ground_table(
                tbl, ctx, anc, abn, request, anc_on, cleaned_descs=cd, fk_maps=fk_maps,
            )
        return SymbolicGroundingDraft(tds, fpm, rrp)

    def finalize(
        self, request: _g.GroundingRequest, draft: SymbolicGroundingDraft,
        rerank_results: Mapping[str, gs.TableRerankResult] | None = None,
    ) -> _g.GroundingResponse:
        """Finalize."""
        src, tres, modes, pol = self._source, [], set(), request.policy
        meta, det = src.metadata, pol.mode == "deterministic_only"
        for tbl in request.tables:
            k, tn = tbl.table_id or tbl.table_name, tbl.table_name
            td, fps = draft.table_drafts[k], draft.fast_path_mask.get(k, set())
            amap = (
                {a.column_name: a for a in tr.assignments}
                if rerank_results and pol.mode == "agentic"
                and (tr := rerank_results.get(k) or rerank_results.get(tn))
                else {}
            )
            cout = []
            for d in td.column_drafts:
                cn, bc, pkt = d.column.column_name, d.base_ctx, d.rerank_packet
                isf = cn in fps
                asgn = amap.get(cn) if not isf and not bc.prescreen_category else None
                out = d.symbolic_outcome
                if asgn is not None:
                    if (
                        not asgn.abstain and asgn.selected_index is not None and pkt
                        and asgn.selected_index >= len(pkt.candidates)
                    ):
                        raise OpenDVError(
                            f"Rerank index {asgn.selected_index} out of range for '{cn}'",
                            error_code=ErrorCode.AGENT_EXECUTION_FAILED,
                        )
                    fc = replace(
                        bc, rerank_assignment=asgn, rerank_expected=True, is_fast_pathed=False,
                    )
                    out = cal.select_and_calibrate(fc, d.candidates, self._calibration, pol)
                em: _g.GroundingExecutionMode = (
                    "deterministic_only" if det else "symbolic_fast_path" if isf
                    else "agentic_reranked" if asgn is not None else "symbolic_only"
                )
                modes.add(em)
                bp, rej = None, out.best_rejected_candidate
                if (
                    out.status == "NO_MATCH"
                    and out.no_match_category == "out_of_vocabulary_domain" and rej
                ):
                    bp = rej.semantic_context.domain_entity_uri or next(
                        iter(src.get_ancestors(rej.entry_id, max_depth=1)), None
                    )
                cout.append(_g.ColumnGroundingResult(
                    table_name=tn, column_name=cn, status=out.status,
                    review_reason=out.review_reason, choices=out.choices,
                    no_match_probability=out.no_match_probability,
                    no_match_category=out.no_match_category, no_match_detail=out.no_match_detail,
                    suggested_broad_parent_uri=bp, best_rejected_candidate=rej,
                    steward_summary=out.steward_summary, inferred_value_profile=d.profile,
                    execution_mode_used=em, selection_rule_applied=out.selection_rule_applied,
                    conformal_set_ids=list(out.conformal_set_ids),
                    null_in_conformal_set=out.null_in_conformal_set,
                    conformal_quantile_used=out.conformal_quantile_used,
                ))
            tres.append(_g.TableGroundingResult(
                table_name=tn, table_id=tbl.table_id, inferred_table_anchors=td.anchors,
                paired_columns=td.paired_columns, columns=cout,
            ))
        rmode: _g.GroundingExecutionMode = (
            "deterministic_only" if det else "agentic_reranked" if "agentic_reranked" in modes
            else "symbolic_fast_path" if modes == {"symbolic_fast_path"} else "symbolic_only"
        )
        return _g.GroundingResponse(
            knowledge_source_id=meta.source_id, knowledge_source_version=meta.version,
            knowledge_source_sha256=meta.sha256, engine_version=self.ENGINE_VERSION,
            mode_used=rmode, skip_reason=pol.skip_reason, tables=tres,
        )

    def ground(self, request: _g.GroundingRequest) -> _g.GroundingResponse:
        if request.policy.mode != "deterministic_only":
            raise OpenDVError(
                "ground() requires deterministic_only mode.",
                error_code=ErrorCode.AGENT_NOT_CONFIGURED,
            )
        return self.finalize(request, self.ground_symbolic(request))


__all__ = [
    "ColumnGroundingEngine", "ColumnSymbolicDraft", "SymbolicGroundingDraft", "TableSymbolicDraft",
]

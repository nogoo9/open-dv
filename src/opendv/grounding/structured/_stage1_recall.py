"""Shared stage-1 table profiling, FK resolution, and primary/secondary recall (Layer-2a)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from opendv.grounding.kernel.calibration import CandidateChannelInputs, ColumnCalibrationContext
from opendv.grounding.spi import KnowledgeSource
from opendv.grounding.structured import steward_context as sc
from opendv.grounding.structured._candidate_inputs import build_candidate_channel_inputs
from opendv.grounding.structured._desc_cleaner import CleanedDescriptionResult
from opendv.grounding.structured._desc_recall import (
    recall_by_description,
    should_run_description_recall,
)
from opendv.models.domain_packs import (
    get_checksum_validator_keys,
    get_corroboration_required_validator_keys,
    has_foreign_role_prefix,
)
from opendv.models.grounding import (
    ColumnEvidence,
    InferredValueProfile,
    TableAnchorCandidate,
    TableEvidence,
)
from opendv.models.grounding_spi import RecallHit, TableReasoningContext
from opendv.models.modeling_preferences import PkContainmentOverlap

_FK_HINT_KINDS: Final[frozenset[str | None]] = frozenset({
    "foreign_key",
    "composite_fk",
    "self_table_hierarchy",
    "lookup",
    None,
})
_TARGET_HINT_KINDS: Final[frozenset[str | None]] = frozenset({
    "foreign_key",
    "composite_fk",
    "lookup",
    None,
})


def is_fk_column(
    col: ColumnEvidence,
    *,
    containment_hints: Sequence[PkContainmentOverlap] = (),
    table_name: str | None = None,
) -> bool:
    """Return True if column is FK via declared fk_ref > containment_hints > role prefix."""
    if col.fk_ref:
        return True
    clow = col.column_name.strip().lower()
    for ov in containment_hints:
        if ov.confidence_tier == "LOW_SUPPRESSED" or ov.edge_kind not in _FK_HINT_KINDS:
            continue
        left_cols = ov.left_cols or ([ov.left_col] if ov.left_col else [])
        if clow in {c.strip().lower() for c in left_cols if c}:
            return True
    return has_foreign_role_prefix(col.column_name, table_name=table_name, is_pk=col.is_pk)


def merge_recall_hits(dst: dict[str, RecallHit], hits: Sequence[RecallHit]) -> None:
    """Merge RecallHits into dst keeping highest raw_score per entry_id."""
    for h in hits:
        if h.entry_id not in dst or h.raw_score > dst[h.entry_id].raw_score:
            dst[h.entry_id] = h


def resolve_fk_targets(tbl: TableEvidence, abn: Mapping[str, str]) -> dict[str, str]:
    """Resolve FK target anchor URIs with explicit precedence: fk_ref > containment_hints."""
    fks: dict[str, str] = {}
    col_by_low = {c.column_name.strip().lower(): c.column_name for c in tbl.columns}
    for col in tbl.columns:
        if col.fk_ref:
            tgt = col.fk_ref.split("(", 1)[0].split(".", 1)[0].strip().lower()
            if tgt in abn:
                fks[col.column_name] = abn[tgt]
    for ov in tbl.containment_hints:
        if ov.confidence_tier == "LOW_SUPPRESSED" or ov.edge_kind not in _TARGET_HINT_KINDS:
            continue
        target_uri = abn.get(ov.right_table_id) or abn.get(ov.right_table_id.strip().lower())
        if not target_uri:
            continue
        for lc in ov.left_cols or ([ov.left_col] if ov.left_col else []):
            if (col_name := col_by_low.get(lc.strip().lower())) and col_name not in fks:
                fks[col_name] = target_uri
    return fks


@dataclass(slots=True)
class TableStage1State:
    """Precomputed table-level stage-1 profiles, prescreens, and TableReasoningContext."""

    tkey: str
    turi: str | None
    tancs: set[str]
    tplay: set[str]
    profs: dict[str, InferredValueProfile]
    unm: dict[str, list[str]]
    pre: dict[str, tuple[str | None, str | None]]
    tctx: TableReasoningContext


def prepare_table_stage1(
    source: KnowledgeSource,
    tbl: TableEvidence,
    sctx: sc.StewardTableContext,
    anchors: list[TableAnchorCandidate],
    abn: Mapping[str, str],
    played_fn: Callable[[str | None], set[str]],
) -> TableStage1State:
    """Profile all columns in tbl, run ETL prescreen, and build TableReasoningContext."""
    tkey, tn, tcols = tbl.table_id or tbl.table_name, tbl.table_name, tbl.columns
    top = anchors[0] if anchors else None
    turi = top.entry_id if top else None
    tancs = set(source.get_ancestors(turi, max_depth=8)) if turi else set()
    tplay = played_fn(turi)
    profs: dict[str, InferredValueProfile] = {}
    unm: dict[str, list[str]] = {}
    pre: dict[str, tuple[str | None, str | None]] = {}
    for col in tcols:
        cn = col.column_name
        profs[cn], unm[cn] = sc.profile_column_evidence(col, tbl)
        pre[cn] = sc.check_etl_prescreen(col, tn)
    fks = resolve_fk_targets(tbl, abn)
    tctx = TableReasoningContext(
        table_name=tn,
        table_id=tbl.table_id,
        anchor_hypotheses=anchors,
        sibling_summaries=[f"{c.column_name}:{c.data_type}" for c in tcols[:50]],
        fk_targets=fks,
        steward_notes=list(sctx.cleaned_table_notes),
        paired_columns=sc.detect_paired_columns(
            tbl, profs, {}, {k: v[0] for k, v in pre.items()}
        ),
    )
    return TableStage1State(tkey, turi, tancs, tplay, profs, unm, pre, tctx)


def recall_column_stage1(
    source: KnowledgeSource,
    col: ColumnEvidence,
    sctx: sc.StewardTableContext,
    st: TableStage1State,
    aligns: Callable[[str | None, str, set[str], set[str]], bool],
    *,
    anc_on: bool,
    enable_description_recall: bool,
    cleaned_descs: CleanedDescriptionResult | None,
) -> tuple[ColumnCalibrationContext, list[CandidateChannelInputs], str | None, bool]:
    """Run Stage-1 recall (primary BM25 + gated description BM25 + surface) for one column."""
    cn = col.column_name
    prof, (pc, pd) = st.profs[cn], st.pre[cn]
    isb = "BOOLEAN" in (prof.declared_logical_type, prof.inferred_logical_type)
    bq, etoks, cnote = sc.build_column_query(col, sctx, source)
    sh = prof.shape
    cands: list[CandidateChannelInputs] = []
    has_surf = chk = nochk = False
    if pc is None:
        th = {h.entry_id: h for h in source.recall_by_text(bq, top_k=25)}
        ct = sc.split_ident_tokens(cn)
        if etoks and set(etoks) != set(ct):
            merge_recall_hits(
                th, source.recall_by_text(" ".join(dict.fromkeys([*ct, *etoks])), top_k=15)
            )
        mm = dict(th)
        desc_scores: dict[str, float] = {}
        desc_details: dict[str, str] = {}
        cleaned_desc = (
            cleaned_descs.column_descriptions.get((st.tkey, cn))
            if cleaned_descs is not None
            else None
        )
        primary_top1 = max((float(h.raw_score) for h in th.values()), default=0.0)
        if cleaned_desc and should_run_description_recall(
            cn,
            primary_top1,
            enable_description_recall=enable_description_recall,
            cleaned_description=cleaned_desc,
        ):
            origin = (
                cleaned_descs.column_origins.get((st.tkey, cn), "catalog")
                if cleaned_descs is not None
                else "catalog"
            )
            d_matches = recall_by_description(
                source, cn, cleaned_desc, desc_origin=origin, top_k=25
            )
            for dm in d_matches:
                eid = dm.hit.entry_id
                if eid not in desc_scores or dm.scaled_score > desc_scores[eid]:
                    desc_scores[eid] = dm.scaled_score
                    desc_details[eid] = dm.detail
            merge_recall_hits(mm, [dm.hit for dm in d_matches])

        sf = (
            []
            if (prof.pii_tags or sh.pii_suppressed)
            else (sh.observed_enum_values or st.unm[cn][:50])
        )
        pats = sh.structural_patterns
        shits = source.match_values_or_mentions(
            sf,
            pii_tags=prof.pii_tags,
            context_hint=sctx.context_text,
            structural_patterns=pats,
        )
        merge_recall_hits(mm, shits)
        merged = sorted(mm.values(), key=lambda h: (-h.raw_score, h.entry_id))[:25]
        evl = source.evaluate_structured_candidates(col, prof, merged, table_context=st.tctx)
        chk = any(pats.get(k, 0.0) >= 0.50 for k in get_checksum_validator_keys())
        nochk = any(pats.get(k, 0.0) >= 0.50 for k in get_corroboration_required_validator_keys())
        has_surf = chk or nochk or bool(shits)
        cands = build_candidate_channel_inputs(
            source,
            col,
            prof,
            merged,
            {k: float(v.raw_score) for k, v in th.items()},
            {h.entry_id: float(h.raw_score) for h in shits},
            {r.entry_id: r for r in evl},
            bq,
            aligns,
            anc_on=anc_on,
            top_uri=st.turi,
            top_ancs=st.tancs,
            top_played=st.tplay,
            has_chk=chk,
            has_nochk=nochk,
            is_bool=isb,
            desc_scores=desc_scores,
            desc_details=desc_details,
        )
    bc = ColumnCalibrationContext(
        cn,
        sh.profiled_non_null_count,
        prof.masked_count,
        True,
        has_surf,
        chk,
        nochk,
        anc_on,
        st.turi is not None,
        None,
        False,
        False,
        pc,  # type: ignore[arg-type]
        pd,
    )
    return (bc, cands, cnote, isb)


__all__ = [
    "TableStage1State",
    "build_candidate_channel_inputs",
    "is_fk_column",
    "merge_recall_hits",
    "prepare_table_stage1",
    "recall_column_stage1",
    "resolve_fk_targets",
]

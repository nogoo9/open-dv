"""CandidateChannelInputs assembly and shared FK role prefix constants (Layer-2a)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Final

from opendv.grounding.kernel.calibration import (
    CandidateChannelInputs,
    normalize_column_tokens,
    normalize_property_label,
)
from opendv.grounding.spi import KnowledgeSource
from opendv.models.domain_packs import get_foreign_role_prefixes
from opendv.models.grounding import ColumnEvidence, InferredValueProfile
from opendv.models.grounding_spi import BackendReasoningResult, RecallHit

FOREIGN_ROLE_PREFIXES: Final[tuple[str, ...]] = get_foreign_role_prefixes()


def build_candidate_channel_inputs(
    source: KnowledgeSource,
    col: ColumnEvidence,
    prof: InferredValueProfile,
    merged: Sequence[RecallHit],
    tsc: Mapping[str, float],
    ssc: Mapping[str, float],
    evmap: Mapping[str, BackendReasoningResult],
    bq: str,
    aligns: Callable[[str | None, str, set[str], set[str]], bool],
    *,
    anc_on: bool,
    top_uri: str | None,
    top_ancs: set[str],
    top_played: set[str],
    has_chk: bool,
    has_nochk: bool,
    is_bool: bool,
    desc_scores: Mapping[str, float] | None = None,
    desc_details: Mapping[str, str] | None = None,
    dense_scores: Mapping[str, float] | None = None,
) -> list[CandidateChannelInputs]:
    """Assemble calibrated channel inputs for merged recall candidates."""
    has_bic = prof.shape.structural_patterns.get("swift_bic", 0.0) >= 0.50
    clow = col.column_name.strip().lower()
    cands: list[CandidateChannelInputs] = []
    for h in merged:
        eid = h.entry_id
        it, ev = source.get_item(eid), evmap.get(eid)
        sem = (ev.semantic_context if ev and ev.semantic_context else None) or (
            it.semantic_context if it is not None else None
        )
        if sem is None:
            continue
        lex = max(tsc.get(eid, 0.0), float(source.score(bq, eid)))
        d_lex = (desc_scores or {}).get(eid, 0.0)
        d_only = d_lex > lex
        d_det = (desc_details or {}).get(eid, "") if d_only else ""
        is_s = eid in ssc
        it_s = bool(
            it
            and (
                it.metadata.get("has_surface_rule")
                or it.metadata.get("allowed_values")
                or it.metadata.get("pattern")
                or it.semantic_context.standard_authority
            )
        )
        if is_s:
            sv = ssc[eid]
            surf = (
                0.6
                if (has_bic and not has_chk and eid.endswith("BusinessIdentifierCode"))
                else (1.0 if sv >= 0.85 else (0.6 if sv >= 0.60 else 0.2))
            )
        else:
            surf = -0.8 if (it_s and ev and ev.shape_range_score < -0.5) else 0.0
        banc = 0.0
        if anc_on and top_uri is not None:
            ents = [sem.domain_entity_uri, sem.identified_entity_uri]
            if it is not None:
                ents.extend(it.neighborhood_links.get("identified_entity_uris", ()))
                ents.extend(it.neighborhood_links.get("domain", ()))
            if any(aligns(u, top_uri, top_ancs, top_played) for u in ents):
                banc = 1.0
            elif (
                sem.archetype != "identifier"
                and ev
                and "disjoint_with_anchor" in ev.support_detail
            ):
                banc = -0.7
        corr = True
        if has_nochk and not has_chk:
            corr = (
                bool(top_uri is not None and banc > 0.0 and lex >= 0.65)
                if has_bic
                else bool(lex >= 0.65 or banc > 0.0)
            )
        lbl = it.label if it is not None else h.label
        als = tuple(it.aliases) if it is not None else ()
        ct = normalize_column_tokens(
            col.column_name, archetype=sem.archetype, is_boolean_datatype=is_bool
        )
        lt = normalize_property_label(lbl)
        at = [normalize_property_label(a) for a in als if a.strip()]
        is_q = ct != lt and (len(ct) > len(lt) or clow.startswith(get_foreign_role_prefixes()))
        cands.append(
            CandidateChannelInputs(
                eid,
                lbl,
                h.entry_kind,
                h.origin_kind,
                sem,
                als,
                tuple(it.replaces_uris) if it is not None else (),
                lex,
                surf,
                is_s or it_s,
                ev.shape_range_score if ev else 0.0,
                ev.hard_veto if ev else False,
                banc,
                ev.inverse_direction_score if ev else 0.0,
                ev.suggested_predicate_hint if ev else None,
                "",
                ev.support_detail if ev else "",
                "",
                corr,
                is_bool,
                is_q,
                ct != lt and ct not in at,
                None,
                d_lex,
                d_only,
                d_det,
                dense_scores.get(eid) if dense_scores is not None else None,
            )
        )
    return cands


__all__ = ["FOREIGN_ROLE_PREFIXES", "build_candidate_channel_inputs"]

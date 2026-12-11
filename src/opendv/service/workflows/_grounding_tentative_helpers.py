"""Track A1-A3 AP-12 detection, composite FK, tentative r8, and hold helpers."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Any

from opendv.models import grounding as gm
from opendv.models import ontology as om
from opendv.models import ontology_deltas as od
from opendv.models._project_staging import TentativeMatchSpec
from opendv.models.diagnostics import ClarificationQuestion, StrictModel
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.sources import ColumnProfile, TableProfile
from opendv.service.workflows._containment_projection import LogicalFkEdge
from opendv.service.workflows._grounding_orchestrator_helpers import ProjectionState, _sid
from opendv.service.workflows._grounding_reranker_helpers import (
    _ENUM_SUF,
    build_projected_attribute,
    is_foreign_fk_column,
    is_pii_column_result,
    looks_like_enum_column,
    pascal_identifier,
    slugify_identifier,
    sorted_declared_pks,
)
from opendv.service.workflows._ontology_grounding import GROUNDING_MIN_CONFIDENCE
from opendv.verifier._v6b_ontology_ap import SOURCE_PREFIX_RE, classify_table_role_hint

_ANC = frozenset({"entity", "agreement", "event_occurrence", "party_role"})
_LBL = re.compile(
    r"(?:(?i:_name$|_label$|_desc$|_description$|_title$|^name$|^label$|^description$)"
    r"|[a-z0-9](?:Name|Label|Desc|Description|Title)$)"
)
_HIER = re.compile(r"(?i)^(?:parent_|child_|manager_|ultimate_)")
_ColPair = tuple[gm.ColumnGroundingResult, ColumnProfile | None]


class TentativeDeltaGroup(StrictModel):
    """Grouped AddAttribute + AddTableBinding delta awaiting steward confirmation."""

    concept_uri: str
    concept_name: str
    ops: list[od.OntologyDelta]
    tentative_match: TentativeMatchSpec


def _ap12_decision(
    tid: str,
    classified: bool,
    reason: str,
    declared_pks: Sequence[_ColPair],
    incoming_fk_count: int,
    qual_anc: gm.TableAnchorCandidate | None,
    row_count_est: int | None,
    *,
    table_role_hint: str | None = None,
) -> dict[str, Any]:
    return {
        "table_id": tid,
        "classified_as_ap12": classified,
        "reason_code": reason,
        "declared_pk_count": len(declared_pks),
        "incoming_fk_count": incoming_fk_count,
        "anchor_archetype": qual_anc.archetype if qual_anc is not None else None,
        "row_count_est": row_count_est,
        "table_role_hint": table_role_hint,
    }


def _has_col_lookup_ev(c: gm.ColumnGroundingResult) -> bool:
    top = c.choices[0] if c.choices else None
    is_enum_kind = bool(
        top
        and (
            top.entry_kind == "enumeration"
            or top.semantic_context.archetype == "code_classifier"
        )
    )
    return is_enum_kind or c.column_name.strip().lower().endswith(_ENUM_SUF)


def detect_ap12_tables(
    tables: Sequence[tuple[str, gm.TableGroundingResult, list[_ColPair]]],
    st: ProjectionState,
    r10s: Mapping[str, list[str]],
    r10m: Mapping[str, list[str]],
    containment_overlaps: Sequence[PkContainmentOverlap],
    *,
    table_profiles_by_id: Mapping[str, TableProfile],
    allow_role_prefix: bool,
) -> tuple[
    set[str],
    dict[str, tuple[str, str]],
    dict[str, list[om.ConceptTableBinding]],
    list[dict[str, Any]],
]:
    """Identify AP-12 lookup tables before containment index building and register enums."""
    outgoing_tids = {
        ov.left_table_id
        for ov in containment_overlaps
        if ov.confidence_tier != "LOW_SUPPRESSED"
    }
    incoming_counts: dict[str, int] = {}
    for ov in containment_overlaps:
        if ov.confidence_tier != "LOW_SUPPRESSED":
            incoming_counts[ov.right_table_id] = incoming_counts.get(ov.right_table_id, 0) + 1
    incoming_tids = set(incoming_counts)
    ap12_tids: set[str] = set()
    ap12_enums: dict[str, tuple[str, str]] = {}
    ap12_bindings: dict[str, list[om.ConceptTableBinding]] = {}
    decisions: list[dict[str, Any]] = []
    for tid, tbl, ccps in tables:
        r10 = set(r10s.get(tid, [])) | set(r10m.get(tid, []))
        act = [(c, cp) for c, cp in ccps if c.column_name not in r10]
        tp = table_profiles_by_id.get(tid)
        role_hint = classify_table_role_hint(tp, containment_overlaps) if tp is not None else None
        role_str = role_hint.role if role_hint is not None else None
        row_count_est = tp.row_count_est if tp is not None else None
        declared_pks = sorted_declared_pks(act)
        ct = SOURCE_PREFIX_RE.sub("", tbl.table_name)
        inc_cnt = incoming_counts.get(tid, 0)
        qual_anc = next(
            (
                a
                for a in tbl.inferred_table_anchors
                if a.suggested_predicate in {"skos:exactMatch", "skos:closeMatch"}
                and a.to_quantized_confidence() >= GROUNDING_MIN_CONFIDENCE
                and a.archetype in _ANC
            ),
            None,
        )
        if role_str in ("wide_multi_entity_candidate", "junction_link_table"):
            decisions.append(
                _ap12_decision(
                    tid,
                    False,
                    f"gate1_{role_str}",
                    declared_pks,
                    inc_cnt,
                    qual_anc,
                    row_count_est,
                    table_role_hint=role_str,
                )
            )
            continue
        if qual_anc is not None:
            decisions.append(
                _ap12_decision(
                    tid,
                    False,
                    "entity_anchor_veto",
                    declared_pks,
                    inc_cnt,
                    qual_anc,
                    row_count_est,
                    table_role_hint=role_str,
                )
            )
            continue
        pks = list(declared_pks)
        if not pks:
            has_tbl_ev = (tid in incoming_tids) or ct.strip().lower().startswith(
                ("ref_", "lookup_")
            )
            pks = [
                (c, cp)
                for c, cp in act
                if cp
                and not _LBL.search(c.column_name)
                and cp.null_ratio <= 0.01
                and c.inferred_value_profile.shape.distinct_ratio >= 0.99
                and looks_like_enum_column(c, cp, allow_pk=True, row_count_est=row_count_est)
                and (has_tbl_ev or _has_col_lookup_ev(c))
            ]
        if (
            len(pks) == 1
            and pks[0][0].choices
            and pks[0][0].choices[0].semantic_context.archetype == "identifier"
        ):
            decisions.append(
                _ap12_decision(
                    tid,
                    False,
                    "identifier_key_veto",
                    declared_pks,
                    inc_cnt,
                    qual_anc,
                    row_count_est,
                    table_role_hint=role_str,
                )
            )
            continue
        declared_or_role_fks = [
            (c, cp)
            for c, cp in act
            if is_foreign_fk_column(c.column_name, cp, allow_role_prefix=allow_role_prefix)
        ]
        pk_cp = pks[0][1] if len(pks) == 1 else None
        is_int_lookup = bool(
            pk_cp is not None
            and tid in incoming_tids
            and 1 <= pk_cp.distinct_count_est <= 10
            and pk_cp.sql_type.upper().split("(")[0]
            in ("INT", "INTEGER", "SMALLINT", "TINYINT", "BIGINT")
        )
        if (
            len(act) in (2, 3, 4)
            and len(pks) == 1
            and not declared_or_role_fks
            and tid not in outgoing_tids
            and (
                looks_like_enum_column(*pks[0], allow_pk=True, row_count_est=row_count_est)
                or is_int_lookup
            )
            and any(_LBL.search(c.column_name) for c, _ in act if c != pks[0][0])
        ):
            ap12_tids.add(tid)
            pkc = pks[0][0]
            su = pkc.choices[0].entry_id if pkc.choices else None
            eu = (st.s2e.get(su) if su else None) or f"urn:opendv:enum:{slugify_identifier(ct)}"
            obs = pkc.inferred_value_profile.shape.observed_enum_values
            enum_name = pascal_identifier(ct)
            source_table_bindings = [
                om.ConceptTableBinding(source_id=_sid(tid), table_id=tid, col_name=c.column_name)
                for c, _ in act
            ]
            st.put_enum(
                eu, enum_name, ct, obs, su, source_table_bindings=source_table_bindings
            )
            ap12_enums[tid] = (eu, enum_name)
            ap12_bindings[tid] = source_table_bindings
            decisions.append(
                _ap12_decision(
                    tid,
                    True,
                    "ap12_lookup_table",
                    declared_pks,
                    inc_cnt,
                    qual_anc,
                    row_count_est,
                    table_role_hint=role_str,
                )
            )
        else:
            reason = "unkeyed_no_lookup_evidence" if not declared_pks and not pks else "not_ap12"
            decisions.append(
                _ap12_decision(
                    tid,
                    False,
                    reason,
                    declared_pks,
                    inc_cnt,
                    qual_anc,
                    row_count_est,
                    table_role_hint=role_str,
                )
            )
    return ap12_tids, ap12_enums, ap12_bindings, decisions


def add_fk_rel(
    st: ProjectionState,
    a_uri: str,
    tgt: str,
    tid: str,
    c0: gm.ColumnGroundingResult,
    left_cols: Sequence[str],
    ub: str,
    unn: float,
    edge: LogicalFkEdge | None,
    ru: str,
    grain: str,
    desc: str,
) -> None:
    """Emit one AddRelationship op onto ProjectionState."""
    joined = "_".join(left_cols)
    slug_joined = slugify_identifier(joined)
    is_hier = (edge is not None and edge.edge_kind == "self_table_hierarchy") or (
        tgt == a_uri and _HIER.search(left_cols[0]) is not None
    )
    if is_hier:
        tl = f"hal_{slug_joined}"
    elif unn >= 0.95 and ub not in st.llk:
        tl = ub
    else:
        tl = f"{ub}_{slug_joined}"
    t0 = c0.choices[0] if c0.choices else None
    sem0 = t0.semantic_context if t0 else None
    r_cols = list(edge.right_cols) if edge else []
    std_prop = t0.entry_id if (t0 and t0.entry_kind == "object_property") else None
    st.add_rel(
        ru,
        relationship_name=pascal_identifier(joined),
        source_concept_uri=a_uri,
        target_concept_uri=tgt,
        cardinality="MANY_TO_ONE",
        target_link=tl,
        grain_semantics=grain,
        description=desc,
        standard_property_uri=std_prop,
        role_uri=sem0.role_uri if sem0 else None,
        played_by_uri=(sem0.played_by_uri or None) if sem0 else None,
        source_table_id=tid,
        source_col_name=left_cols[0],
        source_col_names=list(left_cols),
        target_col_name=r_cols[0] if r_cols else None,
        target_col_names=r_cols,
    )


def emit_composite_fk_edges(
    st: ProjectionState,
    a_uri: str,
    tid: str,
    tn: str,
    edges_for_tbl: Sequence[LogicalFkEdge],
    ccps: Sequence[_ColPair],
    ub: str,
    unn: float,
    mas_fk_cols: AbstractSet[str],
) -> set[str]:
    """Emit atomic multi-column AddRelationship deltas for composite FKs; return consumed cols."""
    col_map = {c.column_name: (c, cp) for c, cp in ccps}
    consumed: set[str] = set()
    for edge in edges_for_tbl:
        if len(edge.left_cols) < 2 or set(edge.left_cols) <= mas_fk_cols:
            continue
        pair = col_map.get(edge.left_cols[0])
        if pair is None:
            continue
        c0, cp0 = pair
        tgt = st.target_of(c0, cp0, tid, edge=edge)
        if tgt is None:
            continue
        if any(is_pii_column_result(*col_map[cn]) for cn in edge.left_cols if cn in col_map):
            st.tag(a_uri, "PII_ISOLATION")
        joined = "_".join(edge.left_cols)
        ru = (
            f"urn:opendv:{st.ns}:rel:{slugify_identifier(tid)}_"
            f"{slugify_identifier(joined)}_{slugify_identifier(edge.right_table_id)}"
        )
        add_fk_rel(
            st,
            a_uri,
            tgt,
            tid,
            c0,
            edge.left_cols,
            ub,
            unn,
            edge,
            ru,
            f"Per {tn}.({', '.join(edge.left_cols)})",
            f"Composite relationship via ({', '.join(edge.left_cols)})",
        )
        consumed.update(edge.left_cols)
    return consumed


def build_tentative_r8_group(
    tid: str,
    c: gm.ColumnGroundingResult,
    cp: ColumnProfile | None,
    target_concept_uri: str,
    target_concept_name: str,
) -> TentativeDeltaGroup | None:
    """Build one TentativeDeltaGroup for a non-BK r8 column, or None when no choices exist."""
    if not c.choices:
        return None
    top = c.choices[0]
    is_pii = is_pii_column_result(c, cp)
    attr = build_projected_attribute(
        c, cp, is_bk=False, is_pii=is_pii, std_prop_uri=None
    )
    ops: list[od.OntologyDelta] = [
        od.AddAttribute(concept_uri=target_concept_uri, attribute=attr),
        od.AddTableBinding(
            concept_uri=target_concept_uri,
            binding=om.ConceptTableBinding(
                source_id=_sid(tid),
                table_id=tid,
                col_name=c.column_name,
                attribute_name=attr.name,
            ),
        ),
    ]
    sh = c.inferred_value_profile.shape
    is_suppressed = bool(
        (cp is not None and cp.pii_tags)
        or c.inferred_value_profile.pii_tags
        or sh.pii_suppressed
    )
    if is_suppressed:
        samples: list[str] = []
    elif sh.observed_enum_values:
        samples = [str(v) for v in sh.observed_enum_values[:5]]
    elif cp is not None and cp.sample_values:
        samples = [str(v) for v in cp.sample_values if v is not None][:5]
    else:
        samples = []
    return TentativeDeltaGroup(
        concept_uri=target_concept_uri,
        concept_name=target_concept_name,
        ops=ops,
        tentative_match=TentativeMatchSpec(
            table_id=tid,
            col_name=c.column_name,
            suggested_target_uri=top.entry_id,
            suggested_label=top.label,
            confidence_point=top.confidence.point,
            confidence_lower=top.confidence.lower,
            confidence_upper=top.confidence.upper,
            review_reason=c.review_reason or c.no_match_category or "competing_candidates",
            sample_values=samples,
            runner_ups=[cand.label for cand in c.choices[1:4]],
        ),
    )


def collect_tentative_r8_groups(
    tid: str,
    r8_cols: Sequence[_ColPair],
    own_bk_names: AbstractSet[str],
    mas_fk_cols: AbstractSet[str],
    concept_uri: str,
    concept_name: str,
    out: list[TentativeDeltaGroup],
) -> None:
    """Append tentative r8 groups for non-BK, non-MAS-FK columns on an anchored table."""
    for c, cp in r8_cols:
        cn = c.column_name
        if cn in own_bk_names or cn in mas_fk_cols:
            continue
        grp = build_tentative_r8_group(tid, c, cp, concept_uri, concept_name)
        if grp is not None:
            out.append(grp)


def resolve_non_pii_bk_override(
    steward_answers: Mapping[str, str] | None,
    tid: str,
    act_col_names: Sequence[str],
    r8_set: set[str],
) -> str | None:
    """Resolve a non-PII BK-hold answer matching raw or slugified tid and clear r8."""
    if not steward_answers:
        return None
    slug_tid = slugify_identifier(tid)
    exact_keys = {tid, slug_tid, f"q-pk-{tid}", f"q-pk-{slug_tid}"}
    prefixes = (f"q-{tid}-", f"q-{slug_tid}-")
    col_by_lower = {cn.lower(): cn for cn in act_col_names}
    for key, raw_ans in steward_answers.items():
        if key.startswith(("q-pii-pk-", "q-junc-")):
            continue
        if key in exact_keys or key.startswith(prefixes):
            matched = col_by_lower.get(raw_ans.strip().lower())
            if matched is not None:
                r8_set.discard(matched)
                return matched
    return None


def filter_structural_clarifications(
    tables: Sequence[tuple[str, gm.TableGroundingResult, list[_ColPair]]],
    hld: Sequence[str],
    pks_by_tid: Mapping[str, Sequence[_ColPair]],
    r10_by_tid: Mapping[str, AbstractSet[str]],
    qs: Sequence[ClarificationQuestion],
    answered_question_ids: AbstractSet[str],
) -> list[ClarificationQuestion]:
    """Drop non-BK r8 questions and ensure every held table has a structural BK question."""
    held_set = set(hld)
    drop_qids: set[str] = set()
    by_tid: dict[str, tuple[gm.TableGroundingResult, list[_ColPair]]] = {}
    for tid, tbl, ccps in tables:
        by_tid[tid] = (tbl, ccps)
        slug_tid = slugify_identifier(tid)
        if tid not in held_set:
            for c, _ in ccps:
                drop_qids.add(f"q-{slug_tid}-{slugify_identifier(c.column_name)}")
        else:
            pk_names = {c.column_name for c, _ in pks_by_tid.get(tid, ())}
            for c, _ in ccps:
                if c.column_name not in pk_names:
                    drop_qids.add(f"q-{slug_tid}-{slugify_identifier(c.column_name)}")
    kept = [q for q in qs if q.question_id not in drop_qids]
    seen_qids = {q.question_id for q in kept}
    for tid in hld:
        if tid not in by_tid:
            continue
        slug_tid = slugify_identifier(tid)
        q_pk_id = f"q-pk-{slug_tid}"
        has_existing = any(
            q.question_id in {q_pk_id, f"q-pii-pk-{slug_tid}", f"q-junc-{slug_tid}"}
            or q.question_id.startswith(f"q-{slug_tid}-")
            for q in kept
        )
        if has_existing or q_pk_id in answered_question_ids or q_pk_id in seen_qids:
            continue
        tbl, ccps = by_tid[tid]
        r10 = r10_by_tid.get(tid, frozenset())
        act_cols = [c.column_name for c, _ in ccps if c.column_name not in r10]
        kept.append(
            ClarificationQuestion(
                question_id=q_pk_id,
                concept_name=pascal_identifier(SOURCE_PREFIX_RE.sub("", tbl.table_name)),
                title=f"Select business key for '{tbl.table_name}'",
                prompt=(
                    f"Table '{tbl.table_name}' has no clear primary business key. "
                    f"Which column uniquely identifies each record? "
                    f"Columns: {', '.join(act_cols[:12])}."
                ),
                sample_rows=[],
                impact_if_locked="Determines the permanent business identifier for this concept.",
                recommended_answer=None,
            )
        )
        seen_qids.add(q_pk_id)
    return kept


__all__ = [
    "_ANC",
    "_HIER",
    "_LBL",
    "TentativeDeltaGroup",
    "add_fk_rel",
    "build_tentative_r8_group",
    "collect_tentative_r8_groups",
    "detect_ap12_tables",
    "emit_composite_fk_edges",
    "filter_structural_clarifications",
    "resolve_non_pii_bk_override",
]

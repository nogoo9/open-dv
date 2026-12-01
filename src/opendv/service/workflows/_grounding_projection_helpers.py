"""Extracted multi-key projection, AP-12 lookup, composite FK, and Step-3 helpers."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet

from opendv.models import grounding as gm
from opendv.models import ontology as om
from opendv.models import ontology_deltas as od
from opendv.models.sources import ColumnProfile
from opendv.service.workflows._containment_projection import (
    ContainmentIndex,
    LogicalFkEdge,
    logical_fks_for_table,
)
from opendv.service.workflows._grounding_orchestrator_helpers import ProjectionState
from opendv.service.workflows._grounding_reranker import (
    build_projected_attribute as _attr,
)
from opendv.service.workflows._grounding_reranker import (
    is_foreign_fk_column as _fk,
)
from opendv.service.workflows._grounding_reranker import (
    is_pii_column_result as _pii,
)
from opendv.service.workflows._grounding_reranker import (
    looks_like_enum_column as _is_enum,
)
from opendv.service.workflows._grounding_reranker import (
    pascal_identifier as _pascal,
)
from opendv.service.workflows._grounding_reranker import (
    resolve_key_authority as _auth,
)
from opendv.service.workflows._grounding_reranker import (
    slugify_identifier as _slug,
)
from opendv.verifier._v6b_ontology_ap import SOURCE_PREFIX_RE

_ANC = frozenset({"entity", "agreement", "event_occurrence", "party_role"})
_CDK = frozenset({"seq_no", "line_no", "item_idx"})
_LBL = re.compile(
    r"(?:(?i:_name$|_label$|_desc$|_description$|_title$|^name$|^label$|^description$)"
    r"|[a-z0-9](?:Name|Label|Desc|Description|Title)$)"
)
_HIER = re.compile(r"(?i)^(?:parent_|child_|manager_|ultimate_)")

_ColPair = tuple[gm.ColumnGroundingResult, ColumnProfile | None]


def _row4(
    st: ProjectionState,
    a_uri: str,
    c: gm.ColumnGroundingResult,
    cp: ColumnProfile | None,
    *,
    bk: bool,
    ap12_enum: tuple[str, str] | None = None,
) -> None:
    t = c.choices[0] if c.choices else None
    if t is not None:
        su = t.entry_id if t.entry_kind in ("class", "enumeration", "individual_lifted") else None
        lbl, std_uri = t.label, t.entry_id
    else:
        su, lbl, std_uri = None, (ap12_enum[1] if ap12_enum else c.column_name), None
    eu = (
        (ap12_enum[0] if ap12_enum else None)
        or (st.s2e.get(su) if su else None)
        or f"urn:opendv:enum:{_slug(su or lbl)}"
    )
    obs = c.inferred_value_profile.shape.observed_enum_values
    if ap12_enum is None:
        st.put_enum(eu, _pascal(lbl), lbl, obs, su)
    if a_uri not in st.lhb:
        pii = _pii(c, cp)
        attr = _attr(c, cp, is_bk=bk, is_pii=pii, enum_uri=eu, std_prop_uri=std_uri)
        st.put_attr(a_uri, attr, pii=pii)


def _row6(
    st: ProjectionState,
    a_uri: str,
    tid: str,
    tn: str,
    c: gm.ColumnGroundingResult,
    cp: ColumnProfile | None,
    ub: str,
    unn: float,
    *,
    edge: LogicalFkEdge | None = None,
) -> None:
    t = c.choices[0] if c.choices else None
    pii = _pii(c, cp)
    sem = t.semantic_context if t else None
    tgt = st.target_of(c, cp, tid, edge=edge)
    if tgt is None:
        attr = _attr(c, cp, is_bk=False, is_pii=pii, std_prop_uri=t.entry_id if t else None)
        st.put_attr(a_uri, attr, pii=pii)
        return
    if pii:
        st.tag(a_uri, "PII_ISOLATION")
    is_self_hier = (edge is not None and edge.edge_kind == "self_table_hierarchy") or (
        tgt == a_uri and _HIER.search(c.column_name) is not None
    )
    if is_self_hier:
        tl = f"hal_{_slug(c.column_name)}"
    elif unn >= 0.95 and ub not in st.llk:
        tl = ub
    else:
        tl = f"{ub}_{_slug(c.column_name)}"
    ru = f"urn:opendv:{st.ns}:rel:{_slug(tid)}_{_slug(c.column_name)}"
    if ru in st.rus and edge is not None:
        ru = f"{ru}_{_slug(edge.right_table_id)}"
    r_cols = list(edge.right_cols) if edge else []
    st.add_rel(
        ru,
        relationship_name=_pascal(c.column_name),
        source_concept_uri=a_uri,
        target_concept_uri=tgt,
        cardinality="MANY_TO_ONE",
        target_link=tl,
        grain_semantics=f"Per {tn}.{c.column_name}",
        description=f"Relationship via {c.column_name}",
        standard_property_uri=t.entry_id if (t and t.entry_kind == "object_property") else None,
        role_uri=sem.role_uri if sem else None,
        played_by_uri=(sem.played_by_uri or None) if sem else None,
        source_table_id=tid,
        source_col_name=c.column_name,
        source_col_names=[c.column_name],
        target_col_name=r_cols[0] if r_cols else None,
        target_col_names=r_cols,
    )


def _emit_composite_fk_edges(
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
        any_pii = any(
            _pii(*col_map[cn]) for cn in edge.left_cols if cn in col_map
        )
        if any_pii:
            st.tag(a_uri, "PII_ISOLATION")
        joined_left = "_".join(edge.left_cols)
        if edge.edge_kind == "self_table_hierarchy" or (
            tgt == a_uri and _HIER.search(edge.left_cols[0]) is not None
        ):
            tl = f"hal_{_slug(joined_left)}"
        elif unn >= 0.95 and ub not in st.llk:
            tl = ub
        else:
            tl = f"{ub}_{_slug(joined_left)}"
        ru = (
            f"urn:opendv:{st.ns}:rel:{_slug(tid)}_"
            f"{_slug(joined_left)}_{_slug(edge.right_table_id)}"
        )
        t0 = c0.choices[0] if c0.choices else None
        sem0 = t0.semantic_context if t0 else None
        st.add_rel(
            ru,
            relationship_name=_pascal(joined_left),
            source_concept_uri=a_uri,
            target_concept_uri=tgt,
            cardinality="MANY_TO_ONE",
            target_link=tl,
            grain_semantics=f"Per {tn}.({', '.join(edge.left_cols)})",
            description=f"Composite relationship via ({', '.join(edge.left_cols)})",
            standard_property_uri=(
                t0.entry_id if (t0 and t0.entry_kind == "object_property") else None
            ),
            role_uri=sem0.role_uri if sem0 else None,
            played_by_uri=(sem0.played_by_uri or None) if sem0 else None,
            source_table_id=tid,
            source_col_name=edge.left_cols[0],
            source_col_names=list(edge.left_cols),
            target_col_name=edge.right_cols[0] if edge.right_cols else None,
            target_col_names=list(edge.right_cols),
        )
        consumed.update(edge.left_cols)
    return consumed


def _emit_own_bk(
    st: ProjectionState,
    a_uri: str,
    tid: str,
    c: gm.ColumnGroundingResult,
    cp: ColumnProfile | None,
    *,
    bk_done: bool,
    alts: AbstractSet[str],
    sem: gm.SemanticContext | None,
    std_prop_uri: str | None,
) -> bool:
    if a_uri in st.lhb:
        if c.column_name in st.lhb[a_uri]:
            st.bind(a_uri, tid, c.column_name)
        else:
            st.put_attr(a_uri, _attr(c, cp, is_bk=False, is_pii=False, std_prop_uri=std_prop_uri))
            st.add_rel(
                f"urn:opendv:{st.ns}:rel:sal_{_slug(tid)}_{_slug(c.column_name)}",
                relationship_name=f"SameAs_{_pascal(c.column_name)}",
                source_concept_uri=a_uri,
                target_concept_uri=a_uri,
                cardinality="ONE_TO_ONE",
                target_link=f"sal_{_slug(st.cn[a_uri])}",
                grain_semantics=f"Crosswalk {c.column_name}",
                description=f"Same-as link for {c.column_name}",
                source_table_id=tid,
                source_col_name=c.column_name,
                source_col_names=[c.column_name],
                target_col_name=next(iter(sorted(st.lhb[a_uri])), None),
            )
        return bk_done

    alt = bk_done and c.column_name in alts and not (cp and cp.is_pk)
    st.put_attr(a_uri, _attr(c, cp, is_bk=not alt, is_pii=False, std_prop_uri=std_prop_uri))
    st.bind(a_uri, tid, c.column_name)
    if not alt:
        bk_done = True
        tier, bkcc, anm = _auth(c.column_name, sem)
        st.dl.append(
            od.SetConceptKeyAuthority(
                concept_uri=a_uri, key_authority_tier=tier, bkcc_default=bkcc
            )
        )
        st.dl.append(
            od.AddKeyAuthorityPattern(
                concept_uri=a_uri,
                pattern=om.KeyAuthorityPattern(
                    tier=tier,
                    authority_name=anm,
                    column_patterns=[c.column_name],
                    bkcc_policy=bkcc or "LOCAL",
                ),
            )
        )
    return bk_done


def _project_step3_table(
    st: ProjectionState,
    tid: str,
    tbl: gm.TableGroundingResult,
    ccps: list[_ColPair],
    *,
    r9_cols: list[_ColPair],
    pb_cols: list[_ColPair],
    r10s: Mapping[str, list[str]],
    r10m: Mapping[str, list[str]],
    mas_fk_cols: AbstractSet[str],
    mas_cdk: str | None,
    own_bk_names: AbstractSet[str],
    c_idx: ContainmentIndex,
    ap12_enums: Mapping[str, tuple[str, str]],
    allow_role_prefix: bool,
) -> None:
    """Run unified 7-tier Step-3 projection over Row 9 and Phase B columns."""
    a_uri = st.tc[tid]
    for cn in r10s.get(tid, []):
        st.con(a_uri, "system_surrogate_cols", f"{tid}:{cn}")
    for cn in r10m.get(tid, []):
        st.con(a_uri, "system_metadata_cols", f"{tid}:{cn}")
    for p in tbl.paired_columns:
        if p.kind in ("amount_currency", "effective_interval") and len(p.columns) == 2:
            ck = "amount_currency_pairs" if p.kind == "amount_currency" else "effective_interval"
            st.con(a_uri, ck, f"{tid}:{p.columns[0]}:{p.columns[1]}")

    alts = {cn for p in tbl.paired_columns if p.kind == "alternative_keys" for cn in p.columns}
    edges_for_tbl = logical_fks_for_table(c_idx, tid)
    single_edge_by_col = {e.left_cols[0]: e for e in edges_for_tbl if len(e.left_cols) == 1}
    fk_cols_for_tid = c_idx.fk_cols_by_table.get(tid, frozenset())

    step3_cols = [x for x in (*r9_cols, *pb_cols) if x[0].column_name not in mas_fk_cols]
    unn = max(
        0.0,
        1.0
        - sum(
            cp.null_ratio
            for c, cp in step3_cols
            if cp
            and (
                (
                    c.choices
                    and (
                        (
                            c.choices[0].entry_kind == "object_property"
                            and bool(
                                c.choices[0].semantic_context.target_entity_uri
                                or c.choices[0].semantic_context.played_by_uri
                                or cp.fk_ref
                            )
                        )
                        or c.choices[0].semantic_context.archetype == "party_role"
                        or (
                            c.choices[0].semantic_context.archetype in _ANC - {"party_role"}
                            and c.choices[0].entry_id != a_uri
                            and st.s2u.get(c.choices[0].entry_id) != a_uri
                        )
                    )
                )
                or c.column_name in single_edge_by_col
                or bool(cp.fk_ref)
            )
        ),
    )
    ub = f"lnk_{_slug(SOURCE_PREFIX_RE.sub('', tbl.table_name))}"
    consumed_composite = _emit_composite_fk_edges(
        st, a_uri, tid, tbl.table_name, edges_for_tbl, ccps, ub, unn, mas_fk_cols
    )
    bk_done = False

    for c, cp in step3_cols:
        cn = c.column_name
        is_cdk = cn == mas_cdk
        pii = _pii(c, cp)
        is_own_bk = cn in own_bk_names and not pii and not is_cdk
        top = c.choices[0] if c.choices else None
        sem = top.semantic_context if top else None
        ek = top.entry_kind if top else None
        arch = sem.archetype if sem else None
        edge = single_edge_by_col.get(cn)
        std_prop = top.entry_id if top else None

        if cn in consumed_composite:
            if is_own_bk:
                bk_done = _emit_own_bk(
                    st, a_uri, tid, c, cp, bk_done=bk_done, alts=alts, sem=sem,
                    std_prop_uri=std_prop,
                )
            continue

        if (
            top is not None
            and sem is not None
            and top.origin_kind == "project_graph_a"
            and arch != "identifier"
            and ek not in ("object_property", "enumeration")
            and (
                ek == "datatype_property"
                or sem.domain_entity_uri == a_uri
                or top.entry_id == a_uri
            )
        ):
            st.put_attr(
                a_uri, _attr(c, cp, is_bk=False, is_pii=pii, std_prop_uri=std_prop), pii=pii
            )
        elif edge is not None and edge.target_is_ap12 and edge.right_table_id in ap12_enums:
            _row4(st, a_uri, c, cp, bk=is_own_bk, ap12_enum=ap12_enums[edge.right_table_id])
        elif top is not None and sem is not None and arch == "identifier":
            if pii or is_cdk:
                st.put_attr(
                    a_uri, _attr(c, cp, is_bk=False, is_pii=pii, std_prop_uri=std_prop), pii=pii
                )
                continue
            ent_uri = sem.identified_entity_uri
            is_fk_col = _fk(
                cn,
                cp,
                ent_uri,
                a_uri,
                containment_fk_cols=fk_cols_for_tid,
                allow_role_prefix=allow_role_prefix,
            )
            own = is_own_bk or (
                not is_fk_col
                and (
                    ent_uri == a_uri
                    or st.s2u.get(ent_uri or "") == a_uri
                    or (
                        ent_uri is None
                        and (cp is None or cp.fk_ref is None)
                        and (
                            bool(cp and cp.is_pk)
                            or c.inferred_value_profile.shape.distinct_ratio >= 0.95
                            or sem.domain_entity_uri == a_uri
                        )
                    )
                )
            )
            if own:
                bk_done = _emit_own_bk(
                    st, a_uri, tid, c, cp, bk_done=bk_done, alts=alts, sem=sem,
                    std_prop_uri=std_prop,
                )
                if is_fk_col or edge is not None:
                    _row6(st, a_uri, tid, tbl.table_name, c, cp, ub, unn, edge=edge)
            else:
                _row6(st, a_uri, tid, tbl.table_name, c, cp, ub, unn, edge=edge)
        elif top is not None and (
            arch == "code_classifier"
            or ek == "enumeration"
            or (ek == "individual_lifted" and arch not in _ANC)
        ):
            _row4(st, a_uri, c, cp, bk=bool(cp and cp.is_pk and not is_cdk))
        elif top is not None and sem is not None and (
            ek == "datatype_property"
            or arch in ("value_object", "temporal", "quantity_measure")
            or (sem.pii_category_hint is not None and arch not in _ANC)
            or (arch in _ANC and (top.entry_id == a_uri or st.s2u.get(top.entry_id) == a_uri))
            or (
                ek == "object_property"
                and not (
                    sem.target_entity_uri or sem.played_by_uri or (cp and cp.fk_ref)
                    or edge is not None
                )
            )
        ):
            has_tgt = bool(
                sem.target_entity_uri or sem.played_by_uri or (cp and cp.fk_ref)
                or edge is not None
            )
            if _is_enum(c, cp):
                _row4(st, a_uri, c, cp, bk=False)
            elif (
                (
                    _HIER.search(cn)
                    or (edge is not None and edge.edge_kind == "self_table_hierarchy")
                )
                and has_tgt
                and not is_cdk
            ):
                _row6(st, a_uri, tid, tbl.table_name, c, cp, ub, unn, edge=edge)
            else:
                st.put_attr(
                    a_uri, _attr(c, cp, is_bk=False, is_pii=pii, std_prop_uri=std_prop), pii=pii
                )
        elif (
            (
                (
                    top is not None
                    and (
                        (
                            ek == "object_property"
                            and bool(
                                (sem and (sem.target_entity_uri or sem.played_by_uri))
                                or (cp and cp.fk_ref)
                                or edge is not None
                            )
                        )
                        or arch in _ANC
                    )
                )
                or edge is not None
                or (cp and cp.fk_ref)
                or (
                    top is None
                    and _fk(
                        cn,
                        cp,
                        containment_fk_cols=fk_cols_for_tid,
                        allow_role_prefix=allow_role_prefix,
                    )
                )
            )
            and not is_cdk
        ):
            if is_own_bk:
                bk_done = _emit_own_bk(
                    st, a_uri, tid, c, cp, bk_done=bk_done, alts=alts, sem=sem,
                    std_prop_uri=std_prop,
                )
            _row6(st, a_uri, tid, tbl.table_name, c, cp, ub, unn, edge=edge)
        elif top is not None and _is_enum(c, cp):
            _row4(st, a_uri, c, cp, bk=False)
        elif is_own_bk:
            bk_done = _emit_own_bk(
                st, a_uri, tid, c, cp, bk_done=bk_done, alts=alts, sem=sem, std_prop_uri=std_prop
            )
        else:
            st.put_attr(
                a_uri, _attr(c, cp, is_bk=False, is_pii=pii, std_prop_uri=std_prop), pii=pii
            )
            if top is None and c.suggested_broad_parent_uri:
                st.con(a_uri, "suggested_broad_parents", c.suggested_broad_parent_uri)

    col_pair_map = {c.column_name: (c, cp) for c, cp in ccps}
    for sh_edge in edges_for_tbl:
        if sh_edge.edge_kind == "self_table_hierarchy" and len(sh_edge.left_cols) == 1:
            sh_cn = sh_edge.left_cols[0]
            if (
                sh_cn not in consumed_composite
                and sh_cn not in mas_fk_cols
                and sh_cn in col_pair_map
            ):
                sh_ru = f"urn:opendv:{st.ns}:rel:{_slug(tid)}_{_slug(sh_cn)}"
                if sh_ru not in st.rus and f"{sh_ru}_{_slug(sh_edge.right_table_id)}" not in st.rus:
                    sh_c, sh_cp = col_pair_map[sh_cn]
                    _row6(st, a_uri, tid, tbl.table_name, sh_c, sh_cp, ub, unn, edge=sh_edge)


__all__ = [
    "_ANC",
    "_CDK",
    "_HIER",
    "_LBL",
    "_emit_composite_fk_edges",
    "_project_step3_table",
    "_row4",
    "_row6",
]

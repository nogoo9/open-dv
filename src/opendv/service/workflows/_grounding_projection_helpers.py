"""Extracted multi-key projection, AP-12 lookup, composite FK, and Step-3 helpers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet

from opendv.models import grounding as gm
from opendv.models import ontology as om
from opendv.models.pii_tokenizer import find_pii_spans, has_redacted_placeholder
from opendv.models.sources import ColumnProfile
from opendv.service.workflows import _grounding_reranker_helpers as _rh
from opendv.service.workflows._containment_projection import (
    ContainmentIndex,
    LogicalFkEdge,
    logical_fks_for_table,
)
from opendv.service.workflows._grounding_orchestrator_helpers import ProjectionState, _sid
from opendv.service.workflows._grounding_tentative_helpers import (
    _ANC,
    _HIER,
    _LBL,
    TentativeDeltaGroup,
    collect_tentative_r8_groups,
)
from opendv.service.workflows._grounding_tentative_helpers import (
    add_fk_rel as _add_fk_rel,
)
from opendv.service.workflows._grounding_tentative_helpers import (
    emit_composite_fk_edges as _emit_composite_fk_edges,
)
from opendv.verifier._v6b_ontology_ap import SOURCE_PREFIX_RE

_attr = _rh.build_projected_attribute
_fk = _rh.is_foreign_fk_column
_pii = _rh.is_pii_column_result
_is_enum = _rh.looks_like_enum_column
_pascal = _rh.pascal_identifier
_slug = _rh.slugify_identifier

_CDK = frozenset({"seq_no", "line_no", "item_idx"})

_ColPair = tuple[gm.ColumnGroundingResult, ColumnProfile | None]
_BkRec = tuple[tuple[bool, int, int], str, gm.SemanticContext | None]


def _bk_sk(cp: ColumnProfile | None, idx: int) -> tuple[bool, int, int]:
    return (cp is None or cp.pk_ord is None, (cp.pk_ord or 0) if cp else 0, idx)


def _row4(
    st: ProjectionState,
    a_uri: str,
    c: gm.ColumnGroundingResult,
    cp: ColumnProfile | None,
    *,
    bk: bool,
    ap12_enum: tuple[str, str] | None = None,
    tid: str | None = None,
    ap12_source_bindings: Sequence[om.ConceptTableBinding] = (),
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
    sh = c.inferred_value_profile.shape
    obs = sh.observed_enum_values
    if ap12_enum is None:
        if (
            not obs
            and cp is not None
            and (
                sh.looks_like_enum
                or (cp.shape_stats is not None and cp.shape_stats.looks_like_enum)
            )
            and not _pii(c, cp)
            and not cp.pii_tags
            and not sh.pii_suppressed
            and not (cp.shape_stats and cp.shape_stats.pii_suppressed)
        ):
            obs = [
                vf.value
                for vf in cp.top_value_frequencies
                if vf.value
                and vf.value.strip()
                and "<MASKED_PII" not in vf.value
                and not vf.value.startswith("<PII:")
                and not has_redacted_placeholder(vf.value)
                and not find_pii_spans(
                    vf.value, col_name=cp.col_name, include_redacted_leaks=True
                )
            ]
        sb = ap12_source_bindings or (
            [om.ConceptTableBinding(source_id=_sid(tid), table_id=tid, col_name=c.column_name)]
            if tid
            else ()
        )
        st.put_enum(eu, _pascal(lbl), lbl, obs, su, source_table_bindings=sb)
    if a_uri not in st.lhb:
        pii = _pii(c, cp)
        attr = _attr(c, cp, is_bk=bk, is_pii=pii, enum_uri=eu, std_prop_uri=std_uri)
        st.put_attr(a_uri, attr, pii=pii, tid=tid, col_name=c.column_name)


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
    tgt = st.target_of(c, cp, tid, edge=edge)
    if tgt is None:
        attr = _attr(c, cp, is_bk=False, is_pii=pii, std_prop_uri=t.entry_id if t else None)
        st.put_attr(a_uri, attr, pii=pii, tid=tid, col_name=c.column_name)
        return
    if pii:
        st.tag(a_uri, "PII_ISOLATION")
    ru = f"urn:opendv:{st.ns}:rel:{_slug(tid)}_{_slug(c.column_name)}"
    if ru in st.rus and edge is not None:
        ru = f"{ru}_{_slug(edge.right_table_id)}"
    _add_fk_rel(
        st, a_uri, tgt, tid, c, [c.column_name], ub, unn, edge, ru,
        f"Per {tn}.{c.column_name}", f"Relationship via {c.column_name}",
    )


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
    col_idx: int,
    bk_records: list[_BkRec],
) -> bool:
    pii = _pii(c, cp)
    if a_uri in st.lhb:
        if c.column_name in st.lhb[a_uri]:
            attr_nm = c.column_name if c.column_name in st.ats.get(a_uri, ()) else None
            st.bind(a_uri, tid, c.column_name, attribute_name=attr_nm)
        else:
            attr = _attr(c, cp, is_bk=False, is_pii=pii, std_prop_uri=std_prop_uri)
            st.put_attr(a_uri, attr, pii=pii, tid=tid, col_name=c.column_name)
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
    attr = _attr(c, cp, is_bk=not alt, is_pii=pii, std_prop_uri=std_prop_uri)
    st.put_attr(a_uri, attr, pii=pii, tid=tid, col_name=c.column_name)
    if not alt:
        bk_done = True
        bk_records.append((_bk_sk(cp, col_idx), c.column_name, sem))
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
    ap12_source_bindings: Mapping[str, Sequence[om.ConceptTableBinding]] | None = None,
    allow_role_prefix: bool,
    r8_cols: Sequence[_ColPair] = (),
    tentative_out: list[TentativeDeltaGroup] | None = None,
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
    seen_s3 = {c.column_name for c, _ in step3_cols}
    missing_bks = own_bk_names - seen_s3 - mas_fk_cols
    if missing_bks:
        step3_cols.extend((c, cp) for c, cp in ccps if c.column_name in missing_bks)

    s_edge_cols = single_edge_by_col.keys()
    unn = max(
        0.0,
        1.0 - sum(
            cp.null_ratio
            for c, cp in step3_cols
            if cp is not None and _rh.is_step3_rel_col(c, cp, s_edge_cols, a_uri, st.s2u, _ANC)
        ),
    )
    ub = f"lnk_{_slug(SOURCE_PREFIX_RE.sub('', tbl.table_name))}"
    consumed_composite = _emit_composite_fk_edges(
        st, a_uri, tid, tbl.table_name, edges_for_tbl, ccps, ub, unn, mas_fk_cols
    )
    col_order = {c.column_name: idx for idx, (c, _) in enumerate(ccps)}
    bk_records: list[_BkRec] = []
    bk_done = False

    def _rec(
        c: gm.ColumnGroundingResult, cp: ColumnProfile | None, sem: gm.SemanticContext | None
    ) -> None:
        nonlocal bk_done
        if a_uri not in st.lhb:
            bk_done = True
            bk_records.append((_bk_sk(cp, col_order.get(c.column_name, 0)), c.column_name, sem))

    def _put(
        c: gm.ColumnGroundingResult, cp: ColumnProfile | None, bk: bool, pii: bool,
        std: str | None, sem: gm.SemanticContext | None = None,
    ) -> None:
        st.put_attr(
            a_uri, _attr(c, cp, is_bk=bk, is_pii=pii, std_prop_uri=std),
            pii=pii, tid=tid, col_name=c.column_name,
        )
        if bk:
            _rec(c, cp, sem)

    def _r4(
        c: gm.ColumnGroundingResult, cp: ColumnProfile | None, bk: bool,
        sem: gm.SemanticContext | None, ap12_e: tuple[str, str] | None = None,
        sb: Sequence[om.ConceptTableBinding] = (),
    ) -> None:
        _row4(st, a_uri, c, cp, bk=bk, ap12_enum=ap12_e, tid=tid, ap12_source_bindings=sb)
        if bk:
            _rec(c, cp, sem)

    def _r6(
        c: gm.ColumnGroundingResult, cp: ColumnProfile | None, edge: LogicalFkEdge | None
    ) -> None:
        _row6(st, a_uri, tid, tbl.table_name, c, cp, ub, unn, edge=edge)

    def _do_bk(
        c: gm.ColumnGroundingResult, cp: ColumnProfile | None,
        sem: gm.SemanticContext | None, std: str | None,
    ) -> None:
        nonlocal bk_done
        bk_done = _emit_own_bk(
            st, a_uri, tid, c, cp, bk_done=bk_done, alts=alts, sem=sem,
            std_prop_uri=std, col_idx=col_order.get(c.column_name, 0), bk_records=bk_records,
        )

    for c, cp in step3_cols:
        cn = c.column_name
        is_cdk = cn == mas_cdk
        pii = _pii(c, cp)
        is_own_bk = cn in own_bk_names and not is_cdk
        top = c.choices[0] if c.choices else None
        sem = top.semantic_context if top else None
        ek = top.entry_kind if top else None
        arch = sem.archetype if sem else None
        edge = single_edge_by_col.get(cn)
        std_prop = top.entry_id if top else None
        has_tgt = bool(
            (sem and (sem.target_entity_uri or sem.played_by_uri))
            or (cp and cp.fk_ref)
            or edge is not None
        )

        if cn in consumed_composite:
            if is_own_bk:
                _do_bk(c, cp, sem, std_prop)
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
            _put(c, cp, is_own_bk, pii, std_prop, sem)
        elif edge is not None and edge.target_is_ap12 and edge.right_table_id in ap12_enums:
            sb = (ap12_source_bindings or {}).get(edge.right_table_id, ())
            _r4(c, cp, is_own_bk, sem, ap12_enums[edge.right_table_id], sb)
        elif top is not None and sem is not None and arch == "identifier":
            if (pii and not is_own_bk) or is_cdk:
                _put(c, cp, False, pii, std_prop)
                continue
            ent_uri = sem.identified_entity_uri
            is_fk_col = _fk(
                cn, cp, ent_uri, a_uri, containment_fk_cols=fk_cols_for_tid,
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
                _do_bk(c, cp, sem, std_prop)
                if is_fk_col or edge is not None:
                    _r6(c, cp, edge)
            else:
                _r6(c, cp, edge)
        elif top is not None and (
            arch == "code_classifier"
            or ek == "enumeration"
            or (ek == "individual_lifted" and arch not in _ANC)
        ):
            _r4(c, cp, is_own_bk, sem)
        elif top is not None and sem is not None and (
            ek == "datatype_property"
            or arch in ("value_object", "temporal", "quantity_measure")
            or (sem.pii_category_hint is not None and arch not in _ANC)
            or (arch in _ANC and (top.entry_id == a_uri or st.s2u.get(top.entry_id) == a_uri))
            or (ek == "object_property" and not has_tgt)
        ):
            if _is_enum(c, cp):
                _r4(c, cp, is_own_bk, sem)
            elif (
                (
                    _HIER.search(cn)
                    or (edge is not None and edge.edge_kind == "self_table_hierarchy")
                )
                and has_tgt
                and not is_cdk
            ):
                if is_own_bk:
                    _do_bk(c, cp, sem, std_prop)
                _r6(c, cp, edge)
            else:
                _put(c, cp, is_own_bk, pii, std_prop, sem)
        elif (
            (
                (top is not None and ((ek == "object_property" and has_tgt) or arch in _ANC))
                or edge is not None
                or (cp and cp.fk_ref)
                or (
                    top is None
                    and _fk(
                        cn, cp, containment_fk_cols=fk_cols_for_tid,
                        allow_role_prefix=allow_role_prefix,
                    )
                )
            )
            and not is_cdk
        ):
            if is_own_bk:
                _do_bk(c, cp, sem, std_prop)
            _r6(c, cp, edge)
        elif top is not None and _is_enum(c, cp):
            _r4(c, cp, is_own_bk, sem)
        elif is_own_bk:
            _do_bk(c, cp, sem, std_prop)
        else:
            _put(c, cp, False, pii, std_prop)
            if top is None and c.suggested_broad_parent_uri:
                st.con(a_uri, "suggested_broad_parents", c.suggested_broad_parent_uri)

    if tentative_out is not None and r8_cols:
        collect_tentative_r8_groups(
            tid, r8_cols, own_bk_names, mas_fk_cols, a_uri, st.cn.get(a_uri, a_uri), tentative_out
        )

    if bk_records and a_uri not in st.lhb:
        st.dl.extend(_rh.coalesce_key_authority_deltas(a_uri, bk_records))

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
                    _r6(sh_c, sh_cp, sh_edge)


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

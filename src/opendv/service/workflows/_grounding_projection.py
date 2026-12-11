"""4-step deterministic projection from GroundingResponse into 36-op OntologyDelta list."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Any

from pydantic import Field

from opendv.grounding.spi import KnowledgeSource
from opendv.models import grounding as gm
from opendv.models import ontology as om
from opendv.models import ontology_deltas as od
from opendv.models.diagnostics import ClarificationQuestion, StrictModel
from opendv.models.enrichment import EnrichmentProjectionResult
from opendv.models.events import GroundingReceipt
from opendv.models.grounding_ext import CatalogDescriptionBundle
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.project import EvolutionLockSpec
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.service._mcp_grounding_helpers import build_clean_cluster_descriptions
from opendv.service.workflows._containment_projection import (
    LogicalFkEdge,
    build_containment_index,
    logical_fks_for_table,
)
from opendv.service.workflows._grounding_orchestrator import (
    ProjectionState,
    emit_junction_relationships,
)
from opendv.service.workflows._grounding_projection_helpers import (
    _CDK,
    _project_step3_table,
    _row4,
    _row6,
)
from opendv.service.workflows._grounding_reranker import (
    is_foreign_fk_column as _fk,
)
from opendv.service.workflows._grounding_reranker import (
    is_pii_column_result as _pii,
)
from opendv.service.workflows._grounding_reranker import (
    pascal_identifier as _pascal,
)
from opendv.service.workflows._grounding_reranker import (
    slugify_identifier as _slug,
)
from opendv.service.workflows._grounding_reranker import (
    triage_phase_a_tables,
)
from opendv.service.workflows._grounding_reranker_helpers import (
    build_pii_pk_clarification as _pii_pk_q,
)
from opendv.service.workflows._grounding_reranker_helpers import (
    select_own_business_keys as _pick_keys,
)
from opendv.service.workflows._grounding_reranker_helpers import (
    sorted_declared_pks as _sorted_pks,
)
from opendv.service.workflows._grounding_tentative_helpers import (
    TentativeDeltaGroup,
    filter_structural_clarifications,
    resolve_non_pii_bk_override,
)
from opendv.service.workflows._grounding_tentative_helpers import (
    detect_ap12_tables as _detect_ap12_tables,
)
from opendv.service.workflows._ontology_grounding import GROUNDING_MIN_CONFIDENCE
from opendv.verifier._v6b_ontology_ap import SOURCE_PREFIX_RE

_ColPair = tuple[gm.ColumnGroundingResult, ColumnProfile | None]


class GroundingProjectionResult(StrictModel):
    """Deterministic Step 4-5 projection outputs from a GroundingResponse."""

    suggested_deltas: list[od.OntologyDelta] = Field(default_factory=list)
    tentative_deltas: list[TentativeDeltaGroup] = Field(default_factory=list)
    clarification_questions: list[ClarificationQuestion] = Field(default_factory=list)
    system_surrogate_cols: list[str] = Field(default_factory=list)
    system_metadata_cols: list[str] = Field(default_factory=list)
    held_table_ids: list[str] = Field(default_factory=list)
    ap12_decisions: list[dict[str, Any]] = Field(default_factory=list)
    enrichment_projection: EnrichmentProjectionResult | None = None


def project_grounding_to_deltas(
    response: gm.GroundingResponse,
    *,
    table_profiles: Sequence[TableProfile],
    existing_ontology: om.GraphAOntology,
    table_id_map: Mapping[str, str],
    receipts_by_id: Mapping[str, GroundingReceipt],
    evolution_locks: Sequence[EvolutionLockSpec] = (),
    source: KnowledgeSource | None = None,
    containment_overlaps: Sequence[PkContainmentOverlap] = (),
    answered_question_ids: AbstractSet[str] = frozenset(),
    steward_answers: Mapping[str, str] | None = None,
    catalog_metadata: Mapping[str, CatalogDescriptionBundle] | None = None,
    active_glossary_labels: AbstractSet[str] = frozenset(),
) -> GroundingProjectionResult:
    """Project GroundingResponse into OntologyDelta ops in 4 deterministic steps."""
    cps = {(t.table_id, c.col_name): c for t in table_profiles for c in t.columns}
    tbl_descs: dict[str, dict[str, str]] = {}
    if catalog_metadata and table_profiles:
        syn_sp = SourceProfile(
            source_id="projection",
            schema_fingerprint="",
            table_count=len(table_profiles),
            tables=list(table_profiles),
        )
        tbl_descs, _ = build_clean_cluster_descriptions(
            [syn_sp],
            catalog_metadata,
            {t.table_id for t in table_profiles},
            active_glossary_labels,
        )
    st = ProjectionState(
        existing_ontology, response, cps, table_id_map, receipts_by_id, evolution_locks,
        src=source,
        tbl_descs=tbl_descs,
    )
    tables: list[tuple[
        str, gm.TableGroundingResult, list[tuple[gm.ColumnGroundingResult, ColumnProfile | None]],
    ]] = []
    for t in response.tables:
        tid = (
            table_id_map.get(t.table_id or t.table_name)
            or t.table_id
            or table_id_map.get(t.table_name)
            or t.table_name
        )
        tables.append((tid, t, [(c, cps.get((tid, c.column_name))) for c in t.columns]))

    # Step 1: Phase A Triage
    r8m, r9m, pbm, r10s, r10m, qs, sur, met = triage_phase_a_tables(
        tables, answered_question_ids=answered_question_ids
    )

    # Pre-Step-2: AP-12 lookup detection + ContainmentIndex construction
    tp_by_id = {t.table_id: t for t in table_profiles}
    allow_role_prefix = not bool(containment_overlaps)
    ap12, ap12_enums, ap12_bindings, ap12_decisions = _detect_ap12_tables(
        tables,
        st,
        r10s,
        r10m,
        containment_overlaps,
        table_profiles_by_id=tp_by_id,
        allow_role_prefix=allow_role_prefix,
    )
    c_idx = build_containment_index(
        table_profiles,
        containment_overlaps,
        table_id_map=table_id_map,
        ap12_table_ids=ap12,
    )
    st.c_idx = c_idx

    # Step 2: Row 2 Table-Anchor Resolution & Structural Guards
    juncs: list[tuple[gm.TableGroundingResult, str, list[_ColPair]]] = []
    mas: list[tuple[gm.TableGroundingResult, str, list[_ColPair], LogicalFkEdge | None, str]] = []
    roles: list[
        tuple[gm.TableGroundingResult, str, list[_ColPair], gm.TableAnchorCandidate]
    ] = []
    hld: list[str] = []
    own_keys_by_tid: dict[str, list[gm.ColumnGroundingResult]] = {}
    pii_opts_by_tid: dict[str, tuple[bool, bool, str | None]] = {}
    pks_by_tid: dict[str, list[_ColPair]] = {}
    r10_by_tid: dict[str, set[str]] = {}

    for tid, tbl, ccps in tables:
        if tid in ap12:
            continue
        r8, r10 = r8m[tid], set(r10s.get(tid, [])) | set(r10m.get(tid, []))
        r10_by_tid[tid] = r10
        act = [(c, cp) for c, cp in ccps if c.column_name not in r10]
        pks = _sorted_pks(act)
        pks_by_tid[tid] = pks
        edges = [e for e in logical_fks_for_table(c_idx, tid) if not e.target_is_ap12]
        edge_cols = {col for e in edges for col in e.left_cols}
        uncovered_fks = [
            (c, cp)
            for c, cp in act
            if c.column_name not in edge_cols
            and _fk(c.column_name, cp, allow_role_prefix=allow_role_prefix)
        ]
        all_fk_cols = edge_cols | {c.column_name for c, _ in uncovered_fks}
        entity_fk_count = len(edges) + len(uncovered_fks)
        non_fk_pks = [(c, cp) for c, cp in pks if c.column_name not in all_fk_cols]
        ct = SOURCE_PREFIX_RE.sub("", tbl.table_name)

        mas_parent_edges = [e for e in edges if set(e.left_cols) <= {c.column_name for c, _ in pks}]
        uncovered_fk_pks = [(c, cp) for c, cp in uncovered_fks if cp and cp.is_pk]
        if (
            len(pks) >= 2
            and len(non_fk_pks) == 1
            and (len(mas_parent_edges) + len(uncovered_fk_pks)) == 1
            and (
                (kn := non_fk_pks[0][0].column_name.lower()) in _CDK
                or kn.endswith(("_seq", "_line_no"))
                or (
                    non_fk_pks[0][1] is not None
                    and non_fk_pks[0][1].distinct_count_est <= 25
                    and non_fk_pks[0][0].inferred_value_profile.shape.distinct_ratio <= 0.25
                )
            )
        ):
            mas.append(
                (
                    tbl,
                    tid,
                    ccps,
                    mas_parent_edges[0] if mas_parent_edges else None,
                    non_fk_pks[0][0].column_name,
                )
            )
            continue

        has_pii_pk = bool(pks) and any(_pii(c, cp) for c, cp in pks)
        pii_pk_answered = False
        allow_fb = False
        waive_pii = False
        ovr_col: str | None = None
        if has_pii_pk:
            q_pii_id = f"q-pii-pk-{_slug(tid)}"
            if q_pii_id not in answered_question_ids:
                qs.append(_pii_pk_q(tid, tbl, act, pks, all_fk_cols, r8))
                hld.append(tid)
                continue
            pii_pk_answered = True
            ans = (steward_answers or {}).get(q_pii_id)
            if ans == "waive_pii_pk":
                waive_pii = True
            elif ans and ans != "isolate_pii_use_non_pii_bk" and any(
                c.column_name == ans for c, _ in act
            ):
                ovr_col = ans
            else:
                allow_fb = True
            pii_opts_by_tid[tid] = (allow_fb, waive_pii, ovr_col)
        else:
            ovr_col = resolve_non_pii_bk_override(
                steward_answers, tid, [c.column_name for c, _ in act], r8
            )
            if ovr_col is not None:
                pii_opts_by_tid[tid] = (False, False, ovr_col)

        own_keys = _pick_keys(
            act,
            all_fk_cols,
            r8,
            r10,
            pks=pks,
            allow_pii_non_pii_fallback=allow_fb,
            waive_pii_pk=waive_pii,
            override_bk_col=ovr_col,
        )
        own_keys_by_tid[tid] = own_keys
        if (
            not pii_pk_answered
            and entity_fk_count >= 2
            and not own_keys
            and not ({c.column_name for c, _ in pks} & r8)
        ):
            juncs.append((tbl, tid, ccps))
        elif (
            not pii_pk_answered
            and (
                (pks and all(c.column_name in r8 or _pii(c, cp) for c, cp in pks) and not own_keys)
                or (not own_keys and not tbl.inferred_table_anchors)
            )
        ):
            hld.append(tid)
        else:
            anc = next(
                (
                    a
                    for a in tbl.inferred_table_anchors
                    if a.suggested_predicate in {"skos:exactMatch", "skos:closeMatch"}
                    and a.to_quantized_confidence() >= GROUNDING_MIN_CONFIDENCE
                ),
                None,
            )
            if anc and anc.archetype == "party_role":
                roles.append((tbl, tid, ccps, anc))
            elif anc and anc.origin_kind == "project_graph_a" and anc.entry_id in st.cn:
                st.tc[tid] = anc.entry_id
                for k_col in own_keys:
                    st.bind(anc.entry_id, tid, k_col.column_name)
            elif (
                anc
                and anc.origin_kind == "reference_standard"
                and (em := st.ext_map(anc, tid))
            ):
                kc = own_keys[0].column_name if own_keys else None
                u = st.fold_or_new(tid, _pascal(anc.label), kc, em)
                st.tc[tid] = u
                for k_col in own_keys[1:]:
                    st.bind(u, tid, k_col.column_name)
            elif own_keys:
                u = st.fold_or_new(tid, _pascal(ct), own_keys[0].column_name)
                st.tc[tid] = u
                for k_col in own_keys[1:]:
                    st.bind(u, tid, k_col.column_name)
            elif pii_pk_answered:
                st.tc[tid] = st.fold_or_new(tid, _pascal(ct), None)
            else:
                hld.append(tid)

    for tbl, tid, ccps, anc in roles:
        r10 = set(r10s.get(tid, [])) | set(r10m.get(tid, []))
        act_role = [(c, cp) for c, cp in ccps if c.column_name not in r10]
        role_pks = _sorted_pks(act_role)
        fk_cols_all = c_idx.fk_cols_by_table.get(tid, frozenset())
        r_allow, r_waive, r_ovr = pii_opts_by_tid.get(tid, (False, False, None))
        ok_list = _pick_keys(
            ccps,
            fk_cols_all,
            r8m[tid],
            r10,
            pks=role_pks,
            allow_pii_non_pii_fallback=r_allow,
            waive_pii_pk=r_waive,
            override_bk_col=r_ovr,
        )
        own_keys_by_tid[tid] = ok_list
        kc = ok_list[0].column_name if ok_list else None
        pby = next(
            (
                c.choices[0].semantic_context.played_by_uri
                for c, _ in ccps
                if c.choices and c.choices[0].semantic_context.played_by_uri
            ),
            None,
        )
        if plr := ((st.s2u.get(pby) or st.pby.get(pby)) if pby else None):
            st.tc[tid] = plr
            for k_col in ok_list:
                st.bind(plr, tid, k_col.column_name)
        else:
            em = st.ext_map(anc, tid) if anc.origin_kind == "reference_standard" else None
            rnm = _pascal(anc.label if em else SOURCE_PREFIX_RE.sub("", tbl.table_name))
            u = st.fold_or_new(tid, rnm, kc, em, pby)
            st.tc[tid] = u
            for k_col in ok_list[1:]:
                st.bind(u, tid, k_col.column_name)

    mas_info: dict[str, tuple[set[str], str]] = {}
    for _tbl, tid, ccps, mas_edge, cdk in mas:
        col_map = {c.column_name: (c, cp) for c, cp in ccps}
        if mas_edge is not None and mas_edge.left_cols[0] in col_map:
            fk_pair = col_map[mas_edge.left_cols[0]]
            fk_col_names = list(mas_edge.left_cols)
        else:
            fk_pair_opt = next(
                (
                    (c, cp)
                    for c, cp in ccps
                    if _fk(c.column_name, cp, allow_role_prefix=allow_role_prefix)
                ),
                None,
            )
            if fk_pair_opt is None:
                continue
            fk_pair = fk_pair_opt
            fk_col_names = [fk_pair[0].column_name]
        if par := st.target_of(fk_pair[0], fk_pair[1], tid, edge=mas_edge):
            st.tc[tid] = par
            for fk_cn in fk_col_names:
                st.bind(par, tid, fk_cn)
            st.con(par, "mas_cdks", f"{tid}:{cdk}")
            mas_info[tid] = (set(fk_col_names), cdk)

    qs_junc, hld_junc = emit_junction_relationships(
        st, juncs, r10s, r10m, answered_question_ids=answered_question_ids
    )
    qs.extend(qs_junc)
    hld.extend(hld_junc)

    # Step 3: Unified Row 9 + Phase B + Tentative r8
    tentative_deltas: list[TentativeDeltaGroup] = []
    for tid, tbl, ccps in tables:
        if tid in ap12 or tid in hld or tid not in st.tc:
            continue
        m_fks, m_cdk = mas_info.get(tid, (set(), None))
        own_bk_names = {c.column_name for c in own_keys_by_tid.get(tid, ())}
        r10 = r10_by_tid.get(tid, set())
        r8_fk_cols = [
            (c, cp)
            for c, cp in ccps
            if (
                c.column_name in r8m[tid]
                and c.column_name not in r10
                and cp is not None
                and cp.fk_ref is not None
            )
        ]
        r8_cols = [
            (c, cp)
            for c, cp in ccps
            if (
                c.column_name in r8m[tid]
                and c.column_name not in r10
                and not (cp is not None and cp.fk_ref is not None)
            )
        ]
        _project_step3_table(
            st,
            tid,
            tbl,
            ccps,
            r9_cols=[*r9m[tid], *r8_fk_cols],
            pb_cols=pbm[tid],
            r10s=r10s,
            r10m=r10m,
            mas_fk_cols=m_fks,
            mas_cdk=m_cdk,
            own_bk_names=own_bk_names,
            c_idx=c_idx,
            ap12_enums=ap12_enums,
            ap12_source_bindings=ap12_bindings,
            allow_role_prefix=allow_role_prefix,
            r8_cols=r8_cols,
            tentative_out=tentative_deltas,
        )

    qs = filter_structural_clarifications(
        tables, hld, pks_by_tid, r10_by_tid, qs, answered_question_ids
    )

    # Step 4: Coalesced SetConceptGovernanceTags
    for u in sorted(st.chg):
        if u in st.cn:
            st.dl.append(
                od.SetConceptGovernanceTags(
                    concept_uri=u,
                    governance_tags=list(st.tgs.get(u, [])),
                    governance_constraints=dict(st.cns.get(u, {})),
                )
            )
    return GroundingProjectionResult(
        suggested_deltas=st.dl,
        tentative_deltas=tentative_deltas,
        clarification_questions=qs,
        system_surrogate_cols=sur,
        system_metadata_cols=met,
        held_table_ids=hld,
        ap12_decisions=ap12_decisions,
    )


__all__ = [
    "GroundingProjectionResult",
    "_row4",
    "_row6",
    "project_grounding_to_deltas",
]

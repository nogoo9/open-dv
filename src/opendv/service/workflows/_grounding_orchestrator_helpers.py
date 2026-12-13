"""ProjectionState, multi-key junction emission, and MultiTableRerankBatch packing helpers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field

from opendv.grounding.spi import KnowledgeSource
from opendv.models import grounding as gm
from opendv.models import ontology as om
from opendv.models import ontology_deltas as od
from opendv.models.diagnostics import ClarificationQuestion
from opendv.models.events import GroundingReceipt
from opendv.models.project import EvolutionLockSpec
from opendv.models.sources import ColumnProfile
from opendv.service.workflows._containment_projection import (
    ContainmentIndex,
    LogicalFkEdge,
    logical_fks_for_table,
    parse_fk_ref,
)
from opendv.service.workflows._grounding_reranker import (
    build_projected_attribute,
    is_foreign_fk_column,
    is_pii_column_result,
    pascal_identifier,
    scrub_jargon_and_pii,
    slugify_identifier,
)
from opendv.service.workflows._ontology_deltas import index_existing_ontology_for_projection
from opendv.service.workflows._ontology_grounding import is_auto_generated_description
from opendv.service.workflows._ontology_knowledge_ctx import build_anchor_external_mapping
from opendv.verifier._v6b_ontology_ap import SOURCE_PREFIX_RE


def _sid(tid: str) -> str:
    return tid.split(":", 1)[0] if ":" in tid else "source"


@dataclass(slots=True)
class ProjectionState:
    """Mutable pre-indexed Graph A and receipt accumulator for 4-step projection."""

    ont: om.GraphAOntology
    resp: gm.GroundingResponse
    cps: dict[tuple[str, str], ColumnProfile]
    tmap: Mapping[str, str]
    rcpts: Mapping[str, GroundingReceipt]
    locks: Sequence[EvolutionLockSpec]
    src: KnowledgeSource | None = None
    c_idx: ContainmentIndex | None = None
    tbl_descs: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    ns: str = ""
    cn: dict[str, str] = field(default_factory=dict)
    pby: dict[str, str] = field(default_factory=dict)
    s2u: dict[str, str] = field(default_factory=dict)
    n2u: dict[str, str] = field(default_factory=dict)
    ats: dict[str, set[str]] = field(default_factory=dict)
    bds: set[tuple[str, str, str, str, str | None]] = field(default_factory=set)
    ens: dict[str, set[str]] = field(default_factory=dict)
    s2e: dict[str, str] = field(default_factory=dict)
    rus: set[str] = field(default_factory=set)
    tgs: dict[str, list[str]] = field(default_factory=dict)
    cns: dict[str, dict[str, str | list[str]]] = field(default_factory=dict)
    lhb: dict[str, set[str]] = field(default_factory=dict)
    llk: set[str] = field(default_factory=set)
    dl: list[od.OntologyDelta] = field(default_factory=list)
    chg: set[str] = field(default_factory=set)
    tc: dict[str, str] = field(default_factory=dict)
    existing_descs: dict[str, str] = field(default_factory=dict)
    desc_set: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        self.ns = self.ont.domain_namespace or "domain"
        self.existing_descs = {c.concept_uri: c.description for c in self.ont.concepts}
        (
            self.cn,
            self.pby,
            self.s2u,
            self.n2u,
            self.ats,
            self.bds,
            self.ens,
            self.s2e,
            self.rus,
            self.tgs,
            self.cns,
            self.lhb,
            self.llk,
        ) = index_existing_ontology_for_projection(self.ont, self.locks, slugify_identifier)

    def tag(self, u: str, t: str) -> None:
        if t not in (lst := self.tgs.setdefault(u, [])):
            lst.append(t)
        self.chg.add(u)

    def con(self, u: str, k: str, v: str) -> None:
        d = self.cns.setdefault(u, {})
        p = d.get(k)
        if isinstance(p, list) and v not in p:
            d[k] = [*p, v]
        elif isinstance(p, str) and p != v:
            d[k] = [p, v]
        elif p is None:
            d[k] = [v]
        self.chg.add(u)

    def bind(
        self, u: str, tid: str, col: str, attribute_name: str | None = None
    ) -> None:
        sid = _sid(tid)
        bk = (u, sid, tid, col, attribute_name)
        if bk in self.bds:
            return
        if attribute_name is None:
            if any(b[0] == u and b[1] == sid and b[2] == tid and b[3] == col for b in self.bds):
                return
            self.bds.add(bk)
            bnd = om.ConceptTableBinding(source_id=sid, table_id=tid, col_name=col)
            self.dl.append(od.AddTableBinding(concept_uri=u, binding=bnd))
            return
        unlinked = (u, sid, tid, col, None)
        if unlinked in self.bds:
            self.bds.remove(unlinked)
            self.bds.add(bk)
            upgraded = False
            for op in self.dl:
                if op.op_type == "AddConcept" and op.concept_uri == u:
                    op_hit = False
                    new_tbs: list[om.ConceptTableBinding] = []
                    for b in op.table_bindings:
                        if (
                            b.source_id == sid
                            and b.table_id == tid
                            and b.col_name == col
                            and b.attribute_name is None
                        ):
                            new_tbs.append(b.model_copy(update={"attribute_name": attribute_name}))
                            op_hit = upgraded = True
                        else:
                            new_tbs.append(b)
                    if op_hit:
                        op.table_bindings = new_tbs
                elif (
                    op.op_type == "AddTableBinding"
                    and op.concept_uri == u
                    and op.binding.source_id == sid
                    and op.binding.table_id == tid
                    and op.binding.col_name == col
                    and op.binding.attribute_name is None
                ):
                    op.binding = op.binding.model_copy(update={"attribute_name": attribute_name})
                    upgraded = True
            if upgraded:
                return
        else:
            self.bds.add(bk)
        bnd = om.ConceptTableBinding(
            source_id=sid, table_id=tid, col_name=col, attribute_name=attribute_name
        )
        self.dl.append(od.AddTableBinding(concept_uri=u, binding=bnd))

    def put_attr(
        self,
        u: str,
        a: om.ConceptAttribute,
        *,
        pii: bool = False,
        tid: str | None = None,
        col_name: str | None = None,
    ) -> None:
        if pii:
            self.tag(u, "PII_ISOLATION")
        if (
            not (a.description or "").strip()
            and tid is not None
            and col_name is not None
            and (cd := (self.tbl_descs.get(tid, {}).get(col_name) or "").strip())
        ):
            a = a.model_copy(update={"description": cd})
        aset = self.ats.setdefault(u, set())
        if a.name not in aset:
            aset.add(a.name)
            self.dl.append(od.AddAttribute(concept_uri=u, attribute=a))
        elif not (u in self.lhb and a.name in self.lhb[u]):
            excl = (
                {"name", "synonyms", "source_citations"}
                if (a.is_business_key and u not in self.lhb)
                else {"name", "is_business_key", "synonyms", "source_citations"}
            )
            meta = a.model_dump(exclude=excl)
            if meta.get("description") == "":
                meta.pop("description", None)
            if meta.get("is_pii") is False:
                meta.pop("is_pii", None)
            if a.synonyms:
                meta["synonyms_add"] = list(a.synonyms)
            if a.source_citations:
                meta["source_citations_add"] = list(a.source_citations)
            self.dl.append(od.UpdateAttributeMetadata(concept_uri=u, attribute_name=a.name, **meta))
        if tid is not None and col_name is not None:
            self.bind(u, tid, col_name, attribute_name=a.name)

    def put_enum(
        self,
        eu: str,
        nm: str,
        tn: str,
        vals: Sequence[str],
        su: str | None,
        source_table_bindings: Sequence[om.ConceptTableBinding] = (),
    ) -> None:
        codes = {str(v): str(v) for v in vals[:50]} or {"DEFAULT": "Default"}
        if eu in self.ens:
            for k, v in codes.items():
                if k not in self.ens[eu]:
                    self.ens[eu].add(k)
                    self.dl.append(od.AddEnumerationCode(enum_uri=eu, code=k, description=v))
        else:
            self.ens[eu] = set(codes)
            if su:
                self.s2e[su] = eu
            ref_tbl = f"ref_{slugify_identifier(tn)}"
            self.dl.append(
                od.AddEnumeration(
                    enumeration=om.OntologyEnumeration(
                        enum_uri=eu,
                        enumeration_name=nm,
                        target_reference_table=ref_tbl,
                        codes=codes,
                        description=f"Enum {nm}.",
                        standard_uri=su,
                        source_table_bindings=list(source_table_bindings),
                    )
                )
            )

    def add_rel(self, ru: str, **kw: object) -> None:
        if ru not in self.rus:
            self.rus.add(ru)
            rel = om.OntologyRelationship(relationship_uri=ru, **kw)  # type: ignore[arg-type]
            self.dl.append(od.AddRelationship(relationship=rel))

    def ext_map(self, a: gm.TableAnchorCandidate, tid: str) -> om.ExternalMapping | None:
        if a.origin_kind != "reference_standard":
            return None
        return build_anchor_external_mapping(a, tid, self.rcpts, self.src, self.resp)

    def fold_or_new(
        self,
        tid: str,
        nm: str,
        kc: str | None,
        mp: om.ExternalMapping | None = None,
        pb: str | None = None,
    ) -> str:
        sn = slugify_identifier(nm)
        tbl_desc = (self.tbl_descs.get(tid, {}).get("__table__") or "").strip()
        if u := ((mp and self.s2u.get(mp.standard_uri)) or self.n2u.get(sn)):
            if kc:
                self.bind(u, tid, kc)
            if (
                tbl_desc
                and u not in self.desc_set
                and is_auto_generated_description(
                    self.cn.get(u, nm), self.existing_descs.get(u, "")
                )
            ):
                self.desc_set.add(u)
                self.existing_descs[u] = tbl_desc
                self.dl.append(od.SetDescription(concept_uri=u, description=tbl_desc))
            return u
        u = f"urn:opendv:{self.ns}:{pascal_identifier(nm)}"
        cs: dict[str, str | list[str]] = {"played_by_uri": pb} if pb else {}
        bs = [om.ConceptTableBinding(source_id=_sid(tid), table_id=tid, col_name=kc)] if kc else []
        if kc:
            self.bds.add((u, _sid(tid), tid, kc, None))
        resolved_desc = tbl_desc or f"{nm} business concept."
        nc = om.CanonicalBusinessConcept(
            concept_uri=u,
            concept_name=nm,
            description=resolved_desc,
            key_authority_tier="TIER_3_LOCAL_SCOPED",
            governance_constraints=cs,
            external_mappings=[mp] if mp else [],
            table_bindings=bs,
        )
        self.cn[u], self.n2u[sn] = nm, u
        self.existing_descs[u] = resolved_desc
        self.ats.setdefault(u, set())
        if mp and mp.mapping_type in {"skos:exactMatch", "skos:closeMatch"}:
            self.s2u[mp.standard_uri] = u
        if pb:
            self.pby[pb] = u
        if cs:
            self.cns.setdefault(u, dict(cs))
        self.dl.append(od.AddConcept(**nc.model_dump()))
        return u

    def _resolve_target_table_concept(self, raw_table: str) -> str | None:
        rtid = self.tmap.get(raw_table) or raw_table
        if rtid in self.tc:
            return self.tc[rtid]
        aliased: str | None = None
        if self.c_idx is not None:
            aliased = self.c_idx.table_id_lookup.get(raw_table) or self.c_idx.table_id_lookup.get(
                raw_table.casefold()
            )
            if aliased and aliased in self.tc:
                return self.tc[aliased]
        candidates = {raw_table, rtid}
        if aliased:
            candidates.add(aliased)
        for cu, _s, tid, _col, _attr in sorted(
            self.bds, key=lambda x: (x[0], x[1], x[2], x[3], x[4] or "")
        ):
            if tid in candidates:
                return cu
        rn = slugify_identifier(SOURCE_PREFIX_RE.sub("", raw_table))
        return self.n2u.get(rn)

    def target_of(
        self,
        c: gm.ColumnGroundingResult,
        cp: ColumnProfile | None,
        tid: str,
        *,
        edge: LogicalFkEdge | None = None,
    ) -> str | None:
        sem = c.choices[0].semantic_context if (c.status == "MATCHED" and c.choices) else None
        cand = (
            (sem.played_by_uri if sem else None)
            or (sem.target_entity_uri if sem else None)
            or (sem.identified_entity_uri if sem else None)
        )
        if edge is not None and (res := self._resolve_target_table_concept(edge.right_table_id)):
            if sem is not None and (pb_raw := sem.played_by_uri):
                pb = self.pby.get(pb_raw) or (
                    pb_raw if pb_raw in self.cn else self.s2u.get(pb_raw)
                )
                if pb and pb != res and (
                    self.cns.get(res, {}).get("played_by_uri") == pb_raw
                    or self.cns.get(pb, {}).get("played_by_uri") == pb_raw
                    or any(
                        (co.concept_uri == res and co.parent_concept_uri == pb)
                        or (co.concept_uri == pb and co.parent_concept_uri == res)
                        for co in self.ont.concepts
                    )
                ):
                    return pb
            return res
        if cand and (cand in self.cn or cand in self.s2u):
            return cand if cand in self.cn else self.s2u[cand]
        if self.c_idx is not None:
            col_cf = c.column_name.casefold()
            for candidate_edge in logical_fks_for_table(self.c_idx, tid):
                if any(lc.casefold() == col_cf for lc in candidate_edge.left_cols) and (
                    res := self._resolve_target_table_concept(candidate_edge.right_table_id)
                ):
                    return res
        if cp and cp.fk_ref:
            lookup = self.c_idx.table_id_lookup if self.c_idx is not None else self.tmap
            rtid, _ = parse_fk_ref(cp.fk_ref, table_id_lookup=lookup)
            raw_rt = rtid or cp.fk_ref.split("(", 1)[0].rsplit(".", 1)[-1].strip()
            if res := self._resolve_target_table_concept(raw_rt):
                return res
        if not cand:
            return None
        lbl = pascal_identifier(cand.rsplit("/", 1)[-1].rsplit(":", 1)[-1])
        return self.fold_or_new(tid, lbl, None)


def emit_junction_relationships(
    st: ProjectionState,
    juncs: Sequence[
        tuple[
            gm.TableGroundingResult,
            str,
            list[tuple[gm.ColumnGroundingResult, ColumnProfile | None]],
        ]
    ],
    r10s: Mapping[str, list[str]],
    r10m: Mapping[str, list[str]],
    *,
    answered_question_ids: AbstractSet[str] = frozenset(),
) -> tuple[list[ClarificationQuestion], list[str]]:
    """Emit Hub-less junction AddRelationship deltas with composite-FK support."""
    qs_junc: list[ClarificationQuestion] = []
    hld_junc: list[str] = []
    for tbl, tid, ccps in juncs:
        r10 = set(r10s.get(tid, [])) | set(r10m.get(tid, []))
        col_map = {c.column_name: (c, cp) for c, cp in ccps}
        edges = [e for e in logical_fks_for_table(st.c_idx, tid) if not e.target_is_ap12]
        covered_cols = {col for e in edges for col in e.left_cols}
        allow_role = st.c_idx is None or not any(
            e.overlap is not None for e in logical_fks_for_table(st.c_idx, tid)
        )
        participants: list[
            tuple[
                tuple[str, ...],
                LogicalFkEdge | None,
                gm.ColumnGroundingResult,
                ColumnProfile | None,
                str,
            ]
        ] = []
        used_fk_cols: set[str] = set()
        unresolved_fk_cols: list[str] = []
        for edge in edges:
            pair = col_map.get(edge.left_cols[0])
            if pair is None or edge.left_cols[0] in r10:
                continue
            target_uri = st.target_of(pair[0], pair[1], tid, edge=edge)
            if target_uri is not None:
                participants.append((edge.left_cols, edge, pair[0], pair[1], target_uri))
                used_fk_cols.update(edge.left_cols)
            else:
                unresolved_fk_cols.extend(edge.left_cols)
        for c, cp in ccps:
            if c.column_name in r10 or c.column_name in covered_cols:
                continue
            if is_foreign_fk_column(c.column_name, cp, allow_role_prefix=allow_role):
                target_uri = st.target_of(c, cp, tid)
                if target_uri is not None:
                    participants.append(((c.column_name,), None, c, cp, target_uri))
                    used_fk_cols.add(c.column_name)
                else:
                    unresolved_fk_cols.append(c.column_name)

        la = [
            build_projected_attribute(c, cp, is_bk=False, is_pii=is_pii_column_result(c, cp))
            for c, cp in ccps
            if c.column_name not in used_fk_cols and c.column_name not in r10
        ]
        if len(participants) < 2:
            q_id = f"q-junc-{slugify_identifier(tid)}"
            if q_id not in answered_question_ids:
                hld_junc.append(tid)
                unres_txt = ", ".join(unresolved_fk_cols) or "none identified"
                qs_junc.append(
                    ClarificationQuestion(
                        question_id=q_id,
                        concept_name=pascal_identifier(SOURCE_PREFIX_RE.sub("", tbl.table_name)),
                        title=scrub_jargon_and_pii(
                            f"Clarify relationship targets for '{tbl.table_name}'"
                        ),
                        prompt=scrub_jargon_and_pii(
                            f"Table '{tbl.table_name}' appears to link multiple concepts, "
                            f"but fewer than 2 target concepts resolved "
                            f"(unresolved columns: {unres_txt}). "
                            "Confirm the target concepts or attach the missing reference tables."
                        ),
                        sample_rows=[],
                        impact_if_locked=(
                            "Resolves which business concepts this relationship links."
                        ),
                        recommended_answer="confirm_junction_targets",
                    )
                )
            continue
        participants.sort(key=lambda item: len(item[0]))
        anchor_cols, _, _, _, sc = participants[0]
        bs = slugify_identifier(SOURCE_PREFIX_RE.sub("", tbl.table_name))
        has_ts = bool({c.column_name.lower() for c, _ in ccps} & {"event_dts", "occurred_at"})
        pf = "t_lnk" if has_ts else "lnk"
        for idx, (p_cols, p_edge, fk_c, _, dc) in enumerate(participants[1:], 1):
            fk_slug = slugify_identifier("_".join(p_cols))
            is_hier = (
                p_edge is not None and p_edge.edge_kind == "self_table_hierarchy"
            ) or (
                sc == dc
                and p_cols[0].lower().startswith(("parent_", "child_", "manager_", "ultimate_"))
            )
            tl = f"hal_{bs}" if is_hier else f"{pf}_{bs}"
            tgt_lnk = f"{tl}_{fk_slug}" if tl in st.llk else tl
            ru = f"urn:opendv:{st.ns}:rel:{slugify_identifier(tid)}_{fk_slug}"
            if ru in st.rus and p_edge is not None:
                ru = f"{ru}_{slugify_identifier(p_edge.right_table_id)}"
            r_cols = list(p_edge.right_cols) if p_edge else []
            rel_name = pascal_identifier("_".join(p_cols) if len(p_cols) > 1 else fk_c.column_name)
            st.add_rel(
                ru,
                relationship_name=rel_name,
                source_concept_uri=sc,
                target_concept_uri=dc,
                cardinality="MANY_TO_MANY",
                target_link=tgt_lnk,
                grain_semantics=f"Junction edge for {tbl.table_name}",
                description=f"Junction link via {', '.join(p_cols)}",
                source_table_id=tid,
                source_col_name=p_cols[0],
                source_col_names=list(p_cols),
                target_col_name=r_cols[0] if r_cols else None,
                target_col_names=r_cols,
                source_anchor_col_name=anchor_cols[0],
                source_anchor_col_names=list(anchor_cols),
                link_attributes=la if idx == 1 else [],
            )
    return qs_junc, hld_junc


__all__ = [
    "ProjectionState",
    "_sid",
    "emit_junction_relationships",
]

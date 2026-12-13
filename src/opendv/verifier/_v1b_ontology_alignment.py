"""Gate V1b: Forward Ontology Alignment (DV-STR-018..023). Layer-1 pure."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

import networkx as nx  # type: ignore[import-untyped]

from opendv.models.diagnostics import (
    AntiPatternJustification,
    DiagnosticSeverity,
    VerifierDiagnostic,
)
from opendv.models.modeling_decisions import ProjectModelingDecision
from opendv.models.modeling_preferences import ModelingPreferences
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptTableBinding,
    GraphAOntology,
    OntologyRelationship,
)
from opendv.models.project import EvolutionLockSpec, OntologyWaiverSpec
from opendv.models.sources import ColumnProfile, SourceProfile
from opendv.models.vault_ir_certified import CertifiedHubSpec, CertifiedLinkSpec, CertifiedVaultIR
from opendv.verifier._v1b_link_helpers import (
    is_concept_link_realized,
    is_rel_blocked_by_exclusions,
    norm_entity_slug,
)
from opendv.verifier._v6b_ontology_ap_local import index_profiles, waiver_id

_KW_SPEC: dict[str, str] = {
    "DV-STR-018": (
        "defer,omit,skip,exclude,collapse,merge,hierarchy,subtype,parent,single hub,shared hub,wave"
    ),
    "DV-STR-019": ("defer,omit,skip,denormaliz,relationship,link,role,hierarchy,degenerate,wave"),
    "DV-STR-020": (
        "keep_in_satellite,keep in satellite,satellite,defer,omit,skip,enum,reference,ref_"
    ),
    "DV-STR-022": (
        "tier,bkcc,surrogate,local,scoped,key_authority,key authority,crosswalk,override"
    ),
}
_V1B_DECISION_KEYWORDS: dict[str, tuple[str, ...]] = {
    rid: tuple(raw.split(",")) for rid, raw in _KW_SPEC.items()
}
_FUTURE_WAVE_RE = re.compile(
    r"(?i)\b(?:next|future|later|subsequent)\s+wave\b|\bwave[\s_-]*(?:[2-9]\d*|1\d+)\b"
)
_SLUG_RE = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class V1bScope:
    names: frozenset[str]
    tables: frozenset[str]


@dataclass(frozen=True)
class V1bIndex:
    ir: CertifiedVaultIR
    ont: GraphAOntology
    wave: set[str]
    cols: dict[tuple[str, str], ColumnProfile]
    by_uri: dict[str, CanonicalBusinessConcept]
    concepts: list[CanonicalBusinessConcept]
    rels: list[OntologyRelationship]
    hubs: dict[str, list[CertifiedHubSpec]]
    sal: dict[str, set[str]]
    c_tbs: dict[str, list[ConceptTableBinding]]
    cfam: dict[str, set[str]]
    prefs: ModelingPreferences | None
    locks: EvolutionLockSpec | None


def _cfs(vals: Iterable[str]) -> set[str]:
    return {s for v in vals if (s := v.strip().casefold())}


def v1b_tbs(tbs: Sequence[ConceptTableBinding], wave: set[str]) -> list[ConceptTableBinding]:
    """Filter concept/enum table bindings to the active profiling wave."""
    return [tb for tb in tbs if not wave or tb.table_id in wave]


def v1b_diag(
    rule: str,
    sev: DiagnosticSeverity,
    ent: str,
    msg: str,
    uri: str | None = None,
    *,
    waivable: bool = False,
) -> VerifierDiagnostic:
    """Build a Gate V1b VerifierDiagnostic."""
    return VerifierDiagnostic(
        gate="V1",
        rule_id=rule,
        severity=sev,
        entity_name=ent,
        concept_uri=uri,
        waivable=waivable,
        suggested_waiver_id=waiver_id("WAIV", rule, ent) if waivable else None,
        message=msg,
    )


def _is_waived_or_decided(
    d: VerifierDiagnostic,
    scope: V1bScope,
    ir_justs: Sequence[AntiPatternJustification],
    justs: Sequence[AntiPatternJustification],
    ont_waivers: Sequence[OntologyWaiverSpec],
    decisions: Sequence[ProjectModelingDecision],
) -> bool:
    if not d.waivable:
        return False
    wid, uri_set = d.suggested_waiver_id, ({d.concept_uri} if d.concept_uri else set())
    e_tgts, ow_tgts = {d.entity_name, "*"} | uri_set, {d.entity_name} | uri_set
    if any(
        (j.actor == "human" or j.reviewed_by_v7)
        and ((j.rule_id == d.rule_id and j.entity_name in e_tgts) or (wid and j.waiver_id == wid))
        for j in (*ir_justs, *justs)
    ):
        return True
    if any(
        ow.rule_id == d.rule_id and (ow.concept_uri in ow_tgts or (wid and ow.waiver_id == wid))
        for ow in ont_waivers
    ):
        return True
    t_names, t_tbls = _cfs(scope.names), _cfs(scope.tables)
    kws, rid_cf = _V1B_DECISION_KEYWORDS.get(d.rule_id, ()), d.rule_id.casefold()
    for dec in decisions:
        if dec.status != "ACTIVE":
            continue
        s_ent, s_tbl = _cfs((*dec.scope_entities, *dec.scope_concepts)), _cfs(dec.scope_tables)
        if not ((s_ent & t_names) or (s_tbl & t_tbls)):
            continue
        if wid and wid in dec.linked_waiver_ids:
            return True
        blob = " ".join(
            p
            for p in (
                dec.risk_category,
                dec.title,
                dec.selected_option_id,
                dec.selected_option_label,
                dec.custom_direction,
                dec.rationale,
                dec.dedup_key,
            )
            if p
        ).casefold()
        if rid_cf in blob or any(
            (_FUTURE_WAVE_RE.search(blob) is not None if kw == "wave" else kw in blob) for kw in kws
        ):
            return True
    return False


def _build_idx(
    ir: CertifiedVaultIR,
    ont: GraphAOntology,
    profiles: Sequence[SourceProfile],
    prefs: ModelingPreferences | None,
    locks: EvolutionLockSpec | None,
) -> V1bIndex:
    cols, tbls = index_profiles(profiles)
    wave, by_uri = set(tbls.keys()), {c.concept_uri: c for c in ont.concepts}
    g: nx.Graph = nx.Graph()
    g.add_nodes_from(h.hub_name for h in ir.hubs)
    for k in ir.links:
        if k.link_kind == "SAME_AS" or k.link_name.startswith("sal_"):
            nx.add_path(g, [p.hub_name for p in k.participants if p.hub_name])
    sal = {h.hub_name: set(nx.node_connected_component(g, h.hub_name)) for h in ir.hubs}
    np_hubs = [h for h in ir.hubs if not h.is_planned_concept]
    concepts: list[CanonicalBusinessConcept] = []
    hubs: dict[str, list[CertifiedHubSpec]] = {}
    c_tbs_map: dict[str, list[ConceptTableBinding]] = {}
    cfam_map: dict[str, set[str]] = {}
    for c in ont.concepts:
        if c.is_planned_deferral or not (ctbs := v1b_tbs(c.table_bindings, wave)):
            continue
        concepts.append(c)
        c_tbs_map[c.concept_uri] = ctbs
        bk_names = {a.name for a in c.attributes if a.is_business_key}
        bk_tbs = [
            tb
            for tb in ctbs
            if not bk_names or tb.attribute_name is None or tb.attribute_name in bk_names
        ]
        c_slug = norm_entity_slug(c.concept_name)
        matched = [
            h
            for h in np_hubs
            if h.concept_uri == c.concept_uri
            or (h.concept_uri is None and norm_entity_slug(h.hub_name) == c_slug)
            or any(
                tb.table_id == bk.table_id
                and tb.col_name.casefold() == bk.col_name.casefold()
                and (not tb.source_id or not bk.source_id or tb.source_id == bk.source_id)
                for bk in h.business_keys
                for tb in bk_tbs
            )
        ]
        if matched:
            hubs[c.concept_uri] = matched
        cfam_map[c.concept_uri] = {m for h in matched for m in sal.get(h.hub_name, {h.hub_name})}
    uris = {c.concept_uri for c in concepts}
    rels = [
        r
        for r in ont.relationships
        if not r.is_planned_deferral
        and (not wave or not r.source_table_id or r.source_table_id in wave)
        and not is_rel_blocked_by_exclusions(r, ont, cols)
        and r.source_concept_uri in uris
        and r.target_concept_uri in uris
    ]
    return V1bIndex(
        ir, ont, wave, cols, by_uri, concepts, rels, hubs, sal, c_tbs_map, cfam_map, prefs, locks
    )


def _check_018(idx: V1bIndex) -> list[tuple[VerifierDiagnostic, V1bScope]]:
    out: list[tuple[VerifierDiagnostic, V1bScope]] = []
    for c in idx.concepts:
        chubs = idx.hubs.get(c.concept_uri, [])
        snake = _SLUG_RE.sub("_", c.concept_name.strip().lower()).strip("_")
        names = {
            c.concept_name,
            c.concept_uri,
            f"hub_{norm_entity_slug(c.concept_name)}",
            *(h.hub_name for h in chubs),
        } | ({f"hub_{snake}"} if snake else set())
        tbls = {tb.table_id for tb in idx.c_tbs[c.concept_uri]}
        for h in chubs:
            tbls.update(
                (b.table_id for b in h.source_bindings), (b.table_id for b in h.business_keys)
            )
        scope = V1bScope(frozenset(names), frozenset(tbls))
        err18: tuple[str, str] | None = None
        if not chubs:
            if not is_concept_link_realized(
                c, idx.c_tbs[c.concept_uri], idx.ir, idx.ont, idx.cols
            ):
                err18 = (c.concept_name, f"Concept '{c.concept_name}' lacks Hub.")
        elif (
            (pu := c.parent_concept_uri)
            and (phubs := idx.hubs.get(pu))
            and {h.hub_name for h in chubs}.isdisjoint({h.hub_name for h in phubs})
        ):
            cf, pf = idx.cfam[c.concept_uri], idx.cfam[pu]
            if not any(
                ({p.hub_name for p in k.participants} & cf)
                and ({p.hub_name for p in k.participants} & pf)
                for k in idx.ir.links
            ):
                err18 = (
                    chubs[0].hub_name,
                    f"Hub '{chubs[0].hub_name}' unlinked to '{idx.by_uri[pu].concept_name}'.",
                )
        if err18 is not None:
            out.append((
                v1b_diag("DV-STR-018", "ERROR", err18[0], err18[1], c.concept_uri, waivable=True),
                scope,
            ))
    return out


def _link_covers(k: CertifiedLinkSpec, sf: set[str], tf: set[str], self_ref: bool) -> bool:
    if self_ref:
        return sum(1 for p in k.participants if p.hub_name in sf) >= 2
    sp = {i for i, p in enumerate(k.participants) if p.hub_name in sf}
    tp = {i for i, p in enumerate(k.participants) if p.hub_name in tf}
    return bool(sp and tp and len(sp | tp) >= 2)


def v1b_rel_cands(idx: V1bIndex, rel: OntologyRelationship) -> list[CertifiedLinkSpec]:
    """Resolve candidate CertifiedLinkSpecs realizing `rel` (URI, target_link, or structural)."""
    tgt = rel.target_link.strip()
    tcf, tsl = tgt.casefold(), (norm_entity_slug(tgt) if tgt else "")
    sf = idx.cfam.get(rel.source_concept_uri, set())
    tf = idx.cfam.get(rel.target_concept_uri, set())
    self_r = rel.source_concept_uri == rel.target_concept_uri or (bool(sf) and sf == tf)
    rmap = {r.relationship_uri: r for r in idx.rels}
    pair = {rel.source_concept_uri, rel.target_concept_uri}
    exp, named, struct = [], [], []
    for k in idx.ir.links:
        if k.relationship_uri == rel.relationship_uri:
            exp.append(k)
        elif tgt and (
            k.link_name.strip().casefold() == tcf or (tsl and norm_entity_slug(k.link_name) == tsl)
        ):
            named.append(k)
        elif (
            k.link_kind != "SAME_AS"
            and not k.link_name.startswith("sal_")
            and _link_covers(k, sf, tf, self_r)
            and (
                k.relationship_uri is None
                or (ot := rmap.get(k.relationship_uri)) is None
                or {ot.source_concept_uri, ot.target_concept_uri} == pair
                or all(p.hub_name in (sf | tf) for p in k.participants)
                or (
                    bool(rel.source_table_id)
                    and ot.source_table_id == rel.source_table_id
                    and any(sb.table_id == rel.source_table_id for sb in k.source_bindings)
                )
            )
        ):
            struct.append(k)
    return [*exp, *named, *struct]


def _check_019(idx: V1bIndex) -> list[tuple[VerifierDiagnostic, V1bScope]]:
    out: list[tuple[VerifierDiagnostic, V1bScope]] = []
    for rel in idx.rels:
        sh, th = idx.hubs.get(rel.source_concept_uri), idx.hubs.get(rel.target_concept_uri)
        if not sh or not th:
            continue
        sf, tf = idx.cfam[rel.source_concept_uri], idx.cfam[rel.target_concept_uri]
        self_r = rel.source_concept_uri == rel.target_concept_uri or sf == tf
        cands = v1b_rel_cands(idx, rel)
        sc, tc = idx.by_uri[rel.source_concept_uri], idx.by_uri[rel.target_concept_uri]
        names = {
            x
            for x in (
                rel.relationship_name, rel.relationship_uri, rel.target_link.strip(),
                sc.concept_name, sc.concept_uri, tc.concept_name, tc.concept_uri,
                *(k.link_name for k in cands),
            )
            if x
        }
        tbls = ({rel.source_table_id} if rel.source_table_id else set()) | {
            sb.table_id for k in cands for sb in k.source_bindings
        }
        ent = cands[0].link_name if cands else (rel.target_link or rel.relationship_name)
        first_err: str | None = None if cands else f"Rel '{rel.relationship_name}' lacks Link."
        ok = False
        req = [la.name for la in rel.link_attributes if la.temporal_role != "technical_audit"]
        for k in cands:
            err: str | None = None
            if not _link_covers(k, sf, tf, self_r):
                err = f"Link '{k.link_name}' fails coverage."
            elif self_r:
                sp = [p for p in k.participants if p.hub_name in sf]
                roles = [p.role_name.strip() for p in sp]
                if (
                    len(sp) < 2
                    or any(not r for r in roles)
                    or len(_cfs(roles)) < len(sp)
                    or len(_cfs(p.fk_col_name for p in sp)) < len(sp)
                ):
                    err = f"Self-ref '{k.link_name}' needs >= 2 distinct roles/FKs."
            if err is None and req:
                sats = [s for s in idx.ir.satellites if s.parent_name == k.link_name]
                tx = k.link_kind == "TRANSACTIONAL"
                sbs = [
                    *(k.source_bindings if tx else ()),
                    *(b for s in sats for b in s.source_bindings),
                ]
                realized = _cfs((
                    *k.degenerate_keys,
                    *(a.name for a in k.attributes if tx),
                    *(a.name for s in sats for a in s.attributes),
                    *(dk for s in sats for dk in s.child_dependent_keys),
                    *(s.applied_dts_col for s in sats if s.applied_dts_col),
                    *(x for sb in sbs for kv in sb.col_mappings.items() for x in kv),
                ))
                if missing := [n for n in req if n.strip().casefold() not in realized]:
                    err = f"Link '{k.link_name}' missing {missing}."
            if err is None:
                ok = True
                break
            first_err = first_err or err
        if not ok:
            d = v1b_diag(
                "DV-STR-019", "ERROR", ent, first_err or "Link mismatch.",
                rel.relationship_uri, waivable=True,
            )
            out.append((d, V1bScope(frozenset(names), frozenset(tbls))))
    return out


def _check_020(idx: V1bIndex) -> list[tuple[VerifierDiagnostic, V1bScope]]:
    if (idx.prefs or ModelingPreferences()).low_cardinality_strategy == "keep_in_satellite":
        return []
    refs: dict[str, tuple[set[str], set[str]]] = {}
    for c in idx.concepts:
        for a in c.attributes:
            if a.enum_uri:
                b = refs.setdefault(a.enum_uri, (set(), set()))
                b[0].update((c.concept_name, c.concept_uri))
                b[1].update(tb.table_id for tb in idx.c_tbs[c.concept_uri])
    for r in idx.rels:
        for la in r.link_attributes:
            if la.enum_uri:
                b = refs.setdefault(la.enum_uri, (set(), set()))
                b[0].update((r.relationship_name, r.relationship_uri))
                b[1].update({r.source_table_id} if r.source_table_id else ())
    hbks = [
        (
            norm_entity_slug(h.hub_name),
            {sb.table_id for sb in h.source_bindings},
            {b.col_name.casefold() for b in h.business_keys},
        )
        for h in idx.ir.hubs
        if not h.is_planned_concept
    ]
    out: list[tuple[VerifierDiagnostic, V1bScope]] = []
    for en in idx.ont.enumerations:
        etbs = v1b_tbs(en.source_table_bindings, idx.wave)
        tcf = en.target_reference_table.strip().casefold()
        esl, tsl = norm_entity_slug(en.enumeration_name), (norm_entity_slug(tcf) if tcf else "")
        has_ref = any(
            rt.enum_uri == en.enum_uri or (tcf and rt.ref_name.strip().casefold() == tcf)
            for rt in idx.ir.reference_tables
        ) or any(
            (esl and hsl == esl)
            or (tsl and hsl == tsl)
            or any(tb.table_id in htids and tb.col_name.casefold() in hbk for tb in etbs)
            for hsl, htids, hbk in hbks
        )
        if (etbs or en.enum_uri in refs) and not has_ref:
            ent = en.target_reference_table or en.enumeration_name
            rc, rt = refs.get(en.enum_uri, (set(), set()))
            msg = f"Enum '{en.enumeration_name}' lacks '{ent}'."
            out.append((
                v1b_diag("DV-STR-020", "WARN", ent, msg, en.enum_uri, waivable=True),
                V1bScope(
                    frozenset({ent, en.enumeration_name, en.enum_uri} | rc),
                    frozenset({tb.table_id for tb in etbs} | rt),
                ),
            ))
    return out


def verify_v1b_forward_ontology_alignment(
    ir: CertifiedVaultIR,
    *,
    profiles: Sequence[SourceProfile] = (),
    ontology: GraphAOntology | None = None,
    justifications: Sequence[AntiPatternJustification] = (),
    ontology_waivers: Sequence[OntologyWaiverSpec] = (),
    active_modeling_decisions: Sequence[ProjectModelingDecision] = (),
    modeling_preferences: ModelingPreferences | None = None,
    evolution_locks: EvolutionLockSpec | None = None,
) -> list[VerifierDiagnostic]:
    """Run deterministic Gate V1b forward ontology alignment rules (DV-STR-018..023)."""
    if ontology is None:
        return []
    from opendv.verifier._v1b_tier_temporal import (
        check_v1b_pii_isolation,
        check_v1b_tier_and_temporal,
    )

    idx = _build_idx(ir, ontology, profiles, modeling_preferences, evolution_locks)
    d022, d023 = check_v1b_tier_and_temporal(idx)
    return [
        *(
            d
            for d, st in (*_check_018(idx), *_check_019(idx), *_check_020(idx), *d022)
            if not _is_waived_or_decided(
                d, st, ir.justifications, justifications, ontology_waivers,
                active_modeling_decisions,
            )
        ),
        *check_v1b_pii_isolation(idx),
        *d023,
    ]


__all__ = [
    "V1bIndex",
    "V1bScope",
    "norm_entity_slug",
    "v1b_diag",
    "v1b_rel_cands",
    "v1b_tbs",
    "verify_v1b_forward_ontology_alignment",
]

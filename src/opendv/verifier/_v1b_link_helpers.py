"""Gate V1b associative-Link and Steward-exclusion alignment predicates.

Zero duckdb, sqlglot, opendv.sources, opendv.modeling, or opendv.service imports.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence

from opendv.models.diagnostics import AntiPatternJustification, VerifierDiagnostic
from opendv.models.modeling_decisions import ProjectModelingDecision
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptTableBinding,
    GraphAOntology,
    OntologyRelationship,
)
from opendv.models.project import OntologyWaiverSpec
from opendv.models.sources import ColumnProfile
from opendv.models.vault_ir_certified import CertifiedVaultIR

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


def cfs(vals: Iterable[str]) -> set[str]:
    """Return stripped casefolded non-empty strings."""
    return {s for v in vals if (s := v.strip().casefold())}


def is_v1b_waived_or_decided(
    d: VerifierDiagnostic,
    scope_names: frozenset[str],
    scope_tables: frozenset[str],
    ir_justs: Sequence[AntiPatternJustification],
    justs: Sequence[AntiPatternJustification],
    ont_waivers: Sequence[OntologyWaiverSpec],
    decisions: Sequence[ProjectModelingDecision],
) -> bool:
    """Return True if a waivable V1b diagnostic is waived or resolved by an active decision."""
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
    t_names, t_tbls = cfs(scope_names), cfs(scope_tables)
    kws, rid_cf = _V1B_DECISION_KEYWORDS.get(d.rule_id, ()), d.rule_id.casefold()
    for dec in decisions:
        if dec.status != "ACTIVE":
            continue
        s_ent, s_tbl = cfs((*dec.scope_entities, *dec.scope_concepts)), cfs(dec.scope_tables)
        if not ((s_ent & t_names) or (s_tbl & t_tbls)):
            continue
        if wid and wid in dec.linked_waiver_ids:
            return True
        blob = " ".join(
            p
            for p in (
                dec.risk_category, dec.title, dec.selected_option_id,
                dec.selected_option_label, dec.custom_direction, dec.rationale, dec.dedup_key,
            )
            if p
        ).casefold()
        if rid_cf in blob or any(
            (_FUTURE_WAVE_RE.search(blob) is not None if kw == "wave" else kw in blob) for kw in kws
        ):
            return True
    return False


def norm_entity_slug(name: str) -> str:
    """Normalize concept or DV2 entity names for fallback structural matching."""
    low = name.strip().lower()
    for pfx in ("hub_", "lnk_", "t_lnk_", "hal_", "sal_", "sat_", "mas_", "esat_", "ref_"):
        if low.startswith(pfx):
            low = low[len(pfx) :]
            break
    return re.sub(r"[-_ ]", "", low.removesuffix("_canonical"))


def is_concept_severed_by_exclusions(
    concept: CanonicalBusinessConcept,
    ctbs: Sequence[ConceptTableBinding],
    ir: CertifiedVaultIR,
    ont: GraphAOntology | None,
    cols: Mapping[tuple[str, str], ColumnProfile] | None,
) -> bool:
    """Return True if human user_excluded columns exclude concept BKs or sever all its Links."""
    if ont is None or not ont.column_exclusions or not ctbs:
        return False
    excl_pairs = {
        (ex.table_id, ex.col_name.strip().casefold())
        for ex in ont.column_exclusions
        if ex.category == "user_excluded" and ex.confirmed_by == "human" and ex.col_name.strip()
    }
    if not excl_pairs:
        return False
    bk_attrs = {a.name.strip().casefold() for a in concept.attributes if a.is_business_key}
    bk_pairs = {
        (tb.table_id, tb.col_name.strip().casefold())
        for tb in ctbs
        if tb.table_id
        and tb.col_name.strip()
        and (not bk_attrs or (tb.attribute_name or tb.col_name).strip().casefold() in bk_attrs)
    }
    if bk_pairs and bk_pairs <= excl_pairs:
        return True
    if cols is None or not any(not h.is_planned_concept for h in ir.hubs):
        return False
    curi = concept.concept_uri
    if concept.parent_concept_uri or any(
        oc.parent_concept_uri == curi for oc in ont.concepts if not oc.is_planned_deferral
    ):
        return False
    incident = [
        r
        for r in ont.relationships
        if not r.is_planned_deferral
        and r.source_concept_uri != r.target_concept_uri
        and curi in (r.source_concept_uri, r.target_concept_uri)
    ]
    if not incident or not all(is_rel_blocked_by_exclusions(r, ont, cols) for r in incident):
        return False
    omitted = {
        (e.table_id, e.col_name.strip().casefold())
        for e in ir.column_triage
        if e.disposition
        in ("OMITTED_INTENTIONALLY", "SYSTEM_METADATA", "SYSTEM_SURROGATE_DROPPED")
        and e.rationale.strip()
    }
    req_pairs = {
        (tb.table_id, tb.col_name.strip().casefold())
        for tb in ctbs
        if tb.table_id and tb.col_name.strip()
    }
    return bool(req_pairs) and req_pairs <= omitted


def is_concept_link_realized(
    concept: CanonicalBusinessConcept,
    ctbs: Sequence[ConceptTableBinding],
    ir: CertifiedVaultIR,
    ont: GraphAOntology | None = None,
    cols: Mapping[tuple[str, str], ColumnProfile] | None = None,
) -> bool:
    """Return True if concept is realized by RefTable, associative Link, or exclusion-severed."""
    c_slug = norm_entity_slug(concept.concept_name)
    if c_slug and any(norm_entity_slug(rt.ref_name) == c_slug for rt in ir.reference_tables):
        return True
    if is_concept_severed_by_exclusions(concept, ctbs, ir, ont, cols):
        return True
    bk_attrs = {a.name.strip().casefold() for a in concept.attributes if a.is_business_key}
    phys_bks = {
        tb.col_name.strip().casefold()
        for tb in ctbs
        if tb.col_name.strip()
        and (not bk_attrs or (tb.attribute_name or tb.col_name).strip().casefold() in bk_attrs)
    }
    if len(phys_bks) < 2:
        return False
    c_tbls = {tb.table_id for tb in ctbs if tb.table_id}
    hub_names = {h.hub_name for h in ir.hubs if not h.is_planned_concept}
    for lnk in ir.links:
        if lnk.link_kind == "SAME_AS" or lnk.link_name.startswith("sal_"):
            continue
        if not any(sb.table_id in c_tbls for sb in lnk.source_bindings):
            continue
        if len({p.hub_name for p in lnk.participants if p.hub_name in hub_names}) < 2:
            continue
        mapped = {
            col.strip().casefold()
            for p in lnk.participants
            for col in p.source_col_names
            if col.strip()
        } | {
            val.strip().casefold()
            for sb in lnk.source_bindings
            if sb.table_id in c_tbls
            for val in sb.col_mappings.values()
            if val.strip()
        }
        if phys_bks <= mapped:
            return True
    return False


def _concept_bk_cols(c: CanonicalBusinessConcept | None) -> set[str]:
    if c is None:
        return set()
    bk_attrs = {a.name.strip().casefold() for a in c.attributes if a.is_business_key}
    return {
        tb.col_name.strip().casefold()
        for tb in c.table_bindings
        if tb.col_name.strip()
        and (not bk_attrs or (tb.attribute_name or tb.col_name).strip().casefold() in bk_attrs)
    } or bk_attrs


def is_rel_blocked_by_exclusions(
    rel: OntologyRelationship,
    ont: GraphAOntology,
    cols: Mapping[tuple[str, str], ColumnProfile],
) -> bool:
    """Return True if human user_excluded column_exclusions block modeling rel."""
    if not ont.column_exclusions:
        return False
    cols_by_tbl: dict[str, set[str]] = {}
    for t, cn in cols:
        if cn.strip():
            cols_by_tbl.setdefault(t, set()).add(cn.strip().casefold())
    cand_tids: list[str] = [rel.source_table_id] if rel.source_table_id else []
    if not cand_tids and rel.target_link:
        tslug = norm_entity_slug(rel.target_link)
        if tslug:
            cand_tids.extend(
                t for t in cols_by_tbl if norm_entity_slug(t.split(":")[-1]) == tslug
            )
    if not cand_tids:
        by_uri = {c.concept_uri: c for c in ont.concepts}
        sc, tc = by_uri.get(rel.source_concept_uri), by_uri.get(rel.target_concept_uri)
        sbks, tbks = _concept_bk_cols(sc), _concept_bk_cols(tc)
        own_tbls = {
            tb.table_id
            for c in (sc, tc)
            if c is not None
            for tb in c.table_bindings
            if tb.table_id
        }
        if sbks and tbks:
            cand_tids.extend(
                t
                for t, tcols in cols_by_tbl.items()
                if t not in own_tbls and bool(tcols & sbks) and bool(tcols & tbks)
            )
    for tid in cand_tids:
        excl_cols = {
            ex.col_name.strip().casefold()
            for ex in ont.column_exclusions
            if ex.table_id == tid
            and ex.category == "user_excluded"
            and ex.confirmed_by == "human"
            and ex.col_name.strip()
        }
        tbl_cols = cols_by_tbl.get(tid, set())
        if excl_cols and tbl_cols and len(tbl_cols - excl_cols) < 2:
            return True
    return False


def are_hubs_linked_subentities(ir: CertifiedVaultIR, hub_names: Sequence[str]) -> bool:
    """Return True if Hubs own pairwise disjoint BK tables and are connected via ir.links."""
    target = set(hub_names)
    if len(target) <= 1:
        return True
    hub_map = {h.hub_name: h for h in ir.hubs if h.hub_name in target}
    if len(hub_map) != len(target):
        return False
    seen_tbls: set[str] = set()
    for hn in target:
        tbls = {b.table_id for b in hub_map[hn].business_keys if b.table_id}
        if not tbls or (tbls & seen_tbls):
            return False
        seen_tbls |= tbls
    adj: dict[str, set[str]] = {hn: set() for hn in target}
    for lnk in ir.links:
        parts = [p.hub_name for p in lnk.participants if p.hub_name in target]
        for u in parts:
            for v in parts:
                if u != v:
                    adj[u].add(v)
    start = next(iter(target))
    visited = {start}
    stack = [start]
    while stack:
        cur = stack.pop()
        for nxt in adj[cur]:
            if nxt not in visited:
                visited.add(nxt)
                stack.append(nxt)
    return len(visited) == len(target)

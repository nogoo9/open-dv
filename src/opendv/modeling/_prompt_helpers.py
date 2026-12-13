"""Prompt compaction, serialization, and fragility helpers."""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Collection, Iterable, Sequence
from typing import Any

import opendv.models as m
from opendv.modeling.token_utils import count_tokens
from opendv.models.domain_packs import is_candidate_alt_bk_column
from opendv.models.pii_tokenizer import strip_pii_spans

MAX_ATTR_DESCRIPTION_TOKENS = 4_000

CompactColumnTuple = tuple[str, str, str, int | None, str | None, float, str | None]
_MAS_RE = re.compile(r"(?i)(?:_seq|_line|_item|_ord|_idx|status|state|type)$")
_TEMP_RE = re.compile(r"(?i)(?:_at|_dts|_date|effective|valid|applied|as_of)")
_SP = Sequence[m.SourceProfile]
_EL = m.EvolutionLockSpec | None


def _j(x: Any) -> Any:
    return x.model_dump(mode="json") if hasattr(x, "model_dump") else x


def _jl(xs: Iterable[Any]) -> list[Any]:
    return [_j(x) for x in xs]


def _tbls(profiles: _SP) -> list[m.TableProfile]:
    return [
        t
        for p in sorted(profiles, key=lambda x: x.source_id)
        for t in sorted(p.tables, key=lambda x: x.table_id)
    ]


def build_compact_7tuple_summary(profiles: _SP) -> list[CompactColumnTuple]:
    """Graph B 7-tuples."""
    return [
        (
            t.table_id,
            c.col_name,
            c.sql_type,
            c.pk_ord,
            c.fk_ref,
            round(c.null_ratio, 4),
            c.pii_tags[0] if c.pii_tags else None,
        )
        for t in _tbls(profiles)
        for c in t.columns
    ]


def scan_fragility_surface(
    ir: m.CertifiedVaultIR,
    profiles: _SP,
    locks: _EL = None,
    *,
    compact_limit_per_kind: int | None = None,
) -> m.FragilitySurfaceSummary:
    """Fragility surface scan."""
    cap = max(0, compact_limit_per_kind) if compact_limit_per_kind is not None else None
    tmap = {"TIER_3_LOCAL_SCOPED": 0, "TIER_2_ENTERPRISE_SOR": 1}
    hubs = [
        (
            (
                tmap.get(h.key_tier, 2),
                not any(m.SURROGATE_BK_RE.search(b.col_name) for b in bks),
                s,
            ),
            s,
        )
        for h in ir.hubs
        if not h.is_planned_concept
        for bks in (h.business_keys,)
        for s in (f"{h.hub_name}({h.key_tier}):{','.join(b.col_name for b in bks)}",)
    ]
    if locks:
        hubs += [
            ((3, True, s), s)
            for hn, cols in sorted(locks.locked_hub_bks.items())
            for s in (f"LOCKED:{hn}:{','.join(cols)}",)
        ]
    links = [
        ((-len(ps), not any(p.is_nullable for p in ps), s), s)
        for k in ir.links
        for ps in (k.participants,)
        for s in (
            f"{k.link_name}[{k.link_kind}]:"
            f"{','.join(f'{p.role_name}->{p.hub_name}' for p in ps)}",
        )
    ]
    sas: list[Any] = []
    narrow: list[Any] = []
    gaps: list[Any] = []
    for s in ir.satellites:
        sn, attrs = s.sat_name, s.attributes
        if s.sat_kind == "STANDARD" and not s.child_dependent_keys:
            v, n = f"{sn}->{s.parent_name}", -len(attrs)
            sas.append(((not any(_MAS_RE.search(a.name) for a in attrs), n, v), v))
            if not s.is_bitemporal and not s.applied_dts_col:
                gaps.append(((not any(_TEMP_RE.search(a.name) for a in attrs), n, sn), sn))
        for a in attrs:
            lt = a.logical_type
            pr = lt.precision if isinstance(lt, m.DecimalType) else 19 if lt == "INT32" else 99
            if pr <= 19 and pr != 18:
                narrow.append(((pr, r := f"{sn}.{a.name}"), r))
    mod = {b.col_name for h in ir.hubs for b in h.business_keys}
    alts = [
        (
            (
                0
                if is_candidate_alt_bk_column(cn)
                else 1
                if c.is_pk and c.surrogate_score < 0.75
                else 2,
                not c.is_pk,
                r := f"{t.table_id}.{cn}",
            ),
            r,
        )
        for t in _tbls(profiles)
        for c in t.columns
        for cn in (c.col_name,)
        if (c.is_pk or is_candidate_alt_bk_column(cn) or cn.endswith("_id")) and cn not in mod
    ]
    return m.FragilitySurfaceSummary(**{
        k: [v for _, v in sorted(xs)][:cap]
        for k, xs in (
            ("hub_bks", hubs),
            ("link_arities", links),
            ("single_active_sats", sas),
            ("narrow_numeric_cols", narrow),
            ("bitemporal_gaps", gaps),
            ("candidate_alt_bks", alts),
        )
    })


def _partition_concept_bindings(
    concept: m.CanonicalBusinessConcept,
) -> tuple[list[str], dict[str, list[str]]]:
    bk_attr_names = {a.name for a in concept.attributes if a.is_business_key}
    bk_seen: dict[str, None] = {}
    attr_by_table: dict[str, dict[str, None]] = {}
    for binding in concept.table_bindings:
        if binding.attribute_name is None or binding.attribute_name in bk_attr_names:
            bk_seen[f"{binding.table_id}.{binding.col_name}"] = None
        else:
            label = (
                binding.col_name
                if binding.col_name == binding.attribute_name
                else f"{binding.col_name}:{binding.attribute_name}"
            )
            attr_by_table.setdefault(binding.table_id, {})[label] = None
    return list(bk_seen.keys()), {tid: list(cols.keys()) for tid, cols in attr_by_table.items()}


def _select_budgeted_attr_descriptions(
    concepts: Sequence[m.CanonicalBusinessConcept],
    *,
    budget_tokens: int = MAX_ATTR_DESCRIPTION_TOKENS,
) -> list[dict[str, str]]:
    per: list[dict[str, str]] = [{} for _ in concepts]
    cands: list[tuple[tuple[int, int, int, int], int, str, str]] = []
    for ci, c in enumerate(concepts):
        for ai, a in enumerate(c.attributes):
            if desc := " ".join(strip_pii_spans(a.description or "").split()):
                pri = (
                    0 if a.is_business_key else 1,
                    0 if a.standard_property_uri is None else 1,
                    ci,
                    ai,
                )
                cands.append((pri, ci, a.name, desc))
    used = 0
    for _, ci, aname, desc in sorted(cands, key=lambda x: x[0]):
        tok = count_tokens(json.dumps({aname: desc}, separators=(",", ":")))
        if used + tok <= budget_tokens:
            per[ci][aname] = desc
            used += tok
    return per


def _clean_desc(text: str | None, limit: int) -> str:
    return strip_pii_spans(text).strip()[:limit].rstrip() if text else ""


def _tr(a: m.ConceptAttribute) -> str | None:
    t = a.temporal_role
    return t if t is not None and str(t) != "regular" else None


def _proj_attr(a: m.ConceptAttribute, *, compact: bool) -> dict[str, Any]:
    out: dict[str, Any] = {
        "name": a.name, "logical_type": _j(a.logical_type), "is_business_key": a.is_business_key,
        "is_pii": a.is_pii, "pii_category": a.pii_category, "enum_uri": a.enum_uri,
    }
    if t := _tr(a):
        out["temporal_role"] = t
    if not compact:
        out["description"] = _clean_desc(a.description, 100)
        out["synonyms"] = list(a.synonyms[:3])
    return out


def _proj_rel(r: m.OntologyRelationship, *, compact: bool) -> dict[str, Any]:
    keys = (
        "relationship_uri", "relationship_name", "source_concept_uri", "target_concept_uri",
        "cardinality", "target_link", "grain_semantics", "standard_property_uri", "role_uri",
        "played_by_uri", "source_table_id", "source_col_name", "target_col_name",
        "source_anchor_col_name",
    )
    out: dict[str, Any] = {k: getattr(r, k) for k in keys}
    out["source_col_names"] = list(r.source_col_names)
    out["target_col_names"] = list(r.target_col_names)
    out["source_anchor_col_names"] = list(r.source_anchor_col_names)
    out["link_attributes"] = [_proj_attr(a, compact=compact) for a in r.link_attributes]
    if not compact:
        out["description"] = _clean_desc(r.description, 160)
    return out


def _proj_concept(
    c: m.CanonicalBusinessConcept,
    *,
    compact: bool,
    attr_descriptions: dict[str, str] | None = None,
) -> dict[str, Any]:
    bk_b, attr_b = _partition_concept_bindings(c)
    out: dict[str, Any] = {
        "name": c.concept_name, "uri": c.concept_uri, "tier": c.key_authority_tier,
        "bkcc": c.bkcc_default, "synonyms": list(c.synonyms[:5]),
        "bindings": bk_b, "bk_bindings": bk_b, "attr_bindings": attr_b,
        "key_authority_patterns": _jl(c.key_authority_patterns),
        "governance_tags": list(c.governance_tags),
        "governance_constraints": {
            k: (list(v) if isinstance(v, list) else v) for k, v in c.governance_constraints.items()
        },
        "attributes": [
            _proj_attr(a, compact=compact) for a in c.attributes
            if a.is_business_key or a.is_pii or a.enum_uri is not None or _tr(a)
            or a.description or a.synonyms
        ],
    }
    if not compact:
        out["description"] = _clean_desc(c.description, 160)
        out["attr_descriptions"] = dict(attr_descriptions or {})
    return out


def _compact_ont(
    ont: m.GraphAOntology | None,
    codes: int = 12,
    *,
    active_table_ids: Collection[str] | None = None,
    compact: bool = False,
    max_attr_desc_tokens: int = MAX_ATTR_DESCRIPTION_TOKENS,
) -> dict[str, Any]:
    if ont is None:
        return {"concepts": [], "relationships": [], "enumerations": []}
    aids = set(active_table_ids or ())
    if active_table_ids is not None:
        bu = {
            c.concept_uri
            for c in ont.concepts
            if any(tb.table_id in aids for tb in c.table_bindings)
        }
        rels = [
            r for r in ont.relationships
            if r.source_concept_uri in bu or r.target_concept_uri in bu
        ]
        su = bu | {u for r in rels for u in (r.source_concept_uri, r.target_concept_uri)}
        concepts = [c for c in ont.concepts if c.concept_uri in su]
    else:
        concepts, rels = list(ont.concepts), list(ont.relationships)
    dmap = (
        [{} for _ in concepts]
        if compact
        else _select_budgeted_attr_descriptions(concepts, budget_tokens=max_attr_desc_tokens)
    )
    excl = [
        f"{e.table_id}.{e.col_name}" for e in ont.column_exclusions
        if e.category == "user_excluded" and e.confirmed_by == "human"
        and (active_table_ids is None or e.table_id in aids)
    ]
    return {
        "ontology_version": ont.ontology_version,
        "concepts": [_proj_concept(c, compact=compact, attr_descriptions=dmap[i])
                     for i, c in enumerate(concepts)],
        "relationships": [_proj_rel(r, compact=compact) for r in rels],
        "enumerations": [
            {"name": e.enumeration_name, "ref": e.target_reference_table,
             "codes": dict(list(e.codes.items())[:codes])}
            for e in ont.enumerations
        ],
        **({"user_excluded_columns": excl} if excl else {}),
    }


def _compact_hub(h: m.CertifiedHubSpec, stub: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        "hub_name": h.hub_name, "key_tier": h.key_tier,
        "bks": [x.col_name for x in h.business_keys],
        "sources": sorted({b.source_id for b in h.source_bindings}),
        "is_planned": h.is_planned_concept,
    }
    if bkcc := sorted({
        *(x.bkcc_value for x in h.business_keys if x.bkcc_value),
        *(f"col:{x.bkcc_col}" for x in h.business_keys if x.bkcc_col),
    }):
        out["bkcc"] = bkcc
    if h.survivorship_priority:
        out["survivorship_priority"] = list(h.survivorship_priority)
    if stub:
        out["is_boundary_stub"] = True
    return out


def _compact_link(k: m.CertifiedLinkSpec) -> dict[str, Any]:
    out: dict[str, Any] = {
        "link_name": k.link_name, "kind": k.link_kind,
        "participants": [p.hub_name for p in k.participants],
    }
    if any(
        p.role_name or p.is_nullable is not None or p.bkcc_value or p.bkcc_col
        for p in k.participants
    ):
        out["participant_details"] = [
            {
                "hub": p.hub_name,
                **({"role": p.role_name} if p.role_name else {}),
                **({"nullable": p.is_nullable} if p.is_nullable is not None else {}),
                **({"bkcc": f"col:{p.bkcc_col}" if p.bkcc_col else p.bkcc_value}
                   if (p.bkcc_value or p.bkcc_col) else {}),
            }
            for p in k.participants
        ]
    if k.driving_hub is not None:
        out["driving_hub"] = k.driving_hub
    if k.degenerate_keys:
        out["degenerate_keys"] = list(k.degenerate_keys)
    if k.attributes:
        out["attrs"] = [a.name for a in k.attributes]
    return out


def _compact_pit_bridge(pb: m.PitBridgeSpec) -> dict[str, Any]:
    out: dict[str, Any] = {
        "object_name": pb.object_name, "kind": pb.object_kind,
        "root_hub": pb.root_hub, "targets": list(pb.target_satellites_or_links),
    }
    if pb.grain_cols:
        out["grain_cols"] = list(pb.grain_cols)
    if pb.hops:
        out["hops"] = [
            {"link_name": hp.link_name,
             **({"from_fk_col": hp.from_fk_col} if hp.from_fk_col else {}),
             **({"to_fk_col": hp.to_fk_col} if hp.to_fk_col else {})}
            for hp in pb.hops
        ]
    return out


def _compact_ir(
    ir: m.CertifiedVaultIR,
    *,
    comp: bool = False,
    fl: set[str] | None = None,
    cap: int | None = None,
    boundary_hubs: set[str] | None = None,
) -> dict[str, Any]:
    ef = set(fl or ()) | {j.entity_name for j in ir.justifications if j.entity_name}
    nb: set[str] = set()
    for s in ir.satellites:
        if s.sat_name in ef:
            nb.add(s.parent_name)
        elif s.parent_name in ef:
            nb.add(s.sat_name)
    for k in ir.links:
        ps = {p.hub_name for p in k.participants}
        if k.link_name in ef or k.link_name in nb or (ps & ef):
            nb.update(ps, (k.link_name,))
    for pb in ir.pit_bridges:
        refs = {pb.root_hub, *pb.target_satellites_or_links}
        if pb.object_name in ef:
            nb.update(refs)
        elif refs & ef:
            nb.add(pb.object_name)
    nb -= ef
    bh = boundary_hubs or set()

    def _p(n: str) -> int:
        return 0 if n in ef else 1 if n in nb else 2

    hs = sorted(ir.hubs, key=lambda h: _p(h.hub_name))
    ks = sorted(ir.links, key=lambda k: _p(k.link_name))
    ss = sorted(ir.satellites, key=lambda s: _p(s.sat_name))
    rs = sorted(ir.reference_tables, key=lambda r: _p(r.ref_name))
    pbs = sorted(ir.pit_bridges, key=lambda b: _p(b.object_name))
    out: dict[str, Any] = {
        "project_id": ir.project_id, "wave_number": ir.wave_number,
        "ontology_version": ir.ontology_version,
        "hubs": [_compact_hub(h, h.hub_name in bh) for h in hs[:cap]],
        "links": [_compact_link(k) for k in ks[:cap]],
        "satellites": [
            {"sat_name": s.sat_name, "kind": s.sat_kind, "parent": s.parent_name,
             "is_bitemporal": s.is_bitemporal}
            | ({"col_count": len(ts), "pii_count": sum(a.is_pii for a in attrs),
                "type_hist": dict(Counter(ts))}
               if comp and s.sat_name not in ef and s.parent_name not in ef
               and s.sat_kind == "STANDARD" and len(ts) < 8
               else {"cdks": s.child_dependent_keys, "driving_keys": s.driving_keys,
                     "applied_dts_col": s.applied_dts_col,
                     "attrs": [f"{a.name}:{t}" if comp else a.name
                               for a, t in zip(attrs, ts, strict=True)]})
            for s in ss[:cap] for attrs in (s.attributes,)
            for ts in ([a.logical_type if isinstance(a.logical_type, str)
                        else a.logical_type.kind for a in attrs],)
        ],
        "justifications": _jl(ir.justifications),
    }
    if rs:
        out["reference_tables"] = [
            {"ref_name": r.ref_name, "enum_uri": r.enum_uri, "code_col": r.code_col,
             "label_col": r.label_col, "code_count": len(r.codes)} for r in rs[:cap]
        ]
    if pbs:
        out["pit_bridges"] = [_compact_pit_bridge(pb) for pb in pbs[:cap]]
    if cap is not None and (
        om := {k: len(xs) - len(xs[:cap])
               for k, xs in (("hubs", hs), ("links", ks), ("satellites", ss),
                             ("reference_tables", rs), ("pit_bridges", pbs))
               if len(xs) > len(xs[:cap])}
    ):
        out["omitted_counts"] = om
    return out


def _ser_tbl(t: m.TableProfile, compact: bool) -> dict[str, Any]:
    cols: Any = (
        [(c.col_name, c.sql_type, c.pk_ord, c.fk_ref, round(c.null_ratio, 3),
          round(c.surrogate_score, 2), c.pii_tags[0] if c.pii_tags else None) for c in t.columns]
        if compact
        else [c.model_dump(mode="json", exclude={"sample_values", "top_value_frequencies"})
              for c in t.columns]
    )
    return t.model_dump(mode="json", exclude={"columns"}) | {"columns": cols}


def _ov_rank(
    o: m.PkContainmentOverlap,
) -> tuple[int, int, float, str, str, tuple[str, ...], tuple[str, ...]]:
    tier = 0 if o.confidence_tier == "HIGH" else 1 if o.confidence_tier == "MEDIUM" else 2
    kind = 0 if o.edge_kind == "composite_fk" else 1
    lcols = tuple(o.left_cols or [o.left_col])
    rcols = tuple(o.right_cols or [o.right_col])
    return (tier, kind, -o.overlap_ratio, o.left_table_id, o.right_table_id, lcols, rcols)


def _select_prioritized_overlaps(
    profiles: _SP, act: Sequence[m.TableProfile], *, is_sharded: bool
) -> list[m.PkContainmentOverlap]:
    act_ids = {t.table_id for t in act}
    ovs = [
        o
        for p in profiles
        for o in p.pk_containment_overlaps
        if o.confidence_tier != "LOW_SUPPRESSED"
        and (not is_sharded or o.left_table_id in act_ids or o.right_table_id in act_ids)
    ]
    return sorted(ovs, key=_ov_rank)


def _compact_overlap_dict(o: m.PkContainmentOverlap) -> dict[str, Any]:
    return {
        "l_tbl": o.left_table_id,
        "l_cols": list(o.left_cols or [o.left_col]),
        "r_tbl": o.right_table_id,
        "r_cols": list(o.right_cols or [o.right_col]),
        "ratio": o.overlap_ratio,
        "kind": o.edge_kind,
    }

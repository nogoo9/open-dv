"""Prompt compaction, serialization, and fragility helpers."""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Collection, Iterable, Sequence
from typing import Any

import opendv.models as m
from opendv.modeling.token_utils import count_tokens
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
    suf = ("_isin", "_lei", "_cik")
    alts = [
        (
            (
                0 if cn.endswith(suf) else 1 if c.is_pk and c.surrogate_score < 0.75 else 2,
                not c.is_pk,
                r := f"{t.table_id}.{cn}",
            ),
            r,
        )
        for t in _tbls(profiles)
        for c in t.columns
        for cn in (c.col_name,)
        if (c.is_pk or cn.endswith((*suf, "_id"))) and cn not in mod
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
    per_concept: list[dict[str, str]] = [{} for _ in concepts]
    candidates: list[tuple[tuple[int, int, int, int], int, str, str]] = []
    for c_idx, concept in enumerate(concepts):
        for a_idx, attr in enumerate(concept.attributes):
            desc = " ".join(strip_pii_spans(attr.description or "").split())
            if not desc:
                continue
            priority = (
                0 if attr.is_business_key else 1,
                0 if attr.standard_property_uri is None else 1,
                c_idx,
                a_idx,
            )
            candidates.append((priority, c_idx, attr.name, desc))
    candidates.sort(key=lambda item: item[0])
    used_tokens = 0
    for _, c_idx, attr_name, desc in candidates:
        item_tokens = count_tokens(json.dumps({attr_name: desc}, separators=(",", ":")))
        if used_tokens + item_tokens > budget_tokens:
            continue
        per_concept[c_idx][attr_name] = desc
        used_tokens += item_tokens
    return per_concept


def _clean_desc(text: str | None, limit: int) -> str:
    return strip_pii_spans(text).strip()[:limit].rstrip() if text else ""


def _proj_attr(a: m.ConceptAttribute, *, compact: bool) -> dict[str, Any]:
    out: dict[str, Any] = {
        "name": a.name,
        "logical_type": _j(a.logical_type),
        "is_business_key": a.is_business_key,
        "is_pii": a.is_pii,
        "pii_category": a.pii_category,
        "enum_uri": a.enum_uri,
    }
    if not compact:
        out["description"] = _clean_desc(a.description, 100)
        out["synonyms"] = list(a.synonyms[:3])
    return out


def _proj_rel(r: m.OntologyRelationship, *, compact: bool) -> dict[str, Any]:
    out: dict[str, Any] = {
        "relationship_uri": r.relationship_uri,
        "relationship_name": r.relationship_name,
        "source_concept_uri": r.source_concept_uri,
        "target_concept_uri": r.target_concept_uri,
        "cardinality": r.cardinality,
        "target_link": r.target_link,
        "grain_semantics": r.grain_semantics,
        "standard_property_uri": r.standard_property_uri,
        "role_uri": r.role_uri,
        "played_by_uri": r.played_by_uri,
        "source_table_id": r.source_table_id,
        "source_col_name": r.source_col_name,
        "target_col_name": r.target_col_name,
        "source_anchor_col_name": r.source_anchor_col_name,
        "source_col_names": list(r.source_col_names),
        "target_col_names": list(r.target_col_names),
        "source_anchor_col_names": list(r.source_anchor_col_names),
        "link_attributes": [_proj_attr(a, compact=compact) for a in r.link_attributes],
    }
    if not compact:
        out["description"] = _clean_desc(r.description, 160)
    return out


def _proj_concept(
    c: m.CanonicalBusinessConcept,
    *,
    compact: bool,
    attr_descriptions: dict[str, str] | None = None,
) -> dict[str, Any]:
    bk_bindings, attr_bindings = _partition_concept_bindings(c)
    out: dict[str, Any] = {
        "name": c.concept_name,
        "uri": c.concept_uri,
        "tier": c.key_authority_tier,
        "bkcc": c.bkcc_default,
        "synonyms": list(c.synonyms[:5]),
        "bindings": bk_bindings,
        "bk_bindings": bk_bindings,
        "attr_bindings": attr_bindings,
        "key_authority_patterns": _jl(c.key_authority_patterns),
        "governance_tags": list(c.governance_tags),
        "governance_constraints": {
            k: (list(v) if isinstance(v, list) else v)
            for k, v in c.governance_constraints.items()
        },
        "attributes": [
            _proj_attr(a, compact=compact)
            for a in c.attributes
            if (
                a.is_business_key
                or a.is_pii
                or a.enum_uri is not None
                or bool(a.description)
                or bool(a.synonyms)
            )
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
    if active_table_ids is not None:
        active_ids = set(active_table_ids)
        bound_uris = {
            c.concept_uri
            for c in ont.concepts
            if any(tb.table_id in active_ids for tb in c.table_bindings)
        }
        rels = [
            r
            for r in ont.relationships
            if r.source_concept_uri in bound_uris or r.target_concept_uri in bound_uris
        ]
        scoped_uris = bound_uris | {
            u for r in rels for u in (r.source_concept_uri, r.target_concept_uri)
        }
        concepts = [c for c in ont.concepts if c.concept_uri in scoped_uris]
    else:
        concepts = list(ont.concepts)
        rels = list(ont.relationships)
    desc_map = (
        [{} for _ in concepts]
        if compact
        else _select_budgeted_attr_descriptions(concepts, budget_tokens=max_attr_desc_tokens)
    )
    return {
        "ontology_version": ont.ontology_version,
        "concepts": [
            _proj_concept(c, compact=compact, attr_descriptions=desc_map[idx])
            for idx, c in enumerate(concepts)
        ],
        "relationships": [_proj_rel(r, compact=compact) for r in rels],
        "enumerations": [
            {
                "name": e.enumeration_name,
                "ref": e.target_reference_table,
                "codes": dict(list(e.codes.items())[:codes]),
            }
            for e in ont.enumerations
        ],
    }


def _compact_hub(h: m.CertifiedHubSpec) -> dict[str, Any]:
    out: dict[str, Any] = {
        "hub_name": h.hub_name,
        "key_tier": h.key_tier,
        "bks": [x.col_name for x in h.business_keys],
        "sources": sorted({b.source_id for b in h.source_bindings}),
        "is_planned": h.is_planned_concept,
    }
    bkcc = sorted({
        *(x.bkcc_value for x in h.business_keys if x.bkcc_value),
        *(f"col:{x.bkcc_col}" for x in h.business_keys if x.bkcc_col),
    })
    if bkcc:
        out["bkcc"] = bkcc
    if h.survivorship_priority:
        out["survivorship_priority"] = list(h.survivorship_priority)
    return out


def _compact_link(k: m.CertifiedLinkSpec) -> dict[str, Any]:
    out: dict[str, Any] = {
        "link_name": k.link_name,
        "kind": k.link_kind,
        "participants": [p.hub_name for p in k.participants],
    }
    has_details = any(
        p.role_name or p.is_nullable is not None or p.bkcc_value or p.bkcc_col
        for p in k.participants
    )
    if has_details:
        out["participant_details"] = [
            {
                "hub": p.hub_name,
                **({"role": p.role_name} if p.role_name else {}),
                **({"nullable": p.is_nullable} if p.is_nullable is not None else {}),
                **(
                    {"bkcc": f"col:{p.bkcc_col}" if p.bkcc_col else p.bkcc_value}
                    if (p.bkcc_value or p.bkcc_col)
                    else {}
                ),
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
        "object_name": pb.object_name,
        "kind": pb.object_kind,
        "root_hub": pb.root_hub,
        "targets": list(pb.target_satellites_or_links),
    }
    if pb.grain_cols:
        out["grain_cols"] = list(pb.grain_cols)
    if pb.hops:
        out["hops"] = [
            {
                "link_name": hp.link_name,
                **({"from_fk_col": hp.from_fk_col} if hp.from_fk_col else {}),
                **({"to_fk_col": hp.to_fk_col} if hp.to_fk_col else {}),
            }
            for hp in pb.hops
        ]
    return out


def _compact_ir(
    ir: m.CertifiedVaultIR,
    *,
    comp: bool = False,
    fl: set[str] | None = None,
    cap: int | None = None,
) -> dict[str, Any]:
    flag = fl or set()
    out: dict[str, Any] = {
        "project_id": ir.project_id,
        "wave_number": ir.wave_number,
        "ontology_version": ir.ontology_version,
        "hubs": [_compact_hub(h) for h in ir.hubs[:cap]],
        "links": [_compact_link(k) for k in ir.links[:cap]],
        "satellites": [
            {
                "sat_name": s.sat_name,
                "kind": s.sat_kind,
                "parent": s.parent_name,
                "is_bitemporal": s.is_bitemporal,
            }
            | (
                {
                    "col_count": len(ts),
                    "pii_count": sum(a.is_pii for a in attrs),
                    "type_hist": dict(Counter(ts)),
                }
                if comp
                and s.sat_name not in flag
                and s.parent_name not in flag
                and s.sat_kind == "STANDARD"
                and len(ts) < 8
                else {
                    "cdks": s.child_dependent_keys,
                    "driving_keys": s.driving_keys,
                    "applied_dts_col": s.applied_dts_col,
                    "attrs": [
                        f"{a.name}:{t}" if comp else a.name
                        for a, t in zip(attrs, ts, strict=True)
                    ],
                }
            )
            for s in ir.satellites[:cap]
            for attrs in (s.attributes,)
            for ts in (
                [
                    a.logical_type if isinstance(a.logical_type, str) else a.logical_type.kind
                    for a in attrs
                ],
            )
        ],
        "justifications": _jl(ir.justifications),
    }
    if ir.reference_tables:
        out["reference_tables"] = [
            {
                "ref_name": r.ref_name,
                "enum_uri": r.enum_uri,
                "code_col": r.code_col,
                "label_col": r.label_col,
                "code_count": len(r.codes),
            }
            for r in ir.reference_tables[:cap]
        ]
    if ir.pit_bridges:
        out["pit_bridges"] = [_compact_pit_bridge(pb) for pb in ir.pit_bridges[:cap]]
    return out


def _ser_tbl(t: m.TableProfile, compact: bool) -> dict[str, Any]:
    cols: Any = (
        [
            (
                c.col_name,
                c.sql_type,
                c.pk_ord,
                c.fk_ref,
                round(c.null_ratio, 3),
                round(c.surrogate_score, 2),
                c.pii_tags[0] if c.pii_tags else None,
            )
            for c in t.columns
        ]
        if compact
        else [
            c.model_dump(mode="json", exclude={"sample_values", "top_value_frequencies"})
            for c in t.columns
        ]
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
